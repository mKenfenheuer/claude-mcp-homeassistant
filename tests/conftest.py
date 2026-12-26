"""Fixtures: a real Home Assistant with lovelace, driven through the MCP dispatcher."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.components import frontend, websocket_api
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser

from custom_components.mcp_bridge import BridgeRuntime
from custom_components.mcp_bridge.const import DOMAIN
from custom_components.mcp_bridge.context import ToolContext
from custom_components.mcp_bridge.exposure import Exposure
from custom_components.mcp_bridge.ws import WebSocketInvoker

YAML_DASHBOARD = """
views:
  - title: From YAML
    cards:
      - type: entity
        entity: light.desk
"""


class Bridge:
    """Calls tools the way an MCP client does."""

    def __init__(self, hass, options: dict[str, Any] | None = None) -> None:
        self.hass = hass
        self.runtime = BridgeRuntime(hass, MockConfigEntry(domain=DOMAIN, options=options or {}))
        self.context: ToolContext | None = None

    async def login(self, *, is_owner: bool, policy: dict[str, Any] | None = None) -> Bridge:
        user = MockUser(is_owner=is_owner).add_to_hass(self.hass)
        if policy is not None:
            user.mock_policy(policy)
        token = await self.hass.auth.async_create_refresh_token(
            user, "https://client.example/", access_token_expiration=timedelta(minutes=5)
        )
        self.context = ToolContext(
            hass=self.hass,
            user=user,
            refresh_token=token,
            options=self.runtime.options,
            exposure=Exposure.from_options(self.hass, self.runtime.options),
            ws=WebSocketInvoker(self.hass, user, token),
            scopes=frozenset(),
        )
        return self

    async def rpc(self, name: str, /, **arguments: Any) -> dict[str, Any]:
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        return await self.runtime.server.async_handle(message, SimpleNamespace(), self.context)

    async def text(self, name: str, /, **arguments: Any) -> str:
        result = (await self.rpc(name, **arguments))["result"]
        assert not result["isError"], result["content"][0]["text"]
        return result["content"][0]["text"]

    async def ok(self, name: str, /, **arguments: Any) -> Any:
        return json.loads(await self.text(name, **arguments))

    async def error(self, name: str, /, **arguments: Any) -> str:
        result = (await self.rpc(name, **arguments))["result"]
        assert result["isError"], result["content"][0]["text"]
        return result["content"][0]["text"]

    async def stored(self, url_path: str | None = None) -> Any:
        """The config as Home Assistant itself returns it."""
        return await self.context.ws.call("lovelace/config", {"url_path": url_path})


@pytest.fixture
async def lovelace(hass, tmp_path, hass_storage):
    """Lovelace with an empty default dashboard and one YAML dashboard."""
    yaml_file = tmp_path / "dashboard.yaml"
    yaml_file.write_text(YAML_DASHBOARD)
    assert await async_setup_component(
        hass,
        "lovelace",
        {
            "lovelace": {
                "dashboards": {
                    "from-yaml": {
                        "mode": "yaml",
                        "title": "From YAML",
                        "filename": str(yaml_file),
                    }
                }
            }
        },
    )
    # The part of the frontend that says which dashboards a user may open.
    hass.data[frontend.DATA_PANELS_CONFIG] = {}
    websocket_api.async_register_command(hass, frontend.websocket_get_panels)
    await hass.async_block_till_done()
    return hass


@pytest.fixture
async def yaml_hass(hass, tmp_path):
    """Automations, scripts and scenes backed by real, empty YAML files."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text(
        "automation: !include automations.yaml\n"
        "script: !include scripts.yaml\n"
        "scene: !include scenes.yaml\n"
    )
    (tmp_path / "automations.yaml").write_text("[]")
    (tmp_path / "scripts.yaml").write_text("{}")
    (tmp_path / "scenes.yaml").write_text("[]")
    for domain in ("homeassistant", "automation", "script", "scene"):
        assert await async_setup_component(hass, domain, {})
    await hass.async_block_till_done()
    return hass


@pytest.fixture
async def bridge(lovelace) -> Bridge:
    """An administrator's connection."""
    return await Bridge(lovelace).login(is_owner=True)
