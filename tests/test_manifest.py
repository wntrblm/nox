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

import typing
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest

import nox
from nox._decorators import Func
from nox._resolver import CycleError
from nox.manifest import (
    WARN_PYTHONS_IGNORED,
    KeywordLocals,
    Manifest,
    _normalize_arg,
    _normalized_session_match,
    _null_session_func_,
)
from nox.sessions import SessionRunner

if TYPE_CHECKING:
    from collections.abc import Sequence


def create_mock_sessions() -> dict[str, mock.Mock]:
    sessions = {}
    sessions["foo"] = mock.Mock(spec=(), python=None, venv_backend=None, tags=["baz"])
    sessions["bar"] = mock.Mock(
        spec=(),
        python=None,
        venv_backend=None,
        tags=["baz", "qux"],
    )
    return sessions


def create_mock_config() -> Any:
    cfg = mock.sentinel.MOCKED_CONFIG
    cfg.force_venv_backend = None
    cfg.default_venv_backend = None
    cfg.extra_pythons = None
    cfg.force_pythons = None
    cfg.posargs = []
    return cfg


def test__normalize_arg() -> None:
    assert _normalize_arg('test(foo="bar")') == _normalize_arg('test(foo="bar")')

    # In the case of SyntaxError it should fallback to string
    assert (
        _normalize_arg("datetime.datetime(1990; 2, 18),")
        == "datetime.datetime(1990; 2, 18),"
    )

    # ast.parse raises ValueError for null bytes on Python 3.10
    assert _normalize_arg("x(\x00)") == "x(\x00)"


def test__normalized_session_match() -> None:
    session_mock = mock.MagicMock()
    session_mock.signatures = ['test(foo="bar")']
    assert _normalized_session_match("test(foo='bar')", session_mock)


def test__normalized_session_match_python_version() -> None:
    session_mock = mock.MagicMock()
    session_mock.name = "tests"
    session_mock.signatures = ["tests-3.10", "tests-3.10(x=1.0)"]
    assert _normalized_session_match("tests-3.10", session_mock)
    assert _normalized_session_match("tests-3.10(x=1.00)", session_mock)
    assert not _normalized_session_match("tests-3.1", session_mock)
    assert not _normalized_session_match("tests-3.1(x=1.0)", session_mock)

    session_mock.signatures = ["tests-3.1"]
    assert not _normalized_session_match("tests-3.10", session_mock)


def test_init() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())

    # Assert that basic properties look correctly.
    assert len(manifest) == 2
    assert manifest["foo"].func is sessions["foo"]
    assert manifest["bar"].func is sessions["bar"]


def test_contains() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())

    # Establish that contains works pre-iteration.
    assert "foo" in manifest
    assert "bar" in manifest
    assert "baz" not in manifest

    # Establish that __contains__ works post-iteration.
    for _session in manifest:
        pass
    assert "foo" in manifest
    assert "bar" in manifest
    assert "baz" not in manifest

    # Establish that sessions themselves work.
    assert manifest["foo"] in manifest


def test_getitem() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())

    # Establish that each session is present, and a made-up session
    # is not.
    assert manifest["foo"].func is sessions["foo"]
    assert manifest["bar"].func is sessions["bar"]
    with pytest.raises(KeyError):
        manifest["baz"]

    # Establish that the sessions are still present even after being
    # consumed by iteration.
    for _session in manifest:
        pass
    assert manifest["foo"].func is sessions["foo"]
    assert manifest["bar"].func is sessions["bar"]


def test_iteration() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())

    # There should be two sessions in the queue.
    assert len(manifest._queue) == 2
    assert len(manifest._consumed) == 0

    # The first item should be our "foo" session.
    foo = next(manifest)
    assert foo.func == sessions["foo"]
    assert foo in manifest._consumed
    assert foo not in manifest._queue
    assert len(manifest._consumed) == 1
    assert len(manifest._queue) == 1

    # The second item should be our "bar" session.
    bar = next(manifest)
    assert bar.func == sessions["bar"]
    assert bar in manifest._consumed
    assert bar not in manifest._queue
    assert len(manifest._consumed) == 2
    assert len(manifest._queue) == 0

    # Consuming the queue must not remove the discovered sessions.
    assert list(manifest.list_all_sessions()) == [(foo, False), (bar, False)]

    # Continuing past the end raises StopIteration.
    with pytest.raises(StopIteration):
        next(manifest)


def test_len() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    assert len(manifest) == 2
    for _session in manifest:
        assert len(manifest) == 2


def test_filter_by_name() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    manifest.filter_by_name(("foo",))
    assert "foo" in manifest
    assert "bar" not in manifest


def test_filter_by_name_maintains_order() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    manifest.filter_by_name(("bar", "foo"))
    assert [session.name for session in manifest] == ["bar", "foo"]


def test_filter_by_name_not_found() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    with pytest.raises(KeyError):
        manifest.filter_by_name(("baz",))


def test_filter_by_name_python_version_not_found() -> None:
    sessions = create_mock_sessions()
    sessions["foo"].python = "3.10"
    manifest = Manifest(sessions, create_mock_config())
    with pytest.raises(KeyError, match=r"foo-3\.1\b"):
        manifest.filter_by_name(("foo-3.1",))


def test_filter_by_python_interpreter() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    manifest["foo"].func.python = "3.8"
    manifest["bar"].func.python = "3.7"
    manifest.filter_by_python_interpreter(("3.8",))
    assert "foo" in manifest
    assert "bar" not in manifest


def test_filter_by_keyword() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    assert len(manifest) == 2
    manifest.filter_by_keywords("foo or bar")
    assert len(manifest) == 2
    manifest.filter_by_keywords("foo")
    assert len(manifest) == 1
    # Match tags
    manifest.filter_by_keywords("not baz")
    assert len(manifest) == 0


@pytest.mark.parametrize(
    ("tags", "session_count"),
    [
        (["baz", "qux"], 2),
        (["baz"], 2),
        (["qux"], 1),
        (["missing"], 0),
        (["baz", "missing"], 2),
    ],
)
def test_filter_by_tags(tags: Sequence[str], session_count: int) -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    assert len(manifest) == 2
    manifest.filter_by_tags(tags)
    assert len(manifest) == session_count


def test_filter_by_tags_iterator() -> None:
    manifest = Manifest(create_mock_sessions(), create_mock_config())
    manifest.filter_by_tags(iter(["baz"]))
    assert [session.name for session in manifest] == ["foo", "bar"]


def test_list_all_sessions_with_filter() -> None:
    sessions = create_mock_sessions()
    manifest = Manifest(sessions, create_mock_config())
    assert len(manifest) == 2
    manifest.filter_by_keywords("foo")
    assert len(manifest) == 1
    all_sessions = list(manifest.list_all_sessions())
    assert len(all_sessions) == 2
    # Only one should be marked as selected.
    assert all_sessions[0][1] is True
    assert all_sessions[1][1] is False


def test_add_session_plain() -> None:
    manifest = Manifest({}, create_mock_config())
    session_func = mock.Mock(spec=(), python=None, venv_backend=None)
    for session in manifest.make_session("my_session", session_func):
        manifest.add_session(session)
    assert len(manifest) == 1


def test_add_session_multiple_pythons() -> None:
    manifest = Manifest({}, create_mock_config())

    def session_func() -> None:
        pass

    func = Func(session_func, python=["3.5", "3.6"])
    for session in manifest.make_session("my_session", func):
        manifest.add_session(session)

    assert len(manifest) == 2


def test_add_session_duplicate_pythons() -> None:
    manifest = Manifest({}, create_mock_config())

    def session_func() -> None:
        pass

    func = Func(session_func, python=["3.6", "3.5", "3.6"])
    for session in manifest.make_session("my_session", func):
        manifest.add_session(session)

    assert len(manifest) == 2
    assert [session.func.python for session in manifest] == ["3.6", "3.5"]


@pytest.mark.parametrize(
    ("python", "extra_pythons", "expected"),
    [
        (None, [], [None]),
        (None, ["3.8"], [None]),
        (None, ["3.8", "3.9"], [None]),
        (False, [], [False]),
        (False, ["3.8"], [False]),
        (False, ["3.8", "3.9"], [False]),
        ("3.5", [], ["3.5"]),
        ("3.5", ["3.8"], ["3.5", "3.8"]),
        ("3.5", ["3.8", "3.9"], ["3.5", "3.8", "3.9"]),
        (["3.5", "3.9"], [], ["3.5", "3.9"]),
        (["3.5", "3.9"], ["3.8"], ["3.5", "3.9", "3.8"]),
        (["3.5", "3.9"], ["3.8", "3.4"], ["3.5", "3.9", "3.8", "3.4"]),
        (["3.5", "3.9"], ["3.5", "3.9"], ["3.5", "3.9"]),
    ],
)
def test_extra_pythons(
    python: list[str] | str | bool | None,
    extra_pythons: list[str],
    expected: list[None] | list[bool] | list[str],
) -> None:
    cfg = create_mock_config()
    cfg.extra_pythons = extra_pythons

    manifest = Manifest({}, cfg)

    def session_func() -> None:
        pass

    func = Func(session_func, python=python)
    for session in manifest.make_session("my_session", func):
        manifest.add_session(session)

    assert expected == [session.func.python for session in manifest._all_sessions]


@pytest.mark.parametrize(
    ("python", "force_pythons", "expected"),
    [
        (None, [], [None]),
        (None, ["3.8"], ["3.8"]),
        (None, ["3.8", "3.9"], ["3.8", "3.9"]),
        (False, [], [False]),
        (False, ["3.8"], ["3.8"]),
        (False, ["3.8", "3.9"], ["3.8", "3.9"]),
        ("3.5", [], ["3.5"]),
        ("3.5", ["3.8"], ["3.5", "3.8"]),
        ("3.5", ["3.8", "3.9"], ["3.5", "3.8", "3.9"]),
        (["3.5", "3.9"], [], ["3.5", "3.9"]),
        (["3.5", "3.9"], ["3.8"], ["3.5", "3.9", "3.8"]),
        (["3.5", "3.9"], ["3.8", "3.4"], ["3.5", "3.9", "3.8", "3.4"]),
        (["3.5", "3.9"], ["3.5", "3.9"], ["3.5", "3.9"]),
    ],
)
def test_force_pythons(
    python: list[str] | str | bool | None,
    force_pythons: list[str],
    expected: list[None] | list[bool] | list[str],
) -> None:
    cfg = create_mock_config()
    cfg.force_pythons = force_pythons
    cfg.extra_pythons = force_pythons

    manifest = Manifest({}, cfg)

    def session_func() -> None:
        pass

    func = Func(session_func, python=python)
    for session in manifest.make_session("my_session", func):
        manifest.add_session(session)

    assert expected == [session.func.python for session in manifest._all_sessions]


def test_add_session_parametrized() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session with parameters.
    @nox.parametrize("param", ("a", "b", "c"))
    def my_session(session: nox.Session, param: str) -> None:
        pass

    func = Func(my_session, python=None)

    # Add the session to the manifest.
    for session in manifest.make_session("my_session", func):
        manifest.add_session(session)
    assert len(manifest) == 3


def test_add_session_parametrized_multiple_pythons() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session with parameters.
    @nox.parametrize("param", ("a", "b"))
    def my_session(session: nox.Session, param: str) -> None:
        pass

    func = Func(my_session, python=["2.7", "3.6"])

    # Add the session to the manifest.
    for session in manifest.make_session("my_session", func):
        manifest.add_session(session)
    assert len(manifest) == 4


def test_add_session_parametrized_noop() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session without any parameters.
    @nox.parametrize("param", ())
    def my_session(session: nox.Session, param: object) -> None:
        pass

    my_session.python = None
    my_session.venv_backend = None

    # Add the session to the manifest.
    for session in manifest.make_session("my_session", my_session):
        manifest.add_session(session)
    assert len(manifest) == 1

    session = manifest["my_session"]

    assert session.func.func is _null_session_func_


def test_add_session_parametrized_noop_keeps_tags_and_default() -> None:
    manifest = Manifest({}, create_mock_config())

    @nox.parametrize("param", ())
    def my_session(session: nox.Session, param: object) -> None:
        pass

    for session in manifest.make_session(
        "my_session", Func(my_session, python=None, tags=["lint"], default=False)
    ):
        manifest.add_session(session)

    assert manifest["my_session"].tags == ["lint"]
    manifest.filter_by_default()
    assert len(manifest) == 0

    manifest = Manifest({}, create_mock_config())
    for session in manifest.make_session(
        "my_session", Func(my_session, python=None, tags=["lint"])
    ):
        manifest.add_session(session)
    manifest.filter_by_tags(["lint"])
    assert [session.name for session in manifest] == ["my_session"]


def test_add_dependencies_with_empty_parametrize() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session without any parameters available.
    @nox.parametrize("param", ())
    def empty(session: nox.Session, param: object) -> None:
        pass

    # Add the placeholder session and a regular session to the manifest.
    for session in manifest.make_session("empty", Func(empty, python=None)):
        manifest.add_session(session)
    for session in manifest.make_session("regular", Func(lambda _: None)):
        manifest.add_session(session)
    assert len(manifest) == 2

    # The placeholder session has no signatures, but dependency resolution
    # must still account for it.
    manifest.add_dependencies()

    assert [session.name for session in manifest._queue] == ["empty", "regular"]


def test_add_dependencies_with_empty_parametrize_and_multiple_pythons() -> None:
    manifest = Manifest({}, create_mock_config())

    # A session parametrized over multiple Pythons with an empty parameter list
    # expands to one placeholder (``multi=True``) session per interpreter, each
    # with no signatures. Dependency resolution must still account for them.
    @nox.parametrize("param", ())
    def empty(session: nox.Session, param: object) -> None:
        pass

    for session in manifest.make_session("empty", Func(empty, python=["3.10", "3.11"])):
        manifest.add_session(session)

    manifest.add_dependencies()
    assert [session.name for session in manifest._queue] == ["empty", "empty"]


@pytest.mark.parametrize(
    "requirement",
    ["tests(django='1.9')", 'tests(django="1.9")', "tests(django = '1.9')"],
)
def test_add_dependencies_parametrized_spelling(requirement: str) -> None:
    cfg = create_mock_config()
    manifest = Manifest({}, cfg)
    func = Func(lambda _: None)
    decoy = SessionRunner("tests", ["tests(django='2.0')"], func, cfg, manifest)
    target = SessionRunner("tests", ["tests(django='1.9')"], func, cfg, manifest)
    lint_func = Func(lambda _: None, requires=[requirement])
    lint = SessionRunner("lint", ["lint"], lint_func, cfg, manifest)
    for session in (decoy, target, lint):
        manifest.add_session(session)
    manifest.filter_by_name(("lint",))

    # ``requires`` takes any spelling that ``-s`` takes.
    assert list(lint.get_direct_dependencies()) == [target]
    manifest.add_dependencies()
    assert list(manifest._queue) == [target, lint]


@pytest.mark.parametrize("python", ["3.12", ["3.11", "3.12"]])
def test_requires_all_parameters_for_one_python(python: str | list[str]) -> None:
    @nox.parametrize("db", ["postgres", "sqlite"])
    def tests(session: nox.Session, db: str) -> None:
        pass

    manifest = Manifest(
        {
            "tests": Func(tests, python=python),
            "coverage": Func(
                lambda _: None, python="3.12", requires=["tests-{python}"]
            ),
        },
        create_mock_config(),
    )
    coverage = manifest["coverage"]
    expected = [
        manifest["tests-3.12(db='postgres')"],
        manifest["tests-3.12(db='sqlite')"],
    ]

    manifest.filter_by_name(["coverage"])
    manifest.add_dependencies()
    assert list(manifest._queue) == [*expected, coverage]
    assert list(coverage.get_direct_dependencies()) == expected


def test_requires_matches_all_sessions_sharing_a_python_alias() -> None:
    @nox.parametrize("db", ["postgres", "sqlite"])
    def tests(session: nox.Session, db: str) -> None:
        pass

    manifest = Manifest(
        {
            "tests": Func(tests, python="3.12"),
            "tests-3.12": Func(lambda _: None, python=False),
            "coverage": Func(lambda _: None, requires=["tests-3.12"]),
        },
        create_mock_config(),
    )
    coverage = manifest["coverage"]
    manifest.filter_by_name(["coverage"])
    manifest.add_dependencies()
    assert [s.name for s in manifest._queue] == [
        "tests",
        "tests",
        "tests-3.12",
        "coverage",
    ]
    assert list(coverage.get_direct_dependencies()) == manifest._queue[:-1]


@pytest.mark.parametrize("parametrize", [False, True])
def test_requires_python_alias_of_own_session(parametrize: bool) -> None:
    def tests(session: nox.Session, db: str = "") -> None:
        pass

    if parametrize:
        tests = nox.parametrize("db", ["postgres", "sqlite"])(tests)

    manifest = Manifest(
        {
            "tests": Func(tests, python="3.12", requires=["tests-3.12"]),
            "tests-3.12": Func(lambda _: None, python=False),
        },
        create_mock_config(),
    )
    *runners, standalone = manifest._queue
    manifest.add_dependencies()
    assert manifest._queue == [standalone, *runners]
    for runner in runners:
        assert list(runner.get_direct_dependencies()) == [standalone]


def test_requires_other_python_of_own_session_with_shared_alias() -> None:
    manifest = Manifest(
        {
            "tests": Func(
                lambda _: None, python=["3.11", "3.12"], requires=["tests-3.11"]
            ),
            "tests-3.11": Func(lambda _: None, python=False),
        },
        create_mock_config(),
    )
    py311, py312, standalone = manifest._queue
    assert list(py311.get_direct_dependencies()) == [standalone]
    assert list(py312.get_direct_dependencies()) == [py311, standalone]

    manifest._queue = [py312]
    manifest.add_dependencies()
    assert manifest._queue == [standalone, py311, py312]


def test_standalone_session_requires_matching_python_alias() -> None:
    @nox.parametrize("db", ["postgres", "sqlite"])
    def tests(session: nox.Session, db: str) -> None:
        pass

    manifest = Manifest(
        {
            "tests-3.12": Func(lambda _: None, python=False, requires=["tests-3.12"]),
            "tests": Func(tests, python="3.12"),
        },
        create_mock_config(),
    )
    standalone, *runners = manifest._queue
    manifest.add_dependencies()
    assert manifest._queue == [*runners, standalone]


@pytest.mark.parametrize("requirement", ["tests", "tests-3.12"])
def test_requires_only_own_session_is_a_cycle(requirement: str) -> None:
    manifest = Manifest(
        {
            "tests": Func(
                lambda _: None, python=["3.11", "3.12"], requires=[requirement]
            )
        },
        create_mock_config(),
    )
    with pytest.raises(CycleError, match="tests -> tests"):
        manifest.add_dependencies()


def test_add_dependencies_missing_keeps_spelling() -> None:
    cfg = create_mock_config()
    manifest = Manifest({}, cfg)
    func = Func(lambda _: None, requires=['tests(django="1.9")'])
    lint = SessionRunner("lint", ["lint"], func, cfg, manifest)
    manifest.add_session(lint)

    with pytest.raises(KeyError, match=r'Session not found: tests\(django="1.9"\)'):
        list(lint.get_direct_dependencies())
    with pytest.raises(KeyError, match=r'Session not found: tests\(django="1.9"\)'):
        manifest.add_dependencies()


@pytest.mark.parametrize(
    ("requirement", "expected"),
    [
        (
            "build-3.12",
            ["build-3.12(backend='sqlite')", "build-3.12(backend='memory')"],
        ),
        ("build-3.12(backend='sqlite')", ["build-3.12(backend='sqlite')"]),
    ],
)
def test_add_dependencies_by_python_instance(
    requirement: str, expected: list[str]
) -> None:
    @nox.parametrize("backend", ["sqlite", "memory"])
    def build(session: nox.Session, backend: str) -> None:
        pass

    def ship(session: nox.Session) -> None:
        pass

    manifest = Manifest(
        {
            "build": Func(build, python=["3.12", "3.11"]),
            "ship": Func(ship, requires=[requirement]),
        },
        create_mock_config(),
    )
    manifest.filter_by_name(["ship"])
    manifest.add_dependencies()

    assert [
        runner.friendly_name for runner in manifest["ship"].get_direct_dependencies()
    ] == expected
    assert [runner.friendly_name for runner in manifest] == [*expected, "ship"]


def test_add_dependencies_python_parametrize_has_no_instance_alias() -> None:
    # Without ``@nox.session(python=...)``, ``nox -s build-3.12`` does not
    # exist, so ``requires`` must not accept it either.
    @nox.parametrize("python", ["3.11", "3.12"])
    @nox.parametrize("backend", ["sqlite", "memory"])
    def build(session: nox.Session, backend: str) -> None:
        pass

    def ship(session: nox.Session) -> None:
        pass

    manifest = Manifest(
        {
            "build": Func(build),
            "ship": Func(ship, requires=["build-3.12"]),
        },
        create_mock_config(),
    )
    manifest.filter_by_name(["ship"])
    with pytest.raises(KeyError, match=r"build-3\.12"):
        manifest.add_dependencies()
    with pytest.raises(KeyError, match=r"build-3\.12"):
        manifest.filter_by_name(["build-3.12"])


def test_add_dependencies_with_python_from_parametrize() -> None:
    manifest = Manifest({}, create_mock_config())

    def build(session: nox.Session) -> None:
        pass

    # The Python is selected by ``@nox.parametrize``, so ``{python}`` in
    # ``requires`` must be formatted with each parametrized Python.
    @nox.parametrize("python", ["3.10", "3.11"])
    def tests(session: nox.Session) -> None:
        pass

    for session in manifest.make_session("build", Func(build, python=["3.10", "3.11"])):
        manifest.add_session(session)
    for session in manifest.make_session(
        "tests", Func(tests, requires=["build-{python}"])
    ):
        manifest.add_session(session)

    manifest.filter_by_name(["tests(python='3.11')"])
    manifest.add_dependencies()

    assert [session.friendly_name for session in manifest._queue] == [
        "build-3.11",
        "tests(python='3.11')",
    ]


def test_add_dependencies_with_parametrize_fields() -> None:
    manifest = Manifest({}, create_mock_config())

    @nox.parametrize("django", ["1.9", "2.0"])
    def build(session: nox.Session, django: str) -> None:
        pass

    @nox.parametrize("django", ["1.9", "2.0"])
    def tests(session: nox.Session, django: str) -> None:
        pass

    for session in manifest.make_session("build", Func(build)):
        manifest.add_session(session)
    for session in manifest.make_session(
        "tests", Func(tests, requires=["build(django={django!r})"])
    ):
        manifest.add_session(session)

    manifest.filter_by_name(["tests(django='2.0')"])
    manifest.add_dependencies()

    assert [session.friendly_name for session in manifest._queue] == [
        "build(django='2.0')",
        "tests(django='2.0')",
    ]


def test_notify() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session.
    def my_session_raw(session: nox.Session) -> None:
        pass

    my_session = typing.cast("Func", my_session_raw)

    my_session.python = None
    my_session.venv_backend = None

    def notified_raw(session: nox.Session) -> None:
        pass

    notified = typing.cast("Func", notified_raw)

    notified.python = None
    notified.venv_backend = None
    notified.requires = []

    # Add the sessions to the manifest.
    for session in manifest.make_session("my_session", my_session):
        manifest.add_session(session)
    for session in manifest.make_session("notified", notified):
        manifest.add_session(session)
    assert len(manifest) == 2

    # Filter so only the first session is included in the queue.
    manifest.filter_by_name(("my_session",))
    assert len(manifest) == 1

    # Notify the notified session.
    manifest.notify("notified")
    assert len(manifest) == 2


def test_notify_noop() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session and add it to the manifest.
    def my_session_raw(session: nox.Session) -> None:
        pass

    my_session = typing.cast("Func", my_session_raw)

    my_session.python = None
    my_session.venv_backend = None

    for session in manifest.make_session("my_session", my_session):
        manifest.add_session(session)

    assert len(manifest) == 1

    # Establish idempotency; notifying a session already in the queue no-ops.
    manifest.notify("my_session")
    assert len(manifest) == 1


def test_notify_with_posargs() -> None:
    cfg = create_mock_config()
    manifest = Manifest({}, cfg)

    session = manifest.make_session("my_session", Func(lambda _: None))[0]
    manifest.add_session(session)

    # delete my_session from the queue
    manifest.filter_by_name(())

    assert session.posargs == cfg.posargs
    assert manifest.notify("my_session", posargs=["--an-arg"])
    assert session.posargs == ["--an-arg"]


def test_notify_parametrized_spelling() -> None:
    cfg = create_mock_config()
    manifest = Manifest({}, cfg)
    func = Func(lambda _: None)
    decoy = SessionRunner("tests", ["tests(django='2.0')"], func, cfg, manifest)
    target = SessionRunner("tests", ["tests(django='1.9')"], func, cfg, manifest)
    for session in (decoy, target):
        manifest.add_session(session)

    # Nothing selected yet.
    manifest.filter_by_name(())

    # ``-s 'tests(django="1.9")'`` runs the 1.9 session, and notify takes the
    # same spelling ("the same name you would use with nox --session").
    assert manifest.notify('tests(django="1.9")')
    assert target in manifest
    assert decoy not in manifest

    # Already queued, whichever spelling names it.
    assert not manifest.notify("tests(django = '1.9')")
    assert len(manifest) == 1
    assert manifest['tests(django="1.9")'] is target


def _parametrized_manifest() -> tuple[Manifest, SessionRunner, SessionRunner]:
    cfg = create_mock_config()
    manifest = Manifest({}, cfg)
    func = Func(lambda _: None)
    first = SessionRunner("tests", ["tests(django='1.9')"], func, cfg, manifest)
    second = SessionRunner("tests", ["tests(django='2.0')"], func, cfg, manifest)
    for session in (first, second):
        manifest.add_session(session)
    manifest.filter_by_name(())
    return manifest, first, second


def test_notify_bare_name_queues_all_parametrizations() -> None:
    manifest, first, second = _parametrized_manifest()

    # Same as ``-s tests``: every parametrization.
    assert manifest.notify("tests", posargs=["--x"])
    assert list(manifest._queue) == [first, second]
    assert first.posargs == second.posargs == ["--x"]

    assert not manifest.notify("tests")
    assert len(manifest) == 2


def test_notify_bare_name_adds_missing_parametrizations() -> None:
    manifest, first, second = _parametrized_manifest()

    assert manifest.notify("tests(django='1.9')")
    assert next(manifest) is first

    # ``first`` ran already, so only ``second`` is added.
    assert manifest.notify("tests")
    assert list(manifest._queue) == [second]


def test_notify_exact_signature_queues_one() -> None:
    manifest, first, _ = _parametrized_manifest()

    assert manifest.notify("tests(django='1.9')")
    assert list(manifest._queue) == [first]


def test_notify_missing_prerequisite_does_not_change_queue() -> None:
    config = create_mock_config()
    pending = Func(lambda _: None)
    target = Func(lambda _: None, requires=["missing"])
    manifest = Manifest({"pending": pending, "target": target}, config)
    manifest.filter_by_name(("pending",))

    with pytest.raises(ValueError, match="Session not found: missing"):
        manifest.notify("target")

    assert [s.name for s in manifest] == ["pending"]


def test_notify_posargs_for_queued_prerequisite() -> None:
    config = create_mock_config()
    collect = Func(lambda _: None)
    publish = Func(lambda _: None, requires=["collect"])
    manifest = Manifest({"collect": collect, "publish": publish}, config)
    manifest.filter_by_name(())

    assert manifest.notify("publish", posargs=["--upload"])
    assert manifest["collect"].posargs == config.posargs

    # Already queued as a prerequisite, but this is its first explicit notify.
    assert not manifest.notify("collect", posargs=["--fast"])
    assert manifest["collect"].posargs == ["--fast"]
    assert manifest["publish"].posargs == ["--upload"]
    assert [s.name for s in manifest._queue] == ["collect", "publish"]

    # Later notifications have no effect.
    assert not manifest.notify("collect", posargs=["--slow"])
    assert manifest["collect"].posargs == ["--fast"]


def test_notify_posargs_ignored_after_prerequisite_ran() -> None:
    config = create_mock_config()
    collect = Func(lambda _: None)
    publish = Func(lambda _: None, requires=["collect"])
    manifest = Manifest({"collect": collect, "publish": publish}, config)
    manifest.filter_by_name(())

    assert manifest.notify("publish")
    ran = next(manifest)
    assert ran.name == "collect"
    assert not manifest.notify("collect", posargs=["--fast"])
    assert ran.posargs == config.posargs


def test_notify_error() -> None:
    manifest = Manifest({}, create_mock_config())
    with pytest.raises(ValueError, match="Session does_not_exist not found"):
        manifest.notify("does_not_exist")


def test_add_session_idempotent() -> None:
    manifest = Manifest({}, create_mock_config())
    session_func = mock.Mock(spec=(), python=None, venv_backend=None)
    for session in manifest.make_session("my_session", session_func):
        manifest.add_session(session)
        manifest.add_session(session)
    assert len(manifest) == 1


def test_null_session_function() -> None:
    session = mock.Mock(spec=("skip",))
    _null_session_func_(session)
    assert session.skip.called


def test_keyword_locals_length() -> None:
    kw = KeywordLocals({"foo", "bar"})
    assert len(kw) == 2


def test_keyword_locals_iter() -> None:
    values = ["bar", "foo"]
    kw = KeywordLocals(values)
    assert sorted(kw) == values


def test_no_venv_backend_but_some_pythons() -> None:
    manifest = Manifest({}, create_mock_config())

    # Define a session and add it to the manifest.
    def my_session_raw(session: nox.Session) -> None:
        pass

    my_session = typing.cast("Func", my_session_raw)

    # the session sets "no venv backend" but declares some pythons
    my_session.python = ["3.7", "3.8"]
    my_session.venv_backend = "none"
    my_session.should_warn = {}

    sessions = manifest.make_session("my_session", my_session)

    # check that the pythons were correctly removed (a log warning is also emitted)
    assert sessions[0].func.python is False
    assert sessions[0].func.should_warn == {WARN_PYTHONS_IGNORED: ["3.7", "3.8"]}


def test_add_dependencies_parent_signature_with_braces() -> None:
    manifest = Manifest({}, create_mock_config())

    @nox.parametrize("opts", [{"a": 1}])
    def tests(session: nox.Session, opts: dict[str, int]) -> None:
        pass

    def c(session: nox.Session) -> None:
        pass

    for session in manifest.make_session("tests", Func(tests)):
        manifest.add_session(session)
    for session in manifest.make_session("c", Func(c, requires=["tests"])):
        manifest.add_session(session)

    manifest.filter_by_name(["c"])
    manifest.add_dependencies()

    assert [session.friendly_name for session in manifest._queue] == [
        "tests(opts={'a': 1})",
        "c",
    ]
