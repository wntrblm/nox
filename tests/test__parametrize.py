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

from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest

import nox
from nox import _decorators, _parametrize, parametrize, session

if TYPE_CHECKING:
    from collections.abc import Iterable


@pytest.mark.parametrize(
    ("param", "other", "expected"),
    [
        (_parametrize.Param(1, 2), _parametrize.Param(1, 2), True),
        (_parametrize.Param(1, 2, id="a"), _parametrize.Param(1, 2, id="a"), True),
        (_parametrize.Param(1, 3), _parametrize.Param(1, 2), False),
        (_parametrize.Param(1, 2, arg_names=("a", "b")), {"a": 1, "b": 2}, True),
    ],
)
def test_param_eq(
    param: _parametrize.Param,
    other: _parametrize.Param | dict[str, int],
    expected: bool,
) -> None:
    assert (param == other) is expected


def test_param_eq_fail() -> None:
    assert _parametrize.Param() != "a"


def test_parametrize_decorator_one() -> None:
    def f() -> None:
        pass

    # A raw int is supported, but not part of the typed API.
    _parametrize.parametrize_decorator("abc", 1)(f)  # type: ignore[arg-type]

    assert f.parametrize == [_parametrize.Param(1, arg_names=("abc",))]  # type: ignore[attr-defined]


def test_parametrize_decorator_one_param() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", _parametrize.Param(1))(f)

    assert f.parametrize == [_parametrize.Param(1, arg_names=("abc",))]  # type: ignore[attr-defined]


@pytest.mark.parametrize("as_list", [False, True])
def test_parametrize_reuses_param_between_sessions(as_list: bool) -> None:
    value = object()
    param = nox.param(value, id="shared", tags=["sample"])
    values = [param] if as_list else param
    received: list[tuple[nox.Session, object]] = []

    @session
    @parametrize("left", values, ids=["outer"], tags=[["outer"]])
    def first(session: nox.Session, left: object) -> None:
        received.append((session, left))

    @session
    @parametrize("right", values)
    def second(session: nox.Session, right: object) -> None:
        received.append((session, right))

    for function in (first, second):
        calls = _decorators.Call.generate_calls(function, function.parametrize)
        assert len(calls) == 1
        assert calls[0].session_signature == "(shared)"
        assert calls[0].tags == ["sample"]
        calls[0](mock.sentinel.session)

    assert received == [(mock.sentinel.session, value)] * 2
    assert param.arg_names == ()
    assert param.id == "shared"
    assert param.tags == ["sample"]


@pytest.mark.parametrize("as_list", [False, True])
def test_parametrize_reuses_param_in_stacked_decorators(as_list: bool) -> None:
    value = object()
    param = nox.param(value, tags=["sample"])
    values = [param] if as_list else param
    received: list[tuple[nox.Session, object, object]] = []

    @session
    @parametrize("left", values)
    @parametrize("right", values)
    def f(session: nox.Session, left: object, right: object) -> None:
        received.append((session, left, right))

    calls = _decorators.Call.generate_calls(f, f.parametrize)
    assert len(calls) == 1
    assert calls[0].call_spec == {"right": value, "left": value}
    assert calls[0].tags == ["sample", "sample"]
    calls[0](mock.sentinel.session)
    assert received == [(mock.sentinel.session, value, value)]
    assert param.arg_names == ()
    assert param.id is None
    assert param.tags == ["sample"]


@pytest.mark.parametrize("as_list", [False, True])
def test_parametrize_reuses_multi_argument_param(as_list: bool) -> None:
    param = nox.param("value", 42)
    values = [param] if as_list else param
    received: list[tuple[nox.Session, str, int]] = []

    @session
    @parametrize("left, count", values)
    def first(session: nox.Session, left: str, count: int) -> None:
        received.append((session, left, count))

    @session
    @parametrize("right, number", values)
    def second(session: nox.Session, right: str, number: int) -> None:
        received.append((session, right, number))

    for function in (first, second):
        calls = _decorators.Call.generate_calls(function, function.parametrize)
        assert len(calls) == 1
        calls[0](mock.sentinel.session)

    assert received == [(mock.sentinel.session, "value", 42)] * 2
    assert param.arg_names == ()


def test_parametrize_decorator_one_with_args() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", [1, 2, 3])(f)

    assert f.parametrize == [{"abc": 1}, {"abc": 2}, {"abc": 3}]  # type: ignore[attr-defined]


def test_parametrize_decorator_param() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator(["abc", "def"], _parametrize.Param(1))(f)

    assert f.parametrize == [_parametrize.Param(1, arg_names=("abc", "def"))]  # type: ignore[attr-defined]


def test_parametrize_decorator_id_list() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", [1, 2, 3], ids=["a", "b", "c"])(f)

    arg_names = ("abc",)
    assert f.parametrize == [  # type: ignore[attr-defined]
        _parametrize.Param(1, arg_names=arg_names, id="a"),
        _parametrize.Param(2, arg_names=arg_names, id="b"),
        _parametrize.Param(3, arg_names=arg_names, id="c"),
    ]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"ids": ["a", "b", "c"]},
            "parametrize has more ids or tags than parameter sets",
        ),
        (
            {"tags": [["a"], ["b"], ["c"]]},
            "parametrize has more ids or tags than parameter sets",
        ),
    ],
)
def test_parametrize_decorator_extra_ids_or_tags(
    kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _parametrize.parametrize_decorator("abc", [1, 2], **kwargs)


def test_parametrize_decorator_multiple_args_as_list() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator(["abc", "def"], [("a", 1), ("b", 2), ("c", 3)])(
        f
    )

    assert f.parametrize == [  # type: ignore[attr-defined]
        {"abc": "a", "def": 1},
        {"abc": "b", "def": 2},
        {"abc": "c", "def": 3},
    ]


def test_parametrize_decorator_multiple_args_as_string() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc, def", [("a", 1), ("b", 2), ("c", 3)])(f)

    assert f.parametrize == [  # type: ignore[attr-defined]
        {"abc": "a", "def": 1},
        {"abc": "b", "def": 2},
        {"abc": "c", "def": 3},
    ]


def test_parametrize_decorator_mixed_params() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator(
        "abc, def", [(1, 2), _parametrize.Param(3, 4, id="b"), _parametrize.Param(5, 6)]
    )(f)

    arg_names = ("abc", "def")
    assert f.parametrize == [  # type: ignore[attr-defined]
        _parametrize.Param(1, 2, arg_names=arg_names),
        _parametrize.Param(3, 4, arg_names=arg_names, id="b"),
        _parametrize.Param(5, 6, arg_names=arg_names),
    ]


def test_parametrize_decorator_stack() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", [1, 2, 3])(f)
    _parametrize.parametrize_decorator("def", ["a", "b"])(f)

    assert f.parametrize == [  # type: ignore[attr-defined]
        {"abc": 1, "def": "a"},
        {"abc": 2, "def": "a"},
        {"abc": 3, "def": "a"},
        {"abc": 1, "def": "b"},
        {"abc": 2, "def": "b"},
        {"abc": 3, "def": "b"},
    ]


def test_parametrize_decorator_multiple_and_stack() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc, def", [(1, "a"), (2, "b")])(f)
    _parametrize.parametrize_decorator("foo", ["bar", "baz"])(f)

    assert f.parametrize == [  # type: ignore[attr-defined]
        {"abc": 1, "def": "a", "foo": "bar"},
        {"abc": 2, "def": "b", "foo": "bar"},
        {"abc": 1, "def": "a", "foo": "baz"},
        {"abc": 2, "def": "b", "foo": "baz"},
    ]


def test_parametrize_decorator_stack_with_empty_inner() -> None:
    # An empty @parametrize stacked *under* a non-empty one must make the
    # Cartesian product empty (a do-nothing placeholder session), not silently
    # drop its own dimension and yield sessions missing that argument.
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", [])(f)
    _parametrize.parametrize_decorator("def", ["a", "b"])(f)

    assert f.parametrize == []  # type: ignore[attr-defined]


def test_parametrize_decorator_stack_with_empty_outer() -> None:
    # The same, with the empty @parametrize on top (already worked, pinned here
    # to keep the two orderings symmetric).
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", [1, 2, 3])(f)
    _parametrize.parametrize_decorator("def", [])(f)

    assert f.parametrize == []  # type: ignore[attr-defined]


def test_generate_calls_simple() -> None:
    f = mock.Mock(should_warn={}, tags=[])
    f.__name__ = "f"
    f._requires = None
    f.some_prop = 42

    arg_names = ("abc",)
    call_specs = [
        _parametrize.Param(1, arg_names=arg_names),
        _parametrize.Param(2, arg_names=arg_names),
        _parametrize.Param(3, arg_names=arg_names),
    ]

    calls = _decorators.Call.generate_calls(f, call_specs)

    assert len(calls) == 3
    assert calls[0].session_signature == "(abc=1)"
    assert calls[1].session_signature == "(abc=2)"
    assert calls[2].session_signature == "(abc=3)"

    calls[0]()
    f.assert_called_with(abc=1)
    calls[1]()
    f.assert_called_with(abc=2)
    calls[2]()
    f.assert_called_with(abc=3)

    # Make sure wrapping was done correctly.
    for call in calls:
        assert call.some_prop == 42  # type: ignore[attr-defined]
        assert call.__name__ == "f"


def test_generate_calls_multiple_args() -> None:
    f = mock.Mock(should_warn=None, tags=[])
    f.__name__ = "f"
    f._requires = None

    arg_names = ("foo", "abc")
    call_specs = [
        _parametrize.Param("a", 1, arg_names=arg_names),
        _parametrize.Param("b", 2, arg_names=arg_names),
        _parametrize.Param("c", 3, arg_names=arg_names),
    ]

    calls = _decorators.Call.generate_calls(f, call_specs)

    assert len(calls) == 3
    assert calls[0].session_signature == "(foo='a', abc=1)"
    assert calls[1].session_signature == "(foo='b', abc=2)"
    assert calls[2].session_signature == "(foo='c', abc=3)"

    calls[0]()
    f.assert_called_with(abc=1, foo="a")
    calls[1]()
    f.assert_called_with(abc=2, foo="b")
    calls[2]()
    f.assert_called_with(abc=3, foo="c")


def test_generate_calls_ids() -> None:
    f = mock.Mock(should_warn={}, tags=[])
    f.__name__ = "f"
    f._requires = None

    arg_names = ("foo",)
    call_specs = [
        _parametrize.Param(1, arg_names=arg_names, id="a"),
        _parametrize.Param(2, arg_names=arg_names, id="b"),
    ]

    calls = _decorators.Call.generate_calls(f, call_specs)

    assert len(calls) == 2
    assert calls[0].session_signature == "(a)"
    assert calls[1].session_signature == "(b)"

    calls[0]()
    f.assert_called_with(foo=1)
    calls[1]()
    f.assert_called_with(foo=2)


def test_generate_calls_tags() -> None:
    f = mock.Mock(should_warn={}, tags=[], _requires=[])
    f.__name__ = "f"

    arg_names = ("foo",)
    call_specs = [
        _parametrize.Param(1, arg_names=arg_names, tags=["tag3"]),
        _parametrize.Param(1, arg_names=arg_names),
        _parametrize.Param(2, arg_names=arg_names, tags=["tag4", "tag5"]),
    ]

    calls = _decorators.Call.generate_calls(f, call_specs)

    assert len(calls) == 3
    assert calls[0].tags == ["tag3"]
    assert calls[1].tags == []
    assert calls[2].tags == ["tag4", "tag5"]


def test_generate_calls_merge_tags() -> None:
    f = mock.Mock(should_warn={}, tags=["tag1", "tag2"], _requires=[])
    f.__name__ = "f"

    arg_names = ("foo",)
    call_specs = [
        _parametrize.Param(1, arg_names=arg_names, tags=["tag3"]),
        _parametrize.Param(1, arg_names=arg_names),
        _parametrize.Param(2, arg_names=arg_names, tags=["tag4", "tag5"]),
    ]

    calls = _decorators.Call.generate_calls(f, call_specs)

    assert len(calls) == 3
    assert calls[0].tags == ["tag1", "tag2", "tag3"]
    assert calls[1].tags == ["tag1", "tag2"]
    assert calls[2].tags == ["tag1", "tag2", "tag4", "tag5"]


def test_generate_calls_session_python() -> None:
    called_with = []

    @session
    @parametrize("python,dependency", [("3.8", "0.9"), ("3.9", "0.9"), ("3.9", "1.0")])
    def f(session: nox.Session, dependency: str) -> None:
        called_with.append((session, dependency))

    calls = _decorators.Call.generate_calls(f, f.parametrize)

    assert len(calls) == 3

    assert calls[0].python == "3.8"
    assert calls[1].python == "3.9"
    assert calls[2].python == "3.9"

    assert calls[0].session_signature == "(python='3.8', dependency='0.9')"
    assert calls[1].session_signature == "(python='3.9', dependency='0.9')"
    assert calls[2].session_signature == "(python='3.9', dependency='1.0')"

    session_ = ()

    calls[0](session_)
    calls[1](session_)
    calls[2](session_)

    assert len(called_with) == 3

    assert called_with[0] == (session_, "0.9")  # type: ignore[comparison-overlap]
    assert called_with[1] == (session_, "0.9")  # type: ignore[unreachable]
    assert called_with[2] == (session_, "1.0")


def test_generate_calls_python_compatibility() -> None:
    called_with = []

    @session
    @parametrize("python,dependency", [("3.8", "0.9"), ("3.9", "0.9"), ("3.9", "1.0")])
    def f(session: nox.Session, python: str, dependency: str) -> None:
        called_with.append((session, python, dependency))

    calls = _decorators.Call.generate_calls(f, f.parametrize)

    assert len(calls) == 3

    assert calls[0].python is None
    assert calls[1].python is None
    assert calls[2].python is None

    assert calls[0].session_signature == "(python='3.8', dependency='0.9')"
    assert calls[1].session_signature == "(python='3.9', dependency='0.9')"
    assert calls[2].session_signature == "(python='3.9', dependency='1.0')"

    session_ = ()

    calls[0](session_)
    calls[1](session_)
    calls[2](session_)

    assert len(called_with) == 3

    assert called_with[0] == (session_, "3.8", "0.9")  # type: ignore[comparison-overlap]
    assert called_with[1] == (session_, "3.9", "0.9")  # type: ignore[unreachable]
    assert called_with[2] == (session_, "3.9", "1.0")


@pytest.mark.parametrize("values", [range(3), iter([0, 1, 2]), (n for n in range(3))])
def test_parametrize_single_argument_iterable(values: Iterable[int]) -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", values)(f)

    assert f.parametrize == [{"abc": 0}, {"abc": 1}, {"abc": 2}]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "value",
    ["3.12", b"ab", bytearray(b"ab"), {"FOO": "1", "BAR": "2"}, {"a", "b"}, 7],
)
def test_parametrize_single_argument_single_value(value: Any) -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator("abc", value)(f)

    assert f.parametrize == [{"abc": value}]  # type: ignore[attr-defined]


def test_requires_py_matches_python_function_argument() -> None:
    def f(session: nox.Session, python: str) -> None:
        pass

    func = _decorators.Func(f, requires=["build-{python}", "build-{py}"])
    param = _parametrize.Param("3.11", arg_names=("python",))

    assert _decorators.Call(func, param).requires == ["build-3.11", "build-3.11"]


def test_requires_python_prefers_session_python() -> None:
    def f(session: nox.Session, python: str) -> None:
        pass

    func = _decorators.Func(f, python="3.12", requires=["build-{python}"])
    param = _parametrize.Param("a", arg_names=("python",))

    assert _decorators.Call(func, param).requires == ["build-3.12"]


def test_parametrize_decorator_param_with_ids_and_tags() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator(
        "abc",
        [_parametrize.Param(1), 2],
        ids=["custom", "two"],
        tags=[["fast"], ["slow"]],
    )(f)

    assert f.parametrize == [  # type: ignore[attr-defined]
        _parametrize.Param(1, arg_names=("abc",), id="custom", tags=["fast"]),
        _parametrize.Param(2, arg_names=("abc",), id="two", tags=["slow"]),
    ]


def test_parametrize_decorator_param_own_id_and_tags_win() -> None:
    def f() -> None:
        pass

    _parametrize.parametrize_decorator(
        "abc",
        [_parametrize.Param(1, id="own", tags=["own"])],
        ids=["outer"],
        tags=[["outer"]],
    )(f)

    assert f.parametrize == [  # type: ignore[attr-defined]
        _parametrize.Param(1, arg_names=("abc",), id="own", tags=["own"]),
    ]


def test_parametrize_decorator_param_explicit_empty_tags_win() -> None:
    def f() -> None:
        pass

    param = _parametrize.Param(1, tags=[])
    _parametrize.parametrize_decorator(
        "abc",
        [param, param.copy(), _parametrize.Param(2).copy()],
        tags=[["fast"], ["fast"], ["slow"]],
    )(f)

    assert [p.tags for p in f.parametrize] == [[], [], ["slow"]]  # type: ignore[attr-defined]
