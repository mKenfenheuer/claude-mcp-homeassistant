"""The patch and restore tools that automations, scripts and scenes share."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant

from ..backups import without_config
from ..config_utils import compact, config_hash, missing_entity_warnings
from ..const import DEFAULT_MAX_CHARS
from ..context import ToolContext
from ..errors import InvalidInput
from ..json_patch import PatchResult, apply_patch, format_pointer, parse_pointer, resolve
from ..registry import require, tool
from ..schema import PAGING, anything, array, boolean, obj, schema, string
from ..yaml_store import YamlConfigStore, async_validate

EXPECTED_HASH = string(
    "The `config_hash` from your last read. If the config has changed since, nothing is saved."
)
CONFIG_PATH = string(
    "JSON Pointer (RFC 6901) of the part of the config to return, e.g. `/actions/2`."
)
OPERATIONS = array(
    "The JSON Patch operations.",
    obj(
        "One operation.",
        {
            "op": string("What to do.", enum=["add", "remove", "replace", "move", "test"]),
            "path": string("JSON Pointer of the target."),
            "from": string("JSON Pointer of the source, for `move`."),
            "value": anything("The value, for `add`, `replace` and `test`."),
        },
        required=["op", "path"],
    ),
    minItems=1,
)
DRY_RUN = boolean(
    "Check the patch and show the resulting parts without saving. Default false."
)


def flag(args: dict[str, Any], name: str) -> bool:
    """An optional boolean argument, false by default."""
    value = args.get(name)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise InvalidInput(f"`{name}` must be true or false")
    return value


def config_part(config: Any, path: str | None) -> dict[str, Any]:
    """The `config` and `config_hash` fields of an answer, optionally for one part."""
    result: dict[str, Any] = {"config_hash": config_hash(config)}
    if path is not None:
        result["path"] = path
    result["config"] = resolve(config, parse_pointer(path or ""))
    return result


def patch_summary(
    hass: HomeAssistant, patch: PatchResult, before: Any, after: Any
) -> dict[str, Any]:
    """What a patch did, without repeating the config."""
    return {
        "changed_paths": list(dict.fromkeys(format_pointer(t) for t in patch.changed)),
        "removed_paths": [format_pointer(t) for t in patch.removed],
        "warnings": missing_entity_warnings(hass, before, after),
    }


def preview(config: Any, paths: list[str]) -> list[dict[str, Any]]:
    """The new values at the changed paths, leaving out what would be too long."""
    result = []
    budget = DEFAULT_MAX_CHARS // 2
    for path in paths:
        value = resolve(config, parse_pointer(path))
        size = len(compact(value))
        if size <= budget:
            budget -= size
            result.append({"path": path, "value": value})
        else:
            result.append({"path": path, "size": size, "omitted": True})
    return result


@dataclass(frozen=True, slots=True)
class ConfigKind:
    """What differs between automations, scripts and scenes."""

    name: str
    group: str
    store: Callable[[HomeAssistant], YamlConfigStore]
    #: Finds the config id from `<name>_id` or `entity_id`.
    resolve: Callable[[ToolContext, dict[str, Any]], Awaitable[str]]
    #: Makes Home Assistant load the changed file.
    reload: Callable[[ToolContext, str], Awaitable[None]]
    #: An example of `operations` for the tool description.
    example: str

    @property
    def id_key(self) -> str:
        """The argument naming the config."""
        return f"{self.name}_id"

    async def async_check(
        self, context: ToolContext, key: str, before: dict[str, Any] | None, after: Any
    ) -> None:
        """Raise unless `after` is a config this user may save."""
        if not isinstance(after, dict):
            raise InvalidInput(f"The {self.name} config must be an object. Nothing was saved.")
        await async_validate(context.hass, self.name, key, after)
        if self.name == "scene":
            old = (before or {}).get("entities") or {}
            context.check_control(
                *(
                    entity_id
                    for entity_id, state in after["entities"].items()
                    if entity_id not in old or old[entity_id] != state
                )
            )


def register_config_tools(kind: ConfigKind) -> None:
    """Add `patch_<name>` and `restore_<name>`."""
    name = kind.name

    async def patch(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        """Apply a JSON Patch to one config."""
        operations, expected_hash = require(args, "operations", "expected_hash")
        dry_run = flag(args, "dry_run")
        context.check_admin()
        key = await kind.resolve(context, args)
        applied: list[PatchResult] = []

        async def build(current: dict[str, Any] | None) -> dict[str, Any]:
            result = apply_patch(current, operations)
            await kind.async_check(context, key, current, result.document)
            applied.append(result)
            return result.document

        change = await kind.store(context.hass).async_change(
            key, build, expected_hash=expected_hash, dry_run=dry_run
        )
        if change.saved:
            await kind.reload(context, key)
        summary = patch_summary(context.hass, applied[0], change.previous, change.config)
        answer: dict[str, Any] = {
            "saved": change.saved,
            kind.id_key: key,
            "config_hash": expected_hash if dry_run else change.config_hash,
            **summary,
            "backup_id": change.backup_id,
        }
        if dry_run:
            answer["dry_run"] = True
            answer["resulting_hash"] = change.config_hash
            answer["preview"] = preview(change.config, summary["changed_paths"])
        elif not change.saved:
            answer["note"] = "The operations change nothing, so there was nothing to save."
        return answer

    tool(
        name=f"patch_{name}",
        group=kind.group,
        title=f"Patch {name}",
        description=f"""
Change parts of {"an" if name[0] in "aeiou" else "a"} {name} without sending the rest. This is the preferred way to
edit an existing one: read it with get_{name}, then pass its `config_hash` as
`expected_hash`.

`operations` is a JSON Patch (RFC 6902) on `config`, applied in order, all or nothing,
e.g. `{kind.example}`. The result is validated before it is saved. The previous version
is backed up; restore_{name} brings it back.
""",
        input_schema=schema(
            {
                kind.id_key: string(f"Which {name}."),
                "entity_id": string(f"The {name} entity, as an alternative."),
                "operations": OPERATIONS,
                "expected_hash": EXPECTED_HASH,
                "dry_run": DRY_RUN,
            },
            ["operations", "expected_hash"],
        ),
        write=True,
        admin=True,
        destructive=True,
    )(patch)

    async def restore(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        """List backups, or restore one."""
        context.check_admin()
        store = kind.store(context.hass)
        backup_id = args.get("backup_id")
        if not backup_id:
            wanted = args.get(kind.id_key)
            current = dict(await store.async_items())
            backups = [
                {
                    **without_config(backup),
                    "current_hash": config_hash(current[backup["item_id"]])
                    if backup["item_id"] in current
                    else None,
                }
                for backup in await store.backups.async_list()
                if not wanted or backup["item_id"] == wanted
            ]
            shown, page = context.page(backups, args)
            return {"count": len(shown), **page, "backups": shown}

        backup = next(
            (b for b in await store.backups.async_list() if b["backup_id"] == backup_id), None
        )
        if backup is None:
            raise InvalidInput(
                f"There is no {name} backup {backup_id!r}. Call this tool without `backup_id` "
                "to list them."
            )
        key = backup["item_id"]
        expected_hash = args.get("expected_hash") or None
        config = await store.async_backup_config(backup)

        async def build(current: dict[str, Any] | None) -> dict[str, Any]:
            if current is not None and expected_hash is None:
                raise InvalidInput(
                    "Missing required argument: 'expected_hash'. The list of backups returns "
                    "it as `current_hash`."
                )
            await kind.async_check(context, key, current, config)
            return config

        change = await store.async_change(key, build, expected_hash=expected_hash)
        await kind.reload(context, key)
        return {
            "restored": backup_id,
            kind.id_key: key,
            "config_hash": change.config_hash,
            "backup_id": change.backup_id,
        }

    tool(
        name=f"restore_{name}",
        group=kind.group,
        title=f"Restore {name}",
        description=f"""
Bring back an earlier version of {"an" if name[0] in "aeiou" else "a"} {name}, or one that was deleted. The last 10
versions replaced or deleted through this server are kept per {name}; changes made in the
Home Assistant UI are not backed up.

Without `backup_id` this only lists the backups, newest first. `current_hash` is null for
a {name} that no longer exists. Restoring backs up the current version too.
""",
        input_schema=schema(
            {
                kind.id_key: string(f"Only list the backups of this {name}."),
                "backup_id": string("The backup to restore. Omit to list the backups."),
                "expected_hash": string(
                    f"The `current_hash` from the list. Required if the {name} still exists. "
                    "If it does not match, nothing is saved."
                ),
                **PAGING,
            }
        ),
        write=True,
        admin=True,
        destructive=True,
    )(restore)
