"""JSON Pointer and JSON Patch semantics."""

from __future__ import annotations

import pytest

from custom_components.mcp_bridge.errors import InvalidInput
from custom_components.mcp_bridge.json_patch import (
    apply_patch,
    format_pointer,
    parse_pointer,
    resolve,
)


def patched(document, *operations):
    return apply_patch(document, list(operations)).document


def test_pointer_escapes_round_trip():
    document = {"a/b": {"m~n": [1, 2]}, "": 3}
    assert resolve(document, parse_pointer("/a~1b/m~0n/1")) == 2
    assert resolve(document, parse_pointer("/")) == 3
    assert resolve(document, parse_pointer("")) is document
    assert format_pointer(("a/b", "m~n", "1")) == "/a~1b/m~0n/1"


@pytest.mark.parametrize("pointer", ["a", "/a~2", "/list/01", "/list/-1", "/list/-", "/list/2", "/x", 3])
def test_bad_pointers(pointer):
    with pytest.raises(InvalidInput):
        resolve({"list": [1, 2]}, parse_pointer(pointer))


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ({"op": "add", "path": "/l/1", "value": 9}, {"l": [1, 9, 2], "d": {"k": 1}}),
        ({"op": "add", "path": "/l/2", "value": 9}, {"l": [1, 2, 9], "d": {"k": 1}}),
        ({"op": "add", "path": "/l/-", "value": None}, {"l": [1, 2, None], "d": {"k": 1}}),
        ({"op": "add", "path": "/d/k", "value": 2}, {"l": [1, 2], "d": {"k": 2}}),
        ({"op": "remove", "path": "/l/0"}, {"l": [2], "d": {"k": 1}}),
        ({"op": "replace", "path": "/l/0", "value": 7}, {"l": [7, 2], "d": {"k": 1}}),
        ({"op": "move", "from": "/l/0", "path": "/l/1"}, {"l": [2, 1], "d": {"k": 1}}),
        ({"op": "move", "from": "/d/k", "path": "/l/0"}, {"l": [1, 1, 2], "d": {}}),
        ({"op": "test", "path": "/l", "value": [1, 2.0]}, {"l": [1, 2], "d": {"k": 1}}),
        ({"op": "replace", "path": "", "value": {}}, {}),
    ],
)
def test_operations(operation, expected):
    document = {"l": [1, 2], "d": {"k": 1}}
    assert patched(document, operation) == expected
    assert document == {"l": [1, 2], "d": {"k": 1}}


@pytest.mark.parametrize(
    "operation",
    [
        {"op": "add", "path": "/l/3", "value": 1},
        {"op": "add", "path": "/nope/x", "value": 1},
        {"op": "add", "path": "/l/0"},
        {"op": "replace", "path": "/nope", "value": 1},
        {"op": "remove", "path": "/l/-"},
        {"op": "remove", "path": ""},
        {"op": "move", "path": "/l/0"},
        {"op": "move", "from": "/d", "path": "/d/k"},
        {"op": "test", "path": "/l/0", "value": True},
        {"op": "copy", "from": "/l", "path": "/m"},
        {"op": "add", "value": 1},
        "remove",
    ],
)
def test_invalid_operations(operation):
    with pytest.raises(InvalidInput, match=r"operations\[0\]"):
        patched({"l": [1, 2], "d": {"k": 1}}, operation)


def test_changed_paths_follow_later_operations():
    result = apply_patch(
        {"l": [{"n": 0}, {"n": 1}, {"n": 2}]},
        [
            {"op": "replace", "path": "/l/2/n", "value": 20},
            {"op": "add", "path": "/l/0", "value": {"n": "new"}},
            {"op": "remove", "path": "/l/1"},
            {"op": "move", "from": "/l/2", "path": "/l/0"},
        ],
    )
    assert result.document == {"l": [{"n": 20}, {"n": "new"}, {"n": 1}]}
    changed = {format_pointer(t): resolve(result.document, t) for t in result.changed}
    assert changed == {"/l/0": {"n": 20}, "/l/0/n": 20, "/l/1": {"n": "new"}}


def test_added_value_is_not_shared():
    value = {"cards": []}
    result = patched(
        {"l": []},
        {"op": "add", "path": "/l/-", "value": value},
        {"op": "add", "path": "/l/-", "value": value},
        {"op": "add", "path": "/l/0/cards/-", "value": 1},
    )
    assert result == {"l": [{"cards": [1]}, {"cards": []}]}
    assert value == {"cards": []}
