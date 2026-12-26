"""Lovelace dashboard tools."""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.core import split_entity_id
from homeassistant.helpers import entity_registry as er

from ..const import DEFAULT_MAX_CHARS, GROUP_DASHBOARD
from ..context import ToolContext
from ..dashboard_config import (
    compact,
    config_hash,
    entity_references,
    normalize,
    outline,
    search,
)
from ..dashboard_store import DashboardStore, async_load_config, check_hash
from ..errors import InvalidInput, MCPBridgeError
from ..json_patch import apply_patch, format_pointer, parse_pointer, resolve
from ..mcp.results import TextResult
from ..registry import require, tool
from ..schema import anything, array, boolean, integer, obj, schema, string

URL_PATH = string("Which dashboard. Omit for the default one.")


def _flag(args: dict[str, Any], name: str) -> bool:
    """An optional boolean argument, false by default."""
    value = args.get(name)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise InvalidInput(f"`{name}` must be true or false")
    return value


@tool(
    name="list_dashboards",
    group=GROUP_DASHBOARD,
    title="List dashboards",
    description="""
Every Lovelace dashboard, plus the custom resources (JavaScript modules) that are
loaded. The default dashboard has no url_path; others are addressed by it.
""",
    input_schema=schema({}),
)
async def list_dashboards(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List dashboards."""
    result: dict[str, Any] = {}
    try:
        result["dashboards"] = await context.ws.call("lovelace/dashboards/list")
    except MCPBridgeError as err:
        raise MCPBridgeError(
            f"Could not list dashboards ({err}). The lovelace integration may be in YAML mode."
        ) from err
    try:
        result["resources"] = await context.ws.call("lovelace/resources")
    except MCPBridgeError:
        result["resources"] = []
    result["note"] = (
        "The default dashboard has url_path null. Pass url_path to get_dashboard_config "
        "for the others."
    )
    return result


@tool(
    name="get_dashboard_config",
    group=GROUP_DASHBOARD,
    title="Get dashboard config",
    description="""
The card configuration of a dashboard, whole or in part. Dashboards get large, so
work in this order:

1. `outline: true` for the structure: views and sections with their JSON Pointers.
2. `path` with such a pointer to read just that part. search_dashboard finds the
   pointer of a card by entity id or text.
3. patch_dashboard_config to change it, passing the `config_hash` returned here.

Without `path` and `outline` you get everything. A dashboard in YAML mode can be
read but not changed.
""",
    input_schema=schema(
        {
            "url_path": URL_PATH,
            "path": string(
                "JSON Pointer (RFC 6901) of the part to return, e.g. `/views/1/sections/3`."
            ),
            "outline": boolean(
                "Return only the structure: title and path per view, heading and card "
                "count per section, each with its JSON Pointer. Not together with `path`."
            ),
            "max_chars": integer(
                "Fail instead of returning a longer answer. Default "
                f"{DEFAULT_MAX_CHARS} with `path` or `outline`, otherwise unlimited.",
                minimum=1,
            ),
        }
    ),
)
async def get_dashboard_config(context: ToolContext, args: dict[str, Any]) -> TextResult:
    """Read a dashboard config, or a part of it."""
    url_path = args.get("url_path")
    path = args.get("path")
    want_outline = _flag(args, "outline")
    max_chars = args.get("max_chars")
    if max_chars is None:
        if path is not None or want_outline:
            max_chars = DEFAULT_MAX_CHARS
    elif not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
        raise InvalidInput("`max_chars` must be a positive integer")
    if path is not None and want_outline:
        raise InvalidInput("Provide only one of: path, outline")
    tokens = parse_pointer(path) if path is not None else ()

    config = await async_load_config(context, url_path)
    if config is None:
        # A dashboard Home Assistant generates automatically has no stored config
        # until something saves one.
        return _compact_result(
            {
                "url_path": url_path,
                "config": None,
                "stored_config": False,
                "config_hash": None,
                "size": 0,
                "note": (
                    "This dashboard is auto-generated and has no stored configuration yet. "
                    "Saving a config with save_dashboard_config takes it over, and the "
                    "automatic layout is then gone - build on what the user already sees, "
                    "or create a separate dashboard instead."
                ),
            }
        )

    result: dict[str, Any] = {
        "url_path": url_path,
        "stored_config": True,
        "config_hash": config_hash(config),
    }
    if want_outline:
        part = result["outline"] = outline(config)
    else:
        if path is not None:
            result["path"] = path
        part = result["config"] = resolve(config, tokens)
    result["size"] = len(compact(part))

    answer = _compact_result(result)
    if max_chars is not None and len(answer.text) > max_chars:
        raise InvalidInput(
            f"The answer has {len(answer.text)} characters (the requested part alone "
            f"{result['size']}), more than max_chars ({max_chars}). Use `outline: true` to see "
            "the structure, then `path` to read a smaller part, or raise `max_chars`."
        )
    return answer


def _compact_result(result: dict[str, Any]) -> TextResult:
    """Return JSON without indentation, which would double a dashboard's length."""
    return TextResult(compact(result), structured=result)


@tool(
    name="search_dashboard",
    group=GROUP_DASHBOARD,
    title="Search dashboard",
    description="""
Find where a dashboard uses an entity or a text, without reading all of it. Covers
nested cards, badges, conditions, actions and templates.

Each hit is the innermost card, badge, section or view containing the match:
`pointer` addresses it for get_dashboard_config and patch_dashboard_config, and
`matches` lists the exact values. A complete entity id only matches itself
(`light.desk` does not find `light.desk_2`); any other text matches as a
case-insensitive substring.
""",
    input_schema=schema(
        {
            "url_path": URL_PATH,
            "query": string("An entity id, or any text."),
        },
        ["query"],
    ),
)
async def search_dashboard(context: ToolContext, args: dict[str, Any]) -> TextResult:
    """Search a dashboard."""
    (query,) = require(args, "query")
    if not isinstance(query, str) or not query.strip():
        raise InvalidInput("`query` must be an entity id or a text")
    dashboard = DashboardStore.resolve(context, args.get("url_path"))
    config = await dashboard.async_load()
    if config is None:
        raise InvalidInput("This dashboard is auto-generated and has no stored configuration")

    found = search(config, query.strip())
    hits: list[dict[str, Any]] = []
    size = 0
    for hit in context.limit(found):
        size += len(compact(hit))
        if size > DEFAULT_MAX_CHARS:
            break
        hits.append(hit)
    return _compact_result(
        {
            "url_path": args.get("url_path"),
            "config_hash": config_hash(config),
            "total": len(found),
            "truncated": len(hits) < len(found),
            "hits": hits,
        }
    )


def _missing_entity_warnings(context: ToolContext, before: Any, after: Any) -> list[str]:
    """Warn about entity ids that `after` uses more often than `before` and do not exist."""
    known = Counter(entity_id for entity_id, _, _ in entity_references(before))
    added: dict[str, list[str]] = {}
    certain: set[str] = set()
    for entity_id, tokens, is_certain in entity_references(after):
        added.setdefault(entity_id, []).append(format_pointer(tokens))
        if is_certain:
            certain.add(entity_id)

    registry = er.async_get(context.hass)
    domains = {split_entity_id(entity_id)[0] for entity_id in registry.entities}
    domains.update(state.domain for state in context.hass.states.async_all())

    warnings = []
    for entity_id, pointers in added.items():
        if len(pointers) <= known[entity_id]:
            continue
        if context.hass.states.get(entity_id) or registry.async_get(entity_id):
            continue
        domain, object_id = split_entity_id(entity_id)
        if entity_id not in certain and (
            domain not in domains or context.hass.services.has_service(domain, object_id)
        ):
            continue
        shown = ", ".join(pointers[:3]) + (", ..." if len(pointers) > 3 else "")
        warnings.append(f"Entity {entity_id} does not exist (used at {shown})")
    return warnings


def _preview(config: Any, paths: list[str]) -> list[dict[str, Any]]:
    """The new values at the changed paths, leaving out what would be too long."""
    preview = []
    budget = DEFAULT_MAX_CHARS
    for path in paths:
        value = resolve(config, parse_pointer(path))
        size = len(compact(value))
        if size <= budget:
            budget -= size
            preview.append({"path": path, "value": value})
        else:
            preview.append({"path": path, "size": size, "omitted": True})
    return preview


@tool(
    name="patch_dashboard_config",
    group=GROUP_DASHBOARD,
    title="Patch dashboard config",
    description="""
Change parts of a dashboard without sending the rest. This is the preferred way to
edit one: read the structure with get_dashboard_config and `outline`, then the part
you need with `path`, then patch it.

`operations` is a JSON Patch (RFC 6902), applied in order, all or nothing. Each
operation sees the result of the previous ones, so inserting into or removing from
a list shifts the pointers behind it. Append to a list with `/-`. Insert a section:
`[{"op": "add", "path": "/views/1/sections/3", "value": {"type": "grid", "cards": []}}]`.
Guard against hitting the wrong card with a `test` operation.

The previous version is backed up; restore_dashboard_config brings it back.
`changed_paths` are valid in the new config, `removed_paths` are where the removed
parts used to be. Use the returned `config_hash` for the next patch.
""",
    input_schema=schema(
        {
            "url_path": URL_PATH,
            "operations": array(
                "The JSON Patch operations.",
                obj(
                    "One operation.",
                    {
                        "op": string(
                            "What to do.", enum=["add", "remove", "replace", "move", "test"]
                        ),
                        "path": string("JSON Pointer of the target."),
                        "from": string("JSON Pointer of the source, for `move`."),
                        "value": anything("The value, for `add`, `replace` and `test`."),
                    },
                    required=["op", "path"],
                ),
                minItems=1,
            ),
            "expected_hash": string(
                "The `config_hash` from your last read. If the dashboard has changed since, "
                "nothing is saved."
            ),
            "dry_run": boolean(
                "Check the patch and show the resulting parts without saving. Default false."
            ),
        },
        ["operations", "expected_hash"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def patch_dashboard_config(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Apply a JSON Patch to a dashboard config."""
    operations, expected_hash = require(args, "operations", "expected_hash")
    dry_run = _flag(args, "dry_run")
    context.check_admin()
    dashboard = DashboardStore.resolve(context, args.get("url_path"))
    dashboard.check_writable()

    async with dashboard.lock:
        current = await dashboard.async_load()
        if current is None:
            raise InvalidInput(
                "This dashboard is auto-generated, so there is nothing to patch. "
                "save_dashboard_config gives it a stored configuration."
            )
        check_hash(current, expected_hash)
        patch = apply_patch(current, operations)
        config = normalize(patch.document)
        if not isinstance(config, dict) or not (
            isinstance(config.get("views"), list) or ("views" not in config and "strategy" in config)
        ):
            raise InvalidInput(
                "The patched config would have no `views` list. Nothing was saved."
            )

        changed_paths = list(dict.fromkeys(format_pointer(t) for t in patch.changed))
        result: dict[str, Any] = {
            "saved": False,
            "url_path": args.get("url_path"),
            "config_hash": expected_hash,
            "changed_paths": changed_paths,
            "removed_paths": [format_pointer(t) for t in patch.removed],
            "warnings": _missing_entity_warnings(context, current, config),
            "backup_id": None,
        }
        new_hash = config_hash(config)
        if dry_run:
            result["dry_run"] = True
            result["resulting_hash"] = new_hash
            result["preview"] = _preview(config, changed_paths)
        elif new_hash == expected_hash:
            result["note"] = "The operations change nothing, so there was nothing to save."
        else:
            result.update(await dashboard.async_save(current, config))
            result["saved"] = True
    return result


@tool(
    name="restore_dashboard_config",
    group=GROUP_DASHBOARD,
    title="Restore dashboard config",
    description="""
Bring back an earlier version of a dashboard. The last 10 versions replaced by
patch_dashboard_config, save_dashboard_config or this tool are kept per dashboard;
changes made in the Home Assistant UI are not backed up.

Without `backup_id` this only lists the backups, newest first. Restoring backs up
the current version too, so it can be undone the same way.
""",
    input_schema=schema(
        {
            "url_path": URL_PATH,
            "backup_id": string("The backup to restore. Omit to list the backups."),
            "expected_hash": string(
                "The current `config_hash` of the dashboard, which the list also returns. "
                "Required with `backup_id`. If it does not match, nothing is saved."
            ),
        }
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def restore_dashboard_config(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List the backups of a dashboard, or restore one."""
    context.check_admin()
    url_path = args.get("url_path")
    backup_id = args.get("backup_id")
    dashboard = DashboardStore.resolve(context, url_path)

    if not backup_id:
        current = await dashboard.async_load()
        return {
            "url_path": url_path,
            "config_hash": None if current is None else config_hash(current),
            "backups": [
                {key: value for key, value in backup.items() if key != "config"}
                for backup in await dashboard.async_backups()
            ],
        }

    dashboard.check_writable()
    async with dashboard.lock:
        current = await dashboard.async_load()
        expected_hash = args.get("expected_hash") or None
        if current is not None and expected_hash is None:
            raise InvalidInput("Missing required argument: 'expected_hash'")
        check_hash(current, expected_hash)
        for backup in await dashboard.async_backups():
            if backup["backup_id"] == backup_id:
                break
        else:
            raise InvalidInput(
                f"There is no backup {backup_id!r} for this dashboard. Call this tool without "
                "`backup_id` to list them."
            )
        saved = await dashboard.async_save(current, backup["config"])
    return {"restored": backup_id, "url_path": url_path, **saved}


@tool(
    name="save_dashboard_config",
    group=GROUP_DASHBOARD,
    title="Save dashboard config",
    description="""
Replace a dashboard's whole configuration. This overwrites everything, so use it for
new or small dashboards. To change part of an existing one, use
patch_dashboard_config: read the `outline`, then the part by `path`, then patch.

If you do replace an existing config, start from the complete current one and pass
its `config_hash` as `expected_hash`. The previous version is backed up;
restore_dashboard_config brings it back.

The config is a Lovelace object: `{"views": [{"title": ..., "cards": [...]}, ...]}`.
Verify every entity id you reference, because a card pointing at a non-existent
entity renders as an error for the user.
""",
    input_schema=schema(
        {
            "config": obj("The complete new dashboard configuration."),
            "url_path": URL_PATH,
            "expected_hash": string(
                "The `config_hash` from your last read. If the dashboard has changed since, "
                "nothing is saved."
            ),
        },
        ["config"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def save_dashboard_config(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Save a dashboard config."""
    (config,) = require(args, "config")
    context.check_admin()
    if not isinstance(config, dict):
        raise InvalidInput("`config` must be an object with a `views` key")
    if "views" not in config:
        raise InvalidInput(
            "`config` has no `views`. A Lovelace config looks like "
            '{"views": [{"title": "Home", "cards": []}]}.'
        )
    if not isinstance(config["views"], list):
        raise InvalidInput("`views` must be a list")
    dashboard = DashboardStore.resolve(context, args.get("url_path"))
    dashboard.check_writable()
    async with dashboard.lock:
        current = await dashboard.async_load()
        if args.get("expected_hash"):
            check_hash(current, args["expected_hash"])
        saved = await dashboard.async_save(current, config)
    return {
        "saved": True,
        "url_path": args.get("url_path"),
        "view_count": len(config["views"]),
        **saved,
    }


@tool(
    name="manage_dashboard",
    group=GROUP_DASHBOARD,
    title="Create, update or delete a dashboard",
    description="""
Manage dashboards themselves. `create` needs a title and a url_path containing a
hyphen (Home Assistant requires one). Deleting a dashboard discards its cards.
""",
    input_schema=schema(
        {
            "action": string("create | update | delete"),
            "dashboard_id": string("The dashboard to update or delete, from list_dashboards."),
            "title": string("The dashboard's title."),
            "url_path": string("URL path, which must contain a hyphen, e.g. `energy-detail`."),
            "icon": string("An mdi icon for the sidebar."),
            "show_in_sidebar": boolean("Show it in the sidebar. Default true."),
            "require_admin": boolean("Only show it to administrators."),
        },
        ["action"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def manage_dashboard(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Create, update or delete a dashboard."""
    context.check_admin()
    action = str(args.get("action", "")).lower()
    fields = ("title", "icon", "show_in_sidebar", "require_admin")
    payload = {key: args[key] for key in fields if args.get(key) is not None}

    if action == "create":
        url_path = args.get("url_path")
        if not args.get("title") or not url_path:
            raise InvalidInput("`title` and `url_path` are required to create a dashboard")
        if "-" not in url_path:
            raise InvalidInput("`url_path` must contain a hyphen, e.g. `energy-detail`")
        created = await context.ws.call(
            "lovelace/dashboards/create", {**payload, "url_path": url_path}
        )
        return {"created": True, "dashboard": created}

    dashboard_id = args.get("dashboard_id")
    if not dashboard_id:
        raise InvalidInput("`dashboard_id` is required to update or delete")

    if action == "delete":
        await context.ws.call("lovelace/dashboards/delete", {"dashboard_id": dashboard_id})
        return {"deleted": dashboard_id}
    if action == "update":
        if not payload:
            raise InvalidInput("Nothing to change")
        updated = await context.ws.call(
            "lovelace/dashboards/update", {"dashboard_id": dashboard_id, **payload}
        )
        return {"updated": True, "dashboard": updated}
    raise InvalidInput("`action` must be create, update or delete")
