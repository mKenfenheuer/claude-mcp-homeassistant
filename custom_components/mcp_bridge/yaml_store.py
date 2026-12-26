"""Read and write the YAML files behind UI-editable automations, scripts and scenes.

Home Assistant stores these in `automations.yaml`, `scripts.yaml` and
`scenes.yaml` and edits them through REST endpoints that only the frontend uses.
This mirrors that file handling - same paths, same atomic write, same validators -
so configuration written here is indistinguishable from configuration written in
the UI, and stays editable there.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from homeassistant.core import HomeAssistant
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.yaml import dump as yaml_dump, load_yaml, parse_yaml

from .backups import BackupStore
from .config_utils import check_hash, config_hash
from .const import CONFIG_BACKUP_KEY
from .errors import InvalidInput, MCPBridgeError
from .json_patch import json_equal

_LOGGER = logging.getLogger(__name__)

Kind = Literal["automation", "script", "scene"]
#: Turns the current config (None if there is none) into the new one (None deletes).
Build = Callable[[dict[str, Any] | None], Awaitable[dict[str, Any] | None]]

#: One lock per file, so concurrent tool calls cannot interleave read/write cycles.
_LOCKS: dict[str, asyncio.Lock] = {}


def _lock_for(path: str) -> asyncio.Lock:
    """The mutation lock for a config file."""
    return _LOCKS.setdefault(path, asyncio.Lock())


def new_config_id() -> str:
    """Generate an id the way the Home Assistant frontend does."""
    return str(int(time.time() * 1000))


@dataclass(slots=True)
class Change:
    """The outcome of one edit."""

    key: str
    previous: dict[str, Any] | None
    config: dict[str, Any] | None
    #: Whether the file was written.
    saved: bool = False
    backup_id: str | None = None

    @property
    def config_hash(self) -> str | None:
        """Hash of the new config."""
        return None if self.config is None else config_hash(self.config)


class YamlConfigStore:
    """A UI-editable YAML config file."""

    def __init__(
        self, hass: HomeAssistant, filename: str, shape: Literal["list", "dict"], *, label: Kind
    ) -> None:
        """Initialise."""
        self.hass = hass
        self.filename = filename
        self.shape = shape
        self.label = label
        self.backups = BackupStore(hass, f"{CONFIG_BACKUP_KEY}.{label}")

    @property
    def path(self) -> str:
        """Absolute path of the config file."""
        return self.hass.config.path(self.filename)

    # Raw file access ---------------------------------------------------------
    def _read_sync(self) -> Any:
        """Read the file, returning an empty container when it does not exist."""
        if not os.path.isfile(self.path):
            return [] if self.shape == "list" else {}
        data = load_yaml(self.path)
        if data is None:
            return [] if self.shape == "list" else {}
        expected = list if self.shape == "list" else dict
        if not isinstance(data, expected):
            raise MCPBridgeError(
                f"{self.filename} does not contain a YAML {expected.__name__}; refusing to touch it."
            )
        return data

    def _position(self, data: Any, key: str) -> Any:
        """The index or key of an item in the file, or None."""
        if self.shape == "dict":
            return next((name for name in data if str(name) == key), None)
        for index, item in enumerate(data):
            if isinstance(item, dict) and "id" in item and str(item["id"]) == key:
                return index
        return None

    def _swap_sync(
        self, key: str, previous: dict[str, Any] | None, config: dict[str, Any] | None
    ) -> None:
        """Replace one item, provided it still is what the edit was based on.

        The lock does not cover Home Assistant's own editor, which may have saved
        while the edit was being validated.
        """
        data = self._read_sync()
        position = self._position(data, key)
        self.check_hash(
            None if position is None else data[position],
            None if previous is None else config_hash(previous),
        )
        if config is None:
            del data[position]
        elif position is not None:
            data[position] = config
        elif self.shape == "dict":
            data[key] = config
        else:
            data.append(config)
        write_utf8_file_atomic(self.path, yaml_dump(data))

    async def async_read(self) -> Any:
        """Read the whole file."""
        return await self.hass.async_add_executor_job(self._read_sync)

    # Item access ------------------------------------------------------------
    async def async_items(self) -> list[tuple[str, dict[str, Any]]]:
        """Every (key, config) pair in the file."""
        data = await self.async_read()
        if self.shape == "dict":
            return [(str(key), value) for key, value in data.items() if isinstance(value, dict)]
        items: list[tuple[str, dict[str, Any]]] = []
        for index, item in enumerate(data):
            if not isinstance(item, dict):
                continue
            items.append((str(item.get("id", f"#{index}")), item))
        return items

    async def async_get(self, key: str) -> dict[str, Any] | None:
        """One config item, or None."""
        for item_key, config in await self.async_items():
            if item_key == key:
                return config
        return None

    def check_hash(self, current: Any, expected_hash: str | None) -> None:
        """Raise unless `current` is the version the client last read."""
        check_hash(current, expected_hash, what=self.label, read_with=f"get_{self.label}")

    async def async_change(
        self,
        key: str | None,
        build: Build,
        *,
        expected_hash: str | None = None,
        dry_run: bool = False,
    ) -> Change:
        """Create, replace or delete one item, holding the lock from reading to writing.

        `build` gets a copy of the current config, so whatever it validates or
        merges is based on what is really in the file. Without a `key` a new item
        gets a fresh id.
        """
        async with _lock_for(self.path):
            items = dict(await self.async_items())
            if key is None:
                number = int(new_config_id())
                while str(number) in items:
                    number += 1
                key = str(number)
            elif self.shape == "list" and key.startswith("#") and "id" not in items.get(key, {}):
                raise InvalidInput(
                    f"This {self.label} has no `id` in {self.filename}, so it cannot be edited. "
                    "Add an id there first."
                )
            current = items.get(key)
            if expected_hash is not None:
                self.check_hash(current, expected_hash)

            config = await build(copy.deepcopy(current))
            if config is not None and self.shape == "list" and str(config.get("id")) != key:
                config = {**config, "id": key}
            change = Change(key, current, config)
            if dry_run or json_equal(current, config):
                return change

            if current is not None:
                # As YAML text, which keeps what JSON would lose, such as number keys.
                change.backup_id = await self.backups.async_add(
                    current,
                    item_id=key,
                    name=str(current.get("alias") or current.get("name") or key),
                    stored=yaml_dump(current),
                )
            await self.hass.async_add_executor_job(self._swap_sync, key, current, config)
            change.saved = True
        _LOGGER.debug("Wrote %s %s", self.label, key)
        return change

    async def async_backup_config(self, backup: dict[str, Any]) -> dict[str, Any]:
        """The config held in a backup."""
        return await self.hass.async_add_executor_job(parse_yaml, backup["config"])


def automation_store(hass: HomeAssistant) -> YamlConfigStore:
    """The automations.yaml store."""
    from homeassistant.config import AUTOMATION_CONFIG_PATH  # noqa: PLC0415

    return YamlConfigStore(hass, AUTOMATION_CONFIG_PATH, "list", label="automation")


def script_store(hass: HomeAssistant) -> YamlConfigStore:
    """The scripts.yaml store."""
    from homeassistant.config import SCRIPT_CONFIG_PATH  # noqa: PLC0415

    return YamlConfigStore(hass, SCRIPT_CONFIG_PATH, "dict", label="script")


def scene_store(hass: HomeAssistant) -> YamlConfigStore:
    """The scenes.yaml store."""
    from homeassistant.config import SCENE_CONFIG_PATH  # noqa: PLC0415

    return YamlConfigStore(hass, SCENE_CONFIG_PATH, "list", label="scene")


async def async_validate(
    hass: HomeAssistant, kind: Kind, key: str, config: dict[str, Any]
) -> None:
    """Validate a config item with Home Assistant's own validator.

    Raises :class:`InvalidInput` with the validator's message, which is the same
    message the UI editor would show.
    """
    # Validators may modify what they are given.
    config = copy.deepcopy(config)
    if kind == "scene":
        from homeassistant.components.homeassistant.scene import (  # noqa: PLC0415
            PLATFORM_SCHEMA,
        )

        try:
            PLATFORM_SCHEMA({"platform": "homeassistant", "states": [config]})
        except Exception as err:  # noqa: BLE001 - whichever schema library is in use
            raise InvalidInput(f"Invalid scene config: {err}") from err
        return

    try:
        if kind == "automation":
            from homeassistant.components.automation.config import (  # noqa: PLC0415
                async_validate_config_item,
            )
        else:
            from homeassistant.components.script.config import (  # noqa: PLC0415
                async_validate_config_item,
            )
    except ImportError as err:  # pragma: no cover - component always present
        raise MCPBridgeError(f"Cannot validate {kind} config: {err}") from err

    try:
        await async_validate_config_item(hass, key, config)
    except InvalidInput:
        raise
    except Exception as err:  # noqa: BLE001 - voluptuous and HA errors both land here
        raise InvalidInput(f"Invalid {kind} config: {err}") from err
