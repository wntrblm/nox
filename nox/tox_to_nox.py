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

"""Naively converts tox.ini files into noxfile.py files."""

from __future__ import annotations

__lazy_modules__ = {
    "argparse",
    "configparser",
    "functools",
    "keyword",
    "pathlib",
    "re",
    "shlex",
    "subprocess",
    "unicodedata",
}

import argparse
import functools
import keyword
import os
import re
import shlex
import sys
import unicodedata
from configparser import ConfigParser
from pathlib import Path
from subprocess import check_output
from typing import TYPE_CHECKING, Any

import jinja2

if TYPE_CHECKING:
    from collections.abc import Iterable

from importlib.resources import files

__all__ = ["main"]


def __dir__() -> list[str]:
    return __all__


DATA = files("nox")

_ENV = jinja2.Environment(extensions=["jinja2.ext.do"])  # noqa: S701 (output is Python, not HTML)
# Writes values as Python literals, so quotes and backslashes survive.
_ENV.filters["repr"] = repr
_TEMPLATE = _ENV.from_string(
    DATA.joinpath("tox4_to_nox.jinja2").read_text(encoding="utf-8")
)


def wrapjoin(seq: Iterable[Any]) -> str:
    """Quote each item as a Python string literal and join them with a comma."""
    return ", ".join(repr(str(item)) for item in seq)


def _split_windows_command(command: str) -> list[str]:
    """
    Split a command line quoted by ``subprocess.list2cmdline``, which is what
    tox uses on Windows. ``shlex`` only understands POSIX quoting.
    """
    args: list[str] = []
    current: list[str] = []
    backslashes = 0
    in_quotes = False
    started = False

    for char in command:
        if char == "\\":
            backslashes += 1
            continue
        if char == '"':
            # Only backslashes before a quote are special, and they pair up.
            current.append("\\" * (backslashes // 2))
            if backslashes % 2:
                current.append('"')
            else:
                in_quotes = not in_quotes
            backslashes = 0
            started = True
            continue
        if backslashes:
            current.append("\\" * backslashes)
            backslashes = 0
            started = True
        if char in " \t" and not in_quotes:
            if started:
                args.append("".join(current))
                current = []
                started = False
        else:
            current.append(char)
            started = True

    if backslashes:
        current.append("\\" * backslashes)
        started = True
    if started:
        args.append("".join(current))

    return args


def _split_command(command: str) -> list[str]:
    """Split a command the same way tox quoted it for the current platform."""
    if sys.platform == "win32":  # pragma: no cover
        return _split_windows_command(command)
    return shlex.split(command)


def _dependency_args(lines: Iterable[str]) -> Iterable[str]:
    for line in lines:
        if re.match(r"^(?:-r|-c|--requirement|--constraint)(?:\s|=|$)", line):
            # Protect Windows path separators without consuming tox's escaped spaces.
            option_line = (
                re.sub(r"\\(?! )", lambda match: match[0] * 2, line)
                if sys.platform == "win32"
                else line
            )
            # Older tox escapes spaces even inside a quoted file name. shlex
            # leaves those backslashes in the resulting argument.
            yield from (arg.replace(r"\ ", " ") for arg in shlex.split(option_line))
        else:
            # A PEP 508 requirement can contain spaces and quoted marker values.
            yield line


def fixname(envname: str) -> str:
    """
    Turn a tox environment name, like ``py3.12-lint`` or ``3.12``, into a
    valid Python identifier.
    """
    normalized = unicodedata.normalize("NFKC", envname.removeprefix("testenv:"))
    name = "".join(char if f"_{char}".isidentifier() else "_" for char in normalized)
    return f"_{name}" if not name.isidentifier() or keyword.iskeyword(name) else name


def session_names(envnames: Iterable[str]) -> dict[str, str]:
    """Assign unique function names without taking another environment's name."""
    names = {envname: fixname(envname) for envname in envnames}
    preferred_names = set(names.values())
    used_names = {"nox"}
    # Keep an environment's name when it is already a usable identifier.
    ordered_envnames = sorted(
        names,
        key=lambda envname: (
            envname.removeprefix("testenv:") != names[envname],
            envname,
        ),
    )
    for envname in ordered_envnames:
        name = names[envname]
        # Dunder names would replace module globals like ``__name__``.
        if name in used_names or (name.startswith("__") and name.endswith("__")):
            suffix = 2
            while (candidate := f"{name}_{suffix}") in preferred_names or (
                candidate in used_names
            ):
                suffix += 1
            names[envname] = candidate
        used_names.add(names[envname])
    return names


def write_output_to_file(output: str, filename: str) -> None:
    """Write output to a file."""
    with open(filename, "w", encoding="utf-8") as outfile:
        outfile.write(output)


def main() -> None:
    make_parser = functools.partial(argparse.ArgumentParser, allow_abbrev=False)
    if sys.version_info >= (3, 14):
        make_parser = functools.partial(make_parser, color=True, suggest_on_error=True)
    parser = make_parser(description="Converts toxfiles to noxfiles.")
    parser.add_argument("--output", default="noxfile.py")

    args = parser.parse_args()

    output = check_output(
        ["tox", "config"],  # noqa: S607
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    # tox config already resolved its values; percent signs are literal here.
    original_config = ConfigParser(interpolation=None)
    original_config.read_string(output)
    config: dict[str, dict[str, Any]] = {}

    for name, section in original_config.items():
        if name == "DEFAULT":
            continue

        config[name] = dict(section)
        # Convert set_env from string to dict
        set_env = {}
        for var in section.get("set_env", "").strip().splitlines():
            k, v = var.split("=", 1)
            if k not in {
                "PYTHONHASHSEED",
                "PIP_DISABLE_PIP_VERSION_CHECK",
                "PYTHONIOENCODING",
                # Listed by tox 4.64.8+
                "PIP_USER",
                "TOX_ENV_DIR",
                "TOX_ENV_NAME",
                "TOX_WORK_DIR",
                "VIRTUAL_ENV",
            }:
                set_env[k] = v

        config[name]["set_env"] = set_env

        for phase in ("commands_pre", "commands", "commands_post"):
            config[name][phase] = [
                wrapjoin(_split_command(command))
                for command in section.get(phase, "").strip().splitlines()
            ]

        config[name]["deps"] = ", ".join(
            repr(arg) for arg in _dependency_args(section["deps"].strip().splitlines())
        )

        for option in "skip_install", "use_develop":
            if section.get(option):
                config[name][option] = section[option] != "False"

        # tox 4 resolves skipsdist, no_package, "package =" and a project
        # without pyproject.toml, setup.py or setup.cfg into "package".
        match section:
            case {"package": "skip"}:
                config[name]["skip_install"] = True
            case {"package": "editable" | "editable-legacy"}:
                config[name]["use_develop"] = True

        if os.path.isabs(section["base_python"]) or re.match(
            r"py\d+", section["base_python"]
        ):
            impl = "python" if section["py_impl"] == "cpython" else section["py_impl"]
            config[name]["base_python"] = impl + section["py_dot_ver"]

        change_dir = Path(section.get("change_dir", ""))
        try:
            rel_to_cwd = change_dir.relative_to(Path.cwd())
        except ValueError:
            # change_dir is outside the project root, keep the absolute path
            config[name]["change_dir"] = change_dir
        else:
            if str(rel_to_cwd) == ".":
                config[name]["change_dir"] = None
            else:
                config[name]["change_dir"] = rel_to_cwd

    output = _TEMPLATE.render(config=config, session_names=session_names(config))

    write_output_to_file(output, args.output)
