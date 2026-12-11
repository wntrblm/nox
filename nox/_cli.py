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

"""The Nox `main` function and helpers."""

from __future__ import annotations

__lazy_modules__ = {
    "importlib.metadata",
    "nox",
    "nox._option_set",
    "nox._version",
    "nox.command",
    "nox.logger",
    "nox.project",
    "nox.registry",
    "nox.virtualenv",
    "packaging.requirements",
    "packaging.specifiers",
    "packaging.utils",
    "packaging.version",
    "pathlib",
    "shutil",
    "subprocess",
    "urllib.parse",
}

import importlib.metadata
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NoReturn, cast

import packaging.requirements
import packaging.specifiers
import packaging.utils
import packaging.version

import nox.command
import nox.registry
import nox.virtualenv
from nox import _options, tasks, workflow
from nox._option_set import Source
from nox._version import get_nox_version
from nox.logger import logger, setup_logging
from nox.project import load_toml

if TYPE_CHECKING:
    from collections.abc import Iterator

    from nox._options import NoxConfig

__all__ = ["execute_workflow", "main", "nox_main"]


def __dir__() -> list[str]:
    return __all__


def execute_workflow(args: NoxConfig) -> int:
    """
    Execute the appropriate tasks.
    """

    return workflow.execute(
        global_config=args,
        workflow=(
            tasks.load_nox_module,
            tasks.merge_noxfile_options,
            tasks.discover_manifest,
            tasks.honor_usage_request,
            tasks.filter_manifest,
            tasks.honor_list_request,
            tasks.run_manifest,
            tasks.print_summary,
            tasks.create_report,
            tasks.final_reduce,
        ),
    )


def get_dependencies(
    req: packaging.requirements.Requirement,
) -> Iterator[packaging.requirements.Requirement]:
    """
    Gets all dependencies. Raises ModuleNotFoundError if a package is not installed.
    """
    seen: set[tuple[packaging.utils.NormalizedName, frozenset[str]]] = set()

    def expand(
        req: packaging.requirements.Requirement,
    ) -> Iterator[packaging.requirements.Requirement]:
        # Skip the metadata read and re-expansion for requirements already
        # visited with the same extras; this avoids rescanning shared
        # dependencies reachable through multiple extras and guards against
        # dependency cycles. The requirement itself is still yielded so that
        # every specifier is checked downstream.
        key = (packaging.utils.canonicalize_name(req.name), frozenset(req.extras))
        if key in seen:
            yield req
            return
        seen.add(key)

        info = importlib.metadata.metadata(req.name)
        yield req

        dist_list = info.get_all("requires-dist") or []
        extra_list = [packaging.requirements.Requirement(mk) for mk in dist_list]
        # "" is the base install (no extra)
        wanted_extras = {"", *req.extras}
        for ireq in extra_list:
            if ireq.marker and not any(
                ireq.marker.evaluate({"extra": extra}) for extra in wanted_extras
            ):
                continue
            yield from expand(ireq)

    yield from expand(req)


def check_dependencies(dependencies: list[str]) -> bool:
    """
    Checks to see if a list of dependencies is currently installed.
    """
    itr_deps = (packaging.requirements.Requirement(d) for d in dependencies)
    deps = [d for d in itr_deps if not d.marker or d.marker.evaluate()]

    # Select the one nox dependency (required)
    nox_dep = [d for d in deps if packaging.utils.canonicalize_name(d.name) == "nox"]
    if not nox_dep:
        msg = "Must have a nox dependency in TOML script dependencies"
        raise ValueError(msg)

    try:
        expanded_deps = {d for req in deps for d in get_dependencies(req)}
    except ModuleNotFoundError:
        return False

    for dep in expanded_deps:
        if dep.specifier:
            version = importlib.metadata.version(dep.name)
            # prereleases=True so an installed prerelease still matches plain
            # specs like ">=1" (packaging<26 rejects it by default); PEP 440
            # ordering (beta < final) still applies.
            try:
                if not dep.specifier.contains(version, prereleases=True):
                    return False
            # packaging<26 raises on non-PEP 440 versions instead of returning False
            except packaging.version.InvalidVersion:
                return False
        if dep.url:
            dist = importlib.metadata.distribution(dep.name)
            if not check_url_dependency(dep.url, dist):
                return False

    return True


def check_requires_python(requires_python: str | None, version: str) -> bool:
    """
    Checks a Python version like ``"3.12.1"`` against a ``requires-python``
    specifier set. True if no specifier is given.
    """
    if not requires_python:
        return True
    try:
        specifiers = packaging.specifiers.SpecifierSet(requires_python)
    except packaging.specifiers.InvalidSpecifier as err:
        msg = f'Invalid "requires-python": {requires_python!r} ({err})'
        raise SystemExit(msg) from err
    # prereleases=True so a prerelease interpreter still matches plain specs
    # like ">=3.9"; PEP 440 ordering (beta < final) still applies.
    return specifiers.contains(version, prereleases=True)


def _format_python_version(version_info: tuple[int, int, int, str, int]) -> str:
    # For the running interpreter, pass sys.version_info[:5] rather than
    # platform.python_version(), which can produce unparsable values like
    # "3.13.0+" on dev builds.
    major, minor, micro, releaselevel, serial = version_info
    pre = {"alpha": "a", "beta": "b", "candidate": "rc"}.get(releaselevel, "")
    suffix = f"{pre}{serial}" if pre else ""
    return f"{major}.{minor}.{micro}{suffix}"


def _venv_python_version(venv: nox.virtualenv.ProcessEnv) -> str | None:
    """The environment's Python version as PEP 440, or None if it can't run."""
    python_cmd = shutil.which("python", path=venv._get_env({}).get("PATH"))
    if python_cmd is None:
        return None
    from python_discovery import PythonInfo  # noqa: PLC0415

    cache = nox.virtualenv._get_python_discovery_cache()
    try:
        info = PythonInfo.from_exe(python_cmd, cache=cache, raise_on_error=False)
    except OSError:
        # The cache dir exists but isn't writable; probe without it.
        info = PythonInfo.from_exe(python_cmd, raise_on_error=False)
    if info is not None:
        return _format_python_version(info.version_info)
    # Discovery can fail to introspect an interpreter that still runs fine
    # (e.g. restricted filesystem permissions); ask the interpreter directly.
    cmd = [python_cmd, "-c", "import sys; print(*sys.version_info[:5])"]
    try:
        out = subprocess.run(
            cmd, check=True, capture_output=True, encoding="utf-8"
        ).stdout
        major, minor, micro, releaselevel, serial = out.split()
        version_info = (int(major), int(minor), int(micro), releaselevel, int(serial))
    except (OSError, subprocess.CalledProcessError, ValueError):
        return None
    return _format_python_version(version_info)


def check_url_dependency(dep_url: str, dist: importlib.metadata.Distribution) -> bool:
    """
    Check to see if a url matches an installed distribution object. Returns false if
    this is not a clear match.
    """

    # The .origin property added in Python 3.13
    origin = getattr(dist, "origin", None)
    if origin is None:
        return False

    dep_purl = urllib.parse.urlparse(dep_url)
    origin_purl = urllib.parse.urlparse(origin.url)

    # pip drops credentials, but can keep a user name such as "git" for SSH.
    if origin_purl.username is not None and dep_purl.username != origin_purl.username:
        return False
    if (dep_purl.hostname, dep_purl.port) != (origin_purl.hostname, origin_purl.port):
        return False

    # Only VCS URLs carry an @revision; an archive path can contain "@".
    vcs_info = getattr(origin, "vcs_info", None)
    dep_path, has_revision, dep_revision = dep_purl.path.rpartition("@")
    if vcs_info is None or not has_revision:
        dep_path, has_revision = dep_purl.path, ""
    host = origin_purl.hostname
    if _normalize_url_path(dep_path, host) != _normalize_url_path(
        origin_purl.path, host
    ):
        return False

    # A dependency without a revision accepts any installed revision.
    if not has_revision:
        return True
    return dep_revision in {
        getattr(vcs_info, "requested_revision", None),
        getattr(vcs_info, "commit_id", None),
    }


# Hosts that serve a repository at both <path> and <path>.git.
_GIT_SUFFIX_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})


def _normalize_url_path(path: str, host: str | None) -> str:
    path = path.rstrip("/")
    if host in _GIT_SUFFIX_HOSTS:
        path = path.removesuffix(".git")
    return path


def get_main_filename() -> str | None:
    main_module = sys.modules.get("__main__")
    if (
        main_module
        and (fname := getattr(main_module, "__file__", ""))
        and os.path.exists(main_filename := os.path.abspath(fname))
    ):
        return main_filename
    return None


def _make_env(
    noxenv: Path,
    *,
    reuse_existing: bool,
    venv_backend: str,
    download_python: Literal["auto", "never", "always"],
    requires_python: str | None,
    verbose: bool,
) -> nox.virtualenv.ProcessEnv:
    # python-discovery takes specifier sets like ">=3.10" directly, and
    # prefers the running interpreter when it qualifies.
    venv = nox.virtualenv.get_virtualenv(
        *venv_backend.split("|"),
        download_python=download_python,
        reuse_existing=reuse_existing,
        envdir=str(noxenv),
        interpreter=requires_python,
        verbose=verbose,
    )
    try:
        venv.create()
    except nox.virtualenv.InterpreterNotFound as err:
        msg = f'No Python satisfies "requires-python": {requires_python!r}'
        raise SystemExit(msg) from err
    return venv


def run_script_mode(
    noxfile: str,
    envdir: Path,
    *,
    reuse: bool,
    dependencies: list[str],
    venv_backend: str,
    download_python: Literal["auto", "never", "always"],
    requires_python: str | None,
    verbose: bool = False,
) -> NoReturn:
    envdir.mkdir(parents=True, exist_ok=True)
    noxenv = envdir.joinpath("_nox_script_mode")

    venv = _make_env(
        noxenv,
        reuse_existing=reuse,
        venv_backend=venv_backend,
        download_python=download_python,
        requires_python=requires_python,
        verbose=verbose,
    )
    if requires_python:
        if not venv.is_sandboxed:
            version = _format_python_version(sys.version_info[:5])
            if not check_requires_python(requires_python, version):
                msg = (
                    f'Python {version} does not satisfy "requires-python":'
                    f' {requires_python!r}, and the "none" script backend cannot'
                    " switch interpreters"
                )
                raise SystemExit(msg)
        else:
            env_version = _venv_python_version(venv)
            satisfied = env_version is not None and check_requires_python(
                requires_python, env_version
            )
            if not satisfied and venv._reused:
                # A reused environment may predate a requires-python change;
                # its interpreter spec is not resolved on the reuse path.
                logger.info(
                    "Recreating script environment: its Python"
                    f" ({env_version or 'unknown'}) does not satisfy"
                    f' "requires-python": {requires_python!r}'
                )
                venv = _make_env(
                    noxenv,
                    reuse_existing=False,
                    venv_backend=venv_backend,
                    download_python=download_python,
                    requires_python=requires_python,
                    verbose=verbose,
                )
                env_version = _venv_python_version(venv)
                satisfied = env_version is not None and check_requires_python(
                    requires_python, env_version
                )
            if not satisfied:
                # E.g. a downloaded fallback interpreter can miss the range.
                msg = (
                    f"Script environment Python ({env_version or 'unknown'})"
                    f' does not satisfy "requires-python": {requires_python!r}'
                )
                raise SystemExit(msg)
    # An outer PYTHONPATH can make the installer and the child Nox process load
    # packages from outside the script environment instead of its dependencies.
    # Stash it so the child can restore it for sessions, which must see the
    # same environment as a NOX_SCRIPT_MODE=none run.
    env_overrides: dict[str, str | None] = {}
    if venv.is_sandboxed:
        env_overrides["PYTHONPATH"] = None
        outer_pythonpath = os.environ.get("PYTHONPATH")
        if outer_pythonpath is not None:
            env_overrides["NOX_OUTER_PYTHONPATH"] = outer_pythonpath
    env = {k: v for k, v in venv._get_env(env_overrides).items() if v is not None}
    env["NOX_SCRIPT_MODE"] = "none"
    if venv.venv_backend == "uv":
        cmd = [nox.virtualenv.UV, "pip", "install"]
    else:
        # On Windows, subprocess resolves the executable against the parent
        # process's PATH, not the child env's, so resolve pip explicitly.
        pip_cmd = shutil.which("pip", path=env["PATH"])
        assert pip_cmd is not None, "pip must be discoverable in the environment"
        cmd = [pip_cmd, "install"]
    subprocess.run([*cmd, *dependencies], env=env, check=True)
    nox_cmd = shutil.which("nox", path=env["PATH"])
    assert nox_cmd is not None, "Nox must be discoverable when installed"
    args = [nox_cmd, "-f", noxfile, *sys.argv[1:]]
    # The os.exec functions don't work properly on Windows
    if sys.platform.startswith("win"):
        raise SystemExit(
            subprocess.run(
                args,
                env=env,
                stdout=None,
                stderr=None,
                encoding="utf-8",
                text=True,
                check=False,
            ).returncode
        )
    os.execle(nox_cmd, *args, env)  # pragma: nocover # noqa: S606


def main() -> None:
    _main(main_ep=False)


def nox_main() -> None:
    _main(main_ep=True)


def _main(*, main_ep: bool) -> None:
    args = _options.options.parse_args()

    if args.help:
        _options.options.print_help()
        return

    if args.version:
        print(get_nox_version(), file=sys.stderr)
        return

    setup_logging(
        color=args.color, verbose=args.verbose, add_timestamp=args.add_timestamp
    )
    # run_script_mode stripped PYTHONPATH so the re-exec'd Nox interpreter does
    # not import from the outer environment; sessions must still see it.
    outer_pythonpath = os.environ.pop("NOX_OUTER_PYTHONPATH", None)
    if outer_pythonpath is not None:
        os.environ["PYTHONPATH"] = outer_pythonpath
    nox_script_mode = os.environ.get("NOX_SCRIPT_MODE", "") or args.script_mode
    if nox_script_mode not in {"none", "reuse", "fresh"}:
        msg = f"Invalid NOX_SCRIPT_MODE: {nox_script_mode!r}, must be one of 'none', 'reuse', or 'fresh'"
        raise SystemExit(msg)
    if nox_script_mode != "none":
        noxfile = (
            args.noxfile
            if main_ep or args.provenance("noxfile") is not Source.DEFAULT
            else (get_main_filename() or args.noxfile)
        )
        toml_config = load_toml(os.path.expandvars(noxfile), missing_ok=True)
        dependencies = toml_config.get("dependencies")
        requires_python = toml_config.get("requires-python")
        if dependencies is not None or requires_python is not None:
            if dependencies is None:
                # The script environment always needs nox itself to re-exec.
                dependencies = ["nox"]
            # requires-python first: it raises on an invalid specifier, so it
            # must not be short-circuited away by a failing dependency check.
            valid_env = check_requires_python(
                requires_python, _format_python_version(sys.version_info[:5])
            ) and check_dependencies(dependencies)
            # Coverage misses this, but it's covered via subprocess call
            if not valid_env:  # pragma: nocover
                venv_backend = (
                    os.environ.get("NOX_SCRIPT_VENV_BACKEND")
                    or args.script_venv_backend
                    or (
                        toml_config.get("tool", {})
                        .get("nox", {})
                        .get("script-venv-backend", "uv|virtualenv")
                    )
                )

                download_python = (
                    os.environ.get("NOX_SCRIPT_DOWNLOAD_PYTHON")
                    or (
                        toml_config.get("tool", {})
                        .get("nox", {})
                        .get("script-download-python")
                    )
                    or args.download_python
                    or "auto"
                )

                if download_python not in ("auto", "never", "always"):
                    logger.warning(
                        f"Invalid parameter for {download_python=}. Defaulting to 'auto'"
                    )
                    download_python = "auto"
                download_python = cast(
                    "Literal['auto', 'never', 'always']", download_python
                )

                verbose = (
                    nox.options.verbose
                    if args.provenance("verbose") is Source.DEFAULT
                    else args.verbose
                )
                envdir = Path(args.envdir)
                run_script_mode(
                    noxfile,
                    envdir,
                    reuse=nox_script_mode == "reuse",
                    dependencies=dependencies,
                    venv_backend=venv_backend,
                    download_python=download_python,
                    requires_python=requires_python,
                    verbose=verbose,
                )

    nox.registry.reset()
    exit_code = execute_workflow(args)

    # Done; exit.
    sys.exit(exit_code)
