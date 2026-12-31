from __future__ import annotations

import dataclasses
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import typing
from types import SimpleNamespace

import packaging.requirements
import packaging.version
import pytest
import python_discovery

import nox._cli
import nox._options
import nox.virtualenv

if typing.TYPE_CHECKING:
    from pathlib import Path


def test_get_dependencies() -> None:
    if importlib.util.find_spec("tox") is None:
        with pytest.raises(ModuleNotFoundError):
            list(
                nox._cli.get_dependencies(
                    packaging.requirements.Requirement("nox[tox-to-nox]")
                )
            )
    else:
        deps = nox._cli.get_dependencies(
            packaging.requirements.Requirement("nox[tox-to-nox]")
        )
        dep_list = {
            "argcomplete",
            "attrs",
            "cachetools",
            "colorama",
            "colorlog",
            "dependency-groups",
            "distlib",
            "filelock",
            "humanize",
            "jinja2",
            "MarkupSafe",
            "nox",
            "packaging",
            "platformdirs",
            "pluggy",
            "pyproject-api",
            "python-discovery",
            "tomli-w",
            "tox",
            "virtualenv",
        }
        if sys.version_info < (3, 11):
            dep_list.add("tomli")
        # tox's typing-extensions marker varies by version
        assert {d.name for d in deps} - {"typing-extensions"} == dep_list


def test_get_dependencies_memoized(monkeypatch: pytest.MonkeyPatch) -> None:
    requires: dict[str, list[str]] = {
        "a": ['b[x]; extra == "y"', 'c; extra == "y"'],
        "b": ['c; extra == "x"', 'a[y]; extra == "x"'],  # cycle back to a
        "c": [],
    }
    metadata_reads: list[str] = []

    @dataclasses.dataclass
    class FakeMetadataMessage:
        name: str

        def get_all(self, key: str) -> list[str] | None:
            assert key == "requires-dist"
            return requires[self.name] or None

    def fake_metadata(name: str) -> FakeMetadataMessage:
        metadata_reads.append(name)
        return FakeMetadataMessage(name)

    monkeypatch.setattr(importlib.metadata, "metadata", fake_metadata)

    deps = list(nox._cli.get_dependencies(packaging.requirements.Requirement("a[y]")))

    # Every encountered requirement is still yielded (so all specifiers get
    # checked), but each package's metadata is read at most once, and the
    # dependency cycle terminates.
    assert [d.name for d in deps] == ["a", "b", "c", "a", "c"]
    assert metadata_reads == ["a", "b", "c"]


def test_version_check() -> None:
    current_version = packaging.version.Version(importlib.metadata.version("nox"))

    assert nox._cli.check_dependencies([f"nox>={current_version}"])
    assert not nox._cli.check_dependencies([f"nox>{current_version}"])

    plus_one = packaging.version.Version(
        f"{current_version.major}.{current_version.minor}.{current_version.micro + 1}"
    )
    assert not nox._cli.check_dependencies([f"nox>={plus_one}"])


def test_version_check_mandatory_dependency_without_extras(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dependency's own mandatory (markerless) requirements must be
    checked even when nothing requests an extra on it. ``nox`` unconditionally
    requires ``packaging>=26.1``; pretend a too-old ``packaging`` is installed
    and confirm that is caught with no extras involved anywhere."""
    real_version = importlib.metadata.version

    def fake_version(name: str) -> str:
        if name == "packaging":
            return "1.0"
        return real_version(name)

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    assert not nox._cli.check_dependencies(["nox"])


def test_nox_check() -> None:
    with pytest.raises(ValueError, match="Must have a nox"):
        nox._cli.check_dependencies(["packaging"])

    with pytest.raises(ValueError, match="Must have a nox"):
        nox._cli.check_dependencies([])


def test_unmatched_specifier() -> None:
    assert not nox._cli.check_dependencies(["packaging<1", "nox"])


def test_check_requires_python() -> None:
    assert nox._cli.check_requires_python(None, "3.12.1")
    assert nox._cli.check_requires_python("", "3.12.1")
    assert nox._cli.check_requires_python(">=3.9", "3.12.1")
    assert nox._cli.check_requires_python(">=3.9,<4", "3.12.1")
    assert not nox._cli.check_requires_python(">=3.13", "3.12.1")
    assert not nox._cli.check_requires_python("<3.10", "3.12.1")
    # A prerelease interpreter satisfies plain specs, but PEP 440 ordering
    # applies: a beta predates its final release.
    assert nox._cli.check_requires_python(">=3.9", "3.15.0b3")
    assert not nox._cli.check_requires_python(">=3.15", "3.15.0b3")
    assert nox._cli.check_requires_python(">=3.15.0b1", "3.15.0b3")


def test_check_requires_python_invalid() -> None:
    with pytest.raises(SystemExit, match="requires-python"):
        nox._cli.check_requires_python("3.12", "3.12.1")


@pytest.mark.parametrize(
    ("version_info", "expected"),
    [
        ((3, 14, 0, "final", 0), "3.14.0"),
        ((3, 14, 0, "beta", 1), "3.14.0b1"),
    ],
)
def test_format_python_version(
    version_info: tuple[int, int, int, str, int],
    expected: str,
) -> None:
    assert nox._cli._format_python_version(version_info) == expected


def test_venv_python_version(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_venv = SimpleNamespace(_get_env=lambda _env: {"PATH": "/fake/venv/bin"})

    monkeypatch.setattr(shutil, "which", lambda _cmd, **_kwargs: sys.executable)
    version = nox._cli._venv_python_version(fake_venv)  # type: ignore[arg-type]
    assert version == nox._cli._format_python_version(sys.version_info[:5])

    monkeypatch.setattr(shutil, "which", lambda _cmd, **_kwargs: None)
    assert nox._cli._venv_python_version(fake_venv) is None  # type: ignore[arg-type]

    # Discovery failure falls back to probing the interpreter directly.
    monkeypatch.setattr(shutil, "which", lambda _cmd, **_kwargs: sys.executable)
    monkeypatch.setattr(
        python_discovery.PythonInfo, "from_exe", lambda *_args, **_kwargs: None
    )
    version = nox._cli._venv_python_version(fake_venv)  # type: ignore[arg-type]
    assert version == nox._cli._format_python_version(sys.version_info[:5])

    # If the direct probe also fails, give up with None.
    monkeypatch.setattr(
        shutil, "which", lambda _cmd, **_kwargs: "/fake/venv/bin/python"
    )
    assert nox._cli._venv_python_version(fake_venv) is None  # type: ignore[arg-type]


def test_venv_python_version_unwritable_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unwritable discovery cache surfaces lazily as OSError; probe without it."""
    fake_venv = SimpleNamespace(_get_env=lambda _env: {"PATH": "/fake/venv/bin"})
    monkeypatch.setattr(shutil, "which", lambda _cmd, **_kwargs: sys.executable)
    monkeypatch.setattr(nox.virtualenv, "_get_python_discovery_cache", object)

    def fake_from_exe(
        _exe: str, cache: object = None, **_kwargs: object
    ) -> SimpleNamespace:
        if cache is not None:
            raise OSError
        return SimpleNamespace(version_info=(3, 12, 1, "final", 0))

    monkeypatch.setattr(
        python_discovery.PythonInfo, "from_exe", staticmethod(fake_from_exe)
    )
    version = nox._cli._venv_python_version(fake_venv)  # type: ignore[arg-type]
    assert version == "3.12.1"


def test_invalid_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOX_SCRIPT_MODE", "invalid")
    monkeypatch.setattr(sys, "argv", ["nox"])

    with pytest.raises(SystemExit, match="Invalid NOX_SCRIPT_MODE"):
        nox._cli.main()


def test_invalid_backend_envvar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOX_SCRIPT_VENV_BACKEND", "invalid")
    monkeypatch.setattr(sys, "argv", ["nox"])
    # This will return pytest's filename instead, so patching it to None
    monkeypatch.setattr(nox._cli, "get_main_filename", lambda: None)
    monkeypatch.chdir(tmp_path)
    tmp_path.joinpath("noxfile.py").write_text(
        "# /// script\n# dependencies=['nox', 'invalid']\n# ///",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Expected venv_backend one of"):
        nox._cli.main()


def test_invalid_backend_inline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "argv", ["nox"])
    # This will return pytest's filename instead, so patching it to None
    monkeypatch.setattr(nox._cli, "get_main_filename", lambda: None)
    monkeypatch.chdir(tmp_path)
    tmp_path.joinpath("noxfile.py").write_text(
        "# /// script\n# dependencies=['nox', 'invalid']\n# tool.nox.script-venv-backend = 'invalid'\n# ///",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Expected venv_backend one of"):
        nox._cli.main()


@dataclasses.dataclass
class FakeDistribution:
    origin: SimpleNamespace | None


def test_url_dependency() -> None:
    assert nox._cli.check_url_dependency(
        "https://github.com/a/package",
        FakeDistribution(origin=SimpleNamespace(url="https://github.com/a/package")),  # type: ignore[arg-type]
    )
    assert not nox._cli.check_url_dependency(
        "https://github.com/a/package",
        FakeDistribution(origin=None),  # type: ignore[arg-type]
    )
    assert nox._cli.check_url_dependency(
        "https://github.com/a/package@v1.2.3",
        FakeDistribution(  # type: ignore[arg-type]
            origin=SimpleNamespace(
                url="https://github.com/a/package",
                vcs_info=SimpleNamespace(requested_revision="v1.2.3"),
            )
        ),
    )


def test_url_dependency_without_revision_matches_any_revision() -> None:
    dist = FakeDistribution(
        origin=SimpleNamespace(
            url="https://github.com/a/package",
            vcs_info=SimpleNamespace(requested_revision="v1.2.3"),
        )
    )
    assert nox._cli.check_url_dependency("git+https://github.com/a/package", dist)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "dep_url",
    [
        "git+https://user:token@github.com/a/package@v1.2.3",
        "git+https://github.com/a/package/@v1.2.3",
        "git+https://GitHub.com/a/package@v1.2.3",
        "git+https://github.com/a/package@" + "a" * 40,
    ],
)
def test_url_dependency_normalized(dep_url: str) -> None:
    dist = FakeDistribution(
        origin=SimpleNamespace(
            url="https://github.com/a/package",
            vcs_info=SimpleNamespace(requested_revision="v1.2.3", commit_id="a" * 40),
        )
    )
    assert nox._cli.check_url_dependency(dep_url, dist)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "dep_url",
    [
        "git+https://github.com/a/package@v1.2.4",
        "git+https://github.com/a/other@v1.2.3",
        "git+https://github.com/a/package.git@v1.2.3",
        "git+https://github.com:8443/a/package@v1.2.3",
        "git+https://gitlab.com/a/package@v1.2.3",
    ],
)
def test_url_dependency_mismatch(dep_url: str) -> None:
    dist = FakeDistribution(
        origin=SimpleNamespace(
            url="https://github.com/a/package",
            vcs_info=SimpleNamespace(requested_revision="v1.2.3", commit_id="a" * 40),
        )
    )
    assert not nox._cli.check_url_dependency(dep_url, dist)  # type: ignore[arg-type]


def test_url_dependency_archive_with_at() -> None:
    url = "https://example.com/builds/team@prod/pkg-1.0.tar.gz"
    dist = FakeDistribution(origin=SimpleNamespace(url=url, archive_info=None))
    assert nox._cli.check_url_dependency(url, dist)  # type: ignore[arg-type]


def test_url_dependency_git_suffix_is_distinct() -> None:
    dist = FakeDistribution(
        origin=SimpleNamespace(
            url="file:///srv/pkg",
            vcs_info=SimpleNamespace(requested_revision=None, commit_id="a" * 40),
        )
    )
    assert not nox._cli.check_url_dependency("git+file:///srv/pkg.git", dist)  # type: ignore[arg-type]


def test_url_dependency_ssh_username() -> None:
    dist = FakeDistribution(
        origin=SimpleNamespace(
            url="ssh://git@example.com/~/pkg.git",
            vcs_info=SimpleNamespace(requested_revision=None, commit_id="a" * 40),
        )
    )
    assert nox._cli.check_url_dependency("git+ssh://git@example.com/~/pkg.git", dist)  # type: ignore[arg-type]
    assert not nox._cli.check_url_dependency(
        "git+ssh://deploy@example.com/~/pkg.git",
        dist,  # type: ignore[arg-type]
    )


@pytest.mark.skipif(sys.version_info < (3, 13), reason="origin requires Python 3.13")
@pytest.mark.parametrize("revision", [None, "v1.2.3"])
def test_url_dependency_from_metadata(tmp_path: Path, revision: str | None) -> None:
    vcs_info = {"vcs": "git", "commit_id": "a" * 40}
    if revision is not None:
        vcs_info["requested_revision"] = revision
    tmp_path.joinpath("direct_url.json").write_text(
        json.dumps({"url": "https://github.com/a/package", "vcs_info": vcs_info}),
        encoding="utf-8",
    )
    dist = importlib.metadata.PathDistribution(tmp_path)
    url = "git+https://github.com/a/package"
    if revision is not None:
        url += f"@{revision}"

    assert nox._cli.check_url_dependency(url, dist)
    assert not nox._cli.check_url_dependency(
        "git+https://github.com/a/package@other", dist
    )


def test_dependencies_with_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nox._cli, "get_dependencies", lambda x: [x])
    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _: FakeDistribution(
            SimpleNamespace(
                url="https://github.com/wntrblm/nox",
                vcs_info=SimpleNamespace(requested_revision="2024.10.09"),
            )
        ),
    )

    assert nox._cli.check_dependencies(
        ["nox @ git+https://github.com/wntrblm/nox@2024.10.09"]
    )
    assert not nox._cli.check_dependencies(
        ["nox @ git+https://github.com/wntrblm/nox@2024.10.10"]
    )
    assert not nox._cli.check_dependencies(
        ["nox @ git+https://github.com/other/nox@2024.10.09"]
    )


def make_fake_script_venv(**overrides: object) -> SimpleNamespace:
    """A stand-in for the venv run_script_mode builds."""
    defaults: dict[str, object] = {
        "venv_backend": "uv",
        "is_sandboxed": True,
        "_reused": False,
        "create": lambda: None,
        "_get_env": lambda _env: {"PATH": "/fake/venv/bin"},
    }
    return SimpleNamespace(**{**defaults, **overrides})


@pytest.fixture
def script_mode_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[list[str], dict[str, str]]]:
    """Stub the install/exec plumbing at the end of run_script_mode.

    Returns the (command, env) pairs passed to subprocess.run and os.execle.
    """
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        # Interpreter-probe calls pass no env; record them with an empty one.
        calls.append((list(cmd), typing.cast("dict[str, str]", kwargs.get("env", {}))))
        return SimpleNamespace(returncode=0, stdout="")

    def fake_execle(_path: str, *args: object) -> typing.NoReturn:
        calls.append(
            (
                [str(a) for a in args[:-1]],
                typing.cast("dict[str, str]", args[-1]),
            )
        )
        raise SystemExit(0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(shutil, "which", lambda cmd, path=None: f"{path}/{cmd}")
    monkeypatch.setattr(os, "execle", fake_execle)
    monkeypatch.setattr(sys, "argv", ["nox"])
    return calls


def run_main_with_script(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    toml: str,
    *,
    deps_ok: bool = True,
    argv: list[str] | None = None,
) -> tuple[dict[str, object], pytest.ExceptionInfo[SystemExit]]:
    """Run main() against a script-block noxfile written in tmp_path.

    Returns the kwargs run_script_mode received (empty if it never triggered)
    and the resulting SystemExit.
    """
    monkeypatch.delenv("NOX_SCRIPT_MODE", raising=False)
    monkeypatch.setattr(sys, "argv", ["nox", *(argv or [])])
    # This will return pytest's filename instead, so patching it to None
    monkeypatch.setattr(nox._cli, "get_main_filename", lambda: None)
    monkeypatch.setattr(nox._cli, "check_dependencies", lambda _deps: deps_ok)
    monkeypatch.setattr(nox._cli, "execute_workflow", lambda _args: 0)

    captured: dict[str, object] = {}

    def fake_run_script_mode(*_args: object, **kwargs: object) -> typing.NoReturn:
        captured.update(kwargs)
        raise SystemExit(0)

    monkeypatch.setattr(nox._cli, "run_script_mode", fake_run_script_mode)
    monkeypatch.chdir(tmp_path)
    tmp_path.joinpath("noxfile.py").write_text(
        f"# /// script\n{toml}# ///", encoding="utf-8"
    )

    with pytest.raises(SystemExit) as excinfo:
        nox._cli.main()

    return captured, excinfo


@pytest.mark.parametrize("backend", ["uv", "virtualenv"])
def test_run_script_mode_pip_resolution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    backend: str,
    script_mode_exec: list[tuple[list[str], dict[str, str]]],
) -> None:
    """pip must be resolved against the venv's PATH (Windows searches the parent's)."""
    fake_venv = make_fake_script_venv(venv_backend=backend)
    monkeypatch.setattr(
        nox.virtualenv, "get_virtualenv", lambda *_args, **_kwargs: fake_venv
    )

    with pytest.raises(SystemExit):
        nox._cli.run_script_mode(
            "noxfile.py",
            tmp_path,
            reuse=False,
            dependencies=["nox", "cowsay"],
            venv_backend=backend,
            download_python="never",
            requires_python=None,
        )

    expected = (
        [nox.virtualenv.UV, "pip", "install"]
        if backend == "uv"
        else ["/fake/venv/bin/pip", "install"]
    )
    assert script_mode_exec[0][0] == [*expected, "nox", "cowsay"]


def test_run_script_mode_nested_envdir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    script_mode_exec: list[tuple[list[str], dict[str, str]]],
) -> None:
    envdir = tmp_path / "build" / ".nox"
    fake_venv = make_fake_script_venv()
    monkeypatch.setattr(
        nox.virtualenv, "get_virtualenv", lambda *_args, **_kwargs: fake_venv
    )

    with pytest.raises(SystemExit) as excinfo:
        nox._cli.run_script_mode(
            "noxfile.py",
            envdir,
            reuse=False,
            dependencies=["nox"],
            venv_backend="uv",
            download_python="never",
            requires_python=None,
        )

    assert excinfo.value.code == 0
    assert envdir.is_dir()
    assert len(script_mode_exec) == 2


@pytest.mark.parametrize(("is_sandboxed", "backend"), [(True, "uv"), (False, "none")])
def test_run_script_mode_pythonpath_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_sandboxed: bool,
    backend: str,
    script_mode_exec: list[tuple[list[str], dict[str, str]]],
) -> None:
    """A sandboxed script environment must not import from the outer environment."""
    monkeypatch.setenv("PYTHONPATH", "/outer/packages")

    def fake_get_env(env: dict[str, str | None]) -> dict[str, str | None]:
        return {
            "PATH": "/fake/venv/bin",
            "PYTHONPATH": "/outer/packages",
            "OUTER_VAR": "kept",
            **env,
        }

    fake_venv = make_fake_script_venv(
        _get_env=fake_get_env,
        is_sandboxed=is_sandboxed,
        venv_backend=backend,
    )
    monkeypatch.setattr(
        nox.virtualenv, "get_virtualenv", lambda *_args, **_kwargs: fake_venv
    )

    with pytest.raises(SystemExit):
        nox._cli.run_script_mode(
            "noxfile.py",
            tmp_path,
            reuse=False,
            dependencies=["nox", "cowsay"],
            venv_backend=backend,
            download_python="never",
            requires_python=None,
        )

    envs = [env for _cmd, env in script_mode_exec]
    assert len(envs) == 2
    if is_sandboxed:
        # "not in" rather than "is None": a None value would crash the real exec.
        assert all("PYTHONPATH" not in env for env in envs)
        assert all(env["NOX_OUTER_PYTHONPATH"] == "/outer/packages" for env in envs)
    else:
        assert all(env["PYTHONPATH"] == "/outer/packages" for env in envs)
        assert all("NOX_OUTER_PYTHONPATH" not in env for env in envs)
    assert all(env["OUTER_VAR"] == "kept" for env in envs)
    assert all(env["PATH"] == "/fake/venv/bin" for env in envs)
    assert all(env["NOX_SCRIPT_MODE"] == "none" for env in envs)


def test_main_restores_outer_pythonpath(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The re-exec'd child must give sessions the PYTHONPATH the user exported."""
    monkeypatch.setenv("NOX_OUTER_PYTHONPATH", "/outer/packages")
    monkeypatch.delenv("PYTHONPATH", raising=False)

    run_main_with_script(monkeypatch, tmp_path, "")

    assert os.environ["PYTHONPATH"] == "/outer/packages"
    assert "NOX_OUTER_PYTHONPATH" not in os.environ


@pytest.mark.parametrize(
    ("noxfile_verbose", "cli_args", "expected"),
    [
        (False, [], False),
        (True, [], True),
        (False, ["--verbose"], True),
        (True, ["--no-verbose"], False),
    ],
)
@pytest.mark.usefixtures("script_mode_exec")
def test_script_mode_verbose(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    noxfile_verbose: bool,
    cli_args: list[str],
    expected: bool,
) -> None:
    noxfile = tmp_path / "script.py"
    noxfile.write_text(
        '# /// script\n# requires-python = ">=3.10"\n# ///\n', encoding="utf-8"
    )
    monkeypatch.setattr(nox, "options", nox._options.NoxfileOptions())
    nox.options.verbose = noxfile_verbose
    monkeypatch.setenv("NOX_SCRIPT_MODE", "reuse")
    monkeypatch.setattr(
        sys, "argv", [str(noxfile), "--envdir", str(tmp_path), *cli_args]
    )
    monkeypatch.setattr(nox._cli, "get_main_filename", lambda: str(noxfile))
    monkeypatch.setattr(nox._cli, "check_dependencies", lambda _deps: False)
    monkeypatch.setattr(
        nox._cli,
        "_venv_python_version",
        lambda venv: "3.9.0" if venv._reused else "3.12.0",
    )

    calls: list[tuple[object, object]] = []

    def fake_get_virtualenv(*_args: object, **kwargs: object) -> SimpleNamespace:
        reuse = kwargs["reuse_existing"]
        calls.append((reuse, kwargs.get("verbose", False)))
        return make_fake_script_venv(_reused=reuse)

    monkeypatch.setattr(nox.virtualenv, "get_virtualenv", fake_get_virtualenv)

    with pytest.raises(SystemExit) as excinfo:
        nox.main()

    assert excinfo.value.code == 0
    assert calls == [(True, expected), (False, expected)]


@pytest.mark.parametrize(
    ("script_env", "global_env", "toml_value", "cli_args", "expected"),
    [
        ("always", "never", "never", ["--download-python", "never"], "always"),
        (None, None, "always", ["--download-python", "never"], "always"),
        (None, None, None, ["--download-python", "never"], "never"),
        (None, "always", None, [], "always"),
        (None, None, None, [], "auto"),
    ],
)
def test_script_mode_download_python_precedence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    script_env: str | None,
    global_env: str | None,
    toml_value: str | None,
    cli_args: list[str],
    expected: str,
) -> None:
    for var, value in (
        ("NOX_SCRIPT_DOWNLOAD_PYTHON", script_env),
        ("NOX_DOWNLOAD_PYTHON", global_env),
    ):
        if value is None:
            monkeypatch.delenv(var, raising=False)
        else:
            monkeypatch.setenv(var, value)
    monkeypatch.delenv("NOX_SCRIPT_VENV_BACKEND", raising=False)
    toml_line = (
        f"# tool.nox.script-download-python = '{toml_value}'\n" if toml_value else ""
    )
    captured, _ = run_main_with_script(
        monkeypatch,
        tmp_path,
        f"# dependencies=['nox']\n{toml_line}",
        deps_ok=False,
        argv=cli_args,
    )
    assert captured["download_python"] == expected


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        pytest.param(
            '# requires-python = ">=4.0"\n# dependencies=["nox"]\n',
            {"requires_python": ">=4.0", "dependencies": ["nox"]},
            id="mismatch",
        ),
        pytest.param(
            '# requires-python = ">=3.9"\n# dependencies=["nox"]\n',
            None,
            id="satisfied",
        ),
        pytest.param(
            '# requires-python = ">=4.0"\n',
            {"requires_python": ">=4.0", "dependencies": ["nox"]},
            id="implied-nox-dependency",
        ),
    ],
)
def test_script_mode_requires_python(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    toml: str,
    expected: dict[str, object] | None,
) -> None:
    """A failing requires-python triggers script mode; a satisfied one doesn't."""
    captured, excinfo = run_main_with_script(monkeypatch, tmp_path, toml)

    assert excinfo.value.code == 0
    if expected is None:
        assert not captured
    else:
        assert captured["requires_python"] == expected["requires_python"]
        assert captured["dependencies"] == expected["dependencies"]


def test_script_mode_invalid_requires_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An invalid spec must error even when the dependency check already failed."""
    captured, excinfo = run_main_with_script(
        monkeypatch,
        tmp_path,
        "# requires-python = \"3.12\"\n# dependencies=['nox']\n",
        deps_ok=False,
    )

    assert 'Invalid "requires-python"' in str(excinfo.value)
    assert not captured, "Must not reach script mode with an invalid spec"


@pytest.mark.usefixtures("script_mode_exec")
def test_run_script_mode_requires_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """requires-python is handed to get_virtualenv as the interpreter spec."""
    captured: dict[str, object] = {}

    fake_venv = make_fake_script_venv()

    def fake_get_virtualenv(*_args: object, **kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return fake_venv

    monkeypatch.setattr(nox.virtualenv, "get_virtualenv", fake_get_virtualenv)

    with pytest.raises(SystemExit):
        nox._cli.run_script_mode(
            "noxfile.py",
            tmp_path,
            reuse=False,
            dependencies=["nox"],
            venv_backend="uv",
            download_python="auto",
            requires_python=">=3.11",
        )

    assert captured["interpreter"] == ">=3.11"


@pytest.mark.parametrize(
    ("env_version", "rebuilds"),
    [("3.9.0", True), (None, True), ("3.12.0", False)],
)
@pytest.mark.usefixtures("script_mode_exec")
def test_run_script_mode_stale_reuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_version: str | None,
    rebuilds: bool,
) -> None:
    """A reused env whose Python fails requires-python must be rebuilt."""
    calls: list[dict[str, object]] = []

    def fake_get_virtualenv(*_args: object, **kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return make_fake_script_venv(_reused=kwargs["reuse_existing"])

    monkeypatch.setattr(nox.virtualenv, "get_virtualenv", fake_get_virtualenv)
    monkeypatch.setattr(nox._cli, "_venv_python_version", lambda _venv: env_version)

    with pytest.raises(SystemExit) as excinfo:
        nox._cli.run_script_mode(
            "noxfile.py",
            tmp_path,
            reuse=True,
            dependencies=["nox"],
            venv_backend="uv",
            download_python="auto",
            requires_python=">=3.10",
        )

    expected = [True, False] if rebuilds else [True]
    assert [c["reuse_existing"] for c in calls] == expected
    if rebuilds:
        # The rebuilt env still fails the check, so it must error, not exec.
        assert "requires-python" in str(excinfo.value)
    else:
        assert excinfo.value.code == 0


def test_run_script_mode_interpreter_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_create() -> typing.NoReturn:
        spec = ">=4.0"
        raise nox.virtualenv.InterpreterNotFound(spec)

    fake_venv = make_fake_script_venv(create=fake_create)
    monkeypatch.setattr(
        nox.virtualenv, "get_virtualenv", lambda *_args, **_kwargs: fake_venv
    )

    with pytest.raises(SystemExit, match="requires-python"):
        nox._cli.run_script_mode(
            "noxfile.py",
            tmp_path,
            reuse=False,
            dependencies=["nox"],
            venv_backend="uv",
            download_python="never",
            requires_python=">=4.0",
        )


@pytest.mark.parametrize(
    ("requires_python", "satisfied"),
    [(">=4.0", False), (">=3.9", True)],
    ids=["mismatch", "satisfied"],
)
@pytest.mark.usefixtures("script_mode_exec")
def test_run_script_mode_none_backend(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    requires_python: str,
    satisfied: bool,
) -> None:
    """The "none" backend can't switch interpreters: a mismatch is an error,
    a satisfied spec runs in the current environment."""
    fake_venv = make_fake_script_venv(venv_backend="none", is_sandboxed=False)
    monkeypatch.setattr(
        nox.virtualenv, "get_virtualenv", lambda *_args, **_kwargs: fake_venv
    )

    with pytest.raises(SystemExit) as excinfo:
        nox._cli.run_script_mode(
            "noxfile.py",
            tmp_path,
            reuse=True,
            dependencies=["nox"],
            venv_backend="none",
            download_python="auto",
            requires_python=requires_python,
        )

    if satisfied:
        assert excinfo.value.code == 0
    else:
        assert "requires-python" in str(excinfo.value)


def test_dependencies_with_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nox._cli, "get_dependencies", lambda x: [x])
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda x: {"nox": "2024.10.09", "uv": "0.4.5", "virtualenv": "21.0.0b1"}[x],
    )

    assert nox._cli.check_dependencies(["nox", "uv"])
    assert nox._cli.check_dependencies(["nox==2024.10.09", "uv>=0.4"])
    assert nox._cli.check_dependencies(["nox<=2025", "uv~=0.4.2"])
    assert not nox._cli.check_dependencies(["nox==2024.10.10", "uv"])
    # An installed prerelease satisfies plain specs, but PEP 440 ordering
    # applies: a beta predates its final release.
    assert nox._cli.check_dependencies(["nox", "virtualenv>=20.15"])
    assert not nox._cli.check_dependencies(["nox", "virtualenv>=21"])


def test_dependencies_with_invalid_installed_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nox._cli, "get_dependencies", lambda x: [x])
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda x: {"nox": "2024.10.09", "legacy": "1.0-foo-bar"}[x],
    )

    assert not nox._cli.check_dependencies(["nox", "legacy>=1"])


def test_list_with_unencodable_docstring(tmp_path):
    # redirecting on Windows encodes stdout with the ANSI code page (e.g. cp1252)
    (tmp_path / "noxfile.py").write_text(
        'import nox\n@nox.session\ndef t(session):\n    """run \\u2192"""\n',
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, "-m", "nox", "--list"],
        capture_output=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert b"run \\u2192" in proc.stdout
