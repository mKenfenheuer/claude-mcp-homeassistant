"""The icon Home Assistant shows for the integration."""

from __future__ import annotations

from pathlib import Path

import pytest
from homeassistant.setup import async_setup_component

BRAND = Path(__file__).parent.parent / "custom_components" / "mcp_bridge" / "brand"


@pytest.mark.parametrize(
    ("requested", "file"),
    [
        ("icon.png", "icon.png"),
        ("icon@2x.png", "icon@2x.png"),
        ("logo.png", "icon.png"),
        ("dark_icon.png", "icon.png"),
    ],
)
async def test_home_assistant_serves_the_icon(
    hass, enable_custom_integrations, hass_client, requested, file
):
    assert await async_setup_component(hass, "brands", {})
    client = await hass_client()
    response = await client.get(f"/api/brands/integration/mcp_bridge/{requested}?placeholder=no")
    assert response.status == 200
    assert await response.read() == (BRAND / file).read_bytes()
