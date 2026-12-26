"""ESPHome tools, against a stand-in for the Device Builder add-on."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mcp_bridge import async_migrate_entry
from custom_components.mcp_bridge.const import (
    CONF_ALLOW_DANGEROUS,
    CONF_READ_ONLY,
    CONF_TOOL_GROUPS,
    DOMAIN,
)
from custom_components.mcp_bridge.tools import esphome

from .conftest import Bridge

URL = "http://127.0.0.1:62000/api/mcp"


class Addons:
    """The part of the Supervisor client the tools use."""

    def __init__(self, **states: str) -> None:
        self.states = states

    async def list(self):
        return [SimpleNamespace(slug=slug, state=state) for slug, state in self.states.items()]

    async def addon_info(self, slug):
        return SimpleNamespace(ingress_port=62000)


@pytest.fixture
def install(monkeypatch):
    """Install add-ons, given as slug=state."""

    def _install(**states: str) -> None:
        client = SimpleNamespace(addons=Addons(**states))
        monkeypatch.setattr(esphome, "_supervisor_client", lambda context: client)

    _install(core_mosquitto="started", abc_esphome="started")
    return _install


def reply(mock, text: str, *, error: bool = False) -> None:
    """Let the add-on answer every call with `text`."""
    result = {"content": [{"type": "text", "text": text}], "isError": error}
    mock.post(URL, json={"jsonrpc": "2.0", "id": 1, "result": result})


async def test_read_and_edit(bridge, install, aioclient_mock) -> None:
    reply(aioclient_mock, json.dumps({"yaml": "a: 1\n", "sha256": "h"}))
    config = await bridge.ok("get_esphome_config", configuration="desk.yaml")
    assert config == {"yaml": "a: 1\n", "sha256": "h"}
    edit = {
        "configuration": "desk.yaml",
        "edits": [{"old_text": "1", "new_text": "2"}],
        "expected_hash": "h",
    }
    await bridge.ok("edit_esphome_config", **edit)

    calls = [call[2]["params"] for call in aioclient_mock.mock_calls]
    assert calls == [
        {"name": "get_config", "arguments": {"configuration": "desk.yaml", "with_hash": True}},
        {"name": "edit_config", "arguments": edit},
    ]


async def test_addon_errors_reach_the_client(bridge, install, aioclient_mock) -> None:
    reply(aioclient_mock, "precondition_failed: changed", error=True)
    message = await bridge.error(
        "update_esphome_config", configuration="desk.yaml", content="a: 1", expected_hash="old"
    )
    assert "precondition_failed: changed" in message


async def test_write_needs_a_hash(bridge, install, aioclient_mock) -> None:
    message = await bridge.error(
        "update_esphome_config", configuration="desk.yaml", content="a: 1"
    )
    assert "expected_hash" in message
    assert not aioclient_mock.mock_calls


@pytest.mark.parametrize("name", ["secrets.yaml", "Secrets.yml", "devices/secrets.yaml"])
async def test_secrets_are_not_readable(bridge, install, aioclient_mock, name) -> None:
    assert "not readable" in await bridge.error("get_esphome_config", configuration=name)
    assert not aioclient_mock.mock_calls


async def test_missing_stopped_and_old_addon(bridge, install, aioclient_mock) -> None:
    install(core_mosquitto="started")
    assert "not installed" in await bridge.error("list_esphome_devices")
    install(abc_esphome="stopped")
    assert "not running" in await bridge.error("list_esphome_devices")
    install(abc_esphome="started")
    aioclient_mock.post(URL, status=404)
    assert "too old" in await bridge.error("list_esphome_devices")


async def test_timeout_is_explained(bridge, install, aioclient_mock) -> None:
    aioclient_mock.post(URL, exc=TimeoutError())
    assert "may still have" in await bridge.error(
        "compile_esphome_firmware", configuration="desk.yaml"
    )


async def test_without_supervisor(bridge) -> None:
    assert "no Supervisor" in await bridge.error("list_esphome_devices")


async def test_gating(lovelace) -> None:
    async def names(is_owner=True, **options) -> set[str]:
        bridge = await Bridge(lovelace, options).login(is_owner=is_owner)
        tools = bridge.runtime.available_tools(bridge.context.user)
        return {tool.name for tool in tools if tool.group == "esphome"}

    assert "install_esphome_firmware" not in await names()
    assert "install_esphome_firmware" in await names(**{CONF_ALLOW_DANGEROUS: True})
    read_only = await names(**{CONF_READ_ONLY: True})
    assert "get_esphome_config" in read_only
    assert "edit_esphome_config" not in read_only
    assert not await names(is_owner=False)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (["states", "supervisor"], ["states", "supervisor", "esphome"]),
        (["states"], ["states"]),
    ],
)
async def test_migration_follows_the_addon_group(hass, before, after) -> None:
    entry = MockConfigEntry(domain=DOMAIN, options={CONF_TOOL_GROUPS: before}, minor_version=1)
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.options[CONF_TOOL_GROUPS] == after
    assert entry.minor_version == 2


async def test_secret_values_stay_out_of_the_log(bridge, install, aioclient_mock, caplog) -> None:
    caplog.set_level("DEBUG", logger="custom_components.mcp_bridge")
    reply(aioclient_mock, '{"name": "wifi", "created": true}')
    await bridge.ok("set_esphome_secret", name="wifi", value="hunter2")
    assert "Calling tool set_esphome_secret" in caplog.text
    assert "hunter2" not in caplog.text
