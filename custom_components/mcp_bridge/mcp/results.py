"""Tool result wrappers for content that is not plain JSON."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from ..config_utils import compact
from ..errors import InvalidInput
from ..json_patch import format_pointer


@dataclass(slots=True)
class ImageResult:
    """An image returned to the client, e.g. a camera snapshot."""

    data: bytes
    mime_type: str = "image/jpeg"
    text: str | None = None

    def as_content(self) -> list[dict[str, Any]]:
        """MCP content blocks."""
        blocks: list[dict[str, Any]] = []
        if self.text:
            blocks.append({"type": "text", "text": self.text})
        blocks.append(
            {
                "type": "image",
                "data": base64.b64encode(self.data).decode(),
                "mimeType": self.mime_type,
            }
        )
        return blocks


@dataclass(slots=True)
class TextResult:
    """Plain text returned verbatim, without JSON encoding."""

    text: str
    structured: dict[str, Any] | None = None

    def as_content(self) -> list[dict[str, Any]]:
        """MCP content blocks."""
        return [{"type": "text", "text": self.text}]


@dataclass(slots=True)
class MultiResult:
    """Several content blocks at once."""

    blocks: list[dict[str, Any]] = field(default_factory=list)

    def as_content(self) -> list[dict[str, Any]]:
        """MCP content blocks."""
        return self.blocks


# Long answers ----------------------------------------------------------------
def _largest_parts(result: Any) -> str:
    """Where the bulk of a result is, as JSON Pointers with sizes."""
    parts: list[tuple[int, str]] = []

    def collect(node: Any, tokens: tuple[str, ...], depth: int) -> None:
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            here = (*tokens, str(key))
            parts.append((len(compact(value)), format_pointer(here)))
            if depth:
                collect(value, here, depth - 1)

    collect(result, (), 2)
    parts.sort(key=lambda part: -part[0])
    return ", ".join(f"{pointer} ({size})" for size, pointer in parts[:8])


def refuse_long(result: Any, max_chars: int, parameters: list[str]) -> None:
    """Raise if a read result is too long, telling the client how to ask for less."""
    size = len(compact(result))
    if size <= max_chars:
        return
    hint = (
        f"Narrow it down with this tool's parameters ({', '.join(parameters)})"
        if parameters
        else "The limit can be raised in the MCP Bridge options"
    )
    parts = _largest_parts(result)
    raise InvalidInput(
        f"The answer has {size} characters, more than the limit of {max_chars}. {hint}."
        + (f" Largest parts: {parts}." if parts else "")
    )


def shorten_long(result: Any, max_chars: int, parameters: list[str]) -> Any:
    """Leave the largest values out of the result of a call that changed something.

    It must not become an error: the client would take the change as failed.
    """
    size = len(compact(result))
    if size <= max_chars:
        return result
    note = "The call was carried out, but parts of its result were too long to return."
    if "path" in parameters:
        note += " If it only read something, repeat it with `path`."
    if not isinstance(result, dict):
        return {"note": note, "size": size}
    parts = _largest_parts(result)
    kept = dict(result)
    omitted: dict[str, int] = {}
    while kept and len(compact(kept)) > max_chars * 0.9:
        key = max(kept, key=lambda name: len(compact(kept[name])))
        omitted[str(key)] = len(compact(kept.pop(key)))
    return {**kept, "note": f"{note} Largest parts: {parts}.", "omitted": omitted}
