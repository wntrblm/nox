# Copyright 2016 Alethea Katherine Flowers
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

import functools
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import types
from importlib import metadata
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn
from unittest import mock

import platformdirs
import pytest
import python_discovery
from packaging import version

import nox._rattler
import nox.command
import nox.virtualenv

if TYPE_CHECKING:
    from collections.abc import Callable

    from nox.virtualenv import CondaEnv, ProcessEnv, VirtualEnv

IS_WINDOWS = sys.platform.startswith("win")
# Under MSYS2/MinGW, sys.platform is "win32" but the native venv layout is POSIX
# ("bin"/"python"), so Windows-layout assertions must exclude this case.
IS_MINGW = nox.virtualenv._IS_MINGW
HAS_UV = shutil.which("uv") is not None
VIRTUALENV_VERSION = metadata.version("virtualenv")

has_uv = pytest.mark.skipif(not HAS_UV, reason="Missing uv command.")
# Under MinGW, uv cannot inspect the native interpreter, so creating a uv venv
# from it fails. Fixed by #1117; xfail (non-strict) keeps the experimental MSYS2
# job green until then, and lets these xpass once the fix lands.
xfail_mingw_uv = pytest.mark.xfail(
    IS_MINGW,
    reason="uv can't inspect the MinGW interpreter (#1088, fixed by #1117)",
    strict=False,
)


class FakeInterpreter(NamedTuple):
    """Stand-in for python-discovery's ``PythonInfo`` in tests."""

    executable: str


@pytest.fixture
def make_one(
    tmp_path: Path,
) -> Callable[..., tuple[nox.virtualenv.VirtualEnv | nox.virtualenv.ProcessEnv, Path]]:
    def factory(
        *args: Any, venv_backend: str = "virtualenv", **kwargs: Any
    ) -> tuple[nox.virtualenv.VirtualEnv | nox.virtualenv.ProcessEnv, Path]:
        location = tmp_path.joinpath("venv")
        try:
            venv_fn = nox.virtualenv.ALL_VENVS[venv_backend]
        except KeyError:
            venv_fn = functools.partial(
                nox.virtualenv.VirtualEnv, venv_backend=venv_backend
            )
        venv = venv_fn(str(location), *args, **kwargs)
        return (venv, location)

    return factory


@pytest.fixture
def make_conda(tmp_path: Path) -> Callable[..., tuple[CondaEnv, Path]]:
    def factory(*args: Any, **kwargs: Any) -> tuple[CondaEnv, Path]:
        location = tmp_path.joinpath("condaenv")
        venv = nox.virtualenv.CondaEnv(str(location), *args, **kwargs)
        return (venv, location)

    return factory


@pytest.fixture
def patch_discover(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[str | None], list[str]]:
    """Patch python-discovery's interpreter lookup used by ``_find_python``.

    The returned setter takes the executable path discovery should report (or
    ``None`` for "not found") and returns the list of specs that get queried, so
    tests can assert nox forwarded the right spec without probing the system.
    """

    def setup(executable: str | None) -> list[str]:
        specs: list[str] = []

        def discover(spec: str) -> FakeInterpreter | None:
            specs.append(spec)
            return FakeInterpreter(executable) if executable is not None else None

        monkeypatch.setattr(nox.virtualenv, "_discover_interpreter", discover)
        return specs

    return setup


def test_process_env_constructor() -> None:
    penv = nox.virtualenv.PassthroughEnv()
    assert not penv.bin_paths
    with pytest.raises(
        ValueError, match=r"^The environment does not have a bin directory\.$"
    ):
        print(penv.bin)

    penv = nox.virtualenv.PassthroughEnv(env={"SIGIL": "123"})
    assert penv.env["SIGIL"] == "123"

    penv = nox.virtualenv.PassthroughEnv(bin_paths=["/bin"])
    assert penv.bin == "/bin"


def test_process_env_create() -> None:
    with pytest.raises(TypeError):
        nox.virtualenv.ProcessEnv()  # type: ignore[abstract]


def test_process_env_get_env_with_bin_paths() -> None:
    penv = nox.virtualenv.PassthroughEnv(bin_paths=["/test/bin"])
    env = penv._get_env({})
    path = env.get("PATH")
    assert path
    assert "/test/bin" in path


def test_process_env_get_env_exclude_outer() -> None:
    penv = nox.virtualenv.PassthroughEnv(bin_paths=["/test/bin"], env={"TEST": "value"})
    env = penv._get_env({}, include_outer_env=False)
    assert env["TEST"] == "value"
    assert env["PATH"] == "/test/bin"


def test_process_env_get_env_windows_path_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nox.virtualenv, "_PLATFORM", "win32")
    monkeypatch.setenv("PATH", "/outer")
    monkeypatch.setenv("SOME_VAR", "outer")
    penv = nox.virtualenv.PassthroughEnv(
        bin_paths=["/test/bin"], env={"Path": "/session"}
    )
    env = penv._get_env({"some_var": "call"})
    assert env["PATH"] == os.pathsep.join(["/test/bin", "/session"])
    assert "Path" not in env
    assert env["some_var"] == "call"
    assert "SOME_VAR" not in env


def test_ensure_gitignore_creates_file(tmp_path: Path) -> None:
    envdir = tmp_path.joinpath(".nox")
    location = envdir.joinpath("session")

    nox.virtualenv._ensure_gitignore(location.parent)

    assert envdir.joinpath(".gitignore").read_text(encoding="utf-8") == "*\n"


def test_ensure_cachedir_tag_creates_file(tmp_path: Path) -> None:
    envdir = tmp_path.joinpath(".nox")
    location = envdir.joinpath("session")

    nox.virtualenv._ensure_cachedir_tag(location.parent)

    assert (
        envdir.joinpath("CACHEDIR.TAG").read_text(encoding="utf-8")
        == "Signature: 8a477f597d28d172789f06886806bc55\n"
    )


def test_create_manage_parent_dir_false(tmp_path: Path) -> None:
    location = tmp_path / ".venv"
    venv = nox.virtualenv.VirtualEnv(str(location), manage_parent_dir=False)

    with mock.patch.object(
        nox.virtualenv.VirtualEnv, "_clean_location", return_value=False
    ):
        assert venv.create() is False

    assert venv._reused
    assert not (tmp_path / ".gitignore").exists()
    assert not (tmp_path / "CACHEDIR.TAG").exists()


def test_ensure_parent_gitignore_keeps_existing_file(tmp_path: Path) -> None:
    envdir = tmp_path.joinpath(".nox")
    envdir.mkdir()
    gitignore = envdir.joinpath(".gitignore")
    gitignore.write_text("!keep\n", encoding="utf-8")

    nox.virtualenv._ensure_gitignore(envdir)

    assert gitignore.read_text(encoding="utf-8") == "!keep\n"


def test_ensure_parent_cachedir_tag_keeps_existing_file(tmp_path: Path) -> None:
    envdir = tmp_path.joinpath(".nox")
    envdir.mkdir()
    cachedir_tag = envdir.joinpath("CACHEDIR.TAG")
    cachedir_tag.write_text("!keep\n", encoding="utf-8")

    nox.virtualenv._ensure_cachedir_tag(envdir)

    assert cachedir_tag.read_text(encoding="utf-8") == "!keep\n"


def test_invalid_venv_create(
    make_one: Callable[
        ..., tuple[nox.virtualenv.VirtualEnv | nox.virtualenv.ProcessEnv, Path]
    ],
) -> None:
    with pytest.raises(ValueError, match="venv_backend 'invalid' not recognized"):
        make_one(venv_backend="invalid")


def test_get_virtualenv_invalid_backend(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="Expected venv_backend one of"):
        nox.virtualenv.get_virtualenv(
            "invalid",
            download_python="auto",
            envdir=str(tmp_path),
            reuse_existing=False,
        )


def test_get_virtualenv_fallback_to_available_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Force optional backends to be unavailable so fallback behavior is deterministic.
    monkeypatch.setattr(
        nox.virtualenv,
        "OPTIONAL_VENVS",
        {"conda": False, "mamba": False, "micromamba": False, "uv": False},
    )
    venv = nox.virtualenv.get_virtualenv(
        "conda",
        "mamba",
        "venv",
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
    )
    assert isinstance(venv, nox.virtualenv.VirtualEnv)
    assert venv.venv_backend == "venv"


def test_get_virtualenv_no_backends_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Simulate no optional backends present.
    monkeypatch.setattr(
        nox.virtualenv,
        "OPTIONAL_VENVS",
        {"conda": False, "mamba": False, "micromamba": False, "uv": False},
    )
    with pytest.raises(ValueError, match="No backends present"):
        nox.virtualenv.get_virtualenv(
            "conda",
            "mamba",
            download_python="auto",
            envdir=str(tmp_path),
            reuse_existing=False,
        )


def test_get_virtualenv_none_backend(
    tmp_path: Path,
) -> None:
    venv = nox.virtualenv.get_virtualenv(
        "none",
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
    )
    assert isinstance(venv, nox.virtualenv.ProcessEnv)


def test_get_virtualenv_interpreter_false(
    tmp_path: Path,
) -> None:
    venv = nox.virtualenv.get_virtualenv(
        "venv",
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
        interpreter=False,
    )
    assert isinstance(venv, nox.virtualenv.ProcessEnv)


def test_get_virtualenv_interpreter_false_backend_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        nox.virtualenv,
        "OPTIONAL_VENVS",
        {"conda": False, "mamba": False, "micromamba": False, "uv": False},
    )
    venv = nox.virtualenv.get_virtualenv(
        "uv",
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
        interpreter=False,
    )
    assert isinstance(venv, nox.virtualenv.PassthroughEnv)


def test_get_virtualenv_non_optional_fallback(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        ValueError, match=r"Only optional backends.*may have a fallback"
    ):
        nox.virtualenv.get_virtualenv(
            "venv",
            "uv",
            download_python="auto",
            envdir=str(tmp_path),
            reuse_existing=False,
        )


@pytest.fixture
def uv_only(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Make uv the only available optional backend, at a chosen uv version."""
    monkeypatch.setattr(
        nox.virtualenv,
        "OPTIONAL_VENVS",
        {
            "conda": False,
            "mamba": False,
            "micromamba": False,
            "rattler": False,
            "uv": True,
        },
    )
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV", "uv")

    def set_version(uv_version: str) -> None:
        monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version(uv_version))

    return set_version


# uv lowered its minimum Python from 3.8 to 3.6 in 0.10.12.
OLD_UV, NEW_UV = "0.10.11", "0.10.12"


@pytest.mark.parametrize(
    ("uv_version", "interpreter", "expected"),
    [
        # Below the floor: fall back.
        (OLD_UV, "3.7", "virtualenv"),
        (OLD_UV, "python3.7", "virtualenv"),
        (OLD_UV, "pypy3.7", "virtualenv"),
        (OLD_UV, "pypy-3.7", "virtualenv"),
        (OLD_UV, "3.7t", "virtualenv"),
        (NEW_UV, "3.5", "virtualenv"),
        (NEW_UV, "2.7", "virtualenv"),
        # At or above the floor: keep uv.
        (OLD_UV, "3.8", "uv"),
        (OLD_UV, "pypy3.10", "uv"),
        (NEW_UV, "3.6", "uv"),
        (NEW_UV, "3.7", "uv"),
        # A range is rejected only if it allows nothing at or above the floor.
        (OLD_UV, "<3.8", "virtualenv"),
        (OLD_UV, "==3.7.*", "virtualenv"),
        (OLD_UV, "<=3.7", "virtualenv"),
        (NEW_UV, "<3.6", "virtualenv"),
        (OLD_UV, ">=3.6", "uv"),
        (OLD_UV, "<4", "uv"),
        (NEW_UV, "==3.7.*", "uv"),
        # No version to compare, or a range packaging can't read: leave it to uv.
        (OLD_UV, None, "uv"),
        (OLD_UV, "python", "uv"),
        (OLD_UV, "~=3", "uv"),
        (OLD_UV, "<3.12.", "uv"),
        (OLD_UV, ">=3.6t", "uv"),
        (OLD_UV, "<3.8t", "virtualenv"),
    ],
)
def test_get_virtualenv_uv_floor(
    tmp_path: Path,
    uv_only: Callable[[str], None],
    uv_version: str,
    interpreter: str | None,
    expected: str,
) -> None:
    uv_only(uv_version)
    venv = nox.virtualenv.get_virtualenv(
        "uv",
        "virtualenv",
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
        interpreter=interpreter,
    )
    assert venv.venv_backend == expected


def test_get_virtualenv_uv_floor_logs_the_switch(
    tmp_path: Path,
    uv_only: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    uv_only(OLD_UV)
    with caplog.at_level("INFO", logger="nox"):
        nox.virtualenv.get_virtualenv(
            "uv",
            "virtualenv",
            download_python="auto",
            envdir=str(tmp_path),
            reuse_existing=False,
            interpreter="3.7",
        )
    assert "using the 'virtualenv' backend instead" in caplog.text


@pytest.mark.parametrize("backends", [("uv",), ("uv", "conda")])
def test_get_virtualenv_uv_kept_without_an_available_fallback(
    tmp_path: Path,
    uv_only: Callable[[str], None],
    backends: tuple[str, ...],
) -> None:
    """With no other available backend, uv is used and reports its own error.

    In ``uv|conda`` with conda missing, conda can't take over, so uv must not be
    skipped in favour of a "No backends present" error.
    """
    uv_only(OLD_UV)
    venv = nox.virtualenv.get_virtualenv(
        *backends,
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
        interpreter="3.7",
    )
    assert venv.venv_backend == "uv"


def test_get_virtualenv_uv_floor_ignores_interpreter_false(
    tmp_path: Path,
    uv_only: Callable[[str], None],
) -> None:
    uv_only(OLD_UV)
    venv = nox.virtualenv.get_virtualenv(
        "uv",
        "virtualenv",
        download_python="auto",
        envdir=str(tmp_path),
        reuse_existing=False,
        interpreter=False,
    )
    assert isinstance(venv, nox.virtualenv.PassthroughEnv)


def test_condaenv_constructor_defaults(
    make_conda: Callable[..., tuple[CondaEnv, Path]],
) -> None:
    venv, _ = make_conda()
    assert venv.location
    assert venv.interpreter is None
    assert venv.reuse_existing is False


def test_condaenv_constructor_explicit(
    make_conda: Callable[..., tuple[CondaEnv, Path]],
) -> None:
    venv, _ = make_conda(interpreter="3.5", reuse_existing=True)
    assert venv.location
    assert venv.interpreter == "3.5"
    assert venv.reuse_existing is True


def test_condaenv_create(make_conda: Callable[..., tuple[CondaEnv, Path]]) -> None:
    venv, dir_ = make_conda()
    venv.create()

    if IS_WINDOWS:
        assert dir_.joinpath("python.exe").exists()
        assert dir_.joinpath("Scripts", "pip.exe").exists()
        assert dir_.joinpath("Library").exists()
    else:
        assert dir_.joinpath("bin", "python").exists()
        assert dir_.joinpath("bin", "pip").exists()
        assert dir_.joinpath("lib").exists()

    # Test running create on an existing environment. It should be deleted.
    dir_.joinpath("test.txt").touch()
    venv.create()
    assert not dir_.joinpath("test.txt").exists()

    # Test running create on an existing environment with reuse_existing
    # enabled, it should not be deleted.
    dir_.joinpath("test.txt").touch()
    assert dir_.joinpath("test.txt").exists()
    venv.reuse_existing = True
    venv.create()
    assert dir_.joinpath("test.txt").exists()
    assert venv._reused


def test_condaenv_create_with_params(
    make_conda: Callable[..., tuple[CondaEnv, Path]],
) -> None:
    venv, dir_ = make_conda(venv_params=["--verbose"])
    venv.create()
    if IS_WINDOWS:
        assert dir_.joinpath("python.exe").exists()
        assert dir_.joinpath("Scripts", "pip.exe").exists()
    else:
        assert dir_.joinpath("bin", "python").exists()
        assert dir_.joinpath("bin", "pip").exists()


def test_condaenv_create_interpreter(
    make_conda: Callable[..., tuple[CondaEnv, Path]],
) -> None:
    venv, dir_ = make_conda(interpreter="3.12")
    venv.create()
    if IS_WINDOWS:
        assert dir_.joinpath("python.exe").exists()
        assert dir_.joinpath("python312.dll").exists()
        assert dir_.joinpath("python312.pdb").exists()
        assert not dir_.joinpath("python312.exe").exists()
    else:
        assert dir_.joinpath("bin", "python").exists()
        assert dir_.joinpath("bin", "python3.12").exists()


def test_conda_env_create_verbose(
    make_conda: Callable[..., tuple[CondaEnv, Path]],
) -> None:
    venv, _dir = make_conda()
    with mock.patch("nox.virtualenv.nox.command.run") as mock_run:
        venv.create()

    _args, kwargs = mock_run.call_args
    assert kwargs["log"] is False

    venv, _dir = make_conda(verbose=True)
    with mock.patch("nox.virtualenv.nox.command.run") as mock_run:
        venv.create()

    _args, kwargs = mock_run.call_args
    assert kwargs["log"] is True


@pytest.mark.parametrize(
    ("interpreter", "expected"),
    [
        (None, "python"),
        ("3.12", "python=3.12"),
        (">=3.10", "python>=3.10"),
        (">= 3.10, <4", "python>=3.10,<4"),
    ],
)
def test_condaenv_python_dep(
    make_conda: Callable[..., tuple[CondaEnv, Path]],
    interpreter: str | None,
    expected: str,
) -> None:
    """PEP 440 ranges must become valid conda specs."""
    venv, _dir = make_conda(interpreter=interpreter)
    with mock.patch("nox.virtualenv.nox.command.run") as mock_run:
        venv.create()

    (cmd,), _kwargs = mock_run.call_args
    assert cmd[-1] == expected


@mock.patch("nox.virtualenv._PLATFORM", new="win32")
def test_condaenv_bin_windows(make_conda: Callable[..., tuple[CondaEnv, Path]]) -> None:
    venv, dir_ = make_conda()
    assert [
        str(dir_),
        str(dir_.joinpath("Library", "mingw-w64", "bin")),
        str(dir_.joinpath("Library", "usr", "bin")),
        str(dir_.joinpath("Library", "bin")),
        str(dir_.joinpath("Scripts")),
        str(dir_.joinpath("bin")),
    ] == venv.bin_paths


def test_condaenv_(make_conda: Callable[..., tuple[CondaEnv, Path]]) -> None:
    venv, _dir = make_conda()
    assert not venv.is_offline()


def test_condaenv_detection(make_conda: Callable[..., tuple[CondaEnv, Path]]) -> None:
    venv, dir_ = make_conda()
    venv.create()
    conda = shutil.which("conda")
    assert conda

    env = {k: v for k, v in {**os.environ, **venv.env}.items() if v is not None}

    proc_result = subprocess.run(
        [conda, "list"],
        env=env,
        check=True,
        capture_output=True,
    )
    output = proc_result.stdout.decode()
    path_regex = re.compile(r"packages in environment at (?P<env_dir>.+):")

    output_match = path_regex.search(output)
    assert output_match
    assert dir_.samefile(output_match.group("env_dir"))


def test_create_args_new_uv(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_mock = mock.Mock()
    monkeypatch.setattr(nox.command, "run", run_mock)
    monkeypatch.setattr(nox.virtualenv, "UV", "uv")
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version("0.10.0"))
    venv, _ = make_one(venv_backend="uv")
    venv.create()
    run_mock.assert_called_once()
    assert run_mock.call_args.args[0][-1] == "--clear"


def test_create_args_old_uv(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_mock = mock.Mock()
    monkeypatch.setattr(nox.virtualenv, "UV", "uv")
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version("0.7.0"))
    monkeypatch.setattr(nox.command, "run", run_mock)
    venv, _ = make_one(venv_backend="uv")
    venv.create()
    run_mock.assert_called_once()
    assert run_mock.call_args.args[0][-1] != "--clear"


@xfail_mingw_uv
@has_uv
def test_uv_creation(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, _ = make_one(venv_backend="uv")
    assert venv.location
    assert venv.interpreter is None
    assert venv.reuse_existing is False
    assert venv.venv_backend == "uv"

    venv.create()
    assert venv._check_reused_environment_type()

    venv.create()
    assert venv._check_reused_environment_type()


@has_uv
def test_uv_managed_python(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    make_one(interpreter="cpython3.12", venv_backend="uv")


def test_constructor_defaults(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, _ = make_one()
    assert venv.location
    assert venv.interpreter is None
    assert venv.reuse_existing is False
    assert venv.venv_backend == "virtualenv"


def test_constructor_pypy_dash(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, _ = make_one(interpreter="pypy-3.10")
    assert venv.location
    assert venv.interpreter == "pypy3.10"
    assert venv.reuse_existing is False
    assert venv.venv_backend == "virtualenv"


@pytest.mark.skipif(IS_WINDOWS, reason="Not testing multiple interpreters on Windows.")
def test_constructor_explicit(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, _ = make_one(interpreter="python3.5", reuse_existing=True)
    assert venv.location
    assert venv.interpreter == "python3.5"
    assert venv.reuse_existing is True


def test_env(
    monkeypatch: pytest.MonkeyPatch,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    monkeypatch.setenv("SIGIL", "123")
    venv, _ = make_one()
    assert len(venv.bin_paths) == 1
    assert venv.bin_paths[0] == venv.bin
    assert venv.bin_paths[0] not in os.environ["PATH"]


def test_blacklisted_env(
    monkeypatch: pytest.MonkeyPatch,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    monkeypatch.setenv("__PYVENV_LAUNCHER__", "meep")
    venv, _ = make_one()
    assert len(venv.bin_paths) == 1
    assert venv.bin_paths[0] == venv.bin
    assert "__PYVENV_LAUNCHER__" not in venv.bin


def test_pythonhome_blacklisted(
    monkeypatch: pytest.MonkeyPatch,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    """A mismatched outer PYTHONHOME is fatal to any venv interpreter."""
    monkeypatch.setenv("PYTHONHOME", "/outer/python")
    venv, _ = make_one()
    assert venv._get_env({})["PYTHONHOME"] is None


def test__clean_location(
    monkeypatch: pytest.MonkeyPatch,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, dir_ = make_one()

    # Don't reuse existing, but doesn't currently exist.
    # Should return True indicating that the venv needs to be created.
    monkeypatch.setattr(
        nox.virtualenv.VirtualEnv, "_check_reused_environment_type", mock.MagicMock()
    )
    monkeypatch.setattr(
        nox.virtualenv.VirtualEnv,
        "_check_reused_environment_interpreter",
        mock.MagicMock(),
    )
    monkeypatch.delattr(nox.virtualenv.shutil, "rmtree")  # type: ignore[attr-defined]
    assert not dir_.exists()
    assert venv._clean_location()

    # Reuse existing, and currently exists.
    # Should return False indicating that the venv doesn't need to be created.
    dir_.mkdir()
    assert dir_.exists()
    venv.reuse_existing = True
    assert not venv._clean_location()

    # Don't reuse existing, and currently exists.
    # Should return True indicating the venv needs to be created.
    monkeypatch.undo()
    assert dir_.exists()
    venv.reuse_existing = False
    assert venv._clean_location()
    assert not dir_.exists()

    # Reuse existing, but doesn't exist.
    # Should return True indicating the venv needs to be created.
    venv.reuse_existing = True
    assert venv._clean_location()


def test_bin_paths(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, dir_ = make_one()

    assert venv.bin_paths
    assert len(venv.bin_paths) == 1
    assert venv.bin_paths[0] == venv.bin

    win_layout = IS_WINDOWS and not IS_MINGW
    assert str(dir_.joinpath("Scripts" if win_layout else "bin")) == venv.bin


@mock.patch("nox.virtualenv._PLATFORM", new="win32")
@mock.patch("nox.virtualenv._IS_MINGW", new=False)
def test_bin_windows(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, dir_ = make_one()
    assert venv.bin_paths
    assert len(venv.bin_paths) == 1
    assert venv.bin_paths[0] == venv.bin
    assert str(dir_.joinpath("Scripts")) == venv.bin


@mock.patch("nox.virtualenv._PLATFORM", new="win32")
@mock.patch("nox.virtualenv._IS_MINGW", new=True)
def test_bin_windows_mingw(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, dir_ = make_one()
    assert venv.bin_paths
    assert len(venv.bin_paths) == 1
    assert venv.bin_paths[0] == venv.bin
    assert str(dir_.joinpath("bin")) == venv.bin


def test_create(
    monkeypatch: pytest.MonkeyPatch,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    monkeypatch.setenv("CONDA_PREFIX", "no-prefix-allowed")
    monkeypatch.setenv("NOT_CONDA_PREFIX", "something-else")

    venv, dir_ = make_one()
    venv.create()

    assert venv.env["CONDA_PREFIX"] is None
    assert "NOT_CONDA_PREFIX" not in venv.env

    if IS_WINDOWS and not IS_MINGW:
        assert dir_.joinpath("Scripts", "python.exe").exists()
        assert dir_.joinpath("Scripts", "pip.exe").exists()
        assert dir_.joinpath("Lib").exists()
        assert str(dir_.joinpath("Scripts")) in venv.bin_paths
    elif IS_MINGW:
        # MinGW uses a POSIX bin/ dir but Windows-style ``.exe`` executables.
        assert dir_.joinpath("bin", "python.exe").exists()
        assert dir_.joinpath("bin", "pip.exe").exists()
        assert dir_.joinpath("lib").exists()
        assert str(dir_.joinpath("bin")) in venv.bin_paths
    else:
        assert dir_.joinpath("bin", "python").exists()
        assert dir_.joinpath("bin", "pip").exists()
        assert dir_.joinpath("lib").exists()
        assert str(dir_.joinpath("bin")) in venv.bin_paths

    # Test running create on an existing environment. It should be deleted.
    dir_.joinpath("test.txt").touch()
    venv.create()
    assert not dir_.joinpath("test.txt").exists()

    # Test running create on an existing environment with reuse_existing
    # enabled, it should not be deleted.
    dir_.joinpath("test.txt").touch()
    assert dir_.joinpath("test.txt").exists()
    venv.reuse_existing = True

    venv.create()

    assert venv._reused
    assert dir_.joinpath("test.txt").exists()


def test_create_reuse_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, _location = make_one(reuse_existing=True)
    venv.create()

    reused = not venv.create()

    assert reused


def test_create_reuse_environment_with_different_interpreter(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Making the reuse requirement more strict
    monkeypatch.setenv("NOX_ENABLE_STALENESS_CHECK", "1")

    venv, location = make_one(reuse_existing=True)
    venv.create()

    # Pretend that the environment was created with a different interpreter.
    monkeypatch.setattr(venv, "_check_reused_environment_interpreter", lambda: False)

    # Create a marker file. It should be gone after the environment is re-created.
    location.joinpath("marker").touch()

    reused = not venv.create()

    assert not reused
    assert not location.joinpath("marker").exists()


@pytest.mark.skipif(IS_WINDOWS, reason="Uses POSIX symlinks.")
@pytest.mark.parametrize(
    "venv_backend",
    [
        "venv",
        "virtualenv",
        pytest.param("uv", marks=has_uv),
    ],
)
def test_create_reuse_environment_with_broken_interpreter_symlink(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
    venv_backend: str,
) -> None:
    venv, location = make_one(reuse_existing=True, venv_backend=venv_backend)
    venv.create()

    marker = location.joinpath("marker")
    marker.touch()

    python = location.joinpath("bin", "python")
    python.unlink()
    python.symlink_to("/definitely/missing/python")

    reused = not venv.create()

    assert not reused
    assert not marker.exists()


@has_uv
def test_create_reuse_stale_venv_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, location = make_one(reuse_existing=True)
    venv.create()

    # Drop a uv-style pyvenv.cfg into the environment.
    pyvenv_cfg = """\
    home = /usr/bin
    include-system-site-packages = false
    version = 3.9.6
    uv = 0.1.9
    """
    location.joinpath("pyvenv.cfg").write_text(dedent(pyvenv_cfg), encoding="utf-8")

    reused = not venv.create()

    assert not reused


def test_not_stale_virtualenv_environment(
    make_one: Callable[
        ..., tuple[nox.virtualenv.VirtualEnv | nox.virtualenv.ProcessEnv, Path]
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Making the reuse requirement more strict
    monkeypatch.setenv("NOX_ENABLE_STALENESS_CHECK", "1")

    venv, _location = make_one(reuse_existing=True, venv_backend="virtualenv")
    venv.create()

    venv, _location = make_one(reuse_existing=True, venv_backend="virtualenv")
    reused = not venv.create()

    assert reused


@pytest.mark.conda
def test_stale_virtualenv_to_conda_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, _location = make_one(reuse_existing=True, venv_backend="virtualenv")
    venv.create()

    venv, _location = make_one(reuse_existing=True, venv_backend="conda")
    reused = not venv.create()

    # The environment is not reused because it is now conda style
    # environment.
    assert not reused


@pytest.mark.conda
def test_reuse_conda_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, _ = make_one(reuse_existing=True, venv_backend="conda")
    venv.create()
    assert venv.bin_paths
    assert venv.bin_paths[-1].endswith("bin")

    venv, _ = make_one(reuse_existing=True, venv_backend="conda")
    reused = not venv.create()

    assert reused


# This mocks micromamba so that it doesn't need to be installed.
@pytest.mark.conda
def test_micromamba_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conda_path = shutil.which("conda")
    which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda x: conda_path if x == "micromamba" else which(x)
    )
    venv, _ = make_one(reuse_existing=True, venv_backend="micromamba")
    run = mock.Mock()
    monkeypatch.setattr(nox.command, "run", run)
    venv.create()
    run.assert_called_once()
    (args,) = run.call_args.args
    assert args[0] == "micromamba"
    assert "--channel=conda-forge" in args


# This mocks micromamba so that it doesn't need to be installed.
@pytest.mark.parametrize(
    "params",
    [["--channel=default"], ["-cdefault"], ["-c", "default"], ["--channel", "default"]],
)
@pytest.mark.conda
def test_micromamba_channel_environment(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
    params: list[str],
) -> None:
    conda_path = shutil.which("conda")
    which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda x: conda_path if x == "micromamba" else which(x)
    )
    venv, _ = make_one(reuse_existing=True, venv_backend="micromamba")
    run = mock.Mock()
    monkeypatch.setattr(nox.command, "run", run)
    venv.venv_params = params
    venv.create()
    run.assert_called_once()
    (args,) = run.call_args.args
    assert args[0] == "micromamba"
    for p in params:
        assert p in args
    assert "--channel=conda-forge" not in args


@pytest.mark.parametrize(
    ("frm", "to", "result"),
    [
        ("virtualenv", "venv", True),
        ("venv", "virtualenv", True),
        ("virtualenv", "uv", True),
        pytest.param("uv", "virtualenv", False, marks=[has_uv, xfail_mingw_uv]),
        pytest.param("conda", "virtualenv", False, marks=pytest.mark.conda),
    ],
)
def test_stale_environment(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    frm: str,
    to: str,
    result: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOX_ENABLE_STALENESS_CHECK", "1")
    venv, _ = make_one(reuse_existing=True, venv_backend=frm)
    venv.create()
    assert venv.venv_backend == frm

    venv, _ = make_one(reuse_existing=True, venv_backend=to)
    reused = venv._check_reused_environment_type()
    assert venv.venv_backend == to

    assert reused == result


def test_passthrough_environment_venv_backend(
    make_one: Callable[..., tuple[ProcessEnv, Path]],
) -> None:
    venv, _ = make_one(venv_backend="none")
    venv.create()
    assert venv.venv_backend == "none"


@has_uv
def test_create_reuse_stale_virtualenv_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOX_ENABLE_STALENESS_CHECK", "1")
    venv, location = make_one(reuse_existing=True, venv_backend="venv")
    venv.create()

    # Drop a uv-style pyvenv.cfg into the environment.
    pyvenv_cfg = """\
    home = /usr
    implementation = CPython
    version_info = 3.9.6.final.0
    uv = 0.1.9
    include-system-site-packages = false
    base-prefix = /usr
    base-exec-prefix = /usr
    base-executable = /usr/bin/python3.9
    """
    location.joinpath("pyvenv.cfg").write_text(dedent(pyvenv_cfg), encoding="utf-8")

    reused = not venv.create()

    # The environment is not reused because it does not look like a
    # venv-style environment.
    assert not reused


@xfail_mingw_uv
@has_uv
def test_create_reuse_uv_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, location = make_one(reuse_existing=True, venv_backend="uv")
    venv.create()

    # Place a spurious occurrence of "uv" in the pyvenv.cfg.
    pyvenv_cfg = location.joinpath("pyvenv.cfg")
    pyvenv_cfg.write_text(
        pyvenv_cfg.read_text(encoding="utf-8") + "bogus = uv\n", encoding="utf-8"
    )

    reused = not venv.create()

    # The environment is reused because it looks like a uv environment
    assert reused


UV_IN_PIPX_VENV = "/home/user/.local/pipx/venvs/nox/bin/uv"


@pytest.mark.parametrize(
    (
        "uv_env",
        "which_result",
        "find_uv_bin_result",
        "found",
        "path",
        "vers",
        "vers_rc",
    ),
    [
        pytest.param(
            None,
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            True,
            UV_IN_PIPX_VENV,
            "0.5.0",
            0,
            id="pkg_pipx_uv_0.5",
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            True,
            UV_IN_PIPX_VENV,
            "0.6.0",
            0,
            id="pkg_pipx_uv_0.6",
        ),
        pytest.param(
            "custom",
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            True,
            "custom",
            "0.6.0",
            0,
            id="UV_pkg_pipx_uv_0.6",
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            True,
            UV_IN_PIPX_VENV,
            "0.7.0",
            0,
            id="pkg_pipx_uv_0.7",
        ),
        pytest.param(
            "custom",
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            True,
            "custom",
            "0.7.0",
            0,
            id="UV_pkg_pipx_uv_0.7",
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            False,
            "uv",
            "0.0.0",
            0,
            id="pkg_system_uv_0.0",
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            False,
            "uv",
            "0.6.0",
            1,
            id="pkg_system_uv_0.6_broken",
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            UV_IN_PIPX_VENV,
            False,
            "uv",
            "0.7.0",
            1,
            id="pkg_system_uv_0.7_broken",
        ),
        pytest.param(
            None, "/usr/bin/uv", None, True, "uv", "0.7.0", 0, id="system_uv_0.7"
        ),
        pytest.param(
            None, "/usr/bin/uv", None, True, "uv", "0.6.0", 0, id="system_uv_0.6"
        ),
        pytest.param(
            None, "/usr/bin/uv", None, False, "uv", "0.0.0", 0, id="system_uv_0.0"
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            None,
            False,
            "uv",
            "0.6.0",
            1,
            id="system_uv_0.6_broken",
        ),
        pytest.param(
            None,
            "/usr/bin/uv",
            None,
            False,
            "uv",
            "0.7.0",
            1,
            id="system_uv_0.7_broken",
        ),
        pytest.param(
            None,
            None,
            UV_IN_PIPX_VENV,
            True,
            UV_IN_PIPX_VENV,
            "0.5.0",
            0,
            id="pipx_uv_0.5",
        ),
        pytest.param(
            None,
            None,
            UV_IN_PIPX_VENV,
            True,
            UV_IN_PIPX_VENV,
            "0.7.0",
            0,
            id="pipx_uv_0.7",
        ),
        pytest.param(None, None, None, False, "uv", "0.5.0", 0, id="no_uv_0.5"),
    ],
)
def test_find_uv(
    monkeypatch: pytest.MonkeyPatch,
    uv_env: str | None,
    which_result: str | None,
    find_uv_bin_result: str | None,
    found: bool,
    path: str,
    vers: str,
    vers_rc: int,
) -> None:
    monkeypatch.delenv("UV", raising=False)
    if uv_env:
        monkeypatch.setenv("UV", uv_env)

    def find_uv_bin() -> str:
        if find_uv_bin_result:
            return find_uv_bin_result
        raise FileNotFoundError()

    def mock_run(*args: Any, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if version.Version(vers) < version.Version("0.7.0") and "self" in args[0]:
            return subprocess.CompletedProcess(
                args=args[0],
                returncode=2,
            )
        return subprocess.CompletedProcess(
            args=args[0],
            stdout=f'{{"version": "{vers}", "commit_info": null}}',
            returncode=vers_rc,
        )

    monkeypatch.setattr(subprocess, "run", mock_run)

    monkeypatch.setattr(
        shutil, "which", lambda x: which_result if x.endswith("uv") else uv_env
    )
    monkeypatch.setattr(Path, "samefile", lambda a, b: a == b)
    monkeypatch.setitem(
        sys.modules, "uv", types.SimpleNamespace(find_uv_bin=find_uv_bin)
    )

    # Bypass the functools.cache wrapper: the suite warms find_uv() with the
    # real environment (see conftest), and this test must not poison it.
    assert nox.virtualenv.find_uv.__wrapped__() == (
        found,
        path,
        version.Version(vers if vers_rc == 0 else "0"),
    )


def test_uv_detection_is_lazy() -> None:
    """Importing nox.virtualenv must not invoke uv (or any subprocess)."""
    code = dedent(
        """
        import sys

        events = []

        def audit_hook(event, args):
            if event == "subprocess.Popen":
                events.append((event, args))

        sys.addaudithook(audit_hook)

        import nox.virtualenv

        assert not events, f"subprocess spawned during import: {events}"
        lazy = {"HAS_UV", "UV", "UV_VERSION", "OPTIONAL_VENVS"}
        computed = lazy & set(vars(nox.virtualenv))
        assert not computed, f"uv detection ran during import: {computed}"
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        text=True,
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr


def test_lazy_uv_module_attrs(monkeypatch: pytest.MonkeyPatch) -> None:
    # Remove any values materialized by earlier monkeypatching so that the
    # module-level __getattr__ is exercised.
    for name in ("HAS_UV", "UV", "UV_VERSION", "OPTIONAL_VENVS"):
        if name in vars(nox.virtualenv):
            monkeypatch.delattr(nox.virtualenv, name)

    assert isinstance(nox.virtualenv.HAS_UV, bool)
    assert isinstance(nox.virtualenv.UV, str)
    assert isinstance(nox.virtualenv.UV_VERSION, version.Version)

    optional_venvs = nox.virtualenv.OPTIONAL_VENVS
    assert set(optional_venvs) == {"conda", "mamba", "micromamba", "rattler", "uv"}
    assert optional_venvs["uv"] == nox.virtualenv.HAS_UV

    # A monkeypatched HAS_UV must flow into OPTIONAL_VENVS.
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", not optional_venvs["uv"])
    assert nox.virtualenv.OPTIONAL_VENVS["uv"] == (not optional_venvs["uv"])

    with pytest.raises(AttributeError, match="has no attribute 'not_a_real_attr'"):
        _ = nox.virtualenv.not_a_real_attr


def test_allowed_globals(
    tmp_path: Path,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert nox.virtualenv.PassthroughEnv().allowed_globals == ()
    assert nox.virtualenv.CondaEnv(str(tmp_path / "conda")).allowed_globals == (
        "conda",
        "mamba",
        "micromamba",
    )

    venv, _ = make_one(venv_backend="uv")
    monkeypatch.setattr(nox.virtualenv, "UV", "/some/uv")
    assert venv.allowed_globals == ("/some/uv", "/some/uvx")

    # nox[uv] on Windows finds the bundled uv.exe
    monkeypatch.setattr(nox.virtualenv, "UV", "/some/uv.exe")
    assert venv.allowed_globals == ("/some/uv.exe", "/some/uvx.exe")

    monkeypatch.setattr(nox.virtualenv, "UV", "/some/UV.EXE")
    assert venv.allowed_globals == ("/some/UV.EXE", "/some/UVx.EXE")

    # Only a .exe suffix is split off
    monkeypatch.setattr(nox.virtualenv, "UV", "/some/uv-0.4.30")
    assert venv.allowed_globals == ("/some/uv-0.4.30", "/some/uv-0.4.30x")


def test_discover_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_discover_interpreter`` forwards the spec to python-discovery."""
    sentinel = object()

    def fake_get(spec: str, cache: object = None) -> object:  # noqa: ARG001
        assert spec == "3.12"
        return sentinel

    monkeypatch.setattr(python_discovery, "get_interpreter", fake_get)
    monkeypatch.setattr(nox.virtualenv, "_get_python_discovery_cache", lambda: None)

    assert nox.virtualenv._discover_interpreter("3.12") is sentinel


@pytest.mark.parametrize(
    ("spec", "expected_spec"),
    [(">=3.13t", ">=3.13"), ("<3.14t,!=3.13.*", "<3.14,!=3.13.*")],
)
def test_discover_interpreter_free_threaded_range(
    monkeypatch: pytest.MonkeyPatch, spec: str, expected_spec: str
) -> None:
    """python-discovery reads a range with a ``t`` suffix as a path."""
    sentinel = object()

    def fake_get(
        spec: str,
        cache: object = None,  # noqa: ARG001
        predicate: Callable[[object], bool] | None = None,
    ) -> object:
        assert spec == expected_spec
        assert predicate is not None
        assert predicate(types.SimpleNamespace(free_threaded=True))
        assert not predicate(types.SimpleNamespace(free_threaded=False))
        return sentinel

    monkeypatch.setattr(python_discovery, "get_interpreter", fake_get)
    monkeypatch.setattr(nox.virtualenv, "_get_python_discovery_cache", lambda: None)

    assert nox.virtualenv._discover_interpreter(spec) is sentinel


def test_discover_interpreter_cache_unwritable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unwritable cache degrades to uncached discovery, not a hard failure."""
    sentinel = object()
    cache = object()
    calls: list[object] = []

    def fake_get(spec: str, cache: object = None) -> object:
        assert spec == "3.12"
        calls.append(cache)
        if cache is not None:
            raise PermissionError
        return sentinel

    monkeypatch.setattr(python_discovery, "get_interpreter", fake_get)
    monkeypatch.setattr(nox.virtualenv, "_get_python_discovery_cache", lambda: cache)

    assert nox.virtualenv._discover_interpreter("3.12") is sentinel
    assert calls == [cache, None]


def test_find_python_cached(
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    """Repeated interpreter discovery (one lookup per session) is cached."""
    specs = patch_discover("/usr/bin/python3.99")

    assert nox.virtualenv._find_python("python3.99") == "/usr/bin/python3.99"
    assert nox.virtualenv._find_python("python3.99") == "/usr/bin/python3.99"
    assert specs == ["python3.99"]


def test_find_python_invalid_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """Newer python-discovery raises ``ValueError`` on a range it can't parse."""

    def discover(spec: str) -> NoReturn:
        raise ValueError(spec)

    monkeypatch.setattr(nox.virtualenv, "_discover_interpreter", discover)
    assert nox.virtualenv._find_python("<3.99.") is None


def test_concrete_install_target_invalid_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Newer python-discovery raises ``ValueError`` on a range it can't parse."""

    def from_string_spec(spec: str) -> NoReturn:
        raise ValueError(spec)

    monkeypatch.setattr(
        python_discovery.PythonSpec, "from_string_spec", from_string_spec
    )
    assert nox.virtualenv._concrete_install_target("<3.12.") is None


def test_get_python_discovery_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platformdirs, "user_cache_dir", lambda *a, **k: str(tmp_path))
    nox.virtualenv._get_python_discovery_cache.cache_clear()
    try:
        assert isinstance(
            nox.virtualenv._get_python_discovery_cache(), python_discovery.DiskCache
        )
    finally:
        nox.virtualenv._get_python_discovery_cache.cache_clear()


def test_get_python_discovery_cache_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> NoReturn:
        raise OSError

    monkeypatch.setattr(python_discovery, "DiskCache", boom)
    nox.virtualenv._get_python_discovery_cache.cache_clear()
    try:
        assert nox.virtualenv._get_python_discovery_cache() is None
    finally:
        nox.virtualenv._get_python_discovery_cache.cache_clear()


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("3.12", "3.12"),
        ("python3.12", "python3.12"),
        ("pypy3.11", "pypy3.11"),
        (">=3.14", "3.14"),
        (">3.10", "3.10"),
        ("~=3.11", "3.11"),
        ("==3.12.*", "3.12"),
        (">=3.11,<3.13", "3.11"),
        ("pypy>=3.10", "pypy3.10"),
        ("cpython>=3.12", "3.12"),
        (">=3.13t", "3.13t"),
        ("<3.14", "3.13"),
        ("<=3.14", "3.13"),
        ("<3.14.4", "3.13"),
        ("pypy<3.11", "pypy3.10"),
        ("<3.12,!=3.11.*", "3.10"),
        ("<3.14,!=3.13.*,!=3.12.*", "3.11"),
        ("<3.14,!=3.13", "3.13"),
        ("<3.14t,!=3.13.*", "3.12t"),
        ("<3.13,<3.14t", "3.12t"),
        ("<3.1,!=3.0.*", None),
        ("pypy>=3.10t", "pypy3.10t"),
        ("<3.12.", None),
        ("<3.14,<3.12.", None),
        ("<4", None),
        ("<3.0", None),
        ("!=3.12", None),
        (">=3", "3"),
        (">=3.11,!=3.11.*,!=3.12.*", "3.13"),
        (">=3.11,!=3.11", "3.11"),
        (">=3.11,<3.12,!=3.11.*", None),
        ("pypy>=3.11t,!=3.11.*", "pypy3.12t"),
    ],
)
def test_concrete_install_target(spec: str, expected: str | None) -> None:
    assert nox.virtualenv._concrete_install_target(spec) == expected


@pytest.mark.parametrize(
    ("return_code", "stdout", "expected_result"),
    [
        (0, '{"version": "0.2.3", "commit_info": null}', "0.2.3"),
        (1, None, "0.0"),
        (1, '{"version": "9.9.9", "commit_info": null}', "0.0"),
    ],
)
def test_uv_version(
    monkeypatch: pytest.MonkeyPatch,
    return_code: int,
    stdout: str | None,
    expected_result: str,
) -> None:
    def mock_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["uv", "self", "version", "--output-format", "json"],
            stdout=stdout,
            returncode=return_code,
        )

    monkeypatch.setattr(subprocess, "run", mock_run)
    assert nox.virtualenv.uv_version(nox.virtualenv.UV) == version.Version(
        expected_result
    )


def test_uv_version_no_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    def mock_exception(*args: object, **kwargs: object) -> NoReturn:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", mock_exception)
    assert nox.virtualenv.uv_version(nox.virtualenv.UV) == version.Version("0.0")


@pytest.mark.parametrize(
    ("requested_python", "expected_result"),
    [
        ("3.11", True),
        ("pypy3.8", True),
        ("cpython3.9", True),
        ("python3.12", True),
        ("nonpython9.22", False),
        ("java11", False),
    ],
)
@has_uv
def test_uv_install(requested_python: str, expected_result: bool) -> None:
    assert nox.virtualenv.uv_install_python(requested_python) == expected_result


def test_uv_install_no_bin_shims(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provisioning must not write python3.X shims into ~/.local/bin (#1139)."""
    captured: dict[str, object] = {}

    def mock_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        captured.update(kwargs)
        return subprocess.CompletedProcess(args=[], returncode=0)

    monkeypatch.setattr(subprocess, "run", mock_run)
    monkeypatch.delenv("UV_PYTHON_INSTALL_BIN", raising=False)

    assert nox.virtualenv.uv_install_python("3.12")
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["UV_PYTHON_INSTALL_BIN"] == "0"

    # An explicit user setting wins over our default.
    monkeypatch.setenv("UV_PYTHON_INSTALL_BIN", "1")
    assert nox.virtualenv.uv_install_python("3.12")
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["UV_PYTHON_INSTALL_BIN"] == "1"


def test_create_reuse_venv_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Making the reuse requirement more strict
    monkeypatch.setenv("NOX_ENABLE_STALENESS_CHECK", "1")

    venv, location = make_one(reuse_existing=True, venv_backend="venv")
    venv.create()

    # Place a spurious occurrence of "virtualenv" in the pyvenv.cfg.
    pyvenv_cfg = location.joinpath("pyvenv.cfg")
    pyvenv_cfg.write_text(
        pyvenv_cfg.read_text(encoding="utf-8") + "bogus = virtualenv\n",
        encoding="utf-8",
    )

    reused = not venv.create()

    # The environment should be detected as venv-style and reused.
    assert reused


@pytest.mark.skipif(IS_WINDOWS, reason="Avoid 'No pyvenv.cfg file' error on Windows.")
def test_create_reuse_oldstyle_virtualenv_environment(
    make_one: Callable[..., tuple[VirtualEnv | ProcessEnv, Path]],
) -> None:
    venv, location = make_one(reuse_existing=True)
    venv.create()

    pyvenv_cfg = location.joinpath("pyvenv.cfg")
    if not pyvenv_cfg.exists():
        pytest.skip("Requires virtualenv >= 20.0.0.")

    # virtualenv < 20.0.0 does not create a pyvenv.cfg file.
    pyvenv_cfg.unlink()

    reused = not venv.create()

    # The environment is detected as virtualenv-style and reused.
    assert reused


@pytest.mark.skipif(IS_WINDOWS, reason="Avoid 'No pyvenv.cfg file' error on Windows.")
def test_inner_functions_reusing_venv(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOX_ENABLE_STALENESS_CHECK", "1")
    venv, location = make_one(reuse_existing=True)
    venv.create()

    txt = location.joinpath("pyvenv.cfg").read_text(encoding="utf-8")
    cfg = {
        (v := line.partition("="))[0].strip(): v[-1].strip()
        for line in txt.splitlines()
    }
    home = cfg["home"]

    # Drop a venv-style pyvenv.cfg into the environment.
    pyvenv_cfg = f"""\
    home = {home}
    include-system-site-packages = false
    version = 3.10
    base-prefix = foo
    """
    location.joinpath("pyvenv.cfg").write_text(dedent(pyvenv_cfg), encoding="utf-8")

    config = venv._read_pyvenv_cfg()
    assert config
    base_prefix = config["base-prefix"]
    assert base_prefix == "foo"

    reused_interpreter = venv._check_reused_environment_interpreter()
    # The created won't match 'foo'
    assert not reused_interpreter


@pytest.mark.skipif(
    version.parse(VIRTUALENV_VERSION) >= version.parse("20.22.0"),
    reason="Python 2.7 unsupported for virtualenv>=20.22.0",
)
def test_create_reuse_python2_environment(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, _location = make_one(reuse_existing=True, interpreter="2.7")

    try:
        venv.create()
    except nox.virtualenv.InterpreterNotFound:
        pytest.skip("Requires Python 2.7 installation.")

    reused = not venv.create()

    assert reused


def test_create_venv_backend(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, _dir = make_one(venv_backend="venv")
    venv.create()


@pytest.mark.parametrize("verbose", [False, True])
def test_create_verbose(
    make_one: Callable[..., tuple[VirtualEnv, Path]], *, verbose: bool
) -> None:
    venv, _dir = make_one(verbose=verbose)
    with mock.patch("nox.virtualenv.nox.command.run") as mock_run:
        venv.create()

    _args, kwargs = mock_run.call_args
    assert kwargs["log"] is verbose


def test_get_virtualenv_verbose(tmp_path: Path) -> None:
    venv = nox.virtualenv.get_virtualenv(
        "virtualenv",
        download_python="never",
        envdir=str(tmp_path),
        reuse_existing=False,
        verbose=True,
    )
    assert isinstance(venv, nox.virtualenv.VirtualEnv)
    assert venv.verbose is True


@pytest.mark.skipif(IS_WINDOWS, reason="Not testing multiple interpreters on Windows.")
def test_create_interpreter(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    venv, dir_ = make_one(interpreter="python3")
    venv.create()
    assert dir_.joinpath("bin", "python").exists()
    assert dir_.joinpath("bin", "python3").exists()


def test__resolved_interpreter_none(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
) -> None:
    # Establish that the _resolved_interpreter method is a no-op if the
    # interpreter is not set.
    venv, _ = make_one(interpreter=None)
    assert venv._resolved_interpreter == sys.executable


@pytest.mark.parametrize(
    "input_",
    ["3", "3.6", "3.6.2", "3.10", "2.7.15", "3.13t", "3.14.1t", "3.6-32", ">=3.14"],
)
def test__resolved_interpreter_found(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
    input_: str,
) -> None:
    # Every spec form (versions, free-threaded, arch suffix, ranges) is handed
    # verbatim to python-discovery, and its executable path is returned.
    specs = patch_discover("/fake/bin/python")
    venv, _ = make_one(interpreter=input_)

    assert venv._resolved_interpreter == "/fake/bin/python"
    assert specs == [input_]


@pytest.mark.parametrize("input_", ["2.", "2.7.", "3.6-32", "goofy", ">=3.99"])
def test__resolved_interpreter_not_found(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
    input_: str,
) -> None:
    specs = patch_discover(None)
    venv, _ = make_one(interpreter=input_, download_python="never")

    with pytest.raises(nox.virtualenv.InterpreterNotFound):
        print(venv._resolved_interpreter)
    assert specs == [input_]


def test__resolved_interpreter_full_path(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    # A fully-qualified path is passed through to discovery, which accepts it.
    specs = patch_discover(r"c:\Python36\python.exe")
    venv, _ = make_one(interpreter=r"c:\Python36\python.exe")

    assert venv._resolved_interpreter == r"c:\Python36\python.exe"
    assert specs == [r"c:\Python36\python.exe"]


def test__resolved_interpreter_cache_result(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    specs = patch_discover("/fake/bin/python3.6")
    venv, _ = make_one(interpreter="3.6")

    assert venv._resolved is None
    assert venv._resolved_interpreter == "/fake/bin/python3.6"
    assert specs == ["3.6"]
    # Check the cache and call again to make sure it is used.
    assert venv._resolved == "/fake/bin/python3.6"
    assert venv._resolved_interpreter == "/fake/bin/python3.6"  # type: ignore[unreachable]
    assert specs == ["3.6"]


def test__resolved_interpreter_cache_failure(
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    specs = patch_discover(None)
    venv, _ = make_one(interpreter="3.7-32", download_python="never")

    assert venv._resolved is None
    with pytest.raises(nox.virtualenv.InterpreterNotFound) as exc_info:
        print(venv._resolved_interpreter)
    caught = exc_info.value

    assert specs == ["3.7-32"]
    # Check the cache and call again to make sure it is used.
    assert venv._resolved is caught
    with pytest.raises(nox.virtualenv.InterpreterNotFound):  # type: ignore[unreachable]
        print(venv._resolved_interpreter)
    assert specs == ["3.7-32"]


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@mock.patch("nox.virtualenv.pbs_install_python")
@mock.patch("nox.virtualenv.uv_install_python")
def test_download_python_never_preexisting_interpreter(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    specs = patch_discover("/usr/bin/python3.11")
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend=venv_backend,
        download_python="never",
    )

    assert venv._resolved_interpreter == "/usr/bin/python3.11"
    assert specs == ["python3.11"]

    # should never try to install
    uv_install_mock.assert_not_called()
    pbs_install_mock.assert_not_called()


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@mock.patch("nox.virtualenv.pbs_install_python")
@mock.patch("nox.virtualenv.uv_install_python")
def test_download_python_never_missing_interpreter(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    specs = patch_discover(None)
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend=venv_backend,
        download_python="never",
    )
    with pytest.raises(nox.virtualenv.InterpreterNotFound):
        _ = venv._resolved_interpreter

    assert specs == ["python3.11"]

    # should never try to install
    uv_install_mock.assert_not_called()
    pbs_install_mock.assert_not_called()


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@mock.patch("nox.virtualenv.pbs_install_python")
@mock.patch("nox.virtualenv.uv_install_python")
def test_download_python_auto_preexisting_interpreter(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    specs = patch_discover("/usr/bin/python3.11")
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend=venv_backend,
        download_python="auto",
    )

    # no install needed
    uv_install_mock.assert_not_called()
    pbs_install_mock.assert_not_called()

    assert venv._resolved_interpreter == "/usr/bin/python3.11"
    assert specs == ["python3.11"]


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@mock.patch(
    "nox.virtualenv.pbs_install_python",
    return_value="/.local/share/nox/cpython@3.11.3/bin/python3.11",
)
@mock.patch(
    "nox.virtualenv.uv_install_python",
    return_value=True,
)
def test_download_python_auto_missing_interpreter(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pretend uv is available so the uv install path is exercised even on
    # hosts without uv installed (gh-1045).
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version("0.10.0"))
    specs = patch_discover(None)
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend=venv_backend,
        download_python="auto",
    )

    resolved_interpreter = venv._resolved_interpreter

    # make sure we tried to find an interpreter first
    assert specs == ["python3.11"]

    # the resolved interpreter should be the one we install
    if venv_backend == "uv":
        uv_install_mock.assert_called_once_with("python3.11")
        pbs_install_mock.assert_not_called()
        assert resolved_interpreter == "python3.11"
    else:
        pbs_install_mock.assert_called_once_with("python3.11")
        uv_install_mock.assert_not_called()
        assert resolved_interpreter == "/.local/share/nox/cpython@3.11.3/bin/python3.11"


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@mock.patch(
    "nox.virtualenv.pbs_install_python",
    return_value="/.local/share/nox/cpython@3.11.3/bin/python3.11",
)
@mock.patch(
    "nox.virtualenv.uv_install_python",
    return_value=True,
)
def test_download_python_always_preexisting_interpreter(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pretend uv is available so the uv install path is exercised even on
    # hosts without uv installed (gh-1045).
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version("0.10.0"))
    specs = patch_discover("/usr/bin/python3.11")
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend=venv_backend,
        download_python="always",
    )

    resolved_interpreter = venv._resolved_interpreter

    # We should NOT try to find an existing interpreter
    assert specs == []

    # the resolved interpreter should be the one we install
    if venv_backend == "uv":
        uv_install_mock.assert_called_once_with("python3.11")
        pbs_install_mock.assert_not_called()
        assert resolved_interpreter == "python3.11"
    else:
        pbs_install_mock.assert_called_once_with("python3.11")
        uv_install_mock.assert_not_called()
        assert resolved_interpreter == "/.local/share/nox/cpython@3.11.3/bin/python3.11"


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@pytest.mark.parametrize("download_python", ["always", "auto"])
@mock.patch("nox.virtualenv.pbs_install_python", return_value=None)
@mock.patch("nox.virtualenv.uv_install_python", return_value=False)
def test_download_python_failed_install(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    download_python: str,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    monkeypatch: pytest.MonkeyPatch,
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    # Pretend uv is available so the uv install path is exercised even on
    # hosts without uv installed (gh-1046).
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version("0.10.0"))
    patch_discover(None)
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend=venv_backend,
        download_python=download_python,
    )

    with pytest.raises(nox.virtualenv.InterpreterNotFound):
        _ = venv._resolved_interpreter

    if venv_backend == "uv":
        uv_install_mock.assert_called_once_with("python3.11")
        pbs_install_mock.assert_not_called()
    else:
        pbs_install_mock.assert_called_once_with("python3.11")
        uv_install_mock.assert_not_called()


@pytest.mark.parametrize("venv_backend", ["uv", "venv", "virtualenv"])
@pytest.mark.parametrize("download_python", ["always", "auto"])
@mock.patch(
    "nox.virtualenv.pbs_install_python",
    return_value="/.local/share/nox/cpython@3.14.0/bin/python3.14",
)
@mock.patch("nox.virtualenv.uv_install_python", return_value=True)
def test_download_python_range_installs_floor(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    download_python: str,
    venv_backend: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pretend uv is available so the uv install path is exercised even on
    # hosts without uv installed (gh-1045).
    monkeypatch.setattr(nox.virtualenv, "HAS_UV", True)
    monkeypatch.setattr(nox.virtualenv, "UV_VERSION", version.Version("0.10.0"))
    # A range that isn't found installs its floor (">=3.14" -> "python3.14").
    patch_discover(None)
    venv, _ = make_one(
        interpreter=">=3.14",
        venv_backend=venv_backend,
        download_python=download_python,
    )

    resolved_interpreter = venv._resolved_interpreter

    if venv_backend == "uv":
        uv_install_mock.assert_called_once_with("python3.14")
        assert resolved_interpreter == "python3.14"
    else:
        pbs_install_mock.assert_called_once_with("python3.14")
        assert resolved_interpreter == "/.local/share/nox/cpython@3.14.0/bin/python3.14"


@pytest.mark.parametrize("download_python", ["always", "auto"])
@mock.patch(
    "nox.virtualenv.pbs_install_python",
    return_value="/.local/share/nox/cpython@3.13.0/bin/python3.13",
)
@mock.patch("nox.virtualenv.uv_install_python", return_value=True)
def test_download_python_range_without_floor(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    download_python: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    # An upper-bound-only range installs the highest version it allows.
    patch_discover(None)
    venv, _ = make_one(interpreter="<3.14", download_python=download_python)

    assert (
        venv._resolved_interpreter == "/.local/share/nox/cpython@3.13.0/bin/python3.13"
    )
    pbs_install_mock.assert_called_once_with("python3.13")
    uv_install_mock.assert_not_called()


@pytest.mark.parametrize("download_python", ["always", "auto"])
@mock.patch("nox.virtualenv.pbs_install_python")
@mock.patch("nox.virtualenv.uv_install_python")
def test_download_python_range_without_bounds(
    uv_install_mock: mock.Mock,
    pbs_install_mock: mock.Mock,
    download_python: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    # An exclusion-only range has no version to install: never install, error.
    patch_discover(None)
    venv, _ = make_one(interpreter="!=3.14", download_python=download_python)

    with pytest.raises(nox.virtualenv.InterpreterNotFound):
        _ = venv._resolved_interpreter

    uv_install_mock.assert_not_called()
    pbs_install_mock.assert_not_called()


@pytest.mark.parametrize(
    ("implementation", "version", "dir_name", "expected"),
    [
        ("cpython", "3.11", "cpython@3.11.5", True),
        ("pypy", "3.8", "pypy@3.8.16", True),
        ("cpython", "3.12", "cpython@3.11.5", False),
        ("pypy", "3.11", "cpython@3.11.5", False),
        # Exact X.Y.Z installs are stored without a suffix (version_dir=True)
        ("cpython", "3.13.2", "cpython@3.13.2", True),
        ("pypy", "3.10.14", "pypy@3.10.14", True),
        ("cpython", "3.1", "cpython@3.13.2", False),
    ],
)
def test_find_pbs_python(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    implementation: str,
    version: str,
    dir_name: str,
    expected: bool,
) -> None:
    """Test find_pbs_python deals with different python implementations/versions"""
    nox_pbs_pythons = tmp_path / "nox_pbs_pythons"
    monkeypatch.setattr("nox.virtualenv.NOX_PBS_PYTHONS", nox_pbs_pythons)

    python_dir = nox_pbs_pythons / dir_name
    if IS_WINDOWS:
        python_dir.mkdir(parents=True)
        python = python_dir / "python.exe"
    else:
        bin_dir = python_dir / "bin"
        bin_dir.mkdir(parents=True)
        python = bin_dir / "python"
    python.touch()

    result = nox.virtualenv._find_pbs_python(implementation, version)
    if expected:
        assert result == str(python)
    else:
        assert result is None


def test_find_pbs_python_missing_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nox_pbs_pythons = tmp_path / "nox_pbs_pythons"
    monkeypatch.setattr("nox.virtualenv.NOX_PBS_PYTHONS", nox_pbs_pythons)

    python_dir = nox_pbs_pythons / "cpython@3.11.5"
    if IS_WINDOWS:
        python_dir.mkdir(parents=True)
    else:
        bin_dir = python_dir / "bin"
        bin_dir.mkdir(parents=True)

    assert nox.virtualenv._find_pbs_python("cpython", "3.11") is None


def test_find_pbs_python_no_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No previously-installed pbs pythons: the directory does not exist.
    monkeypatch.setattr("nox.virtualenv.NOX_PBS_PYTHONS", tmp_path / "missing")
    assert nox.virtualenv._find_pbs_python("cpython", "3.11") is None


def test_pbs_install_python_install_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failing pbs install is caught and reported, returning None."""
    monkeypatch.setattr("nox.virtualenv.NOX_PBS_PYTHONS", tmp_path / "missing")
    pytest.importorskip("pbs_installer")

    def mock_install(*args: Any, **kwargs: Any) -> NoReturn:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr("pbs_installer.install", mock_install)

    assert nox.virtualenv.pbs_install_python("python3.11") is None
    assert "Failed to install a pbs version" in caplog.text


@mock.patch("nox.virtualenv._find_pbs_python", return_value="/existing/python/path")
def test_pbs_install_python_already_installed(find_pbs_mock: mock.Mock) -> None:
    """Test pbs_install_python early return when it was already installed"""
    result = nox.virtualenv.pbs_install_python("python3.11")

    assert result == "/existing/python/path"
    find_pbs_mock.assert_called_once_with("cpython", "3.11")


@mock.patch("nox.virtualenv._find_pbs_python", return_value="/existing/python/path")
def test_pbs_install_python_no_implementation(find_pbs_mock: mock.Mock) -> None:
    """A bare version with no implementation prefix defaults to CPython."""
    result = nox.virtualenv.pbs_install_python("3.12")

    assert result == "/existing/python/path"
    find_pbs_mock.assert_called_once_with("cpython", "3.12")


@pytest.mark.parametrize("python_version", ["", "cpython", "not-a-python"])
def test_pbs_install_python_invalid_version(
    python_version: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Version-less or unparsable requests warn and return None."""
    assert nox.virtualenv.pbs_install_python(python_version) is None
    assert "not a valid version" in caplog.text


def test_pbs_install_python_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nox_pbs_pythons = tmp_path / "nox_pbs_pythons"
    monkeypatch.setattr("nox.virtualenv.NOX_PBS_PYTHONS", nox_pbs_pythons)
    pytest.importorskip("pbs_installer")

    # fake the installation
    python_dir = nox_pbs_pythons / "cpython@3.11.5"
    if IS_WINDOWS:
        python_dir.mkdir(parents=True)
        python_exe = python_dir / "python.exe"
    else:
        bin_dir = python_dir / "bin"
        bin_dir.mkdir(parents=True)
        python_exe = bin_dir / "python"

    def mock_install(*args: Any, **kwargs: Any) -> None:
        python_exe.touch()

    monkeypatch.setattr("pbs_installer.install", mock_install)

    result = nox.virtualenv.pbs_install_python("python3.11")
    # return value is a path to the executable
    assert result == str(python_exe)


@pytest.mark.parametrize("download_python", ["always", "auto"])
@mock.patch("nox.virtualenv.HAS_UV", new=True)
@mock.patch("nox.virtualenv.UV_VERSION", new=version.Version("0.4.0"))
@mock.patch("nox.virtualenv.uv_install_python", return_value=True)
def test_download_python_uv_unsupported_version(
    uv_install_mock: mock.Mock,
    download_python: str,
    make_one: Callable[..., tuple[VirtualEnv, Path]],
    patch_discover: Callable[[str | None], list[str]],
) -> None:
    """Test we dont install for unsupported uv versions"""
    specs = patch_discover(None)
    venv, _ = make_one(
        interpreter="python3.11",
        venv_backend="uv",
        download_python=download_python,
    )

    with pytest.raises(nox.virtualenv.InterpreterNotFound):
        _ = venv._resolved_interpreter

    uv_install_mock.assert_not_called()
    if download_python == "always":
        assert specs == []
    else:  # auto
        assert specs == ["python3.11"]


def test_rattler_parse_args(tmp_path: Path) -> None:
    parse = nox.virtualenv._parse_conda_args
    spec_file = tmp_path / "specs.txt"
    spec_file.write_text("# comment\nnumpy>=2  # pinned\n\nscipy\n", encoding="utf-8")
    assert parse([]) == ([], [])
    assert parse(["-c", "a", "--channel", "b", "--channel=c", "numpy"]) == (
        ["a", "b", "c"],
        ["numpy"],
    )
    assert parse(["--file", str(spec_file), f"--file={spec_file}", "six"]) == (
        [],
        ["numpy>=2", "scipy", "numpy>=2", "scipy", "six"],
    )
    with pytest.raises(ValueError, match="does not support the '--yes' option"):
        parse(["--yes", "six"])


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\xef\xbb\xbf# comment\nnumpy>=1.20\n", ["numpy>=1.20"]),
        (b"\xef\xbb\xbfnumpy>=1.20\n", ["numpy>=1.20"]),
        (b"\xef\xbb\xbf\nnumpy>=1.20\n", ["numpy>=1.20"]),
    ],
)
def test_rattler_read_spec_file_strips_bom(
    tmp_path: Path, data: bytes, expected: list[str]
) -> None:
    spec_file = tmp_path / "specs.txt"
    spec_file.write_bytes(data)
    assert nox._rattler.read_spec_file(spec_file) == expected


@pytest.mark.parametrize(
    "args", [["-c"], ["--channel"], ["--file"], ["-c", "bioconda", "--channel"]]
)
def test_rattler_parse_args_missing_value(args: list[str]) -> None:
    """A channel/file option with no value is a user error, not a crash."""
    with pytest.raises(ValueError, match="Expected a value after the"):
        nox.virtualenv._parse_conda_args(args)


def test_rattler_env_create(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = mock.Mock()
    monkeypatch.setattr(nox._rattler, "sync", sync)
    location = tmp_path / "renv"
    venv = nox.virtualenv.RattlerEnv(
        str(location), interpreter="3.12", venv_params=["-c", "bioconda", "zstd"]
    )

    assert venv.venv_backend == "rattler"
    assert venv.allowed_globals == ()
    assert venv.channels == ["bioconda"]
    assert venv.create()
    sync.assert_called_once_with(
        str(location), ["pip", "python=3.12", "zstd"], ["bioconda"], offline=False
    )

    # Reuse only when the prefix looks like a conda environment.
    venv = nox.virtualenv.RattlerEnv(str(location), reuse_existing=True)
    location.mkdir()
    assert venv.create()
    (location / "conda-meta").mkdir(parents=True)
    assert not venv.create()
    assert venv._reused

    # Without reuse the prefix is removed directly, with no conda command.
    venv = nox.virtualenv.RattlerEnv(str(location), interpreter=">=3.10")
    with mock.patch.object(nox.command, "run") as run:
        assert venv.create()
    assert not run.called
    assert not location.exists()
    assert sync.call_args.args[1] == ["pip", "python>=3.10"]


def test_rattler_env_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = mock.Mock()
    monkeypatch.setattr(nox._rattler, "sync", sync)
    venv = nox.virtualenv.RattlerEnv(str(tmp_path / "renv"))

    venv.install("six")
    sync.assert_called_once_with(
        str(tmp_path / "renv"), ["six"], ["conda-forge"], offline=False
    )

    # Explicit channels come first, then args, then the env's, without repeats.
    sync.reset_mock()
    venv.install(
        "-c", "extra", "six", channel=["bioconda", "conda-forge"], offline=True
    )
    sync.assert_called_once_with(
        str(tmp_path / "renv"),
        ["six"],
        ["bioconda", "conda-forge", "extra"],
        offline=True,
    )


def test_rattler_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: None)
    assert not nox._rattler.is_available()

    monkeypatch.setitem(sys.modules, "rattler", None)
    with pytest.raises(RuntimeError, match=r"\[rattler\]"):
        nox._rattler.sync("/no/such/prefix", ["python"], ["conda-forge"])
