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

__lazy_modules__ = {
    "ast",
    "itertools",
    "nox._resolver",
    "nox.sessions",
    "operator",
    "re",
}

import ast
import functools
import itertools
import operator
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from nox._decorators import Call, Func
from nox._resolver import CycleError, lazy_stable_topo_sort
from nox.sessions import Session, SessionRunner

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from types import CodeType

    from nox._options import NoxConfig
    from nox._typing import Python

__all__ = ["WARN_PYTHONS_IGNORED", "Manifest", "keyword_match"]


def __dir__() -> list[str]:
    return __all__


WARN_PYTHONS_IGNORED = "python_ignored"


def _unique_list(*args: str) -> list[str]:
    """Return a list without duplicates, while preserving order."""
    return list(dict.fromkeys(args))


class Manifest:
    """Session manifest.

    The session manifest provides the source of truth for the sequence of
    sessions that should be run by Nox.

    It is possible for this to be mutated during execution. This allows for
    useful use cases, such as for one session to "notify" another or
    "chain" to another.

    Args:
        session_functions (Mapping[str, function]): The registry of discovered
            session functions.
        global_config (.nox.main.GlobalConfig): The global configuration.
        module_docstring (Optional[str]): The user noxfile.py docstring.
            Defaults to `None`.
    """

    def __init__(
        self,
        session_functions: Mapping[str, Func],
        global_config: NoxConfig,
        module_docstring: str | None = None,
    ) -> None:
        self._all_sessions: list[SessionRunner] = []
        self._consumed: list[SessionRunner] = []
        self._config: NoxConfig = global_config
        self.module_docstring: str | None = module_docstring

        # make_session creates fresh runners, so discovery doesn't need the
        # duplicate checks in add_session for every runner in the matrix.
        for name, func in session_functions.items():
            self._all_sessions.extend(self.make_session(name, func))
        self._queue = self._all_sessions.copy()

    def __contains__(self, needle: str | SessionRunner) -> bool:
        if needle in self._queue or needle in self._consumed:
            return True
        if not isinstance(needle, str):
            return False
        # A session is also named the way ``-s`` accepts it, not only by an
        # exact signature.
        return any(
            _normalized_session_match(needle, session)
            for session in itertools.chain(self._queue, self._consumed)
        )

    def __iter__(self) -> Manifest:
        return self

    def __getitem__(self, key: str) -> SessionRunner:
        for session in itertools.chain(self._queue, self._consumed):
            if _normalized_session_match(key, session):
                return session
        raise KeyError(key)

    def __next__(self) -> SessionRunner:
        """Return the next item in the queue.

        Raises:
            StopIteration: If the queue has been entirely consumed.
        """
        if not self._queue:
            raise StopIteration
        session = self._queue.pop(0)
        self._consumed.append(session)
        return session

    def __len__(self) -> int:
        return len(self._queue) + len(self._consumed)

    def list_all_sessions(self) -> Iterator[tuple[SessionRunner, bool]]:
        """Yields all sessions and whether or not they're selected."""
        for session in self._all_sessions:
            yield session, session in self._queue

    @property
    def all_sessions_by_signature(self) -> dict[str, SessionRunner]:
        return {
            signature: session
            for session in self._all_sessions
            for signature in session.signatures
        }

    @property
    def parametrized_sessions_by_name(self) -> dict[str, list[SessionRunner]]:
        """Returns a mapping from names to all sessions that are parameterizations of
        the ``@session`` with each name.

        The sessions in each returned list will occur in the same order as they occur in
        ``self._all_sessions``.
        """
        parametrized_sessions = filter(operator.attrgetter("multi"), self._all_sessions)
        key = operator.attrgetter("name")
        # Note that ``sorted`` uses a stable sorting algorithm.
        return {
            name: list(sessions_parametrizing_name)
            for name, sessions_parametrizing_name in itertools.groupby(
                sorted(parametrized_sessions, key=key), key
            )
        }

    def add_session(self, session: SessionRunner) -> None:
        """Add the given session to the manifest.

        Args:
            session (~nox.sessions.Session): A session object, such as
                one returned from ``make_session``.
        """
        if session not in self._all_sessions:
            self._all_sessions.append(session)
        if session not in self._queue:
            self._queue.append(session)

    def filter_by_name(self, specified_sessions: Iterable[str]) -> None:
        """Filter sessions in the queue based on the user-specified names.

        Args:
            specified_sessions (Sequence[str]): A list of specified
                session names.

        Raises:
            KeyError: If any explicitly listed sessions are not found.
        """
        # Filter the sessions remaining in the queue based on
        # whether they are individually specified.
        self._queue = [
            session
            for session_name in specified_sessions
            for session in self._queue
            if _normalized_session_match(session_name, session)
        ]

        # If a session was requested and was not found, complain loudly.
        all_sessions = set(
            map(
                _normalize_arg,
                (
                    itertools.chain(
                        [x.name for x in self._all_sessions if x.name],
                        *[x.signatures for x in self._all_sessions],
                    )
                ),
            )
        )
        missing_sessions = [
            session_name
            for session_name in specified_sessions
            if _normalize_arg(session_name) not in all_sessions
        ]
        if missing_sessions:
            msg = f"Sessions not found: {', '.join(missing_sessions)}"
            raise KeyError(msg)

    def filter_by_default(self) -> None:
        """Filter sessions in the queue based on the default flag."""

        self._queue = [x for x in self._queue if x.func.default]

    def filter_by_python_interpreter(self, specified_pythons: Sequence[str]) -> None:
        """Filter sessions in the queue based on the user-specified
        python interpreter versions.

        Args:
            specified_pythons (Sequence[str]): A list of specified
                python interpreter versions.
        """
        self._queue = [x for x in self._queue if x.func.python in specified_pythons]

    def filter_by_keywords(self, keywords: str) -> None:
        """Filter sessions using pytest-like keyword expressions.

        Args:
            keywords (str): A keyword expression checked against session names and tags.
        """
        expression = _compile_keyword_expression(keywords)
        self._queue = [
            x
            for x in self._queue
            if keyword_match(expression, [*x.signatures, *x.tags, x.name])
        ]

    def filter_by_tags(self, tags: Iterable[str]) -> None:
        """Filter sessions by their tags.

        Args:
            tags (Iterable[str]): Tags to match against each session.
        """
        selected_tags = set(tags)
        self._queue = [x for x in self._queue if not selected_tags.isdisjoint(x.tags)]

    def add_dependencies(self) -> None:
        """Add direct and recursive dependencies to the queue.

        Raises:
            KeyError: If any depended-on sessions are not found.
            ~nox._resolver.CycleError: If a dependency cycle is encountered.
        """
        sessions_by_id = {
            _normalize_arg(signature): session
            for signature, session in self.all_sessions_by_signature.items()
        }

        # For each session that was parametrized from a list of Pythons, create a fake
        # parent session that depends on it.
        parent_sessions: set[SessionRunner] = set()
        for (
            parent_name,
            parametrized_sessions,
        ) in self.parametrized_sessions_by_name.items():
            parent_func = _null_session_func.copy()
            parent_func.requires = [
                session.signatures[0]
                for session in parametrized_sessions
                if session.signatures
            ]
            parent_session = SessionRunner(
                parent_name, [], parent_func, self._config, self, multi=False
            )
            parent_sessions.add(parent_session)
            sessions_by_id[parent_name] = parent_session

        # Construct the dependency graph. Note that this is done lazily with iterators
        # so that we won't raise if a session that doesn't actually need to run declares
        # missing/improper dependencies.
        dependency_graph = {
            session: session.get_direct_dependencies(sessions_by_id)
            for session in sessions_by_id.values()
        }

        # Sessions without any signatures (e.g. the placeholder session created
        # when a parametrized session has an empty list of parameters) are not
        # in ``sessions_by_id``, so add any missing queued sessions to the graph.
        for session in self._queue:
            dependency_graph.setdefault(
                session, session.get_direct_dependencies(sessions_by_id)
            )

        # Resolve the dependency graph.
        root = cast("SessionRunner", object())  # sentinel
        try:
            resolved_graph = list(
                lazy_stable_topo_sort({**dependency_graph, root: self._queue}, root)
            )
        except CycleError as exc:
            raise CycleError(
                "Sessions are in a dependency cycle: "
                + " -> ".join(session.name for session in exc.args[1])
            ) from exc

        # Remove fake parent sessions from the resolved graph.
        self._queue = [
            session for session in resolved_graph if session not in parent_sessions
        ]

    def make_session(
        self, name: str, func: Func, *, multi: bool = False
    ) -> list[SessionRunner]:
        """Create a session object from the session function.

        Args:
            name (str): The name of the session.
            func (function): The session function.
            multi (bool): Whether the function is a member of a set of sessions
                with different interpreters.

        Returns:
            Sequence[~nox.session.Session]: A sequence of Session objects
                bound to this manifest and configuration.
        """
        func.python, ignored = self._expand_python(
            func.python, func.venv_backend, multi=multi
        )
        if ignored is not None:
            # we can not log a warning here since the session is maybe deselected.
            # instead let's set a flag, to warn later when session is actually run.
            func.should_warn[WARN_PYTHONS_IGNORED] = ignored

        # If the func has the python attribute set to a list, we'll need
        # to expand them. Duplicates would make identical sessions.
        if isinstance(func.python, (list, tuple, set)):
            sessions = []
            for python in _unique_list(*func.python):
                single_func = func.copy()
                single_func.python = python
                sessions.extend(self.make_session(name, single_func, multi=True))

            return sessions

        instance_name = f"{name}-{func.python}" if func.python else None
        return self._make_runners(name, instance_name, func, multi=multi)

    def _expand_python(
        self, python: Python, venv_backend: str | None, *, multi: bool = False
    ) -> tuple[Python, Iterable[str] | None]:
        """Apply the backend and the extra/forced pythons to ``python``.

        Returns the expanded python (a list gives one instance each), and the
        pythons that are ignored because the backend is "none", if any.
        """
        # If the backend is "none", we won't parametrize `python`.
        backend = (
            self._config.force_venv_backend
            or venv_backend
            or self._config.default_venv_backend
        )
        ignored: Iterable[str] | None = None
        if backend == "none" and isinstance(python, (list, tuple, set)):
            ignored = python
            python = False

        if self._config.extra_pythons:
            # If extra python is provided, expand the python list to
            # include additional python interpreters
            extra_pythons: Sequence[str] = self._config.extra_pythons
            if isinstance(python, (list, tuple, set)):
                python = _unique_list(*python, *extra_pythons)
            elif not multi and python:
                # If this is multi, but there is only a single interpreter, it
                # is the reentrant case. The extra_python interpreter shouldn't
                # be added in that case. If python is False, the session
                # has no backend; if None, it uses the same interpreter as Nox.
                # Otherwise, add the extra specified python.
                assert isinstance(python, str)
                python = _unique_list(python, *extra_pythons)
            elif not python and self._config.force_pythons:
                # If a python is forced by the user, but the underlying function
                # has no version parametrised, add it as sole occupant.
                python = _unique_list(*extra_pythons)

        return python, ignored

    def _make_runners(
        self,
        name: str,
        instance_name: str | None,
        func: Func,
        *,
        multi: bool,
    ) -> list[SessionRunner]:
        """Create the runner(s) for a function with one interpreter.

        Args:
            name: The session name.
            instance_name: The name with the interpreter, if it has one.
            func: The session function.
            multi: Whether the function is a member of a set of sessions
                with different interpreters.
        """
        # Simple case: If this function is not parametrized, then make
        # a simple session.
        if not hasattr(func, "parametrize"):
            long_names = []
            if not multi:
                long_names.append(name)
            if instance_name:
                long_names.append(instance_name)

            return [
                SessionRunner(name, long_names, func, self._config, self, multi=multi)
            ]

        # Since this function is parametrized, we need to add a distinct
        # session for each permutation.
        sessions = []
        calls = Call.generate_calls(func, func.parametrize)
        for call in calls:
            long_names = []
            if not multi or (
                self._config.force_pythons
                and call.python in (self._config.extra_pythons or ())
            ):
                long_names.append(f"{name}{call.session_signature}")

            if instance_name:
                long_names.append(f"{instance_name}{call.session_signature}")
                # Ensure that specifying session-python will run all parameterizations.
                long_names.append(instance_name)

            sessions.append(
                SessionRunner(name, long_names, call, self._config, self, multi=multi)
            )

        # Edge case: If the parameters made it such that there were no valid
        # calls, add an empty, do-nothing session.
        if not calls:
            null_func = Func(
                _null_session_func_,
                python=False,
                tags=getattr(func, "tags", None),
                default=getattr(func, "default", True),
            )
            sessions.append(
                SessionRunner(name, [], null_func, self._config, self, multi=multi)
            )

        # Return the list of sessions.
        return sessions

    def notify(
        self, session: str | SessionRunner, posargs: Iterable[str] | None = None
    ) -> bool:
        """Enqueue the specified session in the queue.

        A name selects sessions the same way ``nox --session`` does, so a
        bare name of a parametrized session enqueues every parametrization.
        Sessions that are already in the queue, or have run already, are
        not added again.

        Args:
            session (Union[str, ~nox.session.Session]): The session to be
                enqueued.
            posargs (Optional[List[str]]): If given, sets the positional
                arguments *only* for the queued sessions. Otherwise, the
                standard globally available positional arguments will be
                used instead.

        Returns:
            bool: Whether any session was added to the queue.

        Raises:
            ValueError: If the session was not found.
        """
        matches = [
            s
            for s in self._all_sessions
            if s == session
            or (isinstance(session, str) and _normalized_session_match(session, s))
        ]
        if not matches:
            msg = f"Session {session} not found."
            raise ValueError(msg)

        added = False
        for s in matches:
            if s in self._queue or s in self._consumed:
                continue
            if posargs is not None:
                s.posargs = list(posargs)
            self._queue.append(s)
            added = True
        return added


class KeywordLocals(Mapping[str, bool]):
    """Eval locals using keywords.

    When looking up a local variable the variable name is compared against
    the set of keywords. If the local variable name matches any *substring* of
    any keyword, then the name lookup returns True. Otherwise, the name lookup
    returns False.
    """

    def __init__(self, keywords: Iterable[str]) -> None:
        self._keywords = frozenset(keywords)

    def __getitem__(self, variable_name: str) -> bool:
        return any(variable_name in keyword for keyword in self._keywords)

    def __iter__(self) -> Iterator[str]:
        return iter(self._keywords)

    def __len__(self) -> int:
        return len(self._keywords)


def _compile_keyword_expression(expression: str) -> CodeType:
    names: dict[str, str] = {}

    def substitute(match: re.Match[str]) -> str:
        term = match[0]
        if term in {"and", "or", "not", "True", "False", "None"}:
            return term
        alias = f"_k{len(names)}"
        names[alias] = term
        return alias

    # Let Python parse boolean precedence and grouping. Temporarily give each
    # pytest-style keyword a valid identifier, even names like tests-3.12.
    source = re.sub(r"[\w:+.\[\]\\/-]+", substitute, expression)
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError:
        pass
    else:
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in names:
                node.id = names[node.id]
            elif (
                isinstance(node, ast.Constant)
                and (node.value is None or isinstance(node.value, bool))
            ) or (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)):
                continue
            elif isinstance(node, ast.expr) and not isinstance(node, ast.BoolOp):
                break
        else:
            return compile(tree, "<string>", "eval")

    # Preserve existing Python expressions such as comparisons and calls.
    return compile(expression, "<string>", "eval")


def keyword_match(expression: str | CodeType, keywords: Iterable[str]) -> Any:
    """See if an expression matches the given set of keywords."""
    if isinstance(expression, str):
        expression = _compile_keyword_expression(expression)
    return eval(expression, {}, KeywordLocals(keywords))  # noqa: S307


def _null_session_func_(session: Session) -> None:
    """A no-op session for parametrized sessions with no available params."""
    session.skip("This session had no parameters available.")


def _normalized_session_match(session_name: str, session: SessionRunner) -> bool:
    """Checks if session_name matches session."""
    if session_name == session.name or session_name in session.signatures:
        return True
    normalized_name = _normalize_arg(session_name)
    for name in session.signatures:
        equal_rep = normalized_name == _normalize_arg(name)
        if equal_rep:
            return True
    # Exhausted
    return False


@functools.cache
def _normalize_arg(arg: str) -> str:
    """Normalize arg for comparison."""
    # Only the parametrize args are Python. The name and Python version are
    # compared as text, so that ``tests-3.1`` does not match ``tests-3.10``.
    prefix, paren, params = arg.partition("(")
    if not paren:
        return arg
    try:
        return prefix.strip() + str(ast.dump(ast.parse(f"_{paren}{params}")))
    except (TypeError, SyntaxError, ValueError):
        return arg


_null_session_func = Func(_null_session_func_, python=False)
