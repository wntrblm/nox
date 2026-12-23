# Copyright 2024 Alethea Katherine Flowers
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import types
import typing
from concurrent.futures import CancelledError
from unittest import mock

import pytest
from colorlog.escape_codes import parse_colors

from nox import _merge, _options, _parallel, tasks
from nox.sessions import Result, Session, SessionRunner, Status

if typing.TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from nox.manifest import Manifest


class FakeSession:
    """A minimal stand-in for ``SessionRunner`` for scheduler tests."""

    def __init__(
        self,
        name: str,
        deps: Sequence[FakeSession] = (),
        *,
        allow_parallel: bool | None = True,
    ) -> None:
        self.name = name
        self.friendly_name = name
        self.signatures = [name]
        self.envdir = f".nox/{name}"
        self.func = types.SimpleNamespace(allow_parallel=allow_parallel)
        self._deps = list(deps)
        self.manifest = mock.Mock()
        self.manifest._worker_matches.return_value = [self]

    def get_direct_dependencies(self) -> list[FakeSession]:
        return self._deps


def _fake_runner(session: FakeSession) -> SessionRunner:
    return typing.cast("SessionRunner", session)


def _config(**kwargs: object) -> _options.NoxConfig:
    kwargs.setdefault("stop_on_first_error", False)
    return _options.options.namespace(**kwargs)


def _patch_run_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    failures: Sequence[str] = (),
    calls: list[str] | None = None,
) -> None:
    def fake_run_session(
        session: SessionRunner,
        _global_config: object,
        _children: object,
        **_kwargs: object,
    ) -> tuple[Result, str]:
        if calls is not None:
            calls.append(session.friendly_name)
        status = Status.FAILED if session.friendly_name in failures else Status.SUCCESS
        return Result(
            session, status, duration=0.0
        ), f"output of {session.friendly_name}"

    monkeypatch.setattr(_parallel, "_run_session", fake_run_session)


def _run(sessions: list[FakeSession], config: object, jobs: int = 4) -> list[Result]:
    runners = [_fake_runner(s) for s in sessions]
    return _parallel.run_manifest_parallel(
        typing.cast("Manifest", runners), typing.cast("typing.Any", config), jobs
    )


def test_parallel_all_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _patch_run_session(monkeypatch, calls=calls)
    sessions = [FakeSession(name) for name in ("a", "b", "c")]

    results = _run(sessions, _config(), jobs=3)

    assert [r.status for r in results] == [Status.SUCCESS] * 3
    # Results are returned in queue order regardless of completion order.
    assert [r.session.friendly_name for r in results] == ["a", "b", "c"]
    assert sorted(calls) == ["a", "b", "c"]


def test_parallel_respects_requires_ordering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    _patch_run_session(monkeypatch, calls=calls)
    a = FakeSession("a")
    c = FakeSession("c", deps=[a])

    results = _run([a, c], _config(), jobs=4)

    # ``c`` requires ``a``, so it must not start until ``a`` has finished.
    assert calls == ["a", "c"]
    assert all(r.status is Status.SUCCESS for r in results)


def test_parallel_prerequisite_failure_cascades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    _patch_run_session(monkeypatch, failures=["d"], calls=calls)
    d = FakeSession("d")
    e = FakeSession("e", deps=[d])

    results = _run([d, e], _config(), jobs=4)

    by_name = {r.session.friendly_name: r for r in results}
    assert by_name["d"].status is Status.FAILED
    assert by_name["e"].status is Status.ABORTED
    assert by_name["e"].reason is not None
    assert "d was not successful" in by_name["e"].reason
    # The aborted session never spawns a subprocess.
    assert "e" not in calls


def test_parallel_stop_on_first_error(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _patch_run_session(monkeypatch, failures=["x"], calls=calls)
    x = FakeSession("x")
    y = FakeSession("y")

    # jobs=1 forces serial submission, so the failure stops ``y`` from starting.
    results = _run([x, y], _config(stop_on_first_error=True), jobs=1)

    assert calls == ["x"]
    assert [r.session.friendly_name for r in results] == ["x"]


def _patch_run_session_tracking_concurrency(
    monkeypatch: pytest.MonkeyPatch, overlap_timeout: float = 0.05
) -> dict[str, int]:
    """Patch ``_run_session`` with a fake that records peak concurrency.

    The returned dict maps each session's envdir (and the ``"total"`` key) to
    the largest number of simultaneously-running sessions observed. Each fake
    session holds until a second one is running or ``overlap_timeout`` passes.
    Tests that expect an overlap need a long timeout, so a slow runner can't
    finish one session before the next one starts.
    """
    lock = threading.Lock()
    overlapped = threading.Event()
    concurrent: dict[str, int] = {}
    peak: dict[str, int] = {}

    def fake_run_session(
        session: SessionRunner,
        _global_config: object,
        _children: object,
        **_kwargs: object,
    ) -> tuple[Result, str]:
        with lock:
            for key in (session.envdir, "total"):
                concurrent[key] = concurrent.get(key, 0) + 1
                peak[key] = max(peak.get(key, 0), concurrent[key])
            if concurrent["total"] > 1:
                overlapped.set()
        overlapped.wait(overlap_timeout)
        with lock:
            for key in (session.envdir, "total"):
                concurrent[key] -= 1
        return Result(session, Status.SUCCESS, duration=0.0), ""

    monkeypatch.setattr(_parallel, "_run_session", fake_run_session)
    return peak


def test_parallel_serializes_shared_envdir(monkeypatch: pytest.MonkeyPatch) -> None:
    # Runners that share an envdir (duplicated friendly names under
    # --force-python) must never run at the same time: the children would
    # create/delete the same virtualenv concurrently and corrupt it.
    peak = _patch_run_session_tracking_concurrency(monkeypatch)
    first, second = FakeSession("test(x=1)"), FakeSession("test(x=1)")

    results = _run([first, second], _config(), jobs=2)

    assert [r.status for r in results] == [Status.SUCCESS] * 2
    assert peak[".nox/test(x=1)"] == 1


def test_parallel_opted_in_sessions_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    peak = _patch_run_session_tracking_concurrency(monkeypatch, overlap_timeout=5)
    sessions = [FakeSession("a"), FakeSession("b")]

    results = _run(sessions, _config(), jobs=2)

    assert [r.status for r in results] == [Status.SUCCESS] * 2
    assert peak["total"] == 2


def test_parallel_exclusive_without_allow_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sessions that don't opt in with allow_parallel=True never run
    # concurrently, even when there is spare capacity.
    peak = _patch_run_session_tracking_concurrency(monkeypatch)
    sessions = [
        FakeSession("a", allow_parallel=False),
        FakeSession("b", allow_parallel=False),
    ]

    results = _run(sessions, _config(), jobs=2)

    assert [r.status for r in results] == [Status.SUCCESS] * 2
    assert peak["total"] == 1


def test_parallel_global_default_allows_overlap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sessions that don't set allow_parallel= inherit --allow-parallel.
    peak = _patch_run_session_tracking_concurrency(monkeypatch, overlap_timeout=5)
    sessions = [
        FakeSession("a", allow_parallel=None),
        FakeSession("b", allow_parallel=None),
    ]

    results = _run(sessions, _config(allow_parallel=True), jobs=2)

    assert [r.status for r in results] == [Status.SUCCESS] * 2
    assert peak["total"] == 2


def test_parallel_unset_sessions_exclusive_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without --allow-parallel, unset sessions still run one at a time.
    peak = _patch_run_session_tracking_concurrency(monkeypatch)
    sessions = [
        FakeSession("a", allow_parallel=None),
        FakeSession("b", allow_parallel=None),
    ]

    results = _run(sessions, _config(), jobs=2)

    assert [r.status for r in results] == [Status.SUCCESS] * 2
    assert peak["total"] == 1


def test_parallel_explicit_false_beats_global(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # allow_parallel=False keeps a session exclusive even under --allow-parallel.
    peak = _patch_run_session_tracking_concurrency(monkeypatch)
    sessions = [
        FakeSession("a", allow_parallel=False),
        FakeSession("b", allow_parallel=False),
    ]

    results = _run(sessions, _config(allow_parallel=True), jobs=2)

    assert [r.status for r in results] == [Status.SUCCESS] * 2
    assert peak["total"] == 1


def test_parallel_exclusive_session_runs_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An exclusive session must not overlap with opted-in sessions either:
    # nothing may be running when it starts, and nothing may start beside it.
    lock = threading.Lock()
    running: set[str] = set()
    overlaps: list[set[str]] = []

    def fake_run_session(
        session: SessionRunner,
        _global_config: object,
        _children: object,
        **_kwargs: object,
    ) -> tuple[Result, str]:
        name = session.friendly_name
        with lock:
            running.add(name)
            if "c" in running and len(running) > 1:
                overlaps.append(set(running))
        time.sleep(0.05)
        with lock:
            running.discard(name)
        return Result(session, Status.SUCCESS, duration=0.0), ""

    monkeypatch.setattr(_parallel, "_run_session", fake_run_session)
    sessions = [
        FakeSession("a"),
        FakeSession("b"),
        FakeSession("c", allow_parallel=False),
        FakeSession("d"),
    ]

    results = _run(sessions, _config(), jobs=4)

    assert [r.status for r in results] == [Status.SUCCESS] * 4
    assert not overlaps


@pytest.mark.parametrize("parallel_worker", [False, True])
def test_session_parallel(parallel_worker: bool) -> None:
    config = _config(parallel=1, parallel_worker=parallel_worker)
    runner = types.SimpleNamespace(global_config=config)
    session = Session(typing.cast("SessionRunner", runner))

    assert session.parallel is parallel_worker


def test_child_argv_marks_parallel_worker() -> None:
    config = _config(parallel=4)
    argv = _parallel._child_argv(config, _fake_runner(FakeSession("tests")), "r.json")
    child_config = _options.options.parse_args(argv[3:])

    assert child_config.parallel_worker is True
    assert child_config.parallel == 1
    assert config.parallel_worker is False
    assert config.parallel == 4


def test_parallel_worker_is_internal() -> None:
    assert not hasattr(_options.NoxfileOptions(), "parallel_worker")
    assert "--parallel-worker" not in _options.options.parser().format_help()


@pytest.mark.parametrize(
    ("args", "allow_parallel", "expected"),
    [
        ([], True, False),
        (["-j", "1"], True, False),
        (["-j", "2"], True, True),
        (["-j", "2"], False, False),
        (["-j", "2", "--allow-parallel"], None, True),
    ],
)
def test_session_parallel_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    allow_parallel: bool | None,
    expected: bool,
) -> None:
    monkeypatch.setenv("NOX_PARALLEL", "1")
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    noxfile = tmp_path / "noxfile.py"
    noxfile.write_text(
        f"""import nox

@nox.session(venv_backend="none", allow_parallel={allow_parallel!r})
@nox.parametrize("index", [1, 2])
def probe(session, index):
    session.log(f"parallel={{session.parallel}}")

@nox.session(venv_backend="none", allow_parallel=False)
def exclusive(session):
    session.log(f"parallel={{session.parallel}}")
""",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "nox",
            "--noxfile",
            str(noxfile),
            "--session",
            "probe",
            "exclusive",
            "--nocolor",
            *args,
        ],
        capture_output=True,
        check=False,
        encoding="utf-8",
        timeout=30,
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode == 0, output
    assert output.count(f"parallel={expected}") == 3


@pytest.mark.parametrize("jobs", [1, 2])
def test_required_wheel_path(tmp_path: Path, jobs: int) -> None:
    _write_noxfile(
        tmp_path,
        """import os
import sys
from pathlib import Path

import nox

@nox.session(venv_backend="none")
def build(session):
    wheel = Path("dist") / f"example-{session.posargs[0]}-py3-none-any.whl"
    wheel.parent.mkdir(exist_ok=True)
    wheel.write_text(session.posargs[0], encoding="utf-8")
    session.set_output("superseded")
    session.set_output(str(wheel))

@nox.session(venv_backend="none", requires=["build"])
def test_wheel(session):
    value = session.required["build"]
    wheel = Path(value)
    assert wheel.name == f"example-{session.posargs[0]}-py3-none-any.whl"
    assert wheel.read_text(encoding="utf-8") == session.posargs[0]
    assert all(value not in arg for arg in sys.argv)
    assert all(value not in entry for entry in os.environ.values())
""",
    )
    for version in ("1", "2"):
        completed = _run_nox_cli(tmp_path, jobs, "-s", "test_wheel", "--", version)
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, output

        report = (tmp_path / "report.json").read_text(encoding="utf-8")
        wheel_name = f"example-{version}-py3-none-any.whl"
        assert wheel_name not in report + output
        assert "superseded" not in report + output
        data = json.loads(report)
        assert set(data) == {"result", "sessions"}
        assert [entry["name"] for entry in data["sessions"]] == ["build", "test_wheel"]
        for entry in data["sessions"]:
            assert set(entry) == {
                "args",
                "name",
                "result",
                "result_code",
                "reason",
                "signatures",
                "duration",
            }


def _write_noxfile(tmp_path: Path, source: str) -> None:
    noxfile = tmp_path / "noxfile.py"
    noxfile.write_text(source, encoding="utf-8")


def _run_nox_cli(
    tmp_path: Path, jobs: int, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "nox",
            "-j",
            str(jobs),
            "--allow-parallel",
            "--nocolor",
            "--report",
            "report.json",
            *args,
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        encoding="utf-8",
        timeout=30,
    )


@pytest.mark.parametrize("jobs", [1, 2])
def test_required_only_contains_unambiguous_direct_exports(
    tmp_path: Path, jobs: int
) -> None:
    _write_noxfile(
        tmp_path,
        """import nox

nox.options.default_venv_backend = "none"

@nox.session
def ancestor(session):
    session.set_output("transitive")

@nox.session(requires=["ancestor"])
@nox.parametrize("flavor", [nox.param("one", id="one")])
def singleton(session, flavor):
    assert session.required == {"ancestor": "transitive"}
    session.set_output(flavor)

@nox.session(python="3.12")
@nox.parametrize("flavor", ["a", "b"])
def matrix(session, flavor):
    if flavor == "b":
        session.set_output("qualified")

@nox.session
@nox.parametrize("flavor", [nox.param("first", id="flavor='same'"),
                            nox.param("second", id='flavor="same"')])
def duplicate(session, flavor):
    assert flavor == "second"
    session.set_output("ambiguous")

@nox.session
def unrelated(session):
    session.set_output("unrelated")

@nox.session
def empty(session):
    session.set_output("")

@nox.session
def no_export(session):
    return object()

@nox.session(
    python="3.12",
    requires=["singleton", "matrix", "matrix-{python}", 'matrix-{python}( flavor = "b" )',
              'duplicate( flavor = "same" )', "empty", "no_export"],
)
def consume(session):
    assert session.required == {"singleton": "one", 'matrix-3.12( flavor = "b" )': "qualified",
                                "empty": ""}, session.required
    try:
        session.required["extra"] = "value"
    except TypeError:
        pass
    else:
        session.error("prerequisite outputs must be read-only")
""",
    )
    completed = _run_nox_cli(tmp_path, jobs, "-s", "unrelated", "consume")
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("jobs", [1, 2])
@pytest.mark.parametrize("producer_status", ["skipped", "failed", "aborted"])
def test_required_discards_unsuccessful_exports(
    tmp_path: Path, jobs: int, producer_status: str
) -> None:
    _write_noxfile(
        tmp_path,
        """import nox

@nox.session(venv_backend="none")
def build(session):
    session.set_output("discarded-output")
    if session.posargs[0] == "skipped":
        session.skip("skipped build")
    if session.posargs[0] == "aborted":
        session.error("aborted build")
    raise nox.command.CommandFailed()

@nox.session(venv_backend="none", requires=["build"])
def consume(session):
    assert session.required == {}
""",
    )
    completed = _run_nox_cli(tmp_path, jobs, "-s", "consume", "--", producer_status)
    output = completed.stdout + completed.stderr
    skipped = producer_status == "skipped"
    assert completed.returncode == (0 if skipped else 1), output
    report = (tmp_path / "report.json").read_text(encoding="utf-8")
    assert "discarded-output" not in report + output
    results = {
        entry["name"]: entry["result"] for entry in json.loads(report)["sessions"]
    }
    assert results == {
        "build": producer_status,
        "consume": "success" if skipped else "aborted",
    }


@pytest.mark.parametrize("jobs", [1, 2])
def test_required_is_empty_with_no_dependencies(tmp_path: Path, jobs: int) -> None:
    _write_noxfile(
        tmp_path,
        """import nox

@nox.session(venv_backend="none")
def build(session):
    session.set_output("explicitly selected")

@nox.session(venv_backend="none", requires=["build"])
def consume(session):
    assert session.required == {}
""",
    )
    completed = _run_nox_cli(
        tmp_path, jobs, "--no-dependencies", "-s", "build", "consume"
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("jobs", [1, 2])
def test_required_from_worker_with_colliding_selector(
    tmp_path: Path, jobs: int
) -> None:
    _write_noxfile(
        tmp_path,
        """import nox

@nox.session(name="build-3.12", venv_backend="none")
def shadow(session):
    session.error("this session was not selected")

@nox.session(python="3.12", venv_backend="none")
def build(session):
    session.set_output("from build")

@nox.session(venv_backend="none", requires=["build"])
def consume(session):
    assert session.required == {"build": "from build"}
""",
    )
    completed = _run_nox_cli(tmp_path, jobs, "-s", "consume")
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_parallel_worker_requires_the_scheduled_session(tmp_path: Path) -> None:
    _write_noxfile(
        tmp_path,
        """import sys

import nox

if "--parallel-worker" not in sys.argv:
    @nox.session(venv_backend="none")
    def build(session):
        session.set_output("from build")
else:
    @nox.session(name="build-3.12", venv_backend="none")
    def shadow(session):
        session.error("this session was not selected")

@nox.session(venv_backend="none", requires=["build"])
def consume(session):
    session.error("this session should be aborted")
""",
    )
    completed = _run_nox_cli(tmp_path, 2, "-s", "consume")
    output = completed.stdout + completed.stderr
    assert completed.returncode == 1, output
    assert "Worker session not found: build" in output
    assert "this session was not selected" not in output
    assert "this session should be aborted" not in output


@pytest.mark.parametrize(
    "data",
    [
        None,
        "{",
        "[]",
        "{}",
        {"name": 1},
        {"signatures": "build"},
        {"signatures": [1]},
        {"index": "0"},
        {"index": False},
        {"index": -1},
        {"required": []},
        {"required": {"prerequisite": 1}},
    ],
)
def test_parallel_worker_rejects_invalid_data(
    tmp_path: Path, data: str | dict[str, object] | None
) -> None:
    _write_noxfile(
        tmp_path,
        """import nox

@nox.session(venv_backend="none")
def build(session):
    session.error("invalid request ran a session")
""",
    )
    data_path = tmp_path / "data.json"
    if isinstance(data, dict):
        data = json.dumps(
            {
                "name": "build",
                "signatures": ["build"],
                "index": 0,
                "required": {},
                **data,
            }
        )
    if data is not None:
        data_path.write_text(data, encoding="utf-8")
    completed = _run_nox_cli(
        tmp_path,
        1,
        "--parallel-worker",
        "--parallel-worker-data",
        str(data_path),
        "--no-dependencies",
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 3, output
    assert "invalid request ran a session" not in output
    assert "Traceback" not in output
    assert not (tmp_path / "report.json").exists()


def test_set_output_rejects_non_string() -> None:
    session = Session(_fake_runner(FakeSession("producer")))
    with pytest.raises(TypeError, match="must be a string"):
        session.set_output(42)  # type: ignore[arg-type]


def test_child_argv_full() -> None:
    config = _options.options.namespace(
        noxfile="nf.py",
        envdir="ed",
        reuse_venv="yes",
        no_install=True,
        install_only=True,
        default_venv_backend="uv",
        force_venv_backend="none",
        download_python="auto",
        error_on_missing_interpreters=True,
        error_on_external_run=True,
        non_interactive=True,
        verbose=True,
        color=True,
        add_timestamp=True,
        posargs=["-k", "foo"],
    )
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("tests-3.12")),
        "report.json",
    )

    assert argv[:3] == [sys.executable, "-m", "nox"]
    assert "--no-dependencies" in argv
    assert argv[argv.index("--session") + 1] == "tests-3.12"
    assert argv[argv.index("--parallel") + 1] == "1"
    assert argv[argv.index("--report") + 1] == "report.json"
    assert argv[argv.index("--noxfile") + 1] == "nf.py"
    assert argv[argv.index("--envdir") + 1] == "ed"
    assert argv[argv.index("--reuse-venv") + 1] == "yes"
    assert "--no-install" in argv
    assert "--install-only" in argv
    assert argv[argv.index("--default-venv-backend") + 1] == "uv"
    assert argv[argv.index("--force-venv-backend") + 1] == "none"
    assert argv[argv.index("--download-python") + 1] == "auto"
    assert "--error-on-missing-interpreters" in argv
    assert "--error-on-external-run" in argv
    assert "--non-interactive" in argv
    assert "--verbose" in argv
    assert "--forcecolor" in argv
    assert "--add-timestamp" in argv
    assert argv[-3:] == ["--", "-k", "foo"]


def test_child_argv_uses_unique_signature() -> None:
    # With --force-python, parametrized runners for different interpreters
    # share the friendly name (e.g. "test(x=1)" for both 3.10 and 3.11), so
    # -s must use the fully-qualified signature or the child runs them all.
    session = FakeSession("test(x=1)")
    session.signatures = ["test(x=1)", "test-3.10(x=1)", "test-3.10"]
    config = _options.options.namespace(
        noxfile="noxfile.py",
        error_on_missing_interpreters=False,
        error_on_external_run=False,
        color=False,
        posargs=[],
    )
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config), _fake_runner(session), "r.json"
    )
    assert argv[argv.index("--session") + 1] == "test-3.10(x=1)"


def test_child_argv_forwards_python_selection() -> None:
    # Forced/extra/filtered interpreters must reach the child so it rebuilds the
    # same manifest (e.g. the scheduled "tests-3.12" signature exists there too).
    config = _options.options.namespace(
        noxfile="noxfile.py",
        force_pythons=["3.12"],
        extra_pythons=["3.13"],
        pythons=["3.12"],
        error_on_missing_interpreters=False,
        error_on_external_run=False,
        color=False,
        posargs=[],
    )
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("tests-3.12")),
        "r.json",
    )
    assert argv[argv.index("--force-python") + 1] == "3.12"
    assert argv[argv.index("--extra-python") + 1] == "3.13"
    assert argv[argv.index("--python") + 1] == "3.12"


def test_child_argv_minimal() -> None:
    config = _options.options.namespace(
        noxfile="noxfile.py",
        error_on_missing_interpreters=False,
        error_on_external_run=False,
        color=False,
        posargs=[],
    )
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("lint")),
        "r.json",
    )

    assert "--no-error-on-missing-interpreters" in argv
    assert "--no-error-on-external-run" in argv
    assert "--nocolor" in argv
    assert "--" not in argv


def test_child_argv_forwards_fallback_backend() -> None:
    config = _options.options.namespace(
        noxfile="noxfile.py",
        default_venv_backend="uv|virtualenv",
        force_venv_backend="uv|venv",
        error_on_missing_interpreters=False,
        error_on_external_run=False,
        color=False,
        posargs=[],
    )
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("tests")),
        "r.json",
    )
    assert argv[argv.index("--default-venv-backend") + 1] == "uv|virtualenv"
    assert argv[argv.index("--force-venv-backend") + 1] == "uv|venv"


def test_child_argv_pins_explicit_default_values() -> None:
    # An explicit CLI value equal to the class default (--reuse-venv=no against
    # a Noxfile that sets "yes") must still reach the child; otherwise the
    # child re-reads the Noxfile and diverges from the parent.
    config = _options.options.parse_args(["--reuse-venv", "no"])
    noxfile_config = _options.NoxfileOptions()
    noxfile_config.reuse_venv = "yes"
    _merge.merge_noxfile_options(config, noxfile_config)
    assert config.reuse_venv == "no"

    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("tests")),
        "r.json",
    )
    assert argv[argv.index("--reuse-venv") + 1] == "no"


def test_child_argv_forwards_new_options_automatically() -> None:
    # The argv is derived from the option model, so an option _child_argv
    # never names (like --allow-parallel) is forwarded without a code change.
    config = _options.options.parse_args(["--allow-parallel", "-R"])
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("tests")),
        "r.json",
    )
    assert "--allow-parallel" in argv
    # -R is an alias; the fields finalize() resolves it into are forwarded.
    assert "-R" not in argv
    assert argv[argv.index("--reuse-venv") + 1] == "yes"
    assert "--no-install" in argv


def test_child_argv_omits_unset_options(monkeypatch: pytest.MonkeyPatch) -> None:
    # Options left at their defaults are re-derived by the child (same
    # environment, same Noxfile) instead of being pinned on the command line.
    monkeypatch.delenv("CI", raising=False)
    config = _options.options.parse_args([])
    argv = _parallel._child_argv(
        typing.cast("typing.Any", config),
        _fake_runner(FakeSession("tests")),
        "r.json",
    )
    assert "--envdir" not in argv
    assert "--reuse-venv" not in argv
    assert "--error-on-missing-interpreters" not in argv
    # ALWAYS-forwarded pairs pin the env-dependent default explicitly.
    assert "--no-error-on-missing-interpreters" in argv


def _report_data(
    *, result: str = "success", reason: object = None, duration: float = 1.5
) -> dict[str, object]:
    """A ``--report`` file's contents for a single session named ``x``."""
    return {
        "result": 1,
        "sessions": [
            {
                "name": "x",
                "result": result,
                "result_code": 1,
                "reason": reason,
                "signatures": ["x"],
                "duration": duration,
            }
        ],
    }


def _write_report(
    path: str, *, result: str = "success", reason: object = None, duration: float = 1.5
) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(_report_data(result=result, reason=reason, duration=duration), f)


def test_read_report_success(tmp_path: object) -> None:
    path = str(tmp_path / "r.json")  # type: ignore[operator]
    _write_report(path, result="success", duration=2.0)
    result = _parallel._read_report(path, _fake_runner(FakeSession("x")), returncode=0)
    assert result.status is Status.SUCCESS
    assert result.duration == 2.0


def test_read_report_skipped_keeps_reason(tmp_path: object) -> None:
    path = str(tmp_path / "r.json")  # type: ignore[operator]
    _write_report(path, result="skipped", reason="no interpreter")
    result = _parallel._read_report(path, _fake_runner(FakeSession("x")), returncode=0)
    assert result.status is Status.SKIPPED
    assert result.reason == "no interpreter"


def test_read_report_nonzero_returncode_overrides_passing_report(
    tmp_path: object,
) -> None:
    # A child that ran an extra notified session may exit non-zero while its
    # first (scheduled) session passed; the failure must not be swallowed.
    path = str(tmp_path / "r.json")  # type: ignore[operator]
    _write_report(path, result="success", duration=3.0)
    result = _parallel._read_report(path, _fake_runner(FakeSession("x")), returncode=1)
    assert result.status is Status.FAILED
    assert result.duration == 3.0


@pytest.mark.parametrize(
    ("returncode", "expected"),
    [(0, Status.SUCCESS), (1, Status.FAILED)],
)
def test_read_report_missing_falls_back_to_returncode(
    tmp_path: object, returncode: int, expected: Status
) -> None:
    path = str(tmp_path / "missing.json")  # type: ignore[operator]
    result = _parallel._read_report(
        path, _fake_runner(FakeSession("x")), returncode=returncode
    )
    assert result.status is expected


@pytest.mark.parametrize("contents", ["{", "[]", '{"sessions": [{"result": 1}]}'])
def test_read_report_malformed_falls_back_to_returncode(
    tmp_path: Path, contents: str
) -> None:
    report = tmp_path / "report.json"
    report.write_text(contents, encoding="utf-8")
    result = _parallel._read_report(str(report), _fake_runner(FakeSession("x")), 0)
    assert result.status is Status.SUCCESS
    assert result.output is None


@pytest.mark.parametrize(
    ("status", "output", "returncode", "expected"),
    [
        ("success", "", 0, ""),
        ("success", {"invalid": "output"}, 0, None),
        ("success", "unusable", 1, None),
        ("skipped", "unusable", 0, None),
    ],
)
def test_read_report_uses_only_successful_string_outputs(
    tmp_path: Path, status: str, output: object, returncode: int, expected: str | None
) -> None:
    report = tmp_path / "report.json"
    data = {"sessions": [{"result": status, "output": output}]}
    report.write_text(json.dumps(data), encoding="utf-8")
    result = _parallel._read_report(
        str(report), _fake_runner(FakeSession("x")), returncode
    )
    assert result.output == expected


def test_reporter_render() -> None:
    reporter = _parallel._Reporter(color=False, tty=False, total=2)
    reporter._active = {"a": 100.0, "b": 100.0}
    reporter._preview = {"a": "compiling module x"}
    lines = reporter._render(105.0, width=0)
    # A summary header, then a line per running session (``a`` has a preview).
    assert lines == [
        "nox > --parallel: running 2 · passed 0 · failed 0 · queued 0",
        "⠋ a (5s)  compiling module x",
        "⠋ b (5s)",
    ]


def test_reporter_render_header_counts() -> None:
    reporter = _parallel._Reporter(color=False, tty=False, total=6)
    reporter._active = {"a": 100.0, "b": 100.0}
    reporter._passed = 2
    reporter._failed = 1
    # queued = total - (passed + failed) - running = 6 - 3 - 2 = 1
    assert reporter._render(105.0, width=0)[0] == (
        "nox > --parallel: running 2 · passed 2 · failed 1 · queued 1"
    )
    # No running sessions -> nothing is drawn.
    reporter._active = {}
    assert reporter._render(105.0, width=0) == []
    # Narrow width hard-truncates the (plain) header.
    reporter._active = {"a": 100.0}
    header = reporter._render(105.0, width=8)[0]
    assert len(header) == 7
    assert "\x1b" not in header


def test_reporter_render_truncates_to_width() -> None:
    reporter = _parallel._Reporter(color=False, tty=False, total=1)
    reporter._active = {"a": 100.0}
    reporter._preview = {"a": "x" * 200}
    # Wide enough for the header plus a trimmed preview: fills width - 1.
    assert len(reporter._render(105.0, width=20)[1]) == 19
    # No room for a preview after the header: session line only, no trailing spaces.
    assert reporter._render(105.0, width=11)[1] == "⠋ a (5s)"
    # Too narrow even for the header: hard truncation to width - 1.
    line = reporter._render(105.0, width=5)[1]
    assert len(line) == 4
    assert "\x1b" not in line


def test_reporter_render_uses_ascii_spinner_for_legacy_encoding() -> None:
    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding="cp1252") as stream:
        reporter = _parallel._Reporter(color=False, tty=True, total=1)
        reporter.stream = stream
        reporter._active = {"a": 100.0}
        assert reporter._render(105.0, width=0)[1] == "| a (5s)"


@pytest.mark.parametrize("encoding", ["cp932", "ascii"])
def test_reporter_header_uses_ascii_for_legacy_encoding(encoding: str) -> None:
    # Neither can encode the middle dot separating the counters.
    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding=encoding) as stream:
        reporter = _parallel._Reporter(color=False, tty=True, total=1)
        reporter.stream = stream
        reporter._active = {"a": 100.0}
        reporter._skipped = 1
        header = reporter._render(105.0, width=0)[0]
        assert "\u00b7" not in header
        header.encode(encoding)


def test_reporter_escapes_unencodable_output() -> None:
    # Session names and child output are arbitrary text; a strict legacy
    # console must not abort the run.
    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding="ascii") as stream:
        with _parallel._Reporter(color=False, tty=False) as reporter:
            reporter.stream = stream
            reporter.started("tést")
            reporter.finished(
                "tést",
                Result(_fake_runner(FakeSession("tést")), Status.SUCCESS, duration=0.0),
                "───\n",
            )
        stream.flush()
        out = buffer.getvalue().decode("ascii")
    assert "Starting session t\\xe9st..." in out
    assert "+ t\\xe9st: success" in out
    assert "\\u2500\\u2500\\u2500" in out


def test_reporter_render_escapes_before_truncating() -> None:
    # Escaping after truncation would let the written line outgrow the width
    # the board accounts for, so redraws leave stale rows behind.
    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding="cp1252") as stream:
        reporter = _parallel._Reporter(color=False, tty=True, total=1)
        reporter.stream = stream
        reporter._active = {"tést": 100.0}
        reporter._preview = {"tést": "─" * 100}
        line = reporter._render(105.0, width=40)[1]
        assert line.startswith("| tést (5s)  \\u2500\\u2500")
        assert len(line) == 39
        assert len(line.encode("cp1252")) == 39


def test_reporter_render_color() -> None:
    reporter = _parallel._Reporter(color=True, tty=False, total=1)
    reporter._active = {"a": 100.0}
    reporter._preview = {"a": "installing"}
    reporter._skipped = 1
    header, line = reporter._render(105.0, width=0)
    bold, dim, reset = (parse_colors(c) for c in ("bold", "thin", "reset"))
    assert f"{bold}\x1b[35mnox > --parallel:{reset}" in header  # bold purple prefix
    assert "\x1b[34m" in header  # blue "running"
    assert "\x1b[32m" in header  # green "passed"
    assert "\x1b[31m" in header  # red "failed"
    assert "\x1b[33m" in header  # yellow "queued"
    assert f"{dim}skipped{reset}" in header  # dim "skipped"
    assert "\x1b[36m" in line  # cyan spinner/name
    assert "\x1b[32m" in line  # green elapsed time
    assert f"{dim}installing{reset}" in line  # dim preview
    assert bold in line  # bold name


def test_reporter_update_preview() -> None:
    reporter = _parallel._Reporter(color=False, tty=False)
    reporter._active = {"a": 0.0}
    # ANSI escapes are stripped so truncation can't corrupt the terminal.
    reporter.update("a", "\x1b[32mnox > installing\x1b[0m\n")
    assert reporter._preview["a"] == "nox > installing"
    # Blank lines don't clobber the last meaningful preview.
    reporter.update("a", "   \n")
    assert reporter._preview["a"] == "nox > installing"
    # Carriage-return redraws keep only the latest segment.
    reporter.update("a", "10%\r50%\r100%\n")
    assert reporter._preview["a"] == "100%"


def test_reporter_started_and_finished(capsys: pytest.CaptureFixture[str]) -> None:
    with _parallel._Reporter(color=False, tty=False) as reporter:
        reporter.started("a")
        reporter.finished(
            "a",
            Result(_fake_runner(FakeSession("a")), Status.SUCCESS, duration=0.0),
            "session output\n",
        )
    out = capsys.readouterr().out
    assert "experimental" not in out
    assert "Starting session a..." in out
    assert "✓ a: success" in out
    assert "session output" in out


def test_reporter_aborted_shows_reason(capsys: pytest.CaptureFixture[str]) -> None:
    reporter = _parallel._Reporter(color=False, tty=False)
    reporter.finished(
        "e",
        Result(
            _fake_runner(FakeSession("e")),
            Status.ABORTED,
            reason="Prerequisite session d was not successful",
            duration=0,
        ),
        "",
    )
    out = capsys.readouterr().out
    assert "↯ e: aborted" in out
    assert "Prerequisite session d was not successful" in out
    assert reporter._failed == 1


def test_reporter_counts_skipped_separately() -> None:
    reporter = _parallel._Reporter(color=False, tty=False, total=3)
    reporter.finished(
        "s",
        Result(_fake_runner(FakeSession("s")), Status.SKIPPED, duration=0.0),
        "",
    )
    assert reporter._passed == 0
    assert reporter._skipped == 1
    reporter._active = {"a": 100.0}
    header = reporter._render(105.0, width=0)[0]
    assert "skipped 1" in header
    # queued = total - done - running = 3 - 1 - 1 = 1
    assert "queued 1" in header


def test_reporter_block_without_output_or_reason(
    capsys: pytest.CaptureFixture[str],
) -> None:
    reporter = _parallel._Reporter(color=False, tty=False)
    reporter._emit_block(
        "x",
        Result(_fake_runner(FakeSession("x")), Status.SUCCESS, duration=0),
        "",
    )
    out = capsys.readouterr().out
    assert "✓ x: success" in out


def test_reporter_block_uses_ascii_symbol_for_legacy_encoding() -> None:
    buffer = io.BytesIO()
    with io.TextIOWrapper(buffer, encoding="cp1252") as stream:
        reporter = _parallel._Reporter(color=False, tty=False)
        reporter.stream = stream
        reporter._emit_block(
            "x",
            Result(_fake_runner(FakeSession("x")), Status.SUCCESS, duration=0),
            "",
        )
        stream.flush()
        assert "+ x: success" in buffer.getvalue().decode("cp1252")


def test_run_session_spawns_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_child_argv(
        _global_config: object, _session: object, report_path: str, **_kwargs: object
    ) -> list[str]:
        report = _report_data(duration=0.5)
        code = (
            "import json,sys;"
            f"open({report_path!r}, 'w').write({json.dumps(json.dumps(report))});"
            "print('child output')"
        )
        return [sys.executable, "-c", code]

    monkeypatch.setattr(_parallel, "_child_argv", fake_child_argv)
    seen: list[str] = []
    result, output = _parallel._run_session(
        _fake_runner(FakeSession("x")),
        _config(),
        _parallel._Children(),
        on_line=seen.append,
    )
    assert result.status is Status.SUCCESS
    assert result.duration == 0.5
    assert "child output" in output
    assert any("child output" in line for line in seen)

    # Without a callback (the default), output is still captured.
    _, output2 = _parallel._run_session(
        _fake_runner(FakeSession("x")), _config(), _parallel._Children()
    )
    assert "child output" in output2


@pytest.mark.parametrize(
    "request_action", ["unlink()", "write_text('{', encoding='utf-8')"]
)
def test_run_session_uses_report_when_request_is_lost_or_corrupt(
    monkeypatch: pytest.MonkeyPatch, request_action: str
) -> None:
    def fake_child_argv(
        _global_config: object, _session: object, report_path: str, *, data_path: str
    ) -> list[str]:
        report = {"sessions": [{"result": "success", "output": "dist/example.whl"}]}
        code = (
            "from pathlib import Path;"
            f"Path({report_path!r}).write_text({json.dumps(report)!r}, encoding='utf-8');"
            f"Path({data_path!r}).{request_action}"
        )
        return [sys.executable, "-c", code]

    monkeypatch.setattr(_parallel, "_child_argv", fake_child_argv)
    result, _ = _parallel._run_session(
        _fake_runner(FakeSession("x")), _config(), _parallel._Children()
    )
    assert result.status is Status.SUCCESS
    assert result.output == "dist/example.whl"


def test_run_session_preserves_carriage_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Progress-bar style \r redraws must reach the buffered block untranslated
    # so the terminal renders them as overwrites, not as separate lines.
    def fake_child_argv(
        _global_config: object, _session: object, _report_path: str, **_kwargs: object
    ) -> list[str]:
        code = (
            "import sys;"
            " sys.stdout.write('10%\\r50%\\r100%\\n');"
            " sys.stdout.flush();"
            " sys.stdout.buffer.write(b'crlf\\r\\n')"
        )
        return [sys.executable, "-c", code]

    monkeypatch.setattr(_parallel, "_child_argv", fake_child_argv)
    seen: list[str] = []
    _, output = _parallel._run_session(
        _fake_runner(FakeSession("x")),
        _config(),
        _parallel._Children(),
        on_line=seen.append,
    )
    assert "10%\r50%\r100%\n" in output
    # Windows-style line endings are normalized so re-emitting the block
    # doesn't double the carriage returns.
    assert output.endswith("crlf\n")
    # The reader hands each \r-terminated segment to the preview callback.
    assert any(line.endswith("100%\n") for line in seen)


def test_children_stop_all_terminates_running_children() -> None:
    # stop_all is the KeyboardInterrupt path: it must stop whatever child is
    # registered at that moment.
    children = _parallel._Children()
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    with children.spawn(argv, None) as proc:
        children.stop_all()
        proc.wait(timeout=30)
    assert proc.returncode != 0


def test_children_rejects_spawn_after_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    children = _parallel._Children()
    popen = mock.MagicMock()
    monkeypatch.setattr(subprocess, "Popen", popen)

    children.stop_all()

    with pytest.raises(CancelledError), children.spawn(["nox"], None):
        pytest.fail("a worker started a child after shutdown")
    popen.assert_not_called()


def test_children_tracks_process_until_context_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    children = _parallel._Children()
    proc = mock.MagicMock()
    proc.__enter__.return_value = proc
    proc.__exit__.side_effect = lambda *_: children.stop_all()
    stop_procs = mock.Mock()
    monkeypatch.setattr(subprocess, "Popen", mock.Mock(return_value=proc))
    monkeypatch.setattr(_parallel, "_stop_procs", stop_procs)

    with children.spawn(["nox"], None):
        pass

    stop_procs.assert_called_once_with([proc])


def test_stop_procs_escalates_to_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "posix":  # pragma: no cover
        pytest.skip("process groups are POSIX-only")
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: signals.append((pgid, sig)))

    polite = mock.Mock(pid=101)
    polite.wait.return_value = 0
    stubborn = mock.Mock(pid=102)
    stubborn.wait.side_effect = [subprocess.TimeoutExpired("nox", 1), 0]

    _parallel._stop_procs([polite, stubborn])

    assert (101, signal.SIGTERM) in signals
    assert (102, signal.SIGTERM) in signals
    # Only the process that ignored SIGTERM gets SIGKILL.
    assert (102, signal.SIGKILL) in signals
    assert (101, signal.SIGKILL) not in signals


@pytest.mark.parametrize(
    ("value", "expected"),
    [("4", 4), (3, 3), (" auto ", None)],
)
def test_parse_parallel_valid(value: object, expected: int | None) -> None:
    result = _options.parse_parallel(typing.cast("typing.Any", value))
    if expected is None:
        assert result >= 1  # "auto" -> CPU count
    else:
        assert result == expected


@pytest.mark.parametrize("value", ["0", "-2", "bad", None])
def test_parse_parallel_invalid(value: object) -> None:
    with pytest.raises(ValueError, match="parallel"):
        _options.parse_parallel(typing.cast("typing.Any", value))


@pytest.mark.skipif(sys.version_info < (3, 13), reason="Requires Python 3.13+")
@pytest.mark.parametrize(("count", "expected"), [(3, 3), (None, 1)])
def test_parallel_auto_uses_process_cpu_count(
    monkeypatch: pytest.MonkeyPatch, count: int | None, expected: int
) -> None:
    monkeypatch.setattr(os, "process_cpu_count", lambda: count)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert _options.parse_parallel("auto") == expected


@pytest.mark.skipif(sys.version_info >= (3, 13), reason="Requires Python < 3.13")
@pytest.mark.parametrize(("count", "expected"), [(8, 8), (None, 1)])
def test_parallel_auto_falls_back_to_cpu_count(
    monkeypatch: pytest.MonkeyPatch, count: int | None, expected: int
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: count)
    assert _options.parse_parallel("auto") == expected


def test_parallel_cli_option() -> None:
    parser = _options.options.parser()
    assert isinstance(parser.parse_args(["-j", "auto"]).parallel, int)
    assert parser.parse_args(["--parallel", "5"]).parallel == 5
    with pytest.raises(SystemExit):
        parser.parse_args(["-j", "nope"])


def test_parallel_env_invalid_errors_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    # A bad NOX_PARALLEL is reported through parser.error, like any other
    # invalid environment-variable value.
    monkeypatch.setenv("NOX_PARALLEL", "bogus")
    with pytest.raises(SystemExit):
        _options.options.parse_args([])


def test_parallel_env_valid_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOX_PARALLEL", "3")
    assert _options.options.parse_args([]).parallel == 3


def test_invalid_noxfile_parallel_errors() -> None:
    # nox.options.parallel bypasses argparse; the field converter rejects a
    # bad value right at the assignment, not with a traceback deep in the run.
    with pytest.raises(ValueError, match="parallel"):
        _options.options.namespace(parallel="bogus")


def test_zero_noxfile_parallel_errors() -> None:
    # 0 is invalid like on the command line, not a silent "sequential".
    with pytest.raises(ValueError, match="parallel"):
        _options.options.namespace(parallel=0)


def test_notify_refused_in_no_dependencies_mode() -> None:
    # Under --parallel each child runs with --no-dependencies; notify() there
    # would run the target session concurrently with (and in addition to) its
    # own scheduled run, racing on the same envdir.
    runner = types.SimpleNamespace(
        global_config=types.SimpleNamespace(no_dependencies=True),
        manifest=mock.Mock(),
    )
    session = Session(typing.cast("SessionRunner", runner))
    with pytest.raises(ValueError, match="notify"):
        session.notify("other")
    runner.manifest.notify.assert_not_called()


def test_worker_skips_preview_callback_without_tty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without a TTY no status board is drawn, so the per-line preview callback
    # is pure overhead and must not be wired up.
    captured: dict[str, object] = {"on_line": "unset"}

    def fake_run_session(
        session: SessionRunner,
        _global_config: object,
        _children: object,
        on_line: object = None,
        **_kwargs: object,
    ) -> tuple[Result, str]:
        captured["on_line"] = on_line
        return Result(session, Status.SUCCESS, duration=0.0), ""

    monkeypatch.setattr(_parallel, "_run_session", fake_run_session)
    _run([FakeSession("a")], _config())
    assert captured["on_line"] is None


def test_parallel_noxfile_settable() -> None:
    assert hasattr(_options.NoxfileOptions(), "parallel")


def test_result_serialize_includes_reason() -> None:
    session = typing.cast(
        "SessionRunner",
        types.SimpleNamespace(func=types.SimpleNamespace(), name="x", signatures=["x"]),
    )
    result = Result(session, Status.SKIPPED, reason="why")
    assert result.serialize()["reason"] == "why"


def test_run_manifest_dispatches_to_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_parallel(
        _manifest: object, _global_config: object, jobs: int
    ) -> list[Result]:
        captured["jobs"] = jobs
        return []

    monkeypatch.setattr(_parallel, "run_manifest_parallel", fake_parallel)
    config = _options.options.namespace(parallel=3, stop_on_first_error=False)
    manifest = types.SimpleNamespace(
        list_all_sessions=lambda: [(FakeSession("a"), True)]
    )
    tasks.run_manifest(typing.cast("typing.Any", manifest), config)
    assert captured["jobs"] == 3


def test_run_manifest_dispatches_with_global_allow_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # --allow-parallel lets a Noxfile with no allow_parallel= declarations
    # run in parallel.
    captured: dict[str, object] = {}

    def fake_parallel(
        _manifest: object, _global_config: object, jobs: int
    ) -> list[Result]:
        captured["jobs"] = jobs
        return []

    monkeypatch.setattr(_parallel, "run_manifest_parallel", fake_parallel)
    config = _options.options.namespace(
        parallel=3, allow_parallel=True, stop_on_first_error=False
    )
    manifest = types.SimpleNamespace(
        list_all_sessions=lambda: [(FakeSession("a", allow_parallel=None), True)]
    )
    tasks.run_manifest(typing.cast("typing.Any", manifest), config)
    assert captured["jobs"] == 3


def test_allow_parallel_noxfile_and_cli_merge() -> None:
    # nox.options.allow_parallel = True is honored, and --no-allow-parallel
    # on the command line overrides it.
    for argv, noxfile_value, expected in [
        ([], True, True),
        (["--allow-parallel"], False, True),
        (["--no-allow-parallel"], True, False),
    ]:
        config = _options.options.parse_args(argv)
        noxfile_args = _options.NoxfileOptions()
        noxfile_args.allow_parallel = noxfile_value
        _merge.merge_noxfile_options(config, noxfile_args)
        assert config.allow_parallel is expected, (argv, noxfile_value)
