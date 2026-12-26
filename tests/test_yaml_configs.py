"""Automations, scripts and scenes."""

from __future__ import annotations

import pytest

from custom_components.mcp_bridge.errors import NotAllowed
from custom_components.mcp_bridge.registry import all_tools
from custom_components.mcp_bridge.yaml_store import automation_store, scene_store, script_store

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
STORES = {"automation": automation_store, "script": script_store, "scene": scene_store}


@pytest.mark.parametrize("kind", CONFIGS)
async def test_editing_needs_admin(yaml_hass, kind):
    """Home Assistant's own editor is for administrators only, and so is this."""
    admin = await Bridge(yaml_hass).login(is_owner=True)
    guest = await Bridge(yaml_hass).login(is_owner=False)
    created = await admin.ok(f"create_{kind}", **CONFIGS[kind])
    before = await STORES[kind](yaml_hass).async_items()

    update = {f"{kind}_id": created[f"{kind}_id"], **CONFIGS[kind], "icon": "mdi:skull"}
    for name, args in ((f"create_{kind}", CONFIGS[kind]), (f"update_{kind}", update)):
        assert "administrator" in (await guest.rpc(name, **args))["error"]["message"]
        # The handler refuses too, not only the list of offered tools.
        with pytest.raises(NotAllowed):
            await all_tools()[name].handler(guest.context, args)
    assert await STORES[kind](yaml_hass).async_items() == before
