"""Long answers: pages, refusals and shortened results."""

from __future__ import annotations

import json

import pytest
from homeassistant.setup import async_setup_component

from custom_components.mcp_bridge.const import DEFAULT_MAX_CHARS
from custom_components.mcp_bridge.registry import all_tools

from .conftest import Bridge


@pytest.fixture
async def home(hass) -> Bridge:
    for number in range(1200):
        hass.states.async_set(
            f"sensor.measurement_{number:04}",
            str(number),
            {"friendly_name": f"Messung {number}", "unit_of_measurement": "W"},
        )
    return await Bridge(hass).login(is_owner=True)


async def test_pages_cover_everything_once(home):
    seen: list[str] = []
    args: dict = {}
    while True:
        text = await home.text("list_entities", **args)
        assert len(text) <= DEFAULT_MAX_CHARS
        page = json.loads(text)
        assert page["total_matching"] == 1200
        seen += [entity["entity_id"] for entity in page["entities"]]
        if not page["truncated"]:
            break
        args["offset"] = page["next_offset"]
    assert "next_offset" not in page
    assert seen == sorted(home.hass.states.async_entity_ids())


async def test_limit_and_offset(home):
    page = await home.ok("list_entities", limit=2, offset=3)
    assert [e["entity_id"] for e in page["entities"]] == [
        "sensor.measurement_0003",
        "sensor.measurement_0004",
    ]
    assert page["next_offset"] == 5
    beyond = await home.ok("list_entities", offset=5000)
    assert beyond["entities"] == []
    assert beyond["truncated"] is False
    for args in ({"offset": -1}, {"limit": "5"}, {"offset": True}):
        assert "non-negative" in await home.error("list_entities", **args)


async def test_one_oversized_item_does_not_block_the_list(hass):
    hass.states.async_set("sensor.a", "1", {"blob": "x" * 60_000})
    hass.states.async_set("sensor.b", "1")
    bridge = await Bridge(hass).login(is_owner=True)
    message = await bridge.error("list_entities", include_attributes=True)
    assert "include_attributes" in message
    page = await bridge.ok("list_entities", include_attributes=True, offset=1)
    assert [e["entity_id"] for e in page["entities"]] == ["sensor.b"]


async def test_long_read_is_refused_with_a_hint(hass):
    hass.states.async_set("sensor.a", "1", {"small": 1, "blob": "x" * 60_000})
    message = await (await Bridge(hass).login(is_owner=True)).error(
        "describe_entity", entity_id="sensor.a"
    )
    assert "more than the limit of 40000" in message
    assert "/attributes/blob (60002)" in message
    assert len(message) < 2_000

    unlimited = await Bridge(hass, {"max_chars": 0}).login(is_owner=True)
    answer = await unlimited.ok("describe_entity", entity_id="sensor.a")
    assert len(answer["attributes"]["blob"]) == 60_000


async def test_long_result_of_a_change_is_shortened_not_an_error(yaml_hass):
    admin = await Bridge(yaml_hass).login(is_owner=True)
    config = {"alias": "S", "sequence": [{"event": "y"}], "description": "x" * 60_000}
    created = await admin.ok("create_script", **config)
    assert created["created"] is True
    assert created["config_hash"]
    assert "carried out" in created["note"]
    assert "config" in created["omitted"]
    assert "config" not in created

    assert "/config/description" in await admin.error("get_script", script_id="s")
    part = await admin.ok("get_script", script_id="s", path="/sequence")
    assert part["config"] == [{"event": "y"}]
    assert part["config_hash"] == created["config_hash"]


async def test_part_of_a_command_result(home):
    assert await async_setup_component(home.hass, "websocket_api", {})
    answer = await home.ok("websocket_command", type="get_config", path="/unit_system/length")
    assert answer["result"] == "km"
    listed = await home.ok("websocket_command", type="get_states")
    assert "result" in listed["omitted"]
    assert "`path`" in listed["note"]


async def test_resources_are_not_paged(home):
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "resources/read",
        "params": {"uri": "homeassistant://entities"},
    }
    answer = await home.runtime.server.async_handle(message, None, home.context)
    payload = json.loads(answer["result"]["contents"][0]["text"])
    assert payload["count"] == 500


def test_every_paged_tool_has_both_parameters():
    for tool in all_tools().values():
        if tool.group == "esphome":
            continue
        properties = tool.input_schema["properties"]
        assert ("offset" in properties) == ("limit" in properties), tool.name
