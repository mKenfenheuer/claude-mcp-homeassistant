"""Tools for Home Assistant helper entities (input_*, counter, timer, schedule).

Helpers are storage collections, so they are created and edited through the same
WebSocket commands the UI uses and appear in Settings > Devices & services > Helpers.
"""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.helpers import entity_registry as er

from ..backups import BackupStore, without_config
from ..config_utils import check_hash, config_hash
from ..const import CONFIG_BACKUP_KEY, DOMAIN, GROUP_HELPERS
from ..context import ToolContext
from ..errors import InvalidInput, MCPBridgeError
from ..registry import require, tool
from ..schema import PAGING, enum, obj, schema, string
from .config_edit import EXPECTED_HASH

LOCKS_KEY = f"{DOMAIN}_helper_locks"

#: Helper domains that expose a storage collection over the WebSocket API.
HELPER_DOMAINS = (
    "input_boolean",
    "input_button",
    "input_datetime",
    "input_number",
    "input_select",
    "input_text",
    "counter",
    "timer",
    "schedule",
)

FIELD_HINTS = """
Required fields per type:
- input_boolean: name
- input_button: name
- input_text: name; optional min, max, pattern, mode (text|password)
- input_number: name, min, max; optional step, mode (box|slider), unit_of_measurement
- input_select: name, options (list of strings); optional initial
- input_datetime: name, and at least one of has_date / has_time
- counter: name; optional initial, minimum, maximum, step, restore
- timer: name; optional duration ("00:05:00"), restore
- schedule: name, plus monday..sunday as lists of {from, to}
All types also accept icon.
"""


@tool(
    name="list_helpers",
    group=GROUP_HELPERS,
    title="List helpers",
    description="""
Every helper entity grouped by type, with its stored config and `config_hash`. Only
helpers created through the UI or this API are editable; ones defined in
configuration.yaml are listed with `editable: false`.
""",
    input_schema=schema(
        {
            "domain": enum(
                "Only this helper type.", list(HELPER_DOMAINS)
            )
        }
    ),
)
async def list_helpers(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List helpers."""
    domains = [args["domain"]] if args.get("domain") else list(HELPER_DOMAINS)
    invalid = set(domains) - set(HELPER_DOMAINS)
    if invalid:
        raise InvalidInput(f"Not a helper domain: {', '.join(sorted(invalid))}")

    result: dict[str, Any] = {}
    for domain in domains:
        try:
            items = await context.ws.call(f"{domain}/list")
        except Exception:  # noqa: BLE001 - the integration may not be loaded
            continue
        stored = {str(item.get("id")): item for item in items or []}
        entries = []
        for state in context.hass.states.async_all(domain):
            if not context.exposure.is_exposed(state.entity_id):
                continue
            helper_id = _helper_id(context, state.entity_id)
            config = stored.get(helper_id)
            entries.append(
                {
                    "entity_id": state.entity_id,
                    "helper_id": helper_id,
                    "name": state.name,
                    "state": state.state,
                    "editable": config is not None,
                    "config": config,
                    "config_hash": None if config is None else config_hash(config),
                }
            )
        if entries:
            result[domain] = entries
    return {"helpers": result, "field_reference": FIELD_HINTS.strip()}


@tool(
    name="create_helper",
    group=GROUP_HELPERS,
    title="Create helper",
    description=f"""
Create a helper entity. Helpers are the usual way to give an automation state of
its own: a toggle to enable a feature, a number to hold a threshold, a timer, or a
schedule.

{FIELD_HINTS}
""",
    input_schema=schema(
        {
            "domain": enum("Which kind of helper to create.", list(HELPER_DOMAINS)),
            "config": obj("The helper's fields, as described above."),
            "name": string("Shorthand for config.name."),
        },
        ["domain"],
    ),
    write=True,
    admin=True,
)
async def create_helper(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Create a helper."""
    (domain,) = require(args, "domain")
    context.check_admin()
    if domain not in HELPER_DOMAINS:
        raise InvalidInput(f"Not a helper domain: {domain!r}")
    config = dict(args.get("config") or {})
    if name := args.get("name"):
        config.setdefault("name", name)
    if not config.get("name"):
        raise InvalidInput("`name` is required")

    created = await context.ws.call(f"{domain}/create", config)
    helper_id = str(created.get("id")) if isinstance(created, dict) else None
    return {
        "created": True,
        "domain": domain,
        "helper_id": helper_id,
        "entity_id": _entity_id(context, domain, helper_id) if helper_id else None,
        "config": created,
    }


@tool(
    name="update_helper",
    group=GROUP_HELPERS,
    title="Update helper",
    description="""
Change a helper's configuration. Pass the complete set of fields: a helper update
replaces the stored config, so omitted optional fields fall back to their defaults.
Start from the config in list_helpers and pass its `config_hash` as `expected_hash`.
The previous version is backed up; restore_helper brings it back.

To change only the current value instead, call the helper's service, e.g.
`input_number.set_value`.
""",
    input_schema=schema(
        {
            "entity_id": string("The helper entity, e.g. `input_number.threshold`."),
            "domain": enum("Helper type, if you pass helper_id instead.", list(HELPER_DOMAINS)),
            "helper_id": string("The helper's object id."),
            "config": obj("The new fields."),
            "expected_hash": EXPECTED_HASH,
        },
        ["config"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def update_helper(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Update a helper."""
    context.check_admin()
    domain, helper_id = _resolve_helper(context, args)
    config = {key: value for key, value in (args.get("config") or {}).items() if key != "id"}
    if not config:
        raise InvalidInput("`config` must not be empty")
    entity_id = _entity_id(context, domain, helper_id)
    context.check_control(entity_id)
    async with _lock(context, domain):
        current = await _stored(context, domain, helper_id)
        _check(current, args.get("expected_hash") or None)
        backup_id = await _backup(context, domain, current)
        updated = await context.ws.call(
            f"{domain}/update", {f"{domain}_id": helper_id, **config}
        )
    return {
        "updated": True,
        "entity_id": entity_id,
        "config_hash": config_hash(updated),
        "backup_id": backup_id,
        "config": updated,
        "previous_config": current,
    }


@tool(
    name="delete_helper",
    group=GROUP_HELPERS,
    title="Delete helper",
    description="""
Remove a helper. Anything referring to it - automations, scripts, dashboards,
templates - will break, so check with find_references first. The config is backed up;
restore_helper brings it back, but not the value the helper had.
""",
    input_schema=schema(
        {
            "entity_id": string("The helper entity to delete."),
            "domain": enum("Helper type, if you pass helper_id instead.", list(HELPER_DOMAINS)),
            "helper_id": string("The helper's object id."),
            "expected_hash": EXPECTED_HASH,
        }
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def delete_helper(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Delete a helper."""
    context.check_admin()
    domain, helper_id = _resolve_helper(context, args)
    entity_id = _entity_id(context, domain, helper_id)
    context.check_control(entity_id)
    async with _lock(context, domain):
        current = await _stored(context, domain, helper_id)
        _check(current, args.get("expected_hash") or None)
        backup_id = await _backup(context, domain, current)
        await context.ws.call(f"{domain}/delete", {f"{domain}_id": helper_id})
    return {
        "deleted": True,
        "entity_id": entity_id,
        "backup_id": backup_id,
        "deleted_config": current,
    }


@tool(
    name="restore_helper",
    group=GROUP_HELPERS,
    title="Restore helper",
    description="""
Bring back an earlier config of a helper, or a helper that was deleted. The last 10
versions replaced or deleted through this server are kept per helper; changes made in the
Home Assistant UI are not backed up.

Without `backup_id` this only lists the backups of one type, newest first. `current_hash`
is null for a helper that no longer exists.
""",
    input_schema=schema(
        {
            "domain": enum("The helper type.", list(HELPER_DOMAINS)),
            "backup_id": string("The backup to restore. Omit to list the backups."),
            "expected_hash": string(
                "The `current_hash` from the list. Required if the helper still exists. If it "
                "does not match, nothing is saved."
            ),
            **PAGING,
        },
        ["domain"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def restore_helper(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List the backups of a helper type, or restore one."""
    (domain,) = require(args, "domain")
    context.check_admin()
    if domain not in HELPER_DOMAINS:
        raise InvalidInput(f"Not a helper domain: {domain!r}")
    backups = await _backups(context, domain).async_list()
    backup_id = args.get("backup_id")
    if not backup_id:
        stored = await _all_stored(context, domain)
        listed = [
            {
                **without_config(backup),
                "current_hash": config_hash(stored[backup["item_id"]])
                if backup["item_id"] in stored
                else None,
            }
            for backup in backups
        ]
        shown, page = context.page(listed, args)
        return {"count": len(shown), **page, "backups": shown}

    backup = next((b for b in backups if b["backup_id"] == backup_id), None)
    if backup is None:
        raise InvalidInput(
            f"There is no {domain} backup {backup_id!r}. Call this tool without `backup_id` "
            "to list them."
        )
    helper_id = backup["item_id"]
    config = {key: value for key, value in backup["config"].items() if key != "id"}
    async with _lock(context, domain):
        current = (await _all_stored(context, domain)).get(helper_id)
        expected_hash = args.get("expected_hash") or None
        replaced = None
        if current is None:
            if expected_hash is not None:
                _check(current, expected_hash)
            # The id is derived from the name, which may have changed since the
            # helper was made. Creating it under its id keeps every reference valid.
            created = await context.ws.call(f"{domain}/create", {**config, "name": helper_id})
            if created["id"] != helper_id:
                await context.ws.call(f"{domain}/delete", {f"{domain}_id": created["id"]})
                raise MCPBridgeError(
                    f"The id {helper_id!r} is taken by another {domain}, so this helper cannot "
                    "be restored."
                )
        else:
            if expected_hash is None:
                raise InvalidInput(
                    "Missing required argument: 'expected_hash'. The list of backups returns it "
                    "as `current_hash`."
                )
            _check(current, expected_hash)
            replaced = await _backup(context, domain, current)
        restored = await context.ws.call(
            f"{domain}/update", {f"{domain}_id": helper_id, **config}
        )
    return {
        "restored": backup_id,
        "entity_id": _entity_id(context, domain, helper_id),
        "config_hash": config_hash(restored),
        "backup_id": replaced,
        "config": restored,
    }


# Stored configs --------------------------------------------------------------
def _lock(context: ToolContext, domain: str) -> asyncio.Lock:
    """Held from reading a helper's config until it is saved."""
    return context.hass.data.setdefault(LOCKS_KEY, {}).setdefault(domain, asyncio.Lock())


def _backups(context: ToolContext, domain: str) -> BackupStore:
    """The backups of one helper type."""
    return BackupStore(context.hass, f"{CONFIG_BACKUP_KEY}.{domain}")


async def _all_stored(context: ToolContext, domain: str) -> dict[str, dict[str, Any]]:
    """The stored config of every helper of one type, by helper id."""
    return {str(item["id"]): item for item in await context.ws.call(f"{domain}/list") or []}


async def _stored(context: ToolContext, domain: str, helper_id: str) -> dict[str, Any]:
    """The stored config of one helper."""
    config = (await _all_stored(context, domain)).get(helper_id)
    if config is None:
        raise InvalidInput(
            f"There is no editable {domain} with the id {helper_id!r}. Helpers defined in "
            "configuration.yaml can only be changed there. See list_helpers."
        )
    return config


async def _backup(context: ToolContext, domain: str, config: dict[str, Any]) -> str:
    """Back up a helper's config. Call with the lock held."""
    return await _backups(context, domain).async_add(
        config, item_id=str(config["id"]), name=config.get("name")
    )


def _check(current: Any, expected_hash: str | None) -> None:
    """Raise if the client passed a hash and it is not the current one."""
    if expected_hash is not None:
        check_hash(current, expected_hash, what="helper", read_with="list_helpers")


# References ------------------------------------------------------------------
def _helper_id(context: ToolContext, entity_id: str) -> str:
    """The id behind a helper entity, which stays the same when the entity is renamed."""
    entry = er.async_get(context.hass).async_get(entity_id)
    if entry is not None and entry.platform == entry.domain:
        return str(entry.unique_id)
    return entity_id.split(".", 1)[1]


def _entity_id(context: ToolContext, domain: str, helper_id: str) -> str:
    """The entity belonging to a helper id."""
    registry = er.async_get(context.hass)
    return registry.async_get_entity_id(domain, domain, helper_id) or f"{domain}.{helper_id}"


def _resolve_helper(context: ToolContext, args: dict[str, Any]) -> tuple[str, str]:
    """Resolve a helper reference to (domain, helper id)."""
    if entity_id := args.get("entity_id"):
        domain, _, object_id = str(entity_id).partition(".")
        if domain not in HELPER_DOMAINS or not object_id:
            raise InvalidInput(f"{entity_id} is not an editable helper entity")
        return domain, _helper_id(context, str(entity_id))
    domain = args.get("domain")
    helper_id = args.get("helper_id")
    if not domain or not helper_id:
        raise InvalidInput("Provide entity_id, or both domain and helper_id")
    if domain not in HELPER_DOMAINS:
        raise InvalidInput(f"Not a helper domain: {domain!r}")
    return str(domain), str(helper_id)
