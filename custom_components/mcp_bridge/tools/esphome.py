"""ESPHome tools: device YAML, validation, firmware builds and logs."""

from __future__ import annotations

import re
from typing import Any

from ..const import GROUP_ESPHOME
from ..context import ToolContext
from ..errors import InvalidInput
from ..esphome_client import DEFAULT_TIMEOUT, async_call
from ..registry import require, tool
from ..schema import array, boolean, enum, integer, obj, schema, string
from .supervisor import _supervisor_client

#: `esphome config` may have to download external components first.
VALIDATE_TIMEOUT = 300
DEFAULT_LOG_SECONDS = 8
MAX_LOG_SECONDS = 300

SECRETS_FILE = re.compile(r"(?:^|[/\\])secrets\.[^/\\]*$", re.IGNORECASE)

CONFIGURATION = string(
    "The device's YAML file name from list_esphome_devices, e.g. `living-room.yaml`."
)
EXPECTED_HASH = string(
    "The `sha256` from get_esphome_config. Nothing is saved if the file changed since."
)
TAIL_LINES = integer(
    "How many output lines to return, counted from the end. Default 50.", minimum=0, maximum=1000
)
LIMIT = integer("Maximum number of results. Default 20.", minimum=1, maximum=100)
PORT = string("`OTA` (default), an IP address or host name, or a serial port on the host.")


async def _call(
    context: ToolContext,
    name: str,
    args: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> Any:
    """Forward a call to the add-on as an administrator."""
    context.check_admin()
    arguments = {key: value for key, value in args.items() if value is not None}
    return await async_call(
        context, _supervisor_client(context), name, arguments, timeout=timeout
    )


# Devices and their YAML -----------------------------------------------------
@tool(
    name="list_esphome_devices",
    group=GROUP_ESPHOME,
    title="List ESPHome devices",
    description="""
Every device configured in the ESPHome Device Builder, with its YAML file name
(`configuration`), whether it is online, its address and its firmware version. The other
ESPHome tools take that file name.
""",
    input_schema=schema({}),
    admin=True,
)
async def list_esphome_devices(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List devices."""
    devices = await _call(context, "list_devices", {})
    return {"count": len(devices), "devices": devices}


@tool(
    name="get_esphome_config",
    group=GROUP_ESPHOME,
    title="Read an ESPHome config",
    description="""
The YAML of an ESPHome device and its `sha256`, which edit_esphome_config and
update_esphome_config need. Secrets files cannot be read; use list_esphome_secret_names.
""",
    input_schema=schema({"configuration": CONFIGURATION}, ["configuration"]),
    admin=True,
    # Edits need the exact text, so a cut or refused answer would block them.
    unbounded=True,
)
async def get_esphome_config(context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Read a device's YAML."""
    (configuration,) = require(args, "configuration")
    if SECRETS_FILE.search(str(configuration)):
        raise InvalidInput(
            "Secrets files are not readable here. Use list_esphome_secret_names for the names "
            "and set_esphome_secret to add or replace one."
        )
    return await _call(
        context, "get_config", {"configuration": configuration, "with_hash": True}
    )


@tool(
    name="edit_esphome_config",
    group=GROUP_ESPHOME,
    title="Edit part of an ESPHome config",
    description="""
Change parts of a device's YAML by exact text replacement. This is the preferred way to edit
one: read it with get_esphome_config, then pass its `sha256` as `expected_hash`. Edits apply
in order, each `old_text` must occur exactly once, and if one fails nothing is saved. Returns
the new `sha256`.

This only saves the file. Run validate_esphome_config afterwards; the device keeps its old
firmware until install_esphome_firmware.
""",
    input_schema=schema(
        {
            "configuration": CONFIGURATION,
            "edits": array(
                "The replacements, applied in order.",
                {
                    "type": "object",
                    "properties": {
                        "old_text": string(
                            "The exact text to replace, with enough context to be unique.",
                            minLength=1,
                        ),
                        "new_text": string("The text to put in its place; empty deletes it."),
                    },
                    "required": ["old_text", "new_text"],
                    "additionalProperties": False,
                },
                minItems=1,
                maxItems=64,
            ),
            "expected_hash": EXPECTED_HASH,
        },
        ["configuration", "edits", "expected_hash"],
    ),
    write=True,
    admin=True,
)
async def edit_esphome_config(context: ToolContext, args: dict[str, Any]) -> Any:
    """Replace parts of a device's YAML."""
    require(args, "configuration", "edits", "expected_hash")
    return await _call(context, "edit_config", args)


@tool(
    name="update_esphome_config",
    group=GROUP_ESPHOME,
    title="Replace an ESPHome config",
    description="""
Replace a device's whole YAML. Use edit_esphome_config for anything smaller than a rewrite.
Read the file with get_esphome_config first and pass its `sha256` as `expected_hash`. New
devices are made with create_esphome_device. Run validate_esphome_config afterwards.
""",
    input_schema=schema(
        {
            "configuration": CONFIGURATION,
            "content": string("The complete new YAML."),
            "expected_hash": EXPECTED_HASH,
        },
        ["configuration", "content", "expected_hash"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def update_esphome_config(context: ToolContext, args: dict[str, Any]) -> Any:
    """Replace a device's YAML."""
    require(args, "configuration", "content", "expected_hash")
    return await _call(context, "update_config", args)


@tool(
    name="create_esphome_device",
    group=GROUP_ESPHOME,
    title="Create an ESPHome device",
    description="""
Create the YAML for a new ESPHome device. Find `board_id` with search_esphome_boards. Wi-Fi
is taken from the secrets `wifi_ssid` and `wifi_password`; check that they exist with
list_esphome_secret_names. The first installation on a new board usually needs a USB cable.
""",
    input_schema=schema(
        {
            "name": string("The host name, e.g. `living-room-sensor`."),
            "friendly_name": string("The name shown to people."),
            "board_id": string("A board id from search_esphome_boards."),
        },
        ["name"],
    ),
    write=True,
    admin=True,
)
async def create_esphome_device(context: ToolContext, args: dict[str, Any]) -> Any:
    """Create a device."""
    require(args, "name")
    return await _call(context, "create_device", args, timeout=VALIDATE_TIMEOUT)


@tool(
    name="add_esphome_component",
    group=GROUP_ESPHOME,
    title="Add a component to an ESPHome config",
    description="""
Add a component from ESPHome's catalog to a device's YAML and save it. Find the id with
search_esphome_components and its fields with get_esphome_component.
""",
    input_schema=schema(
        {
            "configuration": CONFIGURATION,
            "component_id": string("A catalog id, e.g. `sensor.dht`."),
            "fields": obj("Config values by field name.", additionalProperties=True),
        },
        ["configuration", "component_id"],
    ),
    write=True,
    admin=True,
)
async def add_esphome_component(context: ToolContext, args: dict[str, Any]) -> Any:
    """Add a component."""
    require(args, "configuration", "component_id")
    return await _call(context, "add_component", args)


@tool(
    name="validate_esphome_config",
    group=GROUP_ESPHOME,
    title="Validate an ESPHome config",
    description="""
Check a device's saved YAML with ESPHome itself, without building anything. Run this after
every change and before installing. It can take a minute.
""",
    input_schema=schema(
        {"configuration": CONFIGURATION, "tail_lines": TAIL_LINES}, ["configuration"]
    ),
    admin=True,
)
async def validate_esphome_config(context: ToolContext, args: dict[str, Any]) -> Any:
    """Validate a config."""
    require(args, "configuration")
    return await _call(context, "validate_config", args, timeout=VALIDATE_TIMEOUT)


# Firmware -------------------------------------------------------------------
@tool(
    name="compile_esphome_firmware",
    group=GROUP_ESPHOME,
    title="Compile ESPHome firmware",
    description="""
Build a device's firmware without installing it. Builds take minutes, so this returns a
`job_id` at once; follow it with get_esphome_job.
""",
    input_schema=schema({"configuration": CONFIGURATION}, ["configuration"]),
    write=True,
    admin=True,
)
async def compile_esphome_firmware(context: ToolContext, args: dict[str, Any]) -> Any:
    """Queue a compile."""
    require(args, "configuration")
    return await _call(context, "compile", args)


@tool(
    name="install_esphome_firmware",
    group=GROUP_ESPHOME,
    title="Install ESPHome firmware",
    description="""
Build a device's firmware and flash it onto the device. Returns `job_id` for the build and
`upload_job_id` for the upload; follow both with get_esphome_job. An offline device gets the
update when it is next reachable (`deferred`).

A flash cannot be undone. Firmware that builds but lacks a working `wifi`, `api` or `ota`
section, or is for the wrong board, leaves a device only a USB cable can recover. Validate
first, and install only when the user asked for it.
""",
    input_schema=schema({"configuration": CONFIGURATION, "port": PORT}, ["configuration"]),
    write=True,
    admin=True,
    dangerous=True,
    destructive=True,
)
async def install_esphome_firmware(context: ToolContext, args: dict[str, Any]) -> Any:
    """Queue a compile and upload."""
    require(args, "configuration")
    return await _call(context, "install", args)


@tool(
    name="get_esphome_job",
    group=GROUP_ESPHOME,
    title="Get an ESPHome firmware job",
    description="Status, progress and the last output lines of a firmware build or upload.",
    input_schema=schema(
        {"job_id": string("The job id."), "tail_lines": TAIL_LINES}, ["job_id"]
    ),
    admin=True,
)
async def get_esphome_job(context: ToolContext, args: dict[str, Any]) -> Any:
    """Read a job."""
    require(args, "job_id")
    return await _call(context, "get_job", args)


@tool(
    name="cancel_esphome_job",
    group=GROUP_ESPHOME,
    title="Cancel an ESPHome firmware job",
    description="""
Cancel a queued or running firmware job. A running one may still finish, so check it with
get_esphome_job.
""",
    input_schema=schema({"job_id": string("The job id.")}, ["job_id"]),
    write=True,
    admin=True,
)
async def cancel_esphome_job(context: ToolContext, args: dict[str, Any]) -> Any:
    """Cancel a job."""
    require(args, "job_id")
    return await _call(context, "cancel_job", args)


@tool(
    name="get_esphome_logs",
    group=GROUP_ESPHOME,
    title="Get ESPHome device logs",
    description="""
Listen to a device's live log for a few seconds and return what it printed. Use it to check a
device after an installation or to see why a sensor does not report.
""",
    input_schema=schema(
        {
            "configuration": CONFIGURATION,
            "duration": integer(
                f"Seconds to listen. Default {DEFAULT_LOG_SECONDS}.",
                minimum=1,
                maximum=MAX_LOG_SECONDS,
            ),
            "tail_lines": TAIL_LINES,
            "level": enum(
                "Keep this level and more severe ones.",
                ["ERROR", "WARN", "INFO", "CONFIG", "DEBUG", "VERBOSE", "VERY_VERBOSE"],
            ),
            "tags": array("Keep only lines with these log tags, e.g. `sensor`.", maxItems=20),
            "port": PORT,
        },
        ["configuration"],
    ),
    admin=True,
)
async def get_esphome_logs(context: ToolContext, args: dict[str, Any]) -> Any:
    """Capture live logs."""
    require(args, "configuration")
    duration = args.get("duration") or DEFAULT_LOG_SECONDS
    return await _call(context, "get_logs", args, timeout=duration + DEFAULT_TIMEOUT)


# Catalog --------------------------------------------------------------------
@tool(
    name="search_esphome_components",
    group=GROUP_ESPHOME,
    title="Search ESPHome components",
    description="Search ESPHome's component catalog, e.g. for a sensor model.",
    input_schema=schema({"query": string("Search text."), "limit": LIMIT}, ["query"]),
    admin=True,
)
async def search_esphome_components(context: ToolContext, args: dict[str, Any]) -> Any:
    """Search components."""
    require(args, "query")
    return await _call(context, "search_components", args)


@tool(
    name="get_esphome_component",
    group=GROUP_ESPHOME,
    title="Get ESPHome component docs",
    description="""
The config fields of an ESPHome component, with types, defaults and allowed values. Read this
rather than writing component YAML from memory.
""",
    input_schema=schema(
        {
            "component_id": string("A catalog id, e.g. `sensor.dht`."),
            "platform": string("Target platform, e.g. `esp32`, to resolve its defaults."),
            "board_id": string("A board id, to resolve the defaults of its chip."),
            "include_advanced": boolean("Include advanced fields. Default false."),
        },
        ["component_id"],
    ),
    admin=True,
)
async def get_esphome_component(context: ToolContext, args: dict[str, Any]) -> Any:
    """Read a component's fields."""
    require(args, "component_id")
    return await _call(context, "get_component", args)


@tool(
    name="search_esphome_boards",
    group=GROUP_ESPHOME,
    title="Search ESPHome boards",
    description="Search the boards ESPHome knows, by name or chip, for create_esphome_device.",
    input_schema=schema(
        {"query": string("Search text, e.g. `esp32-c3`."), "limit": LIMIT}, ["query"]
    ),
    admin=True,
)
async def search_esphome_boards(context: ToolContext, args: dict[str, Any]) -> Any:
    """Search boards."""
    require(args, "query")
    return await _call(context, "search_boards", args)


# Secrets --------------------------------------------------------------------
@tool(
    name="list_esphome_secret_names",
    group=GROUP_ESPHOME,
    title="List ESPHome secret names",
    description="""
The names defined in ESPHome's secrets.yaml, without their values. Use one in a config as
`!secret <name>`.
""",
    input_schema=schema({}),
    admin=True,
)
async def list_esphome_secret_names(context: ToolContext, args: dict[str, Any]) -> Any:
    """List secret names."""
    return await _call(context, "list_secret_names", {})


@tool(
    name="set_esphome_secret",
    group=GROUP_ESPHOME,
    title="Set an ESPHome secret",
    description="""
Add a secret to ESPHome's secrets.yaml. Replacing an existing one needs `overwrite`, and the
old value is then lost.
""",
    input_schema=schema(
        {
            "name": string("The secret's name, e.g. `wifi_password`."),
            "value": string("The secret's value."),
            "overwrite": boolean("Replace an existing value. Default false."),
        },
        ["name", "value"],
    ),
    write=True,
    admin=True,
    destructive=True,
)
async def set_esphome_secret(context: ToolContext, args: dict[str, Any]) -> Any:
    """Set a secret."""
    require(args, "name", "value")
    return await _call(context, "set_secret", args)
