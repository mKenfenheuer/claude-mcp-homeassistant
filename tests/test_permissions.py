"""Users without administrator rights can do here what Home Assistant lets them do."""

from __future__ import annotations

import pytest
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.mcp_bridge.errors import NotAllowed
from custom_components.mcp_bridge.registry import all_tools

from .conftest import Bridge

#: Everything a normal user is offered. Before adding a tool here, look up what Home
#: Assistant requires for the same thing in its WebSocket and REST API.
USER_TOOLS = {
    "apply_scene",
    "browse_media",
    "call_service",
    "describe_entity",
    "get_camera_snapshot",
    "get_config",
    "get_dashboard_config",
    "get_history",
    "get_logbook",
    "get_overview",
    "get_state",
    "get_statistics",
    "get_system_info",
    "list_areas",
    "list_automations",
    "list_available_integrations",
    "list_dashboards",
    "list_device_automations",
    "list_devices",
    "list_entities",
    "list_event_listeners",
    "list_helpers",
    "list_integrations",
    "list_repairs",
    "list_scenes",
    "list_scripts",
    "list_services",
    "list_statistics",
    "list_template_entities",
    "list_websocket_commands",
    "listen_for_events",
    "render_template",
    "run_script",
    "search_dashboard",
    "set_automation_enabled",
    "trigger_automation",
    "validate_automation_config",
}
ALL_ENTITIES = {"entities": True}
#: May read and control the entities ending in `_mine`, and nothing else.
OWN_ENTITIES = {
    "entities": {
        "entity_ids": {
            entity_id: True
            for entity_id in ("light.mine", "automation.mine", "script.mine", "scene.mine")
        }
    }
}


@pytest.fixture
async def home(yaml_hass) -> Bridge:
    """Two of everything: one called Mine and one called Secret."""
    admin = await Bridge(yaml_hass).login(is_owner=True)
    for name in ("Mine", "Secret"):
        yaml_hass.states.async_set(f"light.{name.lower()}", "on")
        await admin.ok(
            "create_automation",
            alias=name,
            description="for admins",
            actions=[{"event": f"{name}_ran"}],
        )
        await admin.ok("create_script", alias=name, sequence=[{"event": f"{name}_ran"}])
        await admin.ok("create_scene", name=name, entities={f"light.{name.lower()}": "on"})
    await yaml_hass.async_block_till_done()
    return admin


async def test_offered_tools(hass):
    guest = await Bridge(hass, {"allow_dangerous": True}).login(
        is_owner=False, policy=ALL_ENTITIES
    )
    assert {t.name for t in guest.runtime.available_tools(guest.context.user)} == USER_TOOLS


async def test_admin_tools_refuse_in_the_handler_too(home):
    guest = await Bridge(home.hass).login(is_owner=False, policy=ALL_ENTITIES)
    for name, args in (
        ("get_automation", {"alias": "Mine"}),
        ("get_automation_traces", {"alias": "Mine"}),
        ("get_script", {"script_id": "mine"}),
        ("get_scene", {"entity_id": "scene.mine"}),
        ("reload_automations", {}),
        ("fire_event", {"event_type": "x"}),
        ("list_flows_in_progress", {}),
    ):
        assert "administrator" in (await guest.rpc(name, **args))["error"]["message"]
        with pytest.raises(NotAllowed):
            await all_tools()[name].handler(guest.context, args)


@pytest.mark.parametrize("kind", ["automation", "script", "scene"])
async def test_lists_do_not_reveal_configs(home, kind):
    guest = await Bridge(home.hass).login(is_owner=False, policy=ALL_ENTITIES)
    assert "administrator" in await guest.error(f"list_{kind}s", include_config=True)
    listed = await guest.ok(f"list_{kind}s")
    assert listed["count"] == 2
    assert "for admins" not in str(listed)
    assert "for admins" in str(await home.ok("list_automations"))


async def test_automation_that_is_not_loaded_is_not_listed(home):
    guest = await Bridge(home.hass).login(is_owner=False, policy=ALL_ENTITIES)
    home.hass.states.async_remove("automation.secret")
    assert (await home.ok("list_automations"))["count"] == 2
    assert (await guest.ok("list_automations"))["count"] == 1


async def test_only_readable_entities_are_listed(home):
    guest = await Bridge(home.hass).login(is_owner=False, policy=OWN_ENTITIES)
    for name, args in (
        ("list_entities", {}),
        ("list_automations", {}),
        ("list_scripts", {}),
        ("list_scenes", {}),
        ("get_overview", {"include_entity_ids": True}),
    ):
        text = await guest.text(name, **args)
        assert "mine" in text, name
        assert "secret" not in text.lower(), name
    assert "may not read" in await guest.error("get_state", entity_id="light.secret")


async def test_running_and_switching_automations_still_works(home):
    guest = await Bridge(home.hass).login(is_owner=False, policy=OWN_ENTITIES)
    ran = async_capture_events(home.hass, "Mine_ran")
    config_id = home.hass.states.get("automation.mine").attributes["id"]
    await guest.ok("trigger_automation", automation_id=config_id)
    await guest.ok("trigger_automation", entity_id="automation.mine")
    await guest.ok("run_script", script_id="mine")
    await home.hass.async_block_till_done()
    assert len(ran) == 3
    switched = await guest.ok("set_automation_enabled", automation_id="mine", enabled=False)
    assert switched["state"] == "off"

    message = await guest.error("trigger_automation", automation_id="secret")
    assert "No automation matches" in message
    assert "Editable automations" not in message
    assert "may not control" in await guest.error(
        "trigger_automation", entity_id="automation.secret"
    )


async def test_integration_options_are_for_admins(hass):
    MockConfigEntry(
        domain="demo", title="Demo", options={"token": "hunter2"}, data={"api_key": "x"}
    ).add_to_hass(hass)
    guest = await Bridge(hass).login(is_owner=False, policy=ALL_ENTITIES)
    text = await guest.text("list_integrations")
    assert "Demo" in text
    assert "hunter2" not in text
    assert "api_key" not in text
    admin = await Bridge(hass).login(is_owner=True)
    assert "hunter2" in await admin.text("list_integrations")


async def test_admin_dashboards_are_hidden(bridge, lovelace):
    for url_path, require_admin in (("for-all", False), ("for-admins", True)):
        await bridge.ok(
            "manage_dashboard",
            action="create",
            title=url_path,
            url_path=url_path,
            require_admin=require_admin,
        )
        await bridge.ok("save_dashboard_config", url_path=url_path, config={"views": []})
    guest = await Bridge(lovelace).login(is_owner=False, policy=ALL_ENTITIES)
    listed = {d["url_path"] for d in (await guest.ok("list_dashboards"))["dashboards"]}
    assert listed == {"from-yaml", "for-all"}
    await guest.ok("get_dashboard_config", url_path="for-all")
    await guest.ok("get_dashboard_config")
    for name, args in (("get_dashboard_config", {}), ("search_dashboard", {"query": "x"})):
        message = await guest.error(name, url_path="for-admins", **args)
        assert "administrators only" in message
        await bridge.ok(name, url_path="for-admins", **args)


async def test_events_follow_home_assistants_allow_list(hass):
    assert await async_setup_component(hass, "websocket_api", {})
    guest = await Bridge(hass).login(is_owner=False, policy=ALL_ENTITIES)
    assert "nauthorized" in await guest.error("listen_for_events", event_type="call_service")
