"""Automations, scripts and scenes: permissions, conflicts, patches and backups."""

from __future__ import annotations

import asyncio
import copy
import datetime

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.util.yaml import load_yaml

from custom_components.mcp_bridge.errors import NotAllowed
from custom_components.mcp_bridge.registry import all_tools
from custom_components.mcp_bridge.yaml_store import (
    YamlConfigStore,
    automation_store,
    scene_store,
    script_store,
)

from .conftest import Bridge

CONFIGS = {
    "automation": {
        "alias": "A",
        "triggers": [{"trigger": "event", "event_type": "x"}],
        "actions": [{"event": "y"}],
    },
    "script": {"alias": "S", "sequence": [{"event": "y"}]},
    "scene": {"name": "Z", "entities": {"light.a": "on"}},
}
#: A change to each of them: a pointer, a valid value and an invalid one.
CHANGES = {
    "automation": ("/actions/0/event", "changed", {"not": "a string"}),
    "script": ("/sequence/0/event", "changed", {"not": "a string"}),
    "scene": ("/entities/light.a", "off", 5),
}
STORES = {"automation": automation_store, "script": script_store, "scene": scene_store}
KINDS = pytest.mark.parametrize("kind", CONFIGS)


@pytest.fixture
async def admin(yaml_hass) -> Bridge:
    return await Bridge(yaml_hass).login(is_owner=True)


async def create(bridge: Bridge, kind: str) -> tuple[dict[str, str], str]:
    """Create one config and return its reference and hash."""
    created = await bridge.ok(f"create_{kind}", **CONFIGS[kind])
    ref = {f"{kind}_id": created[f"{kind}_id"]}
    assert (await bridge.ok(f"get_{kind}", **ref))["config_hash"] == created["config_hash"]
    return ref, created["config_hash"]


async def items(bridge: Bridge, kind: str) -> list:
    return await STORES[kind](bridge.hass).async_items()


@KINDS
async def test_editing_needs_admin(yaml_hass, admin, kind):
    """Home Assistant's own editor is for administrators only, and so is this."""
    guest = await Bridge(yaml_hass).login(is_owner=False)
    ref, current = await create(admin, kind)
    before = await items(admin, kind)

    pointer, value, _ = CHANGES[kind]
    operations = [{"op": "replace", "path": pointer, "value": value}]
    for name, args in (
        (f"create_{kind}", CONFIGS[kind]),
        (f"update_{kind}", {**ref, **CONFIGS[kind], "icon": "mdi:skull"}),
        (f"patch_{kind}", {**ref, "operations": operations, "expected_hash": current}),
        (f"delete_{kind}", ref),
        (f"restore_{kind}", {}),
    ):
        assert "administrator" in (await guest.rpc(name, **args))["error"]["message"]
        # The handler refuses too, not only the list of offered tools.
        with pytest.raises(NotAllowed):
            await all_tools()[name].handler(guest.context, args)
    assert await items(admin, kind) == before


@KINDS
async def test_patch_and_restore(admin, kind):
    ref, original_hash = await create(admin, kind)
    original = await items(admin, kind)
    pointer, value, _ = CHANGES[kind]
    args = {
        **ref,
        "operations": [{"op": "replace", "path": pointer, "value": value}],
        "expected_hash": original_hash,
    }

    dry = await admin.ok(f"patch_{kind}", dry_run=True, **args)
    assert dry["saved"] is False
    assert dry["preview"] == [{"path": pointer, "value": value}]
    assert await items(admin, kind) == original

    patched = await admin.ok(f"patch_{kind}", **args)
    assert patched["saved"] is True
    assert patched["changed_paths"] == [pointer]
    assert patched["config_hash"] == dry["resulting_hash"]
    assert "config" not in patched
    part = await admin.ok(f"get_{kind}", path=pointer, **ref)
    assert part["config"] == value
    assert part["config_hash"] == patched["config_hash"]

    # The same hash again is stale now, for every tool that writes.
    for name, more in (
        (f"patch_{kind}", args),
        (f"update_{kind}", {**ref, **CONFIGS[kind], "expected_hash": original_hash}),
        (f"delete_{kind}", {**ref, "expected_hash": original_hash}),
        (f"restore_{kind}", {"backup_id": patched["backup_id"], "expected_hash": original_hash}),
    ):
        message = await admin.error(name, **more)
        assert "Conflict" in message
        assert patched["config_hash"] in message

    (backup,) = (await admin.ok(f"restore_{kind}"))["backups"]
    assert backup["backup_id"] == patched["backup_id"]
    assert backup["current_hash"] == patched["config_hash"]
    assert "config" not in backup
    assert "expected_hash" in await admin.error(f"restore_{kind}", backup_id=backup["backup_id"])
    await admin.ok(
        f"restore_{kind}", backup_id=backup["backup_id"], expected_hash=backup["current_hash"]
    )
    assert await items(admin, kind) == original


@KINDS
async def test_invalid_patch_changes_nothing(admin, kind):
    ref, current = await create(admin, kind)
    before = await items(admin, kind)
    pointer, value, invalid = CHANGES[kind]
    good = {"op": "replace", "path": pointer, "value": value}
    for bad in ({**good, "value": invalid}, {"op": "remove", "path": "/nope"}):
        await admin.error(f"patch_{kind}", **ref, operations=[good, bad], expected_hash=current)
    await admin.error(f"patch_{kind}", **ref, operations=[good])
    assert await items(admin, kind) == before
    assert (await admin.ok(f"restore_{kind}"))["backups"] == []


@KINDS
async def test_deleted_config_can_be_restored(admin, kind):
    ref, _ = await create(admin, kind)
    before = await items(admin, kind)
    deleted = await admin.ok(f"delete_{kind}", **ref)
    assert await items(admin, kind) == []

    (backup,) = (await admin.ok(f"restore_{kind}", **ref))["backups"]
    assert backup["backup_id"] == deleted["backup_id"]
    assert backup["current_hash"] is None
    await admin.ok(f"restore_{kind}", backup_id=deleted["backup_id"])
    assert await items(admin, kind) == before
    assert len(admin.hass.states.async_all(kind)) == 1


async def test_automation_without_triggers(admin):
    created = await admin.ok("create_automation", alias="Manual", actions=[{"event": "y"}])
    ref = {"automation_id": created["automation_id"]}
    updated = await admin.ok("update_automation", merge=True, mode="restart", **ref)
    assert updated["config"]["triggers"] == []


async def test_concurrent_merges_are_both_kept(admin):
    ref, _ = await create(admin, "automation")
    await asyncio.gather(
        admin.ok("update_automation", merge=True, description="ONE", **ref),
        admin.ok("update_automation", merge=True, mode="restart", **ref),
    )
    ((_, config),) = await items(admin, "automation")
    assert config["description"] == "ONE"
    assert config["mode"] == "restart"


async def test_concurrent_creates_get_their_own_id(admin):
    await asyncio.gather(*(admin.ok("create_scene", **CONFIGS["scene"]) for _ in range(5)))
    assert len(dict(await items(admin, "scene"))) == 5


async def test_save_in_the_ui_during_a_patch_is_not_lost(admin, monkeypatch):
    """Home Assistant's editor does not know our lock."""
    ref, current = await create(admin, "script")
    swap = YamlConfigStore._swap_sync

    def swap_after_user_saved(self, key, previous, config):
        with open(self.path, "w", encoding="utf-8") as file:
            file.write("s:\n  alias: From the UI\n  sequence: []\n")
        swap(self, key, previous, config)

    monkeypatch.setattr(YamlConfigStore, "_swap_sync", swap_after_user_saved)
    assert "Conflict" in await admin.error(
        "patch_script",
        **ref,
        operations=[{"op": "add", "path": "/mode", "value": "restart"}],
        expected_hash=current,
    )
    assert dict(await items(admin, "script"))["s"]["alias"] == "From the UI"


async def test_yaml_only_values_survive(admin):
    """Number keys and dates exist in YAML but not in JSON."""
    store = script_store(admin.hass)
    text = (
        "s:\n  alias: S\n  variables:\n    names:\n      1: one\n      two: 2\n"
        "    day: 2026-01-02\n  sequence:\n  - event: y\n"
    )

    def write() -> None:
        with open(store.path, "w", encoding="utf-8") as file:
            file.write(text)

    await admin.hass.async_add_executor_job(write)
    before = copy.deepcopy(await store.async_read())
    assert before["s"]["variables"]["day"] == datetime.date(2026, 1, 2)

    patched = await admin.ok(
        "patch_script",
        script_id="s",
        operations=[{"op": "replace", "path": "/alias", "value": "T"}],
        expected_hash=(await admin.ok("get_script", script_id="s"))["config_hash"],
    )
    assert (await store.async_read())["s"]["variables"] == before["s"]["variables"]
    await admin.ok(
        "restore_script", backup_id=patched["backup_id"], expected_hash=patched["config_hash"]
    )
    assert await admin.hass.async_add_executor_job(load_yaml, store.path) == before


async def test_automation_without_id_is_refused(admin):
    store = automation_store(admin.hass)

    def write() -> None:
        with open(store.path, "w", encoding="utf-8") as file:
            file.write("- alias: No id\n  triggers: []\n  actions: []\n")

    await admin.hass.async_add_executor_job(write)
    assert "no `id`" in await admin.error("update_automation", alias="No id", mode="single")
    assert len(await items(admin, "automation")) == 1


async def test_patched_automation_warns_about_missing_entities(admin):
    admin.hass.states.async_set("light.real", "on")
    ref, current = await create(admin, "automation")
    action = {"action": "light.turn_on", "target": {"entity_id": ["light.real", "light.ghost"]}}
    answer = await admin.ok(
        "patch_automation",
        **ref,
        operations=[{"op": "add", "path": "/actions/-", "value": action}],
        expected_hash=current,
    )
    assert answer["warnings"] == [
        "Entity light.ghost does not exist (used at /actions/1/target/entity_id/1)"
    ]


async def test_scene_patch_respects_exposure(yaml_hass, admin):
    ref, current = await create(admin, "scene")
    limited = await Bridge(yaml_hass, {"exclude_entities": ["light.hidden"]}).login(is_owner=True)
    assert "Not exposed" in await limited.error(
        "patch_scene",
        **ref,
        operations=[{"op": "add", "path": "/entities/light.hidden", "value": "on"}],
        expected_hash=current,
    )


async def test_ten_backups_per_item(admin):
    first, _ = await create(admin, "automation")
    other, _ = await create(admin, "automation")
    await admin.ok("update_automation", merge=True, description="other", **other)
    for number in range(12):
        await admin.ok("update_automation", merge=True, description=str(number), **first)
    assert len((await admin.ok("restore_automation", **first))["backups"]) == 10
    assert len((await admin.ok("restore_automation", **other))["backups"]) == 1


async def test_deleting_an_automation_removes_its_entity(admin):
    ref, _ = await create(admin, "automation")
    assert er.async_get(admin.hass).async_get("automation.a")
    await admin.ok("delete_automation", **ref)
    assert er.async_get(admin.hass).async_get("automation.a") is None
