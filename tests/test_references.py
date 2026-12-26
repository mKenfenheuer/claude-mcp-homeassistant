"""find_references across everything that can use an entity."""

from __future__ import annotations

import pytest
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import Bridge

DESK = "light.desk"


@pytest.fixture
async def home(yaml_hass, lovelace) -> Bridge:
    """`light.desk` is used once by everything, and `light.desk_2` never counts."""
    hass = lovelace
    assert await async_setup_component(
        hass, "group", {"group": {"lights": {"entities": [DESK, "light.desk_2"]}}}
    )
    assert await async_setup_component(hass, "search", {})
    MockConfigEntry(
        domain="template",
        title="Desk power",
        options={"state": "{{ states('light.desk') }}", "token": "secret"},
    ).add_to_hass(hass)
    admin = await Bridge(hass).login(is_owner=True)
    await admin.ok(
        "create_automation",
        alias="Evening",
        triggers=[{"trigger": "state", "entity_id": "light.desk_2"}],
        actions=[{"if": "{{ is_state('light.desk', 'on') }}", "then": []}],
    )
    await admin.ok("create_automation", alias="Other", triggers=[], actions=[{"event": DESK + "_2"}])
    await admin.ok(
        "create_script",
        alias="Work",
        sequence=[{"action": "light.turn_on", "target": {"entity_id": [DESK]}}],
    )
    await admin.ok("create_scene", name="Cosy", entities={DESK: "on"})
    await admin.ok(
        "save_dashboard_config",
        config={"views": [{"cards": [{"type": "tile", "entity": DESK}]}]},
    )
    await hass.async_block_till_done()
    return admin


async def test_everything_is_found(home):
    answer = await home.ok("find_references", query=DESK)
    assert answer["not_searched"] == []
    found = {
        (hit["kind"], hit.get("name") or hit.get("url_path")): hit.get("matches")
        for hit in answer["references"]
    }
    assert found == {
        ("automation", "Evening"): ["/actions/0/if"],
        ("script", "Work"): ["/sequence/0/target/entity_id/0"],
        ("scene", "Cosy"): ["/entities/light.desk"],
        ("dashboard", None): ["/views/0/cards/0/entity"],
        ("dashboard", "from-yaml"): ["/views/0/cards/0/entity"],
        ("integration", "Desk power"): ["/state"],
        ("group", "lights"): None,
    }
    assert "secret" not in str(answer)


async def test_matches_fit_the_other_tools(home):
    answer = await home.ok("find_references", query=DESK)
    script = next(hit for hit in answer["references"] if hit["kind"] == "script")
    assert script["entity_id"] == "script.work"
    part = await home.ok("get_script", script_id=script["id"], path=script["matches"][0])
    assert part["config"] == DESK


async def test_disabled_groups_stay_closed(home, lovelace):
    limited = await Bridge(lovelace, {"tool_groups": ["registry", "scene"]}).login(is_owner=True)
    answer = await limited.ok("find_references", query=DESK)
    assert {hit["kind"] for hit in answer["references"]} == {"scene", "group"}
    assert len(answer["not_searched"]) == 4


async def test_needs_admin(home, lovelace):
    guest = await Bridge(lovelace).login(is_owner=False)
    assert "administrator" in (await guest.rpc("find_references", query=DESK))["error"]["message"]
