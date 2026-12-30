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

__lazy_modules__ = {"nox.logger", "pathlib", "shlex", "shutil"}

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Literal, overload

from nox.logger import logger
from nox.popen import (
    DEFAULT_INTERRUPT_TIMEOUT,
    DEFAULT_TERMINATE_TIMEOUT,
    popen,
    tee_popen,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from typing import IO

__all__ = ["CommandFailed", "ExternalType", "run", "run_capture", "which"]

_PLATFORM = sys.platform


def __dir__() -> list[str]:
    return __all__


ExternalType = Literal["error", True, False]


class CommandFailed(Exception):
    """Raised when an executed command returns a non-success status code."""

    def __init__(
        self, reason: str | None = None, *, return_code: int | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.return_code = return_code


def which(
    program: str | os.PathLike[str],
    paths: Sequence[str | os.PathLike[str]] | None,
    *,
    env_path: str | None = None,
) -> str:
    """Finds the full path to an executable.

    Looks in ``paths`` first, then in ``env_path`` (the ``PATH`` the program
    will run with, if it sets one), then in Nox's own ``PATH``.
    """
    if paths is not None:
        full_path = shutil.which(program, path=os.pathsep.join(str(p) for p in paths))
        if full_path:
            return os.fspath(full_path)

    if env_path:
        full_path = shutil.which(program, path=env_path)
        if full_path:
            return os.fspath(full_path)

    full_path = shutil.which(program)
    if full_path:
        return os.fspath(full_path)

    logger.error(f"Program {program} not found.")
    msg = f"Program {program} not found"
    raise CommandFailed(msg)


def _clean_env(env: Mapping[str, str | None] | None = None) -> dict[str, str] | None:
    if env is None:
        return None

    clean_env = {k: v for k, v in env.items() if v is not None}

    # Ensure systemroot is passed down, otherwise Windows will explode.
    if _PLATFORM.startswith("win"):
        clean_env.setdefault("SYSTEMROOT", os.environ.get("SYSTEMROOT", ""))

    return clean_env


def _shlex_join(args: Sequence[str | os.PathLike[str]]) -> str:
    return " ".join(shlex.quote(os.fspath(arg)) for arg in args)


@overload
def run(
    args: Sequence[str | os.PathLike[str]],
    *,
    env: Mapping[str, str | None] | None = ...,
    silent: Literal[True],
    paths: Sequence[str | os.PathLike[str]] | None = ...,
    success_codes: Iterable[int] | None = ...,
    log: bool = ...,
    external: ExternalType = ...,
    stdout: int | IO[str] | None = ...,
    stderr: int | IO[str] | None = ...,
    interrupt_timeout: float | None = ...,
    terminate_timeout: float | None = ...,
) -> str: ...


@overload
def run(
    args: Sequence[str | os.PathLike[str]],
    *,
    env: Mapping[str, str | None] | None = ...,
    silent: Literal[False] = ...,
    paths: Sequence[str | os.PathLike[str]] | None = ...,
    success_codes: Iterable[int] | None = ...,
    log: bool = ...,
    external: ExternalType = ...,
    stdout: int | IO[str] | None = ...,
    stderr: int | IO[str] | None = ...,
    interrupt_timeout: float | None = ...,
    terminate_timeout: float | None = ...,
) -> bool: ...


@overload
def run(
    args: Sequence[str | os.PathLike[str]],
    *,
    env: Mapping[str, str | None] | None = ...,
    silent: bool,
    paths: Sequence[str | os.PathLike[str]] | None = ...,
    success_codes: Iterable[int] | None = ...,
    log: bool = ...,
    external: ExternalType = ...,
    stdout: int | IO[str] | None = ...,
    stderr: int | IO[str] | None = ...,
    interrupt_timeout: float | None = ...,
    terminate_timeout: float | None = ...,
) -> str | bool: ...


def run(
    args: Sequence[str | os.PathLike[str]],
    *,
    env: Mapping[str, str | None] | None = None,
    silent: bool = False,
    paths: Sequence[str | os.PathLike[str]] | None = None,
    success_codes: Iterable[int] | None = None,
    log: bool = True,
    external: ExternalType = False,
    stdout: int | IO[str] | None = None,
    stderr: int | IO[str] | None = subprocess.STDOUT,
    interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
    terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
) -> str | bool:
    """Run a command-line program."""

    if success_codes is None:
        success_codes = [0]

    cmd, args = args[0], args[1:]
    full_cmd = f"{cmd} {_shlex_join(args)}"

    env_path = None
    if env is not None:
        if _PLATFORM.startswith("win"):
            env_path = next(
                (value for key, value in env.items() if key.upper() == "PATH"), None
            )
        else:
            env_path = env.get("PATH")

    cmd_path = which(os.fspath(cmd), paths, env_path=env_path)
    str_args = [os.fspath(arg) for arg in args]

    if log:
        logger.info(full_cmd)

    abs_cmd_path = Path(os.path.abspath(cmd_path))
    is_external_tool = paths is not None and not any(
        abs_cmd_path.is_relative_to(os.path.abspath(path)) for path in paths
    )
    if is_external_tool:
        if external == "error":
            logger.error(
                f"Error: {cmd} is not installed into the virtualenv, it is located"
                f" at {cmd_path}. Pass external=True into run() to explicitly allow"
                " this."
            )
            msg = "External program disallowed."
            raise CommandFailed(msg)
        if external is False and log:
            logger.warning(
                f"Warning: {cmd} is not installed into the virtualenv, it is"
                f" located at {cmd_path}. This might cause issues! Pass"
                " external=True into run() to silence this message."
            )

    env = _clean_env(env)

    try:
        return_code, output = popen(
            [cmd_path, *str_args],
            silent=silent,
            env=env,
            stdout=stdout,
            stderr=stderr,
            interrupt_timeout=interrupt_timeout,
            terminate_timeout=terminate_timeout,
        )

        if return_code not in success_codes:
            suffix = ":" if (silent and output) else ""
            logger.error(
                f"Command {full_cmd} failed with exit code {return_code}{suffix}"
            )

            if silent and output:
                logger.error(output)

            msg = f"Returned code {return_code}"
            raise CommandFailed(msg, return_code=return_code)

        if output:
            logger.output(output)

    except KeyboardInterrupt:
        logger.error("Interrupted...")
        raise

    return output if silent else True


def run_capture(
    args: Sequence[str | os.PathLike[str]],
    *,
    env: Mapping[str, str | None] | None = None,
    silent: bool = False,
    paths: Sequence[str | os.PathLike[str]] | None = None,
    success_codes: Iterable[int] | None = None,
    success_all: bool = False,
    log: bool = True,
    external: ExternalType = False,
    interrupt_timeout: float | None = DEFAULT_INTERRUPT_TIMEOUT,
    terminate_timeout: float | None = DEFAULT_TERMINATE_TIMEOUT,
) -> tuple[str, str, int]:
    """Run a command-line program."""

    if success_all:
        if success_codes is not None:
            msg = "Cannot use success_all=True with success_codes."
            raise ValueError(msg)
        success_codes = None
    elif success_codes is None:
        success_codes = [0]

    cmd, args = args[0], args[1:]
    full_cmd = f"{cmd} {_shlex_join(args)}"

    cmd_path = which(os.fspath(cmd), paths)
    str_args = [os.fspath(arg) for arg in args]

    if log:
        logger.info(full_cmd)

    is_external_tool = paths is not None and not any(
        cmd_path.startswith(str(path)) for path in paths
    )
    if is_external_tool:
        if external == "error":
            logger.error(
                f"Error: {cmd} is not installed into the virtualenv, it is located"
                f" at {cmd_path}. Pass external=True into run() to explicitly allow"
                " this."
            )
            msg = "External program disallowed."
            raise CommandFailed(msg)
        if external is False and log:
            logger.warning(
                f"Warning: {cmd} is not installed into the virtualenv, it is"
                f" located at {cmd_path}. This might cause issues! Pass"
                " external=True into run() to silence this message."
            )

    env = _clean_env(env)

    try:
        if silent:
            return_code, stdout_res, stderr_res = popen(
                [cmd_path, *str_args],
                silent=False,
                return_stderr=True,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                interrupt_timeout=interrupt_timeout,
                terminate_timeout=terminate_timeout,
            )
        else:
            return_code, stdout_res, stderr_res = tee_popen(
                [cmd_path, *str_args],
                env=env,
                interrupt_timeout=interrupt_timeout,
                terminate_timeout=terminate_timeout,
            )

        if success_codes is not None and return_code not in success_codes:
            suffix = ":" if (silent and stderr_res) else ""
            logger.error(
                f"Command {full_cmd} failed with exit code {return_code}{suffix}"
            )

            if silent and stderr_res:
                logger.error(stderr_res)

            msg = f"Returned code {return_code}"
            raise CommandFailed(msg)

        if joined_out := "\n".join([out for out in (stderr_res, stdout_res) if out]):
            logger.output(joined_out)

    except KeyboardInterrupt:
        logger.error("Interrupted...")
        raise

    return stdout_res, stderr_res, return_code
