"""Helpers: conflicts, backups and renamed entities."""

from __future__ import annotations

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.mcp_bridge.tools.helpers import HELPER_DOMAINS

from .conftest import Bridge

CONFIGS = {
    "input_boolean": {},
    "input_button": {},
    "input_datetime": {"has_date": True, "has_time": False},
    "input_number": {"min": 0, "max": 10, "step": 2, "mode": "box"},
    "input_select": {"options": ["a", "b"]},
    "input_text": {"min": 1, "max": 20},
    "counter": {"initial": 3, "step": 2},
    "timer": {"duration": "00:05:00", "restore": True},
    "schedule": {"monday": [{"from": "08:00:00", "to": "10:00:00"}]},
}


@pytest.fixture
async def admin(hass, hass_storage) -> Bridge:
    for domain in HELPER_DOMAINS:
        assert await async_setup_component(hass, domain, {})
    return await Bridge(hass).login(is_owner=True)


async def stored(bridge: Bridge, domain: str) -> list:
    return await bridge.context.ws.call(f"{domain}/list")


@pytest.mark.parametrize("domain", HELPER_DOMAINS)
async def test_change_delete_and_restore(admin, domain):
    created = await admin.ok("create_helper", domain=domain, name="Foo", config=CONFIGS[domain])
    entity_id = created["entity_id"]
    assert entity_id == f"{domain}.foo"
    original = await stored(admin, domain)
    ((listed,),) = (await admin.ok("list_helpers", domain=domain))["helpers"].values()

    # Renamed, so that its id no longer follows from its name.
    config = {**CONFIGS[domain], "name": "Bar"}
    args = {"entity_id": entity_id, "config": config, "expected_hash": listed["config_hash"]}
    updated = await admin.ok("update_helper", **args)
    assert updated["previous_config"] == original[0]
    assert "Conflict" in await admin.error("update_helper", **args)
    assert "Conflict" in await admin.error(
        "delete_helper", entity_id=entity_id, expected_hash=listed["config_hash"]
    )

    changed = await stored(admin, domain)
    deleted = await admin.ok("delete_helper", entity_id=entity_id)
    assert await stored(admin, domain) == []
    assert admin.hass.states.get(entity_id) is None

    backups = (await admin.ok("restore_helper", domain=domain))["backups"]
    assert [b["backup_id"] for b in backups] == [deleted["backup_id"], updated["backup_id"]]
    assert backups[0]["current_hash"] is None
    restored = await admin.ok("restore_helper", domain=domain, backup_id=deleted["backup_id"])
    assert restored["entity_id"] == entity_id
    assert await stored(admin, domain) == changed
    assert admin.hass.states.get(entity_id).name == "Bar"

    await admin.ok(
        "restore_helper",
        domain=domain,
        backup_id=updated["backup_id"],
        expected_hash=restored["config_hash"],
    )
    assert await stored(admin, domain) == original
    # A schedule keeps a timer running for as long as it exists.
    await admin.ok("delete_helper", entity_id=entity_id)


async def test_renamed_entity_reaches_its_own_helper(admin):
    """`input_text.b` is helper `a`, and helper `b` is called something else."""
    for name in ("a", "b"):
        await admin.ok("create_helper", domain="input_text", name=name)
    registry = er.async_get(admin.hass)
    registry.async_update_entity("input_text.b", new_entity_id="input_text.c")
    registry.async_update_entity("input_text.a", new_entity_id="input_text.b")
    await admin.hass.async_block_till_done()

    updated = await admin.ok(
        "update_helper", entity_id="input_text.b", config={"name": "a", "max": 7}
    )
    assert updated["entity_id"] == "input_text.b"
    assert {item["id"]: item["max"] for item in await stored(admin, "input_text")} == {
        "a": 7,
        "b": 100,
    }
    helpers = (await admin.ok("list_helpers", domain="input_text"))["helpers"]["input_text"]
    assert {h["entity_id"]: (h["helper_id"], h["editable"]) for h in helpers} == {
        "input_text.b": ("a", True),
        "input_text.c": ("b", True),
    }


async def test_yaml_helper_is_refused(hass, hass_storage):
    assert await async_setup_component(hass, "input_text", {"input_text": {"fixed": None}})
    admin = await Bridge(hass).login(is_owner=True)
    for name, args in (("update_helper", {"config": {"name": "x"}}), ("delete_helper", {})):
        message = await admin.error(name, entity_id="input_text.fixed", **args)
        assert "configuration.yaml" in message


async def test_editing_needs_admin(admin):
    guest = await Bridge(admin.hass).login(is_owner=False)
    for name in ("create_helper", "update_helper", "delete_helper", "restore_helper"):
        assert "administrator" in (await guest.rpc(name))["error"]["message"]
