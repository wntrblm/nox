# Copyright 2017 Alethea Katherine Flowers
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

import ast
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from nox import registry, tasks
from nox._options import NoxConfig

# Jinja2 might be missing
tox_to_nox = pytest.importorskip("nox.tox_to_nox")

if TYPE_CHECKING:
    from collections.abc import Callable


pytestmark = pytest.mark.skipif(shutil.which("tox") is None, reason="Tox not available")

PYTHON_VERSION = f"{sys.version_info.major}.{sys.version_info.minor}"
PYTHON_VERSION_NODOT = PYTHON_VERSION.replace(".", "")


@pytest.fixture
def makeconfig(tmp_path: Path) -> Callable[[str], str]:
    # Without a project file, tox reports "package = skip" for every env.
    tmp_path.joinpath("pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "0.1"\n', encoding="utf-8"
    )

    def makeconfig(toxini_content: str) -> str:
        tmp_path.joinpath("tox.ini").write_text(toxini_content, encoding="utf-8")
        old = Path.cwd().resolve()
        os.chdir(tmp_path)
        try:
            sys.argv = [sys.executable]
            tox_to_nox.main()
            return tmp_path.joinpath("noxfile.py").read_text(encoding="utf-8")
        finally:
            os.chdir(old)

    return makeconfig


def test_trivial(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = py{PYTHON_VERSION_NODOT}
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def py{PYTHON_VERSION_NODOT}(session):
        session.install('.')
    """
        ).lstrip()
    )


def test_skipinstall(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = py{PYTHON_VERSION_NODOT}

    [testenv]
    skip_install = True
    """
        )
    )

    compile(result, "noxfile.py", "exec")

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def py{PYTHON_VERSION_NODOT}(session):
        pass
    """
        ).lstrip()
    )


def test_usedevelop(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = py{PYTHON_VERSION_NODOT}

    [testenv]
    usedevelop = True
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def py{PYTHON_VERSION_NODOT}(session):
        session.install('-e', '.')
    """
        ).lstrip()
    )


def test_skipsdist(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    skipsdist = True
    envlist = py{PYTHON_VERSION_NODOT}

    [testenv]
    deps = six
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def py{PYTHON_VERSION_NODOT}(session):
        session.install('six')
    """
        ).lstrip()
    )


def test_package_editable(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = py{PYTHON_VERSION_NODOT}

    [testenv]
    package = editable
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def py{PYTHON_VERSION_NODOT}(session):
        session.install('-e', '.')
    """
        ).lstrip()
    )


def test_commands(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    commands =
        python setup.py check --metadata --restructuredtext --strict
        flake8 \\
            --import-order-style=google \\
            google tests
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.install('.')
        session.run('python', 'setup.py', 'check', '--metadata', \
'--restructuredtext', '--strict')
        session.run('flake8', '--import-order-style=google', 'google', 'tests')
    """
        ).lstrip()
    )


def test_commands_keep_quoted_path_with_spaces(
    makeconfig: Callable[[str], str],
) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    commands =
        python --path '/tmp/foo bar'
    """
        )
    )

    assert "session.run('python', '--path', '/tmp/foo bar')" in result


@pytest.mark.parametrize("value", ["50%", "%%", "%(unrelated)s"])
def test_tox_config_preserves_literal_percent_signs(
    makeconfig: Callable[[str], str], value: str
) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = lint

            [testenv:lint]
            basepython = python{PYTHON_VERSION}
            setenv =
                LABEL={value}
            commands =
                python label.py {value}
            """
        )
    )

    assert f"session.env['LABEL'] = '{value}'" in result
    assert f"session.run('python', 'label.py', '{value}')" in result


@pytest.mark.parametrize(
    "args",
    [
        ["python", "-c", "print('hello')"],
        ["python", "--path", r"C:\new\test"],
        ["python", "--name", "O'Reilly"],
        ["python", "--path", "C:\\ends\\with\\sep\\"],
        ["python", "--text", 'a "quoted" word'],
        ["python", "--empty", ""],
        ["python", "--space", "two words"],
    ],
)
def test_split_windows_command_roundtrip(args: list[str]) -> None:
    """Windows tox quotes commands with list2cmdline, so we must invert it."""
    assert tox_to_nox._split_windows_command(subprocess.list2cmdline(args)) == args


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("", []),
        ("   ", []),
        ("  python  -c \tcode  ", ["python", "-c", "code"]),
    ],
)
def test_split_windows_command_padding(command: str, expected: list[str]) -> None:
    """Extra whitespace around and between arguments is dropped."""
    assert tox_to_nox._split_windows_command(command) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('''python -c "print('hello')"''', ["python", "-c", "print('hello')"]),
        (r"python --path 'C:\new\test'", ["python", "--path", r"C:\new\test"]),
        ('''python --name "O'Reilly"''', ["python", "--name", "O'Reilly"]),
    ],
)
@pytest.mark.parametrize("phase", ["commands_pre", "commands", "commands_post"])
def test_commands_preserve_python_literal_characters(
    makeconfig: Callable[[str], str], command: str, expected: list[str], phase: str
) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    {phase} = {command}
    """
        )
    )

    calls = [
        node
        for node in ast.walk(ast.parse(result))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
    ]
    assert len(calls) == 1
    assert [ast.literal_eval(arg) for arg in calls[0].args] == expected


@pytest.mark.parametrize(
    ("pre_exit", "main_exit", "expected_phases"),
    [
        pytest.param(0, 0, ["pre", "main", "post"], id="success"),
        pytest.param(0, 1, ["pre", "main", "post"], id="main-fails"),
        pytest.param(1, 0, ["pre", "post"], id="setup-fails"),
        pytest.param(None, None, ["post"], id="cleanup-only"),
    ],
)
def test_runs_converted_command_phases(
    makeconfig: Callable[[str], str],
    tmp_path: Path,
    pre_exit: int | None,
    main_exit: int | None,
    expected_phases: list[str],
) -> None:
    tmp_path.joinpath("phase.py").write_text(
        "import sys\n"
        'with open("commands.log", "a", encoding="utf-8") as log:\n'
        "    print(sys.argv[1], file=log)\n"
        "sys.exit(int(sys.argv[2]))\n",
        encoding="utf-8",
    )
    command_pre = "" if pre_exit is None else f"python phase.py pre {pre_exit}"
    command_main = "" if main_exit is None else f"python phase.py main {main_exit}"
    makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = phases

            [testenv:phases]
            basepython = python{PYTHON_VERSION}
            package = skip
            commands_pre = {command_pre}
            commands = {command_main}
            commands_post = python phase.py post 0
            """
        )
    )

    result = subprocess.run(
        [sys.executable, "-m", "nox", "--no-venv", "-s", "phases"],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == (1 if pre_exit or main_exit else 0), result.stderr
    assert (
        tmp_path.joinpath("commands.log").read_text(encoding="utf-8").splitlines()
        == expected_phases
    )


def test_deps(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    deps =
      flake8
      gcp-devrel-py-tools>=0.0.3
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.install('flake8', 'gcp-devrel-py-tools>=0.0.3')
        session.install('.')
    """
        ).lstrip()
    )


def test_env(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    setenv =
        SPHINX_APIDOC_OPTIONS=members,inherited-members,show-inheritance
        TEST=meep
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.env['SPHINX_APIDOC_OPTIONS'] = \
'members,inherited-members,show-inheritance'
        session.env['TEST'] = 'meep'
        session.install('.')
    """
        ).lstrip()
    )


def test_env_with_equals_sign_in_value(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    setenv =
        URL=https://example.com/?a=1&b=2
        TEST=meep=morp
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.env['TEST'] = 'meep=morp'
        session.env['URL'] = 'https://example.com/?a=1&b=2'
        session.install('.')
    """
        ).lstrip()
    )


def test_env_with_quotes_and_backslashes(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    setenv =
        PYTEST_ADDOPTS=-m 'not slow'
        WINPATH=C:\\new\\tools
    """
        )
    )

    compile(result, "noxfile.py", "exec")

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.env['PYTEST_ADDOPTS'] = "-m 'not slow'"
        session.env['WINPATH'] = 'C:\\\\new\\\\tools'
        session.install('.')
    """
        ).lstrip()
    )


def test_chdir(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    changedir = docs
    """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.install('.')
        session.chdir('docs')
    """
        ).lstrip()
    )


def test_chdir_outside_project(
    makeconfig: Callable[[str], str], tmp_path: Path
) -> None:
    # A quote in the path must not end the generated string literal early.
    outside = tmp_path.parent / f"{tmp_path.name}-tox's-outside"
    outside.mkdir()
    result = makeconfig(
        textwrap.dedent(
            f"""
    [tox]
    envlist = lint

    [testenv:lint]
    basepython = python{PYTHON_VERSION}
    changedir = {outside}
    """
        )
    )

    compile(result, "noxfile.py", "exec")

    assert (
        result
        == textwrap.dedent(
            f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def lint(session):
        session.install('.')
        session.chdir({str(outside)!r})
    """
        ).lstrip()
    )


def test_dash_in_envname(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = test-with-dash

            [testenv:test-with-dash]
            basepython = python{PYTHON_VERSION}
            """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
        import nox


        @nox.session(python='python{PYTHON_VERSION}')
        def test_with_dash(session):
            session.install('.')
        """
        ).lstrip()
    )


def test_dotted_envname(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = {PYTHON_VERSION}, py{PYTHON_VERSION}-lint

            [testenv]
            basepython = python{PYTHON_VERSION}
            """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
        import nox


        @nox.session(python='python{PYTHON_VERSION}')
        def _{PYTHON_VERSION.replace(".", "_")}(session):
            session.install('.')

        @nox.session(python='python{PYTHON_VERSION}')
        def py{PYTHON_VERSION.replace(".", "_")}_lint(session):
            session.install('.')
        """
        ).lstrip()
    )


@pytest.mark.parametrize(
    ("envs", "session_names"),
    [
        ("import", {"_import": "import"}),
        ("__debug__", {"__debug___2": "__debug__"}),
        ("__name__, __file__", {"__file___2": "__file__", "__name___2": "__name__"}),
        ("nox, tests", {"nox_2": "nox", "tests": "tests"}),
        (
            "test-docs, test_docs, test_docs_2",
            {
                "test_docs": "test_docs",
                "test_docs_2": "test_docs_2",
                "test_docs_3": "test-docs",
            },
        ),
        # Python normalizes fullwidth letters in identifiers.
        (
            "nox, \uff4e\uff4f\uff58, nox_2",
            {"nox_2": "nox_2", "nox_3": "nox", "nox_4": "\uff4e\uff4f\uff58"},
        ),
    ],
)
def test_envnames_generate_loadable_sessions(
    makeconfig: Callable[[str], str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    envs: str,
    session_names: dict[str, str],
) -> None:
    # tox-to-nox must force UTF-8 output, like Windows with a non-UTF-8 console.
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = {envs}

            [testenv]
            basepython = python{PYTHON_VERSION}
            description = {{env_name}}
            """
        )
    )
    monkeypatch.chdir(tmp_path)
    tasks.load_nox_module(NoxConfig(noxfile=str(tmp_path / "noxfile.py")))

    assert {
        name: func.func.__doc__ for name, func in registry.get().items()
    } == session_names


def test_descriptions_into_docstrings(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = lint

            [testenv:lint]
            basepython = python{PYTHON_VERSION}
            description =
                runs the lint action
                now with an unnecessary second line
            """
        )
    )

    assert (
        result
        == textwrap.dedent(
            f"""
            import nox


            @nox.session(python='python{PYTHON_VERSION}')
            def lint(session):
                \"\"\"runs the lint action now with an unnecessary second line\"\"\"
                session.install('.')
            """
        ).lstrip()
    )


def test_commands_with_requirements(makeconfig: Callable[[str], str]) -> None:
    result = makeconfig(
        textwrap.dedent("""
        [tox]
        envlist = aiohttp

        [testenv]
        use_develop = true
        deps =
            pytest
            pytest-cov
            aiohttp: -r requirements/aiohttp.txt
    """)
    )

    assert (
        result
        == textwrap.dedent(f"""
    import nox


    @nox.session(python='python{PYTHON_VERSION}')
    def aiohttp(session):
        session.install('pytest', 'pytest-cov', '-r', 'requirements/aiohttp.txt')
        session.install('-e', '.')
    """).lstrip()
    )


@pytest.mark.parametrize(
    ("requirement_flag", "constraint_flag"),
    [("-r", "-c"), ("--requirement", "--constraint")],
)
def test_dependency_file_paths_with_spaces(
    makeconfig: Callable[[str], str],
    tmp_path: Path,
    requirement_flag: str,
    constraint_flag: str,
) -> None:
    dep_dir = tmp_path / "dependency files"
    dep_dir.mkdir()
    (dep_dir / "requirements.txt").touch()
    (dep_dir / "constraints.txt").touch()
    result = makeconfig(
        textwrap.dedent(
            f"""
            [tox]
            envlist = lint

            [testenv:lint]
            basepython = python{PYTHON_VERSION}
            deps =
                {requirement_flag} "dependency files/requirements.txt"
                {constraint_flag} "dependency files/constraints.txt"
                pytest; python_version >= "3.10"
            """
        )
    )
    assert (
        f"session.install({requirement_flag!r}, 'dependency files/requirements.txt', "
        f"{constraint_flag!r}, 'dependency files/constraints.txt', "
        """'pytest; python_version >= "3.10"')"""
    ) in result


# Exercise serialized tox output directly; a real Windows tox subprocess need
# not accept the corresponding unquoted input in its configuration file.
@pytest.mark.parametrize("flag", ["-r", "--requirement", "-c", "--constraint"])
@pytest.mark.parametrize(
    "path",
    [
        r'"C:\dependency files\requirements.txt"',
        r'"C:\dependency\ files\requirements.txt"',
        r"C:\dependency\ files\requirements.txt",
    ],
)
def test_windows_dependency_file_paths(
    monkeypatch: pytest.MonkeyPatch, flag: str, path: str
) -> None:
    monkeypatch.setattr(tox_to_nox.sys, "platform", "win32")
    assert list(tox_to_nox._dependency_args([f"{flag} {path}"])) == [
        flag,
        r"C:\dependency files\requirements.txt",
    ]
