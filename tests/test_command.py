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

import ctypes
import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from textwrap import dedent
from typing import Any
from unittest import mock

import pytest

import nox.command
import nox.popen

PYTHON = sys.executable

skip_on_windows_primary_console_session = pytest.mark.skipif(
    sys.platform.startswith("win") and "SECONDARY_CONSOLE_SESSION" not in os.environ,
    reason="On Windows, this test must run in a separate console session.",
)

only_on_windows = pytest.mark.skipif(
    not sys.platform.startswith("win"), reason="Only run this test on Windows."
)


def _write_echo_batch(tmp_path: Path, suffix: str = ".bat") -> Path:
    """Write a batch script that echoes its first argument."""
    batch = tmp_path / f"echo-arg{suffix}"
    batch.write_text(
        f'@"{PYTHON}" -c "import sys; print(sys.argv[1])" %*\n',
        encoding="utf-8",
    )
    return batch


def test_windows_batch_command() -> None:
    command = nox.popen._windows_batch_command(
        [r"C:\Program Files\tool.cmd", "plain", "has space", "requests<99", "py(3)"]
    )

    expected = r'"C:\Program Files\tool.cmd" plain "has space" "requests<99" "py(3)"'
    assert command == expected


@pytest.mark.parametrize("argument", ['a"<b', 'a">b', '"urllib3<1.25', 'urllib3<1.25"'])
def test_windows_batch_command_rejects_quoted_metacharacters(argument: str) -> None:
    # cmd.exe only counts quote characters, so an argument mixing quotes and
    # metacharacters cannot be escaped reliably; 'a">b' would even run
    # successfully while silently redirecting output into a stray file "b".
    with pytest.raises(ValueError, match="Cannot escape"):
        nox.popen._windows_batch_command([r"C:\tool.bat", argument])


def test_windows_batch_command_accepts_pre_quoted_argument() -> None:
    # the historical workaround from #312: the caller quotes the constraint
    # themselves, and the outer quotes already protect the metacharacters.
    command = nox.popen._windows_batch_command([r"C:\tool.bat", '"urllib3<1.25"'])

    assert command == r'C:\tool.bat "urllib3<1.25"'


@pytest.mark.parametrize(
    "argument",
    ["%NOX_TEST_VAR%", "pre%NOX_TEST_VAR%post", "%%NOX_TEST_VAR%%", '"%NOX_TEST_VAR%"'],
)
def test_windows_batch_command_rejects_percent_expansion(argument: str) -> None:
    # cmd.exe expands %VAR% references even inside double quotes, so an
    # argument referencing a defined variable cannot be passed through
    # faithfully; a variable value could even inject extra commands.
    with pytest.raises(ValueError, match="would expand %NOX_TEST_VAR%"):
        nox.popen._windows_batch_command(
            [r"C:\tool.bat", argument], {"nox_test_var": "value"}
        )


@pytest.mark.parametrize("argument", ["%RANDOM%", "%__CD__%", "%=C:%", "%PATH:;=,%"])
def test_windows_batch_command_rejects_dynamic_percent_expansion(
    argument: str,
) -> None:
    # these expand even when the variable is missing from the child
    # environment: cmd.exe resolves them dynamically or defines them itself.
    with pytest.raises(ValueError, match="would expand"):
        nox.popen._windows_batch_command([r"C:\tool.bat", argument], {"PATH": "C:;D:"})


@pytest.mark.parametrize(
    "argument", ["100%", "%%", "%undefined_variable%", "https://x.test/%20a%20b.whl"]
)
def test_windows_batch_command_allows_literal_percents(argument: str) -> None:
    # cmd.exe leaves references to undefined variables alone, so these
    # arguments survive verbatim and are safe to pass through.
    command = nox.popen._windows_batch_command([r"C:\tool.bat", argument], {})

    assert command == f"C:\\tool.bat {argument}"


@only_on_windows
@pytest.mark.parametrize("suffix", [".bat", ".cmd"])
@pytest.mark.parametrize(
    "argument",
    [
        "name&value",
        "name<value",
        "name>value",
        "name^value",
        "name|value",
        "name(value",
        "name)value",
    ],
)
def test_run_windows_batch_metacharacter_arg(
    tmp_path: Path, suffix: str, argument: str
) -> None:
    batch = _write_echo_batch(tmp_path, suffix)

    result = nox.command.run([batch, argument], silent=True)

    assert result.strip() == argument


@only_on_windows
def test_run_windows_batch_paren_arg_in_block(tmp_path: Path) -> None:
    # conda.bat-style scripts wrap commands in if (...) blocks, where an
    # unquoted ")" in an argument ends the block early and silently corrupts
    # the argument (or aborts with "... was unexpected at this time").
    batch = tmp_path / "block.bat"
    batch.write_text(
        f'@echo off\nif "1"=="1" (\n'
        f'  "{PYTHON}" -c "import sys; print(sys.argv[1])" %*\n)\n',
        encoding="utf-8",
    )

    result = nox.command.run([batch, "(pkg)"], silent=True)

    assert result.strip() == "(pkg)"


@only_on_windows
def test_run_windows_batch_pre_quoted_arg(tmp_path: Path) -> None:
    # the pre-quoted idiom from #312 keeps working; the child process sees
    # the argument without the caller's quotes, which is what conda expects.
    batch = _write_echo_batch(tmp_path)

    result = nox.command.run([batch, '"urllib3<1.25"'], silent=True)

    assert result.strip() == "urllib3<1.25"


@only_on_windows
def test_run_windows_batch_quoted_metacharacter_arg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = _write_echo_batch(tmp_path)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="Cannot escape"):
        nox.command.run([batch, 'a">b'], silent=True)

    # the command must not have run at all, let alone create "b" via redirection
    assert [path.name for path in tmp_path.iterdir()] == [batch.name]


def test_run_defaults() -> None:
    result = nox.command.run([PYTHON, "-c", "print(123)"])

    assert result is True


def test_run_silent(capsys: pytest.CaptureFixture[str]) -> None:
    result = nox.command.run([PYTHON, "-c", "print(123)"], silent=True)

    out, _ = capsys.readouterr()

    assert "123" in result
    assert out == ""


@pytest.mark.skipif(shutil.which("git") is None, reason="Needs git")
def test_run_not_in_path() -> None:
    # Paths falls back on the environment PATH if the command is not found.
    result = nox.command.run(["git", "--version"], paths=["."])
    assert result is True


def test_run_verbosity(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        result = nox.command.run([PYTHON, "-c", "print(123)"], silent=True)

        out, _ = capsys.readouterr()

        assert "123" in result
        assert out == ""

    logs = [rec for rec in caplog.records if rec.levelname == "OUTPUT"]
    assert not logs

    caplog.clear()
    with caplog.at_level(logging.DEBUG - 1):
        result = nox.command.run([PYTHON, "-c", "print(123)"], silent=True)

        out, _ = capsys.readouterr()

        assert "123" in result
        assert out == ""

    logs = [rec for rec in caplog.records if rec.levelname == "OUTPUT"]
    assert logs
    assert logs[0].message.strip() == "123"


def test_run_verbosity_failed_command(caplog: pytest.LogCaptureFixture) -> None:
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(nox.command.CommandFailed) as exc:
            nox.command.run([PYTHON, "-c", "print(123); exit(1)"], silent=True)

        assert "123" in caplog.text
        assert exc.value.return_code == 1

    logs = [rec for rec in caplog.records if rec.levelname == "OUTPUT"]
    assert not logs

    caplog.clear()
    with caplog.at_level(logging.DEBUG - 1):
        with pytest.raises(nox.command.CommandFailed) as exc:
            nox.command.run([PYTHON, "-c", "print(123); exit(42)"], silent=True)

        assert "123" in caplog.text
        assert exc.value.return_code == 42

    # Nothing is logged but the error is still written to stderr
    assert not logs


@pytest.mark.skipif(
    sys.platform.startswith("win"),
    reason="See https://github.com/python/cpython/issues/85815",
)
def test_run_non_str() -> None:
    result = nox.command.run(
        [Path(PYTHON), "-c", "import sys; print(sys.argv)", Path(PYTHON)],
        silent=True,
    )

    assert PYTHON in result


def test_run_env_unicode() -> None:
    result = nox.command.run(
        [PYTHON, "-c", 'import os; print(os.environ["SIGIL"])'],
        silent=True,
        env={"SIGIL": "123"},
    )

    assert "123" in result


def test_run_env_remove(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMPTY", "notempty")
    nox.command.run(
        [PYTHON, "-c", 'import os; assert "EMPTY" in os.environ'],
        silent=True,
    )
    nox.command.run(
        [PYTHON, "-c", 'import os; assert "EMPTY" not in os.environ'],
        silent=True,
        env={"EMPTY": None},
    )


@mock.patch("nox.command._PLATFORM", "win32")
def test_run_env_systemroot() -> None:
    systemroot = os.environ.setdefault("SYSTEMROOT", "sigil")

    result = nox.command.run(
        [PYTHON, "-c", 'import os; print(os.environ["SYSTEMROOT"])'], silent=True
    )

    assert systemroot in result


def test_run_not_found() -> None:
    with pytest.raises(nox.command.CommandFailed):
        nox.command.run(["nonexistentcmd"])


def test_run_path_nonexistent() -> None:
    result = nox.command.run(
        [PYTHON, "-c", "import sys; print(sys.executable)"],
        silent=True,
        paths=["/non/existent"],
    )

    assert "/non/existent" not in result


def test_run_path_existent(tmp_path: Path) -> None:
    executable_name = (
        "testexc.exe" if "windows" in platform.platform().lower() else "testexc"
    )
    tmp_path.touch()
    executable = tmp_path.joinpath(executable_name)
    executable.touch()
    executable.chmod(0o700)

    with mock.patch("nox.command.popen") as mock_command:
        mock_command.return_value = (0, "")
        nox.command.run([executable_name], silent=True, paths=[str(tmp_path)])
        mock_command.assert_called_with(
            [str(executable)],
            env=None,
            silent=True,
            stdout=None,
            stderr=subprocess.STDOUT,
            interrupt_timeout=0.3,
            terminate_timeout=0.2,
        )


def _make_executable(directory: Path) -> Path:
    name = "testexc.exe" if "windows" in platform.platform().lower() else "testexc"
    directory.mkdir()
    executable = directory / name
    executable.touch()
    executable.chmod(0o700)
    return executable


@pytest.mark.parametrize("in_outer_path", [False, True])
@pytest.mark.parametrize("path_key", ["PATH", "Path"])
def test_run_env_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path_key: str,
    *,
    in_outer_path: bool,
) -> None:
    # The PATH the command runs with is searched before Nox's own PATH.
    if path_key == "Path":
        monkeypatch.setattr(nox.command, "_PLATFORM", "win32")
    env_executable = _make_executable(tmp_path / "env")
    outer_dir = tmp_path / "outer"
    if in_outer_path:
        _make_executable(outer_dir)
    else:
        outer_dir.mkdir()
    monkeypatch.setenv("PATH", str(outer_dir))

    with mock.patch("nox.command.popen") as mock_command:
        mock_command.return_value = (0, "")
        nox.command.run(
            [env_executable.name],
            silent=True,
            env={path_key: str(env_executable.parent)},
        )

    assert mock_command.call_args.args[0] == [str(env_executable)]


def test_run_env_path_falls_back_to_outer_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outer_executable = _make_executable(tmp_path / "outer")
    (tmp_path / "env").mkdir()
    monkeypatch.setenv("PATH", str(outer_executable.parent))

    with mock.patch("nox.command.popen") as mock_command:
        mock_command.return_value = (0, "")
        nox.command.run(
            [outer_executable.name], silent=True, env={"PATH": str(tmp_path / "env")}
        )

    assert mock_command.call_args.args[0] == [str(outer_executable)]


def test_run_paths_before_env_path(tmp_path: Path) -> None:
    bin_executable = _make_executable(tmp_path / "bin")
    env_executable = _make_executable(tmp_path / "env")

    with mock.patch("nox.command.popen") as mock_command:
        mock_command.return_value = (0, "")
        nox.command.run(
            [bin_executable.name],
            silent=True,
            paths=[str(bin_executable.parent)],
            env={"PATH": str(env_executable.parent)},
        )

    assert mock_command.call_args.args[0] == [str(bin_executable)]


def test_run_external_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)

    nox.command.run([PYTHON, "--version"], silent=True, paths=[tmp_path])

    assert "external=True" in caplog.text


def test_run_external_silences(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)

    nox.command.run([PYTHON, "--version"], silent=True, paths=[tmp_path], external=True)

    assert "external=True" not in caplog.text


def test_run_external_raises(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.ERROR)

    with pytest.raises(nox.command.CommandFailed) as exc:
        nox.command.run(
            [PYTHON, "--version"], silent=True, paths=[tmp_path], external="error"
        )

    assert "external=True" in caplog.text
    assert exc.value.return_code is None


def test_run_external_raises_without_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)

    with pytest.raises(nox.command.CommandFailed):
        nox.command.run(
            [PYTHON, "--version"],
            silent=True,
            paths=[tmp_path],
            external="error",
            log=False,
        )

    assert "external=True" in caplog.text


def test_run_external_no_warning_without_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)

    nox.command.run([PYTHON, "--version"], silent=True, paths=[tmp_path], log=False)

    assert "external=True" not in caplog.text


def test_exit_codes() -> None:
    assert nox.command.run([PYTHON, "-c", "import sys; sys.exit(0)"])

    with pytest.raises(nox.command.CommandFailed):
        nox.command.run([PYTHON, "-c", "import sys; sys.exit(1)"])

    assert nox.command.run(
        [PYTHON, "-c", "import sys; sys.exit(1)"], success_codes=[1, 2]
    )


def test_fail_with_silent(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.clear()
    with pytest.raises(nox.command.CommandFailed):
        nox.command.run(
            [
                PYTHON,
                "-c",
                (
                    'import sys; sys.stdout.write("out");'
                    'sys.stderr.write("err"); sys.exit(1)'
                ),
            ],
            silent=True,
        )
    _out, err = capsys.readouterr()
    assert "out" not in err
    assert "err" not in err
    assert "out" in caplog.text
    assert "err" in caplog.text


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    """A marker file for process communication."""
    return tmp_path / "marker"


def enable_ctrl_c(*, enabled: bool) -> None:
    """Enable keyboard interrupts (CTRL-C) on Windows."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]

    if not kernel32.SetConsoleCtrlHandler(None, not enabled):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]


def interrupt_process(proc: subprocess.Popen[Any]) -> None:
    """Send SIGINT or CTRL_C_EVENT to the process."""
    if sys.platform.startswith("win"):
        # Disable Ctrl-C so we don't terminate ourselves.
        enable_ctrl_c(enabled=False)

        # Send the keyboard interrupt to all processes attached to the current
        # console session.
        os.kill(0, signal.CTRL_C_EVENT)  # type: ignore[attr-defined]
    else:
        proc.send_signal(signal.SIGINT)


@pytest.fixture
def command_with_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch, marker: Any
) -> None:
    """Monkeypatch Popen.communicate to raise KeyboardInterrupt."""
    if sys.platform.startswith("win"):
        # Enable Ctrl-C because the child inherits the setting from us.
        enable_ctrl_c(enabled=True)

    communicate = subprocess.Popen.communicate

    def wrapper(
        proc: subprocess.Popen[Any], *args: Any, **kwargs: Any
    ) -> tuple[Any, Any]:
        # Raise the interrupt only on the first call, so Nox has a chance to
        # shut down the child process subsequently.

        if wrapper.firstcall:  # type: ignore[attr-defined]
            wrapper.firstcall = False  # type: ignore[attr-defined]

            # Give the child time to install its signal handlers.
            while not marker.exists():
                time.sleep(0.05)

            # Send a real keyboard interrupt to the child.
            interrupt_process(proc)

            # Fake a keyboard interrupt in the parent.
            raise KeyboardInterrupt

        return communicate(proc, *args, **kwargs)

    wrapper.firstcall = True  # type: ignore[attr-defined]

    monkeypatch.setattr("subprocess.Popen.communicate", wrapper)


def format_program(program: str, marker: Any) -> str:
    """Preprocess the Python program run by the child process."""
    main = f"""
    import time
    from pathlib import Path

    Path({str(marker)!r}).touch()
    time.sleep(3)
    """
    return dedent(program).format(MAIN=dedent(main))


def run_pytest_in_new_console_session(test: str) -> None:
    """Run the given test in a separate console session."""
    env = dict(os.environ, SECONDARY_CONSOLE_SESSION="")
    creationflags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]

    subprocess.run(
        [sys.executable, "-m", "pytest", f"{__file__}::{test}"],
        env=env,
        check=True,
        capture_output=True,
        creationflags=creationflags,
    )


@skip_on_windows_primary_console_session
@pytest.mark.parametrize(
    "program",
    [
        """
        {MAIN}
        """,
        """
        import signal

        signal.signal(signal.SIGINT, signal.SIG_IGN)

        {MAIN}
        """,
        """
        import signal

        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)

        {MAIN}
        """,
    ],
)
@pytest.mark.usefixtures("command_with_keyboard_interrupt")
def test_interrupt_raises(
    program: str,
    marker: Any,
) -> None:
    """It kills the process and reraises the keyboard interrupt."""
    with pytest.raises(KeyboardInterrupt):
        nox.command.run([PYTHON, "-c", format_program(program, marker)])


@only_on_windows
def test_interrupt_raises_on_windows() -> None:
    """It kills the process and reraises the keyboard interrupt."""
    run_pytest_in_new_console_session("test_interrupt_raises")


@skip_on_windows_primary_console_session
def test_interrupt_handled(command_with_keyboard_interrupt: None, marker: Any) -> None:  # noqa: ARG001
    """It does not raise if the child handles the keyboard interrupt."""
    program = """
    import signal

    def exithandler(sig, frame):
        raise SystemExit()

    signal.signal(signal.SIGINT, exithandler)

    {MAIN}
    """
    # The child can be slow to exit on loaded runners (e.g., writing coverage)
    nox.command.run(
        [PYTHON, "-c", format_program(program, marker)], interrupt_timeout=10
    )


@only_on_windows
def test_interrupt_handled_on_windows() -> None:
    """It does not raise if the child handles the keyboard interrupt."""
    run_pytest_in_new_console_session("test_interrupt_handled")


def test_custom_stdout(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    with (tmp_path / "out.txt").open("w+", encoding="utf-8") as stdout:
        nox.command.run(
            [
                PYTHON,
                "-c",
                (
                    'import sys; sys.stdout.write("out");'
                    'sys.stderr.write("err"); sys.exit(0)'
                ),
            ],
            stdout=stdout,
        )
        out, err = capsys.readouterr()
        assert not out
        assert "out" not in err
        assert "err" not in err
        stdout.seek(0)
        tempfile_contents = stdout.read()
        assert "out" in tempfile_contents
        assert "err" in tempfile_contents


def test_custom_stdout_silent_flag(tmp_path: Path) -> None:
    with (tmp_path / "out.txt").open("w+", encoding="utf-8") as stdout:  # noqa: SIM117
        with pytest.raises(ValueError, match="silent"):
            nox.command.run([PYTHON, "-c", 'print("hi")'], stdout=stdout, silent=True)


def test_custom_stdout_failed_command(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with (tmp_path / "out.txt").open("w+", encoding="utf-8") as stdout:
        with pytest.raises(nox.command.CommandFailed):
            nox.command.run(
                [
                    PYTHON,
                    "-c",
                    (
                        'import sys; sys.stdout.write("out");'
                        'sys.stderr.write("err"); sys.exit(1)'
                    ),
                ],
                stdout=stdout,
            )
        out, err = capsys.readouterr()
        assert not out
        assert "out" not in err
        assert "err" not in err
        stdout.seek(0)
        tempfile_contents = stdout.read()
        assert "out" in tempfile_contents
        assert "err" in tempfile_contents


def test_custom_stderr(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    with (tmp_path / "err.txt").open("w+", encoding="utf-8") as stderr:
        nox.command.run(
            [
                PYTHON,
                "-c",
                (
                    'import sys; sys.stdout.write("out");'
                    'sys.stderr.write("err"); sys.exit(0)'
                ),
            ],
            stderr=stderr,
        )
        out, err = capsys.readouterr()
        assert not err
        assert "out" not in out
        assert "err" not in out
        stderr.seek(0)
        tempfile_contents = stderr.read()
        assert "out" not in tempfile_contents
        assert "err" in tempfile_contents


def test_custom_stderr_failed_command(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with (tmp_path / "out.txt").open("w+", encoding="utf-8") as stderr:
        with pytest.raises(nox.command.CommandFailed):
            nox.command.run(
                [
                    PYTHON,
                    "-c",
                    (
                        'import sys; sys.stdout.write("out");'
                        'sys.stderr.write("err"); sys.exit(1)'
                    ),
                ],
                stderr=stderr,
            )
        out, err = capsys.readouterr()
        assert not err
        assert "out" not in out
        assert "err" not in out
        stderr.seek(0)
        tempfile_contents = stderr.read()
        assert "out" not in tempfile_contents
        assert "err" in tempfile_contents


def test_output_decoding() -> None:
    result = nox.popen.decode_output(b"abc")

    assert result == "abc"


def test_output_decoding_non_ascii() -> None:
    result = nox.popen.decode_output("ü".encode())

    assert result == "ü"


def test_output_decoding_utf8_only_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nox.popen.locale, "getpreferredencoding", lambda: "utf8")  # type: ignore[attr-defined]

    with pytest.raises(UnicodeDecodeError) as exc:
        nox.popen.decode_output(b"\x95")

    assert exc.value.encoding == "utf-8"


def test_output_decoding_utf8_fail_cp1252_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nox.popen.locale, "getpreferredencoding", lambda: "cp1252")  # type: ignore[attr-defined]

    result = nox.popen.decode_output(b"\x95")

    assert result == "•"  # U+2022


def test_output_decoding_both_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nox.popen.locale, "getpreferredencoding", lambda: "ascii")  # type: ignore[attr-defined]

    with pytest.raises(UnicodeDecodeError) as exc:
        nox.popen.decode_output(b"\x95")

    assert exc.value.encoding == "ascii"


@pytest.mark.parametrize("external", [False, "error"])
def test_run_external_directory_prefix(
    external: nox.command.ExternalType, caplog: pytest.LogCaptureFixture
) -> None:
    binary_dir = Path(PYTHON).parent
    prefix_dir = binary_dir.with_name(binary_dir.name[:-1])
    caplog.set_level(logging.WARNING)

    if external == "error":
        with pytest.raises(
            nox.command.CommandFailed, match="External program disallowed"
        ):
            nox.command.run(
                [PYTHON, "--version"],
                silent=True,
                paths=[prefix_dir],
                external=external,
            )
    else:
        nox.command.run(
            [PYTHON, "--version"], silent=True, paths=[prefix_dir], external=external
        )

    assert "external=True" in caplog.text


@pytest.mark.parametrize("normalized", [False, True])
def test_run_internal_directory(normalized: bool) -> None:
    binary_dir = Path(PYTHON).parent
    path = binary_dir / ".." / binary_dir.name if normalized else binary_dir

    result = nox.command.run(
        [PYTHON, "--version"], silent=True, paths=[path], external="error"
    )

    assert "Python" in result
