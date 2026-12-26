"""Talk to the ESPHome Device Builder add-on.

The add-on serves its own small MCP endpoint next to its UI. Going through it
rather than editing `/config/esphome` directly keeps ESPHome's conflict checks,
version history, validation and build queue in play.
"""

from __future__ import annotations

import json
import re
from typing import Any

import aiohttp

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .context import ToolContext
from .errors import MCPBridgeError

#: The stable, beta and dev add-ons, whatever repository they were installed from.
ADDON_SLUG = re.compile(r"(?:^|_)esphome(?:-beta|-dev)?$")
DEFAULT_TIMEOUT = 60

NOT_INSTALLED = (
    "The ESPHome Device Builder add-on is not installed. These tools work through it, so "
    "they need Home Assistant OS or a Supervised installation with that add-on."
)
TOO_OLD = "The installed ESPHome Device Builder is too old for this. Update the add-on."


async def _async_endpoint(client: Any) -> str:
    """The URL of the add-on's MCP endpoint, on the port only the host can reach."""
    addons = [addon for addon in await client.addons.list() if ADDON_SLUG.search(addon.slug)]
    if not addons:
        raise MCPBridgeError(NOT_INSTALLED)
    addon = next((addon for addon in addons if str(addon.state) == "started"), None)
    if addon is None:
        raise MCPBridgeError(
            f"The ESPHome add-on ({addons[0].slug}) is not running. Start it first."
        )
    info = await client.addons.addon_info(addon.slug)
    if not info.ingress_port:
        raise MCPBridgeError(f"The Supervisor reports no ingress port for {addon.slug}.")
    # The add-on and Home Assistant both use the host network.
    return f"http://127.0.0.1:{info.ingress_port}/api/mcp"


async def async_call(
    context: ToolContext,
    client: Any,
    tool: str,
    arguments: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> Any:
    """Call one of the add-on's tools and return its decoded result."""
    url = await _async_endpoint(client)
    try:
        async with async_get_clientsession(context.hass).post(
            url,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as response:
            if response.status in (404, 405):
                raise MCPBridgeError(TOO_OLD)
            if response.status != 200:
                raise MCPBridgeError(f"ESPHome answered with HTTP status {response.status}.")
            reply = await response.json()
    except TimeoutError as err:
        raise MCPBridgeError(
            f"ESPHome did not answer within {timeout:.0f} seconds. The request may still have "
            "taken effect, so check before repeating it."
        ) from err
    except (aiohttp.ClientError, ValueError) as err:
        raise MCPBridgeError(f"Cannot talk to the ESPHome add-on: {err}") from err

    if error := reply.get("error"):
        message = str(error.get("message"))
        raise MCPBridgeError(TOO_OLD if message.startswith("Unknown tool") else message)
    result = reply["result"]
    text = "".join(block.get("text", "") for block in result["content"])
    if result.get("isError"):
        raise MCPBridgeError(f"ESPHome: {text}")
    try:
        return json.loads(text)
    except ValueError:
        return text
