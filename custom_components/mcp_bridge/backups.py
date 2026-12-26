"""Earlier versions of configs that were replaced or deleted through this server."""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .config_utils import compact, config_hash
from .const import BACKUP_STORAGE_VERSION, MAX_BACKUPS_PER_FILE, MAX_BACKUPS_PER_ITEM


class BackupStore:
    """One backup file. Callers hold the lock of whatever they are changing."""

    def __init__(self, hass: HomeAssistant, key: str) -> None:
        """Initialise."""
        self._store: Store[dict[str, Any]] = Store(
            hass, BACKUP_STORAGE_VERSION, key, atomic_writes=True
        )

    async def async_list(self) -> list[dict[str, Any]]:
        """Every backup including its config, newest first."""
        return list((await self._store.async_load() or {}).get("backups", []))

    async def async_add(
        self,
        config: Any,
        *,
        item_id: str | None = None,
        name: str | None = None,
        stored: Any = None,
    ) -> str:
        """Store a backup of `config` and drop the oldest ones.

        `stored` is what to write instead of `config`, for data JSON cannot hold.
        """
        backup = {
            "backup_id": uuid.uuid4().hex[:12],
            "created_at": dt_util.utcnow().isoformat(),
            "size": len(compact(config)),
            "config_hash": config_hash(config),
            "config": config if stored is None else stored,
        }
        if item_id is not None:
            backup |= {"item_id": item_id, "name": name}

        kept: list[dict[str, Any]] = []
        per_item: Counter[str | None] = Counter()
        for entry in (backup, *await self.async_list()):
            per_item[entry.get("item_id")] += 1
            if per_item[entry.get("item_id")] <= MAX_BACKUPS_PER_ITEM:
                kept.append(entry)
        await self._store.async_save({"backups": kept[:MAX_BACKUPS_PER_FILE]})
        return backup["backup_id"]


def without_config(backup: dict[str, Any]) -> dict[str, Any]:
    """A backup as shown in a list."""
    return {key: value for key, value in backup.items() if key != "config"}
