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

__lazy_modules__ = {
    "datetime",
    "hashlib",
    "humanize",
    "inspect",
    "json",
    "nox.command",
    "nox.logger",
    "nox.virtualenv",
    "pathlib",
    "re",
    "shutil",
    "unicodedata",
}

import contextlib
import datetime as dt
import enum
import functools
import hashlib
import inspect
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import typing
import unicodedata

import humanize

import nox.command
import nox.virtualenv
from nox.logger import logger
from nox.popen import DEFAULT_INTERRUPT_TIMEOUT, DEFAULT_TERMINATE_TIMEOUT
from nox.virtualenv import (
    CondaEnv,
    PassthroughEnv,
    ProcessEnv,
    RattlerEnv,
    VirtualEnv,
    get_virtualenv,
)

if typing.TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Generator,
        Iterable,
        Iterator,
        Mapping,
        Sequence,
    )
    from types import TracebackType
    from typing import (
        IO,
        Any,
        Literal,
        NoReturn,
    )

    from nox._decorators import Func
    from nox._options import NoxConfig
    from nox.command import ExternalType
    from nox.environments import Environment
    from nox.manifest import Manifest

__all__ = ["EnvRunner", "Result", "Session", "SessionRunner", "Status", "nox"]


def __dir__() -> list[str]:
    return __all__


@contextlib.contextmanager
def _chdir(path: str) -> Generator[None, None, None]:
    """
    Change the current working directory to the given path.
    Follows python 3.11's chdir behaviour.
    """
    cwd = os.getcwd()
    try:
        os.chdir(path)
        yield
    finally:
        os.chdir(cwd)


_SPECIFIER_OPERATORS = {
    "===": "-aeq-",
    "~=": "-compat-",
    "==": "-eq-",
    "!=": "-ne-",
    "<=": "-le-",
    ">=": "-ge-",
    "<": "-lt-",
    ">": "-gt-",
}


def _normalize_path(envdir: str, path: str) -> str:
    """Normalizes a string to be a "safe" filesystem path for a virtualenv."""
    orig_path = path
    path = unicodedata.normalize("NFKD", path).encode("ascii", "ignore").decode("ascii")
    # Spell out version specifier operators, so that sessions like "t-<3.12"
    # and "t->=3.12" do not end up sharing one virtualenv.
    path = re.sub(
        r"===|~=|==|!=|<=|>=|<|>", lambda m: _SPECIFIER_OPERATORS[m.group()], path
    )
    path = re.sub(r"[^\w\s-]", "-", path).strip().lower()
    path = re.sub(r"[-\s]+", "-", path)
    path = path.strip("-")

    if not path:
        path = hashlib.sha1(orig_path.encode("utf-8")).hexdigest()[:8]  # noqa: S324
        logger.warning(
            "The virtualenv name was hashed because it contains no usable "
            "ASCII characters."
        )

    full_path = os.path.join(envdir, path)
    if len(full_path) > 100 - len("bin/pythonX.Y"):
        if len(envdir) < 100 - 9:
            path = hashlib.sha1(path.encode("ascii")).hexdigest()[:8]  # noqa: S324
            full_path = os.path.join(envdir, path)
            logger.warning("The virtualenv name was hashed to avoid being too long.")
        else:
            logger.error(
                f"The virtualenv path {full_path} is too long and will cause issues on "
                "some environments. Use the --envdir path to modify where "
                "Nox stores virtualenvs."
            )

    return full_path


class _SessionQuit(Exception):
    pass


class _SessionSkip(Exception):
    pass


class Status(enum.Enum):
    ABORTED = -1
    FAILED = 0
    SUCCESS = 1
    SKIPPED = 2


class _WorkingDirContext:
    def __init__(self, dir: str | os.PathLike[str]) -> None:
        self._prev_working_dir = os.getcwd()
        os.chdir(dir)

    def __enter__(self) -> _WorkingDirContext:  # noqa: PYI034
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        os.chdir(self._prev_working_dir)


class Session:
    """The Session object is passed into each user-defined session function.

    This is your primary means for installing package and running commands in
    your Nox session.
    """

    __slots__ = ("_runner",)

    def __init__(self, runner: SessionRunner) -> None:
        self._runner = runner

    @property
    def __dict__(self) -> dict[str, SessionRunner]:  # type: ignore[override]
        """Attribute dictionary for object inspection.

        This is needed because ``__slots__`` turns off ``__dict__`` by
        default. Unlike a typical object, modifying the result of this
        dictionary won't allow modification of the instance.
        """
        return {"_runner": self._runner}

    @property
    def name(self) -> str:
        """The name of this session."""
        return self._runner.friendly_name

    @property
    def env(self) -> dict[str, str | None]:
        """A dictionary of environment variables to pass into all commands."""
        return self.virtualenv.env

    @property
    def env_dir(self) -> pathlib.Path:
        """The path to the environment of this session."""
        return self._in_noxfile_dir(self._runner.envdir)

    @property
    def posargs(self) -> list[str]:
        """Any extra arguments from the ``nox`` commandline or :class:`Session.notify`."""
        return self._runner.posargs

    @property
    def virtualenv(self) -> ProcessEnv:
        """The virtualenv that all commands are run in."""
        venv = self._runner.venv
        if venv is None:
            msg = "A virtualenv has not been created for this session"
            raise ValueError(msg)
        return venv

    @property
    def venv_backend(self) -> str:
        """The venv_backend selected."""
        venv = self._runner.venv
        if venv is None:
            return "none"
        return venv.venv_backend

    @property
    def python(self) -> str | Sequence[str] | bool | None:
        """The python version passed into ``@nox.session``."""
        return self._runner.func.python

    @property
    def bin_paths(self) -> list[str] | None:
        """The bin directories for the virtualenv."""
        return self.virtualenv.bin_paths

    @property
    def bin(self) -> str:
        """The first bin directory for the virtualenv."""
        paths = self.bin_paths
        if paths is None:
            msg = "The environment does not have a bin directory."
            raise ValueError(msg)
        return paths[0]

    def create_tmp(self) -> str:
        """Create, and return, a temporary directory."""
        tmpdir = os.fspath(self._in_noxfile_dir(self._runner.envdir, "tmp"))
        os.makedirs(tmpdir, exist_ok=True)
        self.env["TMPDIR"] = tmpdir
        return tmpdir

    @property
    def cache_dir(self) -> pathlib.Path:
        """Create and return a 'shared cache' directory to be used across sessions."""
        path = self._in_noxfile_dir(self._runner.global_config.envdir, ".cache")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _in_noxfile_dir(self, *parts: str | os.PathLike[str]) -> pathlib.Path:
        """Resolve a path the way it was resolved when the session started.

        A relative ``--envdir`` (``.nox`` by default) lives in the session's
        start directory, so anchor to it to keep these paths right after
        :meth:`chdir`.
        """
        return pathlib.Path(self._runner.start_dir, *parts)

    @property
    def interactive(self) -> bool:
        """Returns True if Nox is being run in an interactive session or False otherwise."""
        return not self._runner.global_config.non_interactive and sys.stdin.isatty()

    @property
    def parallel(self) -> bool:
        """Whether this session is running under Nox's parallel scheduler.

        This describes the execution mode, not the number of sessions
        currently running. It remains true for a session that runs alone
        because of dependencies or ``allow_parallel=False``.
        """
        return self._runner.global_config.parallel_worker

    def install_and_run_script(
        self,
        script: str | os.PathLike[str],
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: bool = False,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> str | bool | None:
        """
        Install dependencies and run a Python script.
        """
        deps = nox.project.load_toml(script).get("dependencies", [])
        if deps:
            self.install(*deps)

        return self.run(
            "python",
            script,
            *args,
            env=env,
            include_outer_env=include_outer_env,
            silent=silent,
            success_codes=success_codes,
            external=None,
            log=log,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    @property
    def invoked_from(self) -> str:
        """The directory that Nox was originally invoked from.

        Since you can use the ``--noxfile / -f`` command-line
        argument to run a Noxfile in a location different from your shell's
        current working directory, Nox automatically changes the working directory
        to the Noxfile's directory before running any sessions. This gives
        you the original working directory that Nox was invoked form.
        """
        return self._runner.global_config.invoked_from

    def chdir(self, dir: str | os.PathLike[str]) -> _WorkingDirContext:
        """Change the current working directory.

        Can be used as a context manager to automatically restore the working directory::

            with session.chdir("somewhere/deep/in/monorepo"):
                # Runs in "/somewhere/deep/in/monorepo"
                session.run("pytest")

            # Runs in original working directory
            session.run("flake8")

        """
        self.log(f"cd {dir}")
        return _WorkingDirContext(dir)

    cd = chdir
    """An alias for :meth:`chdir`."""

    def _run_func(self, func: Callable[..., Any], args: Iterable[Any]) -> Any:
        """Legacy support for running a function through :func`run`."""
        self.log(f"{func}(args={args!r})")
        try:
            return func(*args)
        except Exception as e:
            logger.exception(f"Function {func!r} raised {e!r}.")
            raise nox.command.CommandFailed() from e

    @typing.overload
    def run(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: Literal[False] = ...,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> bool | None: ...

    @typing.overload
    def run(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: Literal[True],
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> str | None: ...

    @typing.overload
    def run(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: bool,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> str | bool | None: ...

    def run(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: bool = False,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> str | bool | None:
        """Run a command.

        Commands must be specified as a list of strings, for example::

            session.run('pytest', '-k', 'fast', 'tests/')
            session.run('flake8', '--import-order-style=google')

        You **can not** just pass everything as one string. For example, this
        **will not work**::

            session.run('pytest -k fast tests/')

        You can set environment variables for the command using ``env``::

            session.run(
                'bash', '-c', 'echo $SOME_ENV',
                env={'SOME_ENV': 'Hello'})

        You can extend the shutdown timeout to allow long-running cleanup tasks to
        complete before being terminated. For example, if you wanted to allow ``pytest``
        extra time to clean up large projects in the case that Nox receives an
        interrupt signal from your build system and needs to terminate its child
        processes::

            session.run(
                'pytest', '-k', 'long_cleanup',
                interrupt_timeout=10.0,
                terminate_timeout=2.0)

        You can also tell Nox to treat non-zero exit codes as success using
        ``success_codes``. For example, if you wanted to treat the ``pytest``
        "tests discovered, but none selected" error as success::

            session.run(
                'pytest', '-k', 'not slow',
                success_codes=[0, 5])

        On Windows, builtin commands like ``del`` cannot be directly invoked,
        but you can use ``cmd /c`` to invoke them::

            session.run('cmd', '/c', 'del', 'docs/modules.rst')

        If ``session.run`` fails, it will stop the session and will not run the next steps.
        Basically, this will raise a Python exception. Taking this in count, you can use a
        ``try...finally`` block for cleanup runs, that will run even if the other runs fail::

           try:
               session.run("coverage", "run", "-m", "pytest")
           finally:
               # Display coverage report even when tests fail.
               session.run("coverage", "report")

        If you pass ``silent=True``, you can capture the output of a command that would
        otherwise be shown to the user. For example to get the current Git commit ID::

            out = session.run(
                "git", "rev-parse", "--short", "HEAD",
                external=True, silent=True
            )

            print("Current Git commit is", out.strip())

        :param env: A dictionary of environment variables to expose to the
            command. By default, all environment variables are passed. You
            can block an environment variable from the outer environment by
            setting it to None.
        :type env: dict or None
        :param include_outer_env: Boolean parameter that determines if the
            environment variables from the nox invocation environment should
            be passed to the command. ``True`` by default.
        :type include_outer_env: bool
        :param bool silent: Silence command output, unless the command fails.
            If ``True``, returns the command output (unless the command fails).
            ``False`` by default.
        :param success_codes: A list of return codes that are considered
            successful. By default, only ``0`` is considered success.
        :type success_codes: list, tuple, or None
        :param external: If False (the default) then programs not in the
            virtualenv path will cause a warning. If True, no warning will be
            emitted. These warnings can be turned into errors using
            ``--error-on-external-run``. This has no effect for sessions that
            do not have a virtualenv.
        :type external: bool
        :param interrupt_timeout: The timeout (in seconds) that Nox should wait after it
            and its children receive an interrupt signal before sending a terminate
            signal to its children. Set to ``None`` to never send a terminate signal.
            Default: ``0.3``
        :type interrupt_timeout: float or None
        :param terminate_timeout: The timeout (in seconds) that Nox should wait after it
            sends a terminate signal to its children before sending a kill signal to
            them. Set to ``None`` to never send a kill signal.
            Default: ``0.2``
        :type terminate_timeout: float or None
        :param stdout: Redirect standard output of the command into a file. Can't be
            combined with *silent*.
        :type stdout: file or file descriptor
        :param stderr: Redirect standard output of the command into a file. Can't be
            combined with *silent*.
        :type stderr: file or file descriptor
        """
        if not args:
            msg = "At least one argument required to run()."
            raise ValueError(msg)

        if len(args) == 1 and isinstance(args[0], (list, tuple)):
            msg = "First argument to `session.run` is a list. Did you mean to use `session.run(*args)`?"
            raise ValueError(msg)

        if self._runner.global_config.install_only:
            logger.info(f"Skipping {args[0]} run, as --install-only is set.")
            return None

        return self._run(
            *args,
            env=env,
            include_outer_env=include_outer_env,
            silent=silent,
            success_codes=success_codes,
            log=log,
            external=external,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    def run_install(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: bool = False,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> str | bool | None:
        """Run a command in the install step.

        This is a variant of :meth:`run` that runs even in the presence of
        ``--install-only``. This method returns early if ``--no-install`` is
        specified and the virtualenv is being reused. (In nox 2023.04.22 and
        earlier, this was called ``run_always``, and that continues to be
        available as an alias.)

        Here are some cases where this method is useful:

        - You need to install packages using a command other than ``pip
          install`` or ``conda install``.
        - You need to run a command as a prerequisite of package installation,
          such as building a package or compiling a binary extension.

        :param env: A dictionary of environment variables to expose to the
            command. By default, all environment variables are passed.
        :type env: dict or None
        :param include_outer_env: Boolean parameter that determines if the
            environment variables from the nox invocation environment should
            be passed to the command. ``True`` by default.
        :type include_outer_env: bool
        :param bool silent: Silence command output, unless the command fails.
            ``False`` by default.
        :param success_codes: A list of return codes that are considered
            successful. By default, only ``0`` is considered success.
        :type success_codes: list, tuple, or None
        :param external: If False (the default) then programs not in the
            virtualenv path will cause a warning. If True, no warning will be
            emitted. These warnings can be turned into errors using
            ``--error-on-external-run``. This has no effect for sessions that
            do not have a virtualenv.
        :type external: bool
        :param interrupt_timeout: The timeout (in seconds) that Nox should wait after it
            and its children receive an interrupt signal before sending a terminate
            signal to its children. Set to ``None`` to never send a terminate signal.
            Default: ``0.3``
        :type interrupt_timeout: float or None
        :param terminate_timeout: The timeout (in seconds) that Nox should wait after it
            sends a terminate signal to its children before sending a kill signal to
            them. Set to ``None`` to never send a kill signal.
            Default: ``0.2``
        :type terminate_timeout: float or None
        """
        if (
            self._runner.global_config.no_install
            and self._runner.venv is not None
            and self._runner.venv._reused
        ):
            return None

        if not args:
            msg = "At least one argument required to run_install()"
            raise ValueError(msg)

        return self._run(
            *args,
            env=env,
            include_outer_env=include_outer_env,
            silent=silent,
            success_codes=success_codes,
            log=log,
            external=external,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    def run_always(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: bool = False,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> str | bool | None:
        """This is an alias to ``run_install``, which better describes the use case.

        :meta private:
        """

        return self.run_install(
            *args,
            env=env,
            include_outer_env=include_outer_env,
            silent=silent,
            success_codes=success_codes,
            log=log,
            external=external,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    def _run(
        self,
        *args: str | os.PathLike[str],
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool,
        silent: bool,
        success_codes: Iterable[int] | None,
        log: bool,
        external: ExternalType | None,
        stdout: int | IO[str] | None,
        stderr: int | IO[str] | None,
        interrupt_timeout: float | None,
        terminate_timeout: float | None,
    ) -> str | bool:
        """Like run(), except that it runs even if --install-only is provided."""
        # Legacy support - run a function given.
        if callable(args[0]):
            return self._run_func(args[0], args[1:])  # type: ignore[unreachable]

        # Using `"uv"` or `"uvx" when `uv` is the backend is guaranteed to
        # work, even if it was co-installed with nox.
        if self.virtualenv.venv_backend == "uv" and nox.virtualenv.UV != "uv":
            if (
                args[0] == "uv"
                and shutil.which("uv", path=self.bin)
                is None  # Session uv takes priority
            ):
                args = (nox.virtualenv.UV, *args[1:])
            elif args[0] == "uvx" and shutil.which("uvx", path=self.bin) is None:
                args = (nox.virtualenv.uvx_path(nox.virtualenv.UV), *args[1:])

        # Combine the env argument with our virtualenv's env vars.
        env = self.virtualenv._get_env(env or {}, include_outer_env=include_outer_env)

        # If --error-on-external-run is specified, error on external programs.
        if self._runner.global_config.error_on_external_run and external is None:
            external = "error"

        # Allow all external programs when running outside a sandbox.
        if (
            not self.virtualenv.is_sandboxed
            or args[0] in self.virtualenv.allowed_globals
        ):
            external = True

        if external is None:
            external = False

        # Run a shell command.
        return nox.command.run(
            args,
            env=env,
            paths=self.bin_paths,
            silent=silent,
            success_codes=success_codes,
            log=log,
            external=external,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    def conda_install(
        self,
        *args: str,
        auto_offline: bool = True,
        channel: str | Sequence[str] = "",
        env: Mapping[str, str] | None = None,
        include_outer_env: bool = True,
        silent: bool | None = None,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> None:
        """Install invokes `conda install`_ to install packages inside of the
        session's environment.

        To install packages directly::

            session.conda_install('pandas')
            session.conda_install('numpy', 'scipy')
            session.conda_install('dask==2.1.0', channel='conda-forge')

        To install packages from a ``requirements.txt`` file::

            session.conda_install('--file', 'requirements.txt')
            session.conda_install('--file', 'requirements-dev.txt')

        By default this method will detect when internet connection is not
        available and will add the `--offline` flag automatically in that case.
        To disable this behaviour, set `auto_offline=False`.

        To install the current package without clobbering conda-installed
        dependencies::

            session.install('.', '--no-deps')
            # Install in editable mode.
            session.install('-e', '.', '--no-deps')

        You can specify a conda channel using `channel=`; a falsey value will
        not change the current channels. You can specify a list of channels if
        needed. It is highly recommended to specify this; micromamba does not
        set default channels, and default channels vary for conda. Note that
        "defaults" is also not permissively licensed like "conda-forge" is.

        The ``rattler`` backend runs in-process and accepts specs,
        ``--channel`` and ``--file`` only; other ``conda install`` options
        raise ``ValueError``.

        Additional keyword args are the same as for :meth:`run`.

        .. _conda install:
        """
        venv = self._runner.venv

        prefix_args: tuple[str, ...] = ()
        if isinstance(venv, CondaEnv):
            prefix_args = ("--prefix", venv.location)
        elif not isinstance(venv, PassthroughEnv):
            msg = (
                "A session without a conda environment can not install dependencies"
                " from conda."
            )
            raise TypeError(msg)

        if not args:
            msg = "At least one argument required to install()."
            raise ValueError(msg)

        if self._runner.global_config.no_install and (
            isinstance(venv, PassthroughEnv) or venv._reused
        ):
            return

        if silent is None:
            silent = not self._runner.global_config.verbose

        offline = auto_offline and venv.is_offline()
        if offline:
            logger.warning(
                "Automatically setting the `--offline` flag as conda repo seems"
                " unreachable."
            )
        channels = [channel] if isinstance(channel, str) else list(channel)
        channels = [c for c in channels if c]

        if isinstance(venv, RattlerEnv):
            if log:
                logger.info(f"rattler install {' '.join(args)}")
            venv.install(*args, channel=channels, offline=offline)
            return

        extraopts: list[str] = []
        if offline:
            extraopts.append("--offline")
        extraopts += [f"--channel={c}" for c in channels]

        self._run(
            venv.conda_cmd,
            "install",
            "--yes",
            *extraopts,
            *prefix_args,
            *args,
            env=env,
            include_outer_env=include_outer_env,
            silent=silent,
            success_codes=success_codes,
            log=log,
            external="error",
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    def install(
        self,
        *args: str,
        env: Mapping[str, str | None] | None = None,
        include_outer_env: bool = True,
        silent: bool | None = None,
        success_codes: Iterable[int] | None = None,
        log: bool = True,
        external: ExternalType | None = None,  # noqa: ARG002
        stdout: int | IO[str] | None = None,
        stderr: int | IO[str] | None = subprocess.STDOUT,
        interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
        terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
    ) -> None:
        """Install invokes `pip`_ to install packages inside of the session's
        virtualenv.

        To install packages directly::

            session.install('pytest')
            session.install('requests', 'mock')
            session.install('requests[security]==2.9.1')

        To install packages from a ``requirements.txt`` file::

            session.install('-r', 'requirements.txt')
            session.install('-r', 'requirements-dev.txt')

        To install the current package::

            session.install('.')
            # Install in editable mode.
            session.install('-e', '.')

        Additional keyword args are the same as for :meth:`run`.

        .. warning::

            Running ``session.install`` without a virtual environment
            is no longer supported. If you still want to do that, please
            use ``session.run("pip", "install", ...)`` instead.

        .. warning::

           The ``uv`` backend does not reinstall, even for local packages, so
           you need to include ``--reinstall-package <pkg-name>`` (uv-only) if
           reusing the environment.

        .. _pip: https://pip.readthedocs.org
        """
        venv = self._runner.venv

        if not isinstance(
            venv, (CondaEnv, VirtualEnv, PassthroughEnv)
        ):  # pragma: no cover
            msg = f"A session without a virtualenv (got {venv!r}) can not install dependencies."
            raise TypeError(msg)
        if isinstance(venv, PassthroughEnv):
            if self._runner.global_config.no_install:
                return
            msg = (
                f"Session {self.name} does not have a virtual environment, so use of"
                " session.install() is no longer allowed since it would modify the"
                " global Python environment. If you're really sure that is what you"
                ' want to do, use session.run("pip", "install", ...) instead.'
            )
            raise ValueError(msg)
        if not args:
            msg = "At least one argument required to install()."
            raise ValueError(msg)

        if self._runner.global_config.no_install and venv._reused:
            return

        env_runner = self._runner.env_runner
        if (
            env_runner.shared
            and not env_runner._syncing
            and not env_runner._install_warned
        ):
            env_runner._install_warned = True
            logger.warning(
                f"'{self._runner.friendly_name}' installs packages at run time"
                f" into the shared environment '{env_runner.name}';"
                " prefer declaring dependencies on the environment."
            )

        if silent is None:
            silent = not self._runner.global_config.verbose

        if isinstance(venv, VirtualEnv) and venv.venv_backend == "uv":
            cmd = ["uv", "pip", "install"]
        else:
            cmd = ["python", "-m", "pip", "install"]
        self._run(
            *cmd,
            *args,
            env=env,
            include_outer_env=include_outer_env,
            external="error",
            silent=silent,
            success_codes=success_codes,
            log=log,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

    def notify(
        self,
        target: str | SessionRunner,
        posargs: Iterable[str] | None = None,
    ) -> None:
        """Place the given session at the end of the queue.

        This method is idempotent; multiple notifications to the same session
        have no effect.

        A common use case is to notify a code coverage analysis session
        from a test session::

            @nox.session
            def test(session):
                session.run("pytest")
                session.notify("coverage")

            @nox.session
            def coverage(session):
                session.run("coverage")

        Now if you run `nox -s test`, the coverage session will run afterwards.

        Args:
            target (str): The session name to notify, as used for ``nox -s``.
                Passing the decorated function object is not currently
                supported. For a session without a custom name, you can
                pass the decorated function's ``__name__`` instead.
                A bare name of a parametrized session queues every
                parametrization, the same as ``nox -s``.
            posargs (Optional[Iterable[str]]): If given, sets the positional
                arguments *only* for the queued sessions. Otherwise, the
                standard globally available positional arguments will be
                used instead.

        Raises:
            ValueError: If called under ``--no-dependencies`` (which includes
                every session run by ``--parallel``): the notified session
                would run here *in addition to* anywhere else it is scheduled,
                racing on its virtualenv. Use ``requires=`` instead.
        """
        if self._runner.global_config.no_dependencies:
            msg = (
                "session.notify() is not supported with --no-dependencies (which"
                " --parallel uses to run each session); declare the ordering with"
                " requires= instead."
            )
            raise ValueError(msg)
        if posargs is not None:
            posargs = list(posargs)
        self._runner.manifest.notify(target, posargs)

    def log(self, *args: Any, **kwargs: Any) -> None:
        """Outputs a log during the session."""
        logger.info(*args, **kwargs)

    def warn(self, *args: Any, **kwargs: Any) -> None:
        """Outputs a warning during the session."""
        logger.warning(*args, **kwargs)

    def debug(self, *args: Any, **kwargs: Any) -> None:
        """Outputs a debug-level message during the session."""
        logger.debug(*args, **kwargs)

    def error(self, *args: Any) -> NoReturn:
        """Immediately aborts the session and optionally logs an error."""
        raise _SessionQuit(*args)

    def skip(self, *args: Any) -> NoReturn:
        """Immediately skips the session and optionally logs a warning."""
        raise _SessionSkip(*args)


def resolve_venv_backends(global_config: NoxConfig, func: Func) -> list[str]:
    """The venv backends to try for a session: forced, session-declared, or default."""
    backends = (
        global_config.force_venv_backend
        or func.venv_backend
        or global_config.default_venv_backend
    )
    return backends.split("|")


def resolve_allow_parallel(global_config: NoxConfig, func: Func) -> bool:
    """Whether a session may run concurrently under ``--parallel``.

    A session's own ``allow_parallel=`` wins; unset sessions fall back to the
    global ``--allow-parallel`` / ``nox.options.allow_parallel`` default.
    """
    if func.allow_parallel is None:
        return bool(global_config.allow_parallel)
    return func.allow_parallel


def resolve_download_python(
    global_config: NoxConfig, func: Func
) -> Literal["auto", "never", "always"]:
    """Whether to download missing interpreters for a session."""
    return global_config.download_python or func.download_python or "auto"


def resolve_reuse_existing_venv(global_config: NoxConfig, func: Func) -> bool:
    """Determines whether to reuse an existing virtual environment.

    The decision matrix is as follows:

    +--------------------------+-----------------+-------------+
    | global_config.reuse_venv | func.reuse_venv | Reuse venv? |
    +==========================+=================+=============+
    | "always"                 | N/A             | Yes         |
    +--------------------------+-----------------+-------------+
    | "never"                  | N/A             | No          |
    +--------------------------+-----------------+-------------+
    | "yes"                    | True|None       | Yes         |
    +--------------------------+-----------------+-------------+
    | "yes"                    | False           | No          |
    +--------------------------+-----------------+-------------+
    | "no"                     | True            | Yes         |
    +--------------------------+-----------------+-------------+
    | "no"                     | False|None      | No          |
    +--------------------------+-----------------+-------------+

    Summary
    ~~~~~~~
    - "always" forces reuse regardless of `func.reuse_venv`.
    - "never" forces recreation regardless of `func.reuse_venv`.
    - "yes" and "no" respect `func.reuse_venv` being ``False`` or ``True`` respectively.
    """
    return any(
        (
            # "always" forces reuse regardless of func.reuse_venv
            global_config.reuse_venv == "always",
            # Respect func.reuse_venv when it's explicitly True, unless global_config is "never"
            func.reuse_venv is True and global_config.reuse_venv != "never",
            # Delegate to reuse ("yes") when func.reuse_venv is not explicitly False
            func.reuse_venv is not False and global_config.reuse_venv == "yes",
        )
    )


class EnvRunner:
    """Owns one virtualenv and creates it for the task(s) that run in it.

    A classic session has its own; the tasks of one instance of an
    :class:`~nox.environments.Environment` share one.

    Args:
        name: The name of the virtualenv, used for its directory.
        func: Supplies the interpreter and virtualenv settings.
        global_config: The global configuration.
        environment: The environment this virtualenv belongs to, if any.
        instance_name: The selector for this instance (``env`` or
            ``env-python``).
        shared: Whether more than one task runs in this virtualenv.
    """

    def __init__(
        self,
        name: str,
        func: Func,
        global_config: NoxConfig,
        environment: Environment | None = None,
        *,
        instance_name: str | None = None,
        shared: bool = False,
    ) -> None:
        self.name = name
        self.func = func
        self.global_config = global_config
        self.environment = environment
        self.instance_name = instance_name
        self.shared = shared
        self.venv: ProcessEnv | None = None
        self._ensured = False
        self._provisioned = False
        self._syncing = False
        self._install_warned = False
        self._error: BaseException | None = None

    @property
    def envdir(self) -> str:
        if self.environment is not None and self.environment.location is not None:
            location = self.environment.location.format(
                name=self.name, python=self.func.python or ""
            )
            root = os.path.realpath(os.path.dirname(self.global_config.noxfile))
            return os.path.normpath(os.path.join(root, location))
        return _normalize_path(os.fspath(self.global_config.envdir), self.name)

    @property
    def ensured(self) -> bool:
        return self._ensured

    @property
    def _stamp_path(self) -> str:
        return os.path.join(self.envdir, ".nox-env.json")

    def ensure(self) -> None:
        """Create the virtualenv if this runner hasn't already done so.

        A failure is remembered so that later tasks sharing this environment
        fail fast instead of retrying the creation.
        """
        if self._error is not None:
            raise self._error
        if self._ensured:
            return
        try:
            self._create_venv()
        except BaseException as exc:
            if not isinstance(exc, KeyboardInterrupt):
                self._error = exc
            raise
        self._ensured = True

    def _create_venv(self, *, reuse_existing: bool | None = None) -> None:
        if reuse_existing is None:
            reuse_existing = self.reuse_existing_venv()
        custom_location = (
            self.environment is not None and self.environment.location is not None
        )
        if custom_location:
            self._check_location_ownership()

        self.venv = get_virtualenv(
            *resolve_venv_backends(self.global_config, self.func),
            download_python=resolve_download_python(self.global_config, self.func),
            envdir=self.envdir,
            reuse_existing=reuse_existing,
            interpreter=self.func.python,
            venv_params=self.func.venv_params,
            verbose=self.global_config.verbose,
            manage_parent_dir=not custom_location,
        )

        self.venv.create()

    def _check_location_ownership(self) -> None:
        """Never delete or reuse a user path that isn't a virtual environment."""
        location = self.envdir
        if os.path.isfile(location):
            msg = (
                f"Refusing to use {location!r} for environment "
                f"{self.name!r}: it is a file (such as a PEP 832 "
                "'.venv' redirect file), not a directory."
            )
            raise OSError(msg)
        if not os.path.isdir(location) or not os.listdir(location):
            return
        if os.path.isfile(os.path.join(location, "pyvenv.cfg")):
            return
        if os.path.isdir(os.path.join(location, "conda-meta")):
            return
        msg = (
            f"Refusing to use {location!r} for environment "
            f"{self.name!r}: the directory exists, is not empty, and "
            "does not look like a virtual environment."
        )
        raise OSError(msg)

    def provision(self, session: Session) -> None:
        """Sync the environment's declared dependencies, once, if stale.

        No-op for classic sessions. A failure is remembered so later tasks
        sharing this environment fail fast.
        """
        if self._error is not None:
            raise self._error
        if self._provisioned or self.environment is None:
            self._provisioned = True
            return
        try:
            self._provision(session)
        except BaseException as exc:
            if not isinstance(exc, KeyboardInterrupt):
                self._error = exc
            raise
        self._provisioned = True

    def _provision(self, session: Session) -> None:
        environment = self.environment
        assert environment is not None
        if isinstance(self.venv, PassthroughEnv) and environment.needs_venv():
            msg = (
                f"Environment {environment.name!r} installs packages but "
                "does not have a virtualenv (venv_backend 'none')."
            )
            raise ValueError(msg)
        reused = self.venv is not None and self.venv._reused
        if self.global_config.no_install and reused:
            return

        stamp = self._stamp_content()
        if stamp is not None and reused:
            if self._read_stamp() == stamp:
                logger.debug(f"Environment {self.name} is already up to date.")
                return
            if not environment.sync_is_exact(session):
                # An additive sync would leave removed dependencies behind;
                # start over so the environment matches its declaration.
                logger.info(
                    f"Recreating environment {self.name}: its "
                    "provisioning inputs changed."
                )
                self._create_venv(reuse_existing=False)

        # Remove the stamp first so an interrupted sync reads as stale.
        with contextlib.suppress(OSError):
            os.remove(self._stamp_path)

        self._syncing = True
        try:
            environment.sync(session)
            if environment.setup_func is not None:
                environment.setup_func(session)
        finally:
            self._syncing = False

        # Under --install-only a setup hook's session.run() calls are
        # skipped, so only then could the sync be incomplete.
        if stamp is not None and not (
            self.global_config.install_only and environment.setup_func is not None
        ):
            self._write_stamp(stamp)

    def _stamp_content(self) -> dict[str, Any] | None:
        assert self.environment is not None
        data = self.environment.stamp_data()
        if data is None:
            return None
        return {
            "version": 1,
            "backend": self.venv.venv_backend if self.venv is not None else None,
            "python": self.func.python,
            "venv_params": list(self.func.venv_params),
            "env": data,
        }

    def _read_stamp(self) -> dict[str, Any] | None:
        try:
            with open(self._stamp_path, encoding="utf-8") as stamp_file:
                content = json.load(stamp_file)
        except (OSError, ValueError):
            return None
        return content if isinstance(content, dict) else None

    def _write_stamp(self, stamp: dict[str, Any]) -> None:
        temp_path = self._stamp_path + ".tmp"
        try:
            with open(temp_path, "w", encoding="utf-8") as stamp_file:
                json.dump(stamp, stamp_file)
            os.replace(temp_path, self._stamp_path)
        except OSError:  # pragma: no cover
            logger.debug(f"Failed to write {self._stamp_path}")

    def reuse_existing_venv(self) -> bool:
        """
        Determines whether to reuse an existing virtual environment.

        See :func:`resolve_reuse_existing_venv` for the decision matrix.

        Returns:
            bool: True if the existing virtual environment should be reused, False otherwise.
        """
        return resolve_reuse_existing_venv(self.global_config, self.func)


class SessionRunner:
    """Runs one session: a classic session or a task of an environment.

    Args:
        env_runner: The virtualenv to run in; a classic session has its own.
        task_name: The task name, for a task of an environment.
        hidden: Leave the session out of ``--list`` unless it is selected.
    """

    def __init__(
        self,
        name: str,
        signatures: Sequence[str],
        func: Func,
        global_config: NoxConfig,
        manifest: Manifest,
        *,
        multi: bool = False,
        env_runner: EnvRunner | None = None,
        task_name: str | None = None,
        hidden: bool = False,
    ) -> None:
        self.name = name
        self.signatures = signatures
        self.func = func
        self.global_config = global_config
        self.manifest = manifest
        self.env_runner = env_runner or EnvRunner(
            self.friendly_name, func, global_config
        )
        self.task_name = task_name
        self.hidden = hidden
        self.posargs: list[str] = list(global_config.posargs)
        self.result: Result | None = None
        self.multi = multi

        if getattr(func, "parametrize", None):
            self.multi = True

    def __repr__(self) -> str:
        return (
            f"<{self.__class__.__name__} {self.name}: {self.signatures!r} {self.multi}>"
        )

    @functools.cached_property
    def start_dir(self) -> str:
        """The directory the session runs in, the Noxfile's directory.

        Cached so a relative Noxfile path keeps its meaning after a chdir.
        """
        return os.path.realpath(os.path.dirname(self.global_config.noxfile))

    @property
    def description(self) -> str | None:
        doc = self.func.__doc__
        if doc:
            return doc.strip().split("\n")[0]
        return None

    @property
    def full_description(self) -> str | None:
        doc = self.func.__doc__
        if doc:
            return inspect.cleandoc(doc)
        return None

    def __str__(self) -> str:
        sigs = ", ".join(self.signatures)
        return f"Session(name={self.name}, signatures={sigs})"

    @property
    def friendly_name(self) -> str:
        return self.signatures[0] if self.signatures else self.name

    @property
    def tags(self) -> list[str]:
        return self.func.tags

    @property
    def env_base_name(self) -> str | None:
        """The name of the environment; None for a classic session."""
        environment = self.env_runner.environment
        return None if environment is None else environment.name

    @property
    def env_instance_name(self) -> str | None:
        """The selector of the environment instance (``env`` or ``env-python``)."""
        return self.env_runner.instance_name

    @property
    def venv(self) -> ProcessEnv | None:
        return self.env_runner.venv

    @venv.setter
    def venv(self, value: ProcessEnv | None) -> None:
        self.env_runner.venv = value

    @property
    def envdir(self) -> str:
        return self.env_runner.envdir

    def get_direct_dependencies(
        self, sessions_by_id: Mapping[str, Sequence[SessionRunner]] | None = None
    ) -> Iterator[SessionRunner]:
        """Yields the sessions of the session's direct dependencies.

        Args:
            sessions_by_id: Optional mapping from each normalized dependency name
                or signature to the matching runners. Defaults to the manifest's
                mapping.

        Returns:
            Iterator[~nox.session.SessionRunner]

        Raises:
            KeyError: If a dependency's session could not be found.
        """
        if sessions_by_id is None:
            sessions_by_id = self.manifest.sessions_by_dependency()
        try:
            for requirement in self.func.requires:
                sessions = self.manifest.resolve_requirement(
                    requirement, sessions_by_id
                )
                # A standalone session can share this session's Python alias. If
                # only this session matches, keep it so the cycle is reported.
                if self in sessions:
                    others = [s for s in sessions if s.name != self.name]
                    sessions = others or sessions
                yield from sessions
        except KeyError as exc:
            msg = f"Session not found: {exc.args[0]}"
            raise KeyError(msg) from exc

    def _create_venv(self) -> None:
        self.env_runner.ensure()

    def reuse_existing_venv(self) -> bool:
        """See :meth:`EnvRunner.reuse_existing_venv`."""
        return self.env_runner.reuse_existing_venv()

    def execute(self) -> Result:
        logger.session_info(f"Running session {self.friendly_name}")

        # With --no-dependencies, prerequisites aren't queued (and may not have
        # run in this process), so skip the dependency-result check entirely.
        if not self.global_config.no_dependencies:
            for dependency in self.get_direct_dependencies():
                if not dependency.result:
                    self.result = Result.aborted_prerequisite(self, dependency)
                    return self.result

        start = time.perf_counter()
        try:
            with _chdir(self.start_dir):
                if self.env_runner.environment is None and self.env_runner.ensured:
                    self.env_runner = EnvRunner(
                        self.friendly_name, self.func, self.global_config
                    )
                self._create_venv()
                session = Session(self)
                session.env["NOX_CURRENT_SESSION"] = session.name
                self.env_runner.provision(session)
                # Provisioning can replace the virtualenv and its variables.
                session.env["NOX_CURRENT_SESSION"] = session.name
                self.func(session)

            # Nothing went wrong; return a success.
            self.result = Result(
                self, Status.SUCCESS, duration=time.perf_counter() - start
            )

        except nox.virtualenv.InterpreterNotFound as exc:
            if self.global_config.error_on_missing_interpreters:
                self.result = Result(
                    self,
                    Status.FAILED,
                    reason=str(exc),
                    duration=time.perf_counter() - start,
                )
            else:
                logger.warning(
                    "Missing interpreters will error by default on CI systems."
                )
                self.result = Result(
                    self,
                    Status.SKIPPED,
                    reason=str(exc),
                    duration=time.perf_counter() - start,
                )

        except _SessionQuit as exc:
            self.result = Result(
                self,
                Status.ABORTED,
                reason=str(exc),
                duration=time.perf_counter() - start,
            )

        except _SessionSkip as exc:
            self.result = Result(
                self,
                Status.SKIPPED,
                reason=str(exc),
                duration=time.perf_counter() - start,
            )

        except nox.command.CommandFailed:
            self.result = Result(
                self, Status.FAILED, duration=time.perf_counter() - start
            )

        except KeyboardInterrupt:
            logger.error(f"Session {self.friendly_name} interrupted.")
            raise

        except Exception as exc:  # noqa: BLE001
            logger.exception(f"Session {self.friendly_name} raised exception {exc!r}")
            self.result = Result(
                self, Status.FAILED, duration=time.perf_counter() - start
            )

        return self.result


def _duration_str(seconds: float, text: str) -> str:
    time_str = humanize.naturaldelta(dt.timedelta(seconds=seconds))

    # Might be "a moment" if short, return empty string in that case
    if time_str == "a moment":
        return ""

    return text.format(time=time_str)


class Result:
    """An object representing the result of a session."""

    def __init__(
        self,
        session: SessionRunner,
        status: Status,
        reason: str | None = None,
        *,
        duration: float = 0.0,
    ) -> None:
        """Initialize the Result object.

        Args:
            session (~nox.sessions.SessionRunner):
                The session runner which ran.
            status (~nox.sessions.Status): The final result status.
            reason (str): Additional info.
            duration (float): Time taken in seconds.
        """
        self.session = session
        self.status = status
        self.reason = reason
        self.duration = duration

    def __bool__(self) -> bool:
        return self.status.value > 0

    @classmethod
    def aborted_prerequisite(
        cls, session: SessionRunner, dependency: SessionRunner
    ) -> Result:
        """Return the result for a session whose prerequisite did not succeed."""
        return cls(
            session,
            Status.ABORTED,
            reason=(
                f"Prerequisite session {dependency.friendly_name} was not successful"
            ),
            duration=0,
        )

    @property
    def imperfect(self) -> str:
        """Return the English imperfect tense for the status.

        Returns:
            str: A word or phrase representing the status.
        """
        match self.status:
            case Status.SUCCESS:
                return "was successful" + _duration_str(self.duration, " in {time}")
            case _:
                status = self.status.name.lower()
                if self.reason:
                    duration_err = _duration_str(self.duration, " (took {time})")
                    return f"{status}: {self.reason}{duration_err}"
                return status

    def log(self, message: str) -> None:
        """Log a message using the appropriate log function.

        Args:
            message (str): The message to be logged.
        """
        match self.status:
            case Status.SUCCESS:
                log_function = logger.success
            case Status.SKIPPED:
                log_function = logger.warning
            case status:
                log_function = logger.error if status.value <= 0 else logger.info
        log_function(message)

    def serialize(self) -> dict[str, Any]:
        """Return a serialized representation of this result.

        Returns:
            dict: The serialized result.
        """
        return {
            "args": getattr(self.session.func, "call_spec", {}),
            "name": self.session.name,
            "result": self.status.name.lower(),
            "result_code": self.status.value,
            "reason": self.reason,
            "signatures": self.session.signatures,
            "duration": self.duration,
        }

    @classmethod
    def from_dict(cls, session: SessionRunner, entry: dict[str, Any]) -> Result:
        """Rebuild a result from a :meth:`serialize` entry."""
        return cls(
            session,
            Status[entry["result"].upper()],
            entry.get("reason"),
            duration=entry.get("duration", 0.0),
        )
