"""JSON Pointer (RFC 6901) and JSON Patch (RFC 6902).

Home Assistant ships no JSON Patch library, and this integration has no
requirements of its own, so the small subset it needs lives here.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from .errors import InvalidInput

OPERATIONS = ("add", "remove", "replace", "move", "test")

_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]*")
_BAD_ESCAPE = re.compile(r"~(?![01])")

Tokens = tuple[str, ...]


# Pointers --------------------------------------------------------------------
def parse_pointer(pointer: Any) -> Tokens:
    """Split a JSON Pointer into its unescaped tokens."""
    if not isinstance(pointer, str):
        raise InvalidInput("A JSON Pointer must be a string, e.g. `/views/0/cards/2`")
    if pointer == "":
        return ()
    if not pointer.startswith("/"):
        raise InvalidInput(f"JSON Pointer {pointer!r} must start with `/`, e.g. `/views/0`")
    if _BAD_ESCAPE.search(pointer):
        raise InvalidInput(
            f"JSON Pointer {pointer!r} has an invalid escape; write `~` as `~0` and `/` as `~1`"
        )
    return tuple(
        token.replace("~1", "/").replace("~0", "~") for token in pointer[1:].split("/")
    )


def format_pointer(tokens: Tokens) -> str:
    """Join tokens into a JSON Pointer."""
    return "".join(f"/{str(t).replace('~', '~0').replace('/', '~1')}" for t in tokens)


def _index(items: list[Any], token: str, where: Tokens, *, insert: bool = False) -> int:
    """Resolve an array token to an index, which must be in range."""
    if insert and token == "-":
        return len(items)
    if not _ARRAY_INDEX.fullmatch(token):
        raise InvalidInput(
            f"{format_pointer(where) or 'the root'} is a list, so {token!r} is not a valid index"
        )
    index = int(token)
    if index >= len(items) + insert:
        raise InvalidInput(
            f"index {index} is out of range: {format_pointer(where) or 'the root'} "
            f"has {len(items)} items"
        )
    return index


def _child(node: Any, token: str, where: Tokens) -> Any:
    """One step down from `node`, which sits at `where`."""
    if isinstance(node, list):
        return node[_index(node, token, where)]
    if isinstance(node, dict):
        if token not in node:
            raise InvalidInput(f"{format_pointer((*where, token))} does not exist")
        return node[token]
    raise InvalidInput(
        f"{format_pointer((*where, token))} does not exist: its parent is not a container"
    )


def resolve(document: Any, tokens: Tokens) -> Any:
    """The value at a pointer."""
    node = document
    for depth, token in enumerate(tokens):
        node = _child(node, token, tokens[:depth])
    return node


# Patches ---------------------------------------------------------------------
def json_equal(left: Any, right: Any) -> bool:
    """Compare two JSON values. Unlike `==`, true is not equal to 1."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            json_equal(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(json_equal, left, right))
    return bool(left == right)


@dataclass(slots=True)
class PatchResult:
    """A patched document and what changed in it."""

    document: Any
    #: Added or replaced locations, valid in the patched document.
    changed: list[Tokens] = field(default_factory=list)
    #: Removed locations, as they were when the operation ran.
    removed: list[Tokens] = field(default_factory=list)

    # Operations --------------------------------------------------------------
    def insert(self, tokens: Tokens, value: Any) -> Tokens:
        """RFC 6902 `add`. Returns the location with `-` resolved."""
        if not tokens:
            self.document = value
            self._forget(())
            return ()
        where, token = tokens[:-1], tokens[-1]
        parent = resolve(self.document, where)
        if isinstance(parent, list):
            index = _index(parent, token, where, insert=True)
            parent.insert(index, value)
            self._shift(where, index, 1)
            return (*where, str(index))
        if isinstance(parent, dict):
            parent[token] = value
            self._forget(tokens)
            return tokens
        raise InvalidInput(f"{format_pointer(where)} is not a container")

    def delete(self, tokens: Tokens) -> Any:
        """RFC 6902 `remove`. Returns the removed value."""
        if not tokens:
            raise InvalidInput("the whole document cannot be removed")
        value = resolve(self.document, tokens)
        where, token = tokens[:-1], tokens[-1]
        parent = resolve(self.document, where)
        self._forget(tokens)
        if isinstance(parent, list):
            del parent[int(token)]
            self._shift(where, int(token) + 1, -1)
        else:
            del parent[token]
        return value

    def replace(self, tokens: Tokens, value: Any) -> None:
        """RFC 6902 `replace`."""
        resolve(self.document, tokens)
        self._forget(tokens)
        if not tokens:
            self.document = value
            return
        parent = resolve(self.document, tokens[:-1])
        parent[int(tokens[-1]) if isinstance(parent, list) else tokens[-1]] = value

    def move(self, source: Tokens, target: Tokens) -> Tokens:
        """RFC 6902 `move`. Returns the final location."""
        if source == target:
            resolve(self.document, source)
            return target
        if target[: len(source)] == source:
            raise InvalidInput("a value cannot be moved into itself")
        # Changes made inside the moved value travel with it.
        inside = [t[len(source) :] for t in self.changed if t[: len(source)] == source]
        final = self.insert(target, self.delete(source))
        self.changed.extend((*final, *rest) for rest in inside if rest)
        return final

    # Change tracking ---------------------------------------------------------
    def _forget(self, tokens: Tokens) -> None:
        """Drop recorded changes at or below a location that is being overwritten."""
        self.changed = [t for t in self.changed if t[: len(tokens)] != tokens]

    def _shift(self, where: Tokens, start: int, delta: int) -> None:
        """Follow list items that moved because of an insert or a removal."""
        depth = len(where)
        self.changed = [
            (*where, str(int(t[depth]) + delta), *t[depth + 1 :])
            if len(t) > depth and t[:depth] == where and int(t[depth]) >= start
            else t
            for t in self.changed
        ]


def _apply(result: PatchResult, operation: dict[str, Any]) -> None:
    """Apply one operation to `result`."""
    name = operation.get("op")
    if name not in OPERATIONS:
        raise InvalidInput(f"unsupported op {name!r}; use one of {', '.join(OPERATIONS)}")
    if "path" not in operation:
        raise InvalidInput("`path` is missing")
    path = parse_pointer(operation["path"])
    if name in ("add", "replace", "test") and "value" not in operation:
        raise InvalidInput("`value` is missing")

    if name == "add":
        final = result.insert(path, copy.deepcopy(operation["value"]))
        result.changed.append(final)
    elif name == "replace":
        result.replace(path, copy.deepcopy(operation["value"]))
        result.changed.append(path)
    elif name == "remove":
        result.delete(path)
        result.removed.append(path)
    elif name == "move":
        if "from" not in operation:
            raise InvalidInput("`from` is missing")
        source = parse_pointer(operation["from"])
        final = result.move(source, path)
        if source != path:
            result.removed.append(source)
            result.changed.append(final)
    elif not json_equal(resolve(result.document, path), operation["value"]):
        raise InvalidInput("the current value is not the tested value")


def apply_patch(document: Any, operations: Any) -> PatchResult:
    """Apply every operation to a copy of `document`, or raise and change nothing."""
    if not isinstance(operations, list) or not operations:
        raise InvalidInput(
            "`operations` must be a non-empty list of JSON Patch operations, e.g. "
            '[{"op": "add", "path": "/views/0/cards/-", "value": {...}}]'
        )
    result = PatchResult(copy.deepcopy(document))
    for number, operation in enumerate(operations):
        if not isinstance(operation, dict):
            raise InvalidInput(f"operations[{number}] must be an object. Nothing was saved.")
        try:
            _apply(result, operation)
        except InvalidInput as err:
            raise InvalidInput(
                f"operations[{number}] ({operation.get('op')} {operation.get('path')!r}) "
                f"failed: {err}. Nothing was saved."
            ) from err
    return result
