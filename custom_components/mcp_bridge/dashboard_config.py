"""Inspect a Lovelace config: outline it and search it.

Everything here works on plain JSON data. Custom cards can nest anything
anywhere, so nothing assumes a shape beyond what Home Assistant itself defines.
"""

from __future__ import annotations

from typing import Any

from .config_utils import text_matcher
from .json_patch import Tokens, format_pointer

#: Titles and names are for orientation only, so long ones are cut.
MAX_LABEL = 80
#: Matches listed per search hit; `match_count` always has the full number.
MAX_MATCHES = 10

#: Keys whose list items (or whose value) are cards, and what to call them.
_CONTAINER_KEYS = {
    "cards": "card",
    "card": "card",
    "badges": "badge",
    "elements": "element",
    "chips": "chip",
}


# Outline ---------------------------------------------------------------------
def _label(node: Any, *keys: str) -> str | None:
    """The first non-empty text among `keys`."""
    if not isinstance(node, dict):
        return None
    for key in keys:
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value if len(value) <= MAX_LABEL else f"{value[: MAX_LABEL - 1]}…"
    return None


def _list(node: Any, key: str) -> list[Any]:
    """A list member, or an empty list."""
    value = node.get(key) if isinstance(node, dict) else None
    return value if isinstance(value, list) else []


def _section_heading(section: Any) -> str | None:
    """A section's title: its own, or that of its first heading card."""
    if title := _label(section, "title"):
        return title
    for card in _list(section, "cards"):
        if isinstance(card, dict) and card.get("type") == "heading":
            if heading := _label(card, "heading"):
                return heading
    return None


def _strategy(node: Any) -> str | None:
    """The type of the strategy that generates this dashboard or view."""
    return _label(node.get("strategy"), "type") if isinstance(node, dict) else None


def outline(config: Any) -> dict[str, Any]:
    """The structure of a dashboard, without any card configuration."""
    views = []
    for index, view in enumerate(_list(config, "views")):
        pointer = f"/views/{index}"
        entry: dict[str, Any] = {
            "pointer": pointer,
            "title": _label(view, "title"),
            "path": _label(view, "path"),
        }
        if strategy := _strategy(view):
            entry["strategy"] = strategy
        for key in ("badges", "cards"):
            if items := _list(view, key):
                entry[key] = len(items)
        if sections := _list(view, "sections"):
            entry["sections"] = [
                {
                    "pointer": f"{pointer}/sections/{number}",
                    "heading": _section_heading(section),
                    "cards": len(_list(section, "cards")),
                }
                for number, section in enumerate(sections)
            ]
        views.append(entry)
    result: dict[str, Any] = {"views": views}
    if strategy := _strategy(config):
        result["strategy"] = strategy
    return result


# Search ----------------------------------------------------------------------
def _container_kind(tokens: Tokens, parent_kind: str) -> str | None:
    """What the value at `tokens` is, if it is something worth reporting."""
    if len(tokens) == 2 and tokens[0] == "views":
        return "view"
    if parent_kind == "view" and len(tokens) == 4 and tokens[2] == "sections":
        return "section"
    if tokens and tokens[-1] == "card":
        return "card"
    if len(tokens) > 1 and tokens[-1].isdecimal():
        return _CONTAINER_KEYS.get(tokens[-2])
    return None


def search(config: Any, query: str) -> list[dict[str, Any]]:
    """Every card, badge, section or view that mentions `query`.

    A match is reported on the innermost of them, together with the exact
    location of the matching values.
    """
    pattern, is_entity = text_matcher(query)
    hits: dict[Tokens, dict[str, Any]] = {}

    def record(tokens: Tokens, owner: tuple[Tokens, str, Any]) -> None:
        where, kind, node = owner
        hit = hits.get(where)
        if hit is None:
            hit = hits[where] = {
                "pointer": format_pointer(where),
                "kind": kind,
                "type": _label(node, "type"),
                "name": _section_heading(node)
                if kind == "section"
                else _label(node, "name", "title", "heading", "primary", "entity"),
                "match_count": 0,
                "matches": [],
            }
        hit["match_count"] += 1
        if len(hit["matches"]) < MAX_MATCHES:
            hit["matches"].append(format_pointer(tokens))

    def walk(node: Any, tokens: Tokens, owner: tuple[Tokens, str, Any]) -> None:
        # `card: {...}` is a card; `card: 3` or a list under that key is not.
        if kind := _container_kind(tokens, owner[1]):
            if isinstance(node, (dict, str)):
                owner = (tokens, kind, node)
        if isinstance(node, dict):
            for key, value in node.items():
                # Some custom cards key their options by entity id.
                if is_entity and pattern.search(key):
                    record((*tokens, key), owner)
                walk(value, (*tokens, key), owner)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, (*tokens, str(index)), owner)
        elif isinstance(node, str) and pattern.search(node):
            record(tokens, owner)

    walk(config, (), ((), "dashboard", config))
    return list(hits.values())
