"""Find what uses an entity, across everything that can be edited here."""

from __future__ import annotations

from typing import Any

from homeassistant.core import valid_entity_id
from homeassistant.helpers import entity_registry as er

from ..config_utils import find_text
from ..const import (
    CONF_TOOL_GROUPS,
    DEFAULT_TOOL_GROUPS,
    GROUP_AUTOMATION,
    GROUP_DASHBOARD,
    GROUP_INTEGRATIONS,
    GROUP_REGISTRY,
    GROUP_SCENE,
    GROUP_SCRIPT,
)
from ..context import ToolContext
from ..dashboard_store import DashboardStore
from ..errors import InvalidInput, MCPBridgeError
from ..registry import require, tool
from ..schema import PAGING, schema, string
from ..yaml_store import automation_store, scene_store, script_store

#: Locations listed per hit; `match_count` always has the full number.
MAX_MATCHES = 10

#: Kind -> (tool group, store, platform of the entities in the registry).
YAML_KINDS = {
    "automation": (GROUP_AUTOMATION, automation_store, "automation"),
    "script": (GROUP_SCRIPT, script_store, "script"),
    "scene": (GROUP_SCENE, scene_store, "homeassistant"),
}
#: What Home Assistant's own search adds, and the tool group it belongs to.
RELATED_KINDS = {
    "automation": GROUP_AUTOMATION,
    "script": GROUP_SCRIPT,
    "scene": GROUP_SCENE,
    "group": GROUP_REGISTRY,
    "person": GROUP_REGISTRY,
}


@tool(
    name="find_references",
    group=GROUP_REGISTRY,
    title="Find references",
    description="""
Everything that uses an entity: automations, scripts, scenes, dashboards, groups, persons
and the options of integrations such as template or group helpers. Call this before
renaming an entity or deleting a helper, script or scene, and fix what it finds.

`matches` are JSON Pointers into the config of the hit, ready for `path` of get_automation,
get_script, get_scene and get_dashboard_config and for the matching patch tools. A complete
entity id only matches itself; any other text matches as a case-insensitive substring.

Not covered: templates and packages in configuration.yaml, ESPHome devices and add-ons such
as Node-RED. `not_searched` lists what this server's settings or an error kept out.
""",
    input_schema=schema(
        {"query": string("An entity id, or any text such as a device id."), **PAGING},
        ["query"],
    ),
    admin=True,
)
async def find_references(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Find references to an entity or a text."""
    (query,) = require(args, "query")
    context.check_admin()
    if not isinstance(query, str) or not query.strip():
        raise InvalidInput("`query` must be an entity id or a text")
    query = query.strip()
    groups = set(context.options.get(CONF_TOOL_GROUPS, DEFAULT_TOOL_GROUPS))
    hits: list[dict[str, Any]] = []
    not_searched: list[str] = []

    def record(kind: str, config: Any, **identity: Any) -> None:
        if matches := find_text(config, query):
            hits.append(
                {
                    "kind": kind,
                    **identity,
                    "match_count": len(matches),
                    "matches": matches[:MAX_MATCHES],
                }
            )

    registry = er.async_get(context.hass)
    for kind, (group, store, platform) in YAML_KINDS.items():
        if group not in groups:
            not_searched.append(f"{kind}s (tool group disabled)")
            continue
        try:
            items = await store(context.hass).async_items()
        except Exception as err:  # noqa: BLE001 - one broken file must not hide the rest
            not_searched.append(f"{kind}s ({err})")
            continue
        for key, config in items:
            record(
                kind,
                config,
                id=key,
                entity_id=registry.async_get_entity_id(kind, platform, key),
                name=config.get("alias") or config.get("name"),
            )

    if GROUP_DASHBOARD in groups:
        for url_path in DashboardStore.url_paths(context):
            try:
                config = await DashboardStore.resolve(context, url_path).async_load()
            except MCPBridgeError as err:
                not_searched.append(f"dashboard {url_path} ({err})")
                continue
            record("dashboard", config, url_path=url_path)
    else:
        not_searched.append("dashboards (tool group disabled)")

    if GROUP_INTEGRATIONS in groups:
        for entry in context.hass.config_entries.async_entries():
            # Only where it matches is returned: options may hold secrets.
            record(
                "integration",
                dict(entry.options),
                id=entry.entry_id,
                domain=entry.domain,
                name=entry.title,
            )
    else:
        not_searched.append("integrations (tool group disabled)")

    if valid_entity_id(query):
        hits += await _related(context, query, groups, {hit.get("entity_id") for hit in hits})

    shown, page = context.page(hits, args)
    return {
        "query": query,
        "count": len(shown),
        **page,
        "references": shown,
        "not_searched": not_searched,
    }


async def _related(
    context: ToolContext, entity_id: str, groups: set[str], known: set[str | None]
) -> list[dict[str, Any]]:
    """What only Home Assistant's own search knows: groups, persons, YAML automations."""
    try:
        related = await context.ws.call(
            "search/related", {"item_type": "entity", "item_id": entity_id}
        )
    except MCPBridgeError:
        return []  # The search integration is not loaded.
    hits = []
    for kind, group in RELATED_KINDS.items():
        for found in sorted(related.get(kind, ())) if group in groups else ():
            if found in known or found == entity_id:
                continue
            state = context.hass.states.get(found)
            hits.append(
                {
                    "kind": kind,
                    "entity_id": found,
                    "name": state.name if state else None,
                    "note": "Reported by Home Assistant without an exact location. It may be "
                    "defined in configuration.yaml, or use the entity indirectly.",
                }
            )
    return hits
