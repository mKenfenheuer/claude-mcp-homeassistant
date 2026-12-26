"""What every config editor here needs: hashing, conflict checks, entity references.

Works on plain data, whether it came from JSON storage or from a YAML file.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from homeassistant.core import split_entity_id, valid_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.json import json_bytes

from .errors import Conflict, InvalidInput
from .json_patch import Tokens, format_pointer

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

#: Keys that always hold entity ids.
_ENTITY_KEYS = frozenset({"entity", "entity_id", "entities", "camera_image"})
#: Keys whose values look like entity ids but name an action, trigger or condition.
_ACTION_KEYS = frozenset(
    {"action", "service", "perform_action", "trigger", "platform", "condition"}
)

_TEMPLATE_MARKERS = ("{{", "{%", "[[[")
_QUOTED_ENTITY = re.compile(r"""['"]([a-z0-9_]+\.[a-z0-9_]+)['"]""")
_STATES_ENTITY = re.compile(r"\bstates\.([a-z0-9_]+\.[a-z0-9_]+)")


# Serialising -----------------------------------------------------------------
def compact(value: Any) -> str:
    """Serialise the way answers are delivered to the client."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def config_hash(config: Any) -> str:
    """SHA-256 over the canonical form: sorted keys, no whitespace, UTF-8."""
    # YAML allows keys that are not strings, which cannot be sorted together.
    plain = json.loads(compact(config))
    text = json.dumps(plain, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(text.encode()).hexdigest()


def normalize(config: Any) -> Any:
    """A copy of `config` exactly as Home Assistant will store and return it.

    Raises for values Home Assistant cannot store. It would otherwise only fail
    after replacing the config in memory.
    """
    try:
        return json.loads(json_bytes(config))
    except (TypeError, ValueError) as err:
        raise InvalidInput(f"The config cannot be stored as JSON: {err}") from err


# Conflicts -------------------------------------------------------------------
def check_hash(current: Any, expected_hash: str | None, *, what: str, read_with: str) -> None:
    """Raise unless `current` is the version the client last read."""
    actual = None if current is None else config_hash(current)
    if expected_hash == actual:
        return
    if actual is None:
        raise Conflict(
            f"Conflict: the {what} has no stored configuration (any more), so "
            "`expected_hash` cannot match. Nothing was saved."
        )
    raise Conflict(
        f"Conflict: the {what} changed since you read it, so nothing was saved. "
        f"The current config_hash is {actual}. Read it again with {read_with} before "
        "retrying; pointers may have shifted."
    )


# Entity references -----------------------------------------------------------
def entity_references(
    node: Any, tokens: Tokens = (), key: str = ""
) -> Iterator[tuple[str, Tokens, bool]]:
    """Yield (entity id, location, certain) for everything that looks like one.

    `certain` is false when only the text's shape suggests an entity id, which is
    also true of a file name such as `floor.png`.
    """
    if isinstance(node, dict):
        for name, value in node.items():
            if isinstance(name, str) and valid_entity_id(name):
                yield name, (*tokens, name), False
            yield from entity_references(value, (*tokens, str(name)), str(name))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from entity_references(value, (*tokens, str(index)), key)
    elif isinstance(node, str):
        if any(marker in node for marker in _TEMPLATE_MARKERS):
            found = {*_QUOTED_ENTITY.findall(node), *_STATES_ENTITY.findall(node)}
            for entity_id in sorted(found):
                if valid_entity_id(entity_id):
                    yield entity_id, tokens, False
        elif key not in _ACTION_KEYS:
            for part in node.split(","):
                if valid_entity_id(part.strip()):
                    yield part.strip(), tokens, key in _ENTITY_KEYS


def missing_entity_warnings(hass: HomeAssistant, before: Any, after: Any) -> list[str]:
    """Warn about entity ids that `after` uses more often than `before` and do not exist."""
    known = Counter(entity_id for entity_id, _, _ in entity_references(before))
    added: dict[str, list[str]] = {}
    certain: set[str] = set()
    for entity_id, tokens, is_certain in entity_references(after):
        added.setdefault(entity_id, []).append(format_pointer(tokens))
        if is_certain:
            certain.add(entity_id)

    registry = er.async_get(hass)
    domains = {split_entity_id(entity_id)[0] for entity_id in registry.entities}
    domains.update(state.domain for state in hass.states.async_all())

    warnings = []
    for entity_id, pointers in added.items():
        if len(pointers) <= known[entity_id]:
            continue
        if hass.states.get(entity_id) or registry.async_get(entity_id):
            continue
        domain, object_id = split_entity_id(entity_id)
        if entity_id not in certain and (
            domain not in domains or hass.services.has_service(domain, object_id)
        ):
            continue
        shown = ", ".join(pointers[:3]) + (", ..." if len(pointers) > 3 else "")
        warnings.append(f"Entity {entity_id} does not exist (used at {shown})")
    return warnings


# Search ----------------------------------------------------------------------
def text_matcher(query: str) -> tuple[re.Pattern[str], bool]:
    """A pattern for `query`, and whether the query is an entity id.

    An entity id matches as a whole, so `light.desk` does not find `light.desk_2`.
    """
    if valid_entity_id(query):
        return re.compile(rf"(?<!\w){re.escape(query)}(?!\w)"), True
    return re.compile(re.escape(query), re.IGNORECASE), False


def find_text(node: Any, query: str) -> list[str]:
    """JSON Pointers of every value, and every entity id used as a key, matching `query`."""
    pattern, is_entity = text_matcher(query)
    found: list[str] = []

    def walk(value: Any, tokens: Tokens) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                here = (*tokens, str(key))
                if is_entity and pattern.search(str(key)):
                    found.append(format_pointer(here))
                walk(child, here)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                walk(child, (*tokens, str(index)))
        elif isinstance(value, str) and pattern.search(value):
            found.append(format_pointer(tokens))

    walk(node, ())
    return found
