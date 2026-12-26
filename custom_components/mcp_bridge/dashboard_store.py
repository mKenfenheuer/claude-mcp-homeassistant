"""Load and save dashboards safely: locking, conflict detection and backups."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DASHBOARD_BACKUP_KEY,
    DASHBOARD_BACKUP_VERSION,
    DOMAIN,
    MAX_DASHBOARD_BACKUPS,
)
from .context import ToolContext
from .dashboard_config import compact, config_hash, normalize
from .errors import Conflict, InvalidInput, MCPBridgeError
from .ws import WebSocketCommandError

LOVELACE_DOMAIN = "lovelace"
LOCKS_KEY = f"{DOMAIN}_dashboard_locks"


async def async_load_config(context: ToolContext, url_path: str | None) -> Any:
    """A private copy of a dashboard's config, or None when it has none stored."""
    try:
        return await context.ws.call("lovelace/config", {"url_path": url_path})
    except WebSocketCommandError as err:
        if err.code != "config_not_found":
            raise
        return None


def check_hash(current: Any, expected_hash: str | None) -> None:
    """Raise unless `current` is the version the client last read."""
    actual = None if current is None else config_hash(current)
    if expected_hash == actual:
        return
    if actual is None:
        raise Conflict(
            "Conflict: this dashboard has no stored configuration (any more), so "
            "`expected_hash` cannot match. Nothing was saved."
        )
    raise Conflict(
        "Conflict: the dashboard changed since you read it, so nothing was saved. "
        f"The current config_hash is {actual}. Read the affected parts again with "
        "get_dashboard_config before retrying; pointers may have shifted."
    )


@dataclass(slots=True)
class DashboardStore:
    """One dashboard, as resolved from its url_path."""

    context: ToolContext
    url_path: str | None
    mode: str
    #: Home Assistant's own id of the dashboard; None for the default one.
    dashboard_id: str | None

    @classmethod
    def resolve(cls, context: ToolContext, url_path: str | None) -> DashboardStore:
        """Find a dashboard the way Home Assistant does."""
        data = context.hass.data.get(LOVELACE_DOMAIN)
        # Before 2025.2 this was a plain dict.
        dashboards = (
            data.get("dashboards") if isinstance(data, dict) else getattr(data, "dashboards", None)
        )
        if dashboards is None:
            raise MCPBridgeError("The lovelace integration is not loaded")
        # The default dashboard may be registered as "lovelace". Both spellings
        # must end up at the same lock and the same backups.
        dashboard = (
            dashboards.get(LOVELACE_DOMAIN) or dashboards.get(None)
            if url_path is None
            else dashboards.get(url_path)
        )
        if dashboard is None:
            raise InvalidInput(
                f"There is no dashboard with url_path {url_path!r}. See list_dashboards."
            )
        config = dashboard.config or {}
        return cls(context, url_path, dashboard.mode, config.get("id"))

    def check_writable(self) -> None:
        """Raise if the dashboard is defined in YAML."""
        if self.mode == "yaml":
            raise InvalidInput(
                "This dashboard is in YAML mode: it can be read here, but only changed by "
                "editing its YAML file. Nothing was saved."
            )

    @property
    def lock(self) -> asyncio.Lock:
        """Held from loading a config until it is saved."""
        locks = self.context.hass.data.setdefault(LOCKS_KEY, {})
        return locks.setdefault(self.dashboard_id, asyncio.Lock())

    async def async_load(self) -> Any:
        """The current config, or None."""
        return await async_load_config(self.context, self.url_path)

    async def async_save(self, current: Any, config: Any) -> dict[str, Any]:
        """Back up `current`, then replace it with `config`. Call with the lock held."""
        config = normalize(config)
        backup_id = None
        if current is not None:
            backup_id = await self._async_backup(current)
            # The lock does not cover the dashboard editor in the frontend, which
            # may have saved while the backup was being written.
            check_hash(await self.async_load(), config_hash(current))
        await self.context.ws.call(
            "lovelace/config/save", {"url_path": self.url_path, "config": config}
        )
        return {"config_hash": config_hash(config), "backup_id": backup_id}

    # Backups -----------------------------------------------------------------
    @property
    def _store(self) -> Store[dict[str, Any]]:
        """The backup file, named like Home Assistant's file for the dashboard."""
        key = DASHBOARD_BACKUP_KEY
        if self.dashboard_id is not None:
            key = f"{key}.{self.dashboard_id}"
        return Store(self.context.hass, DASHBOARD_BACKUP_VERSION, key, atomic_writes=True)

    async def async_backups(self) -> list[dict[str, Any]]:
        """Every backup including its config, newest first."""
        return list((await self._store.async_load() or {}).get("backups", []))

    async def _async_backup(self, config: Any) -> str:
        """Store a backup and drop the oldest ones."""
        backup = {
            "backup_id": uuid.uuid4().hex[:12],
            "created_at": dt_util.utcnow().isoformat(),
            "size": len(compact(config)),
            "config_hash": config_hash(config),
            "config": config,
        }
        backups = [backup, *await self.async_backups()][:MAX_DASHBOARD_BACKUPS]
        await self._store.async_save({"backups": backups})
        return backup["backup_id"]
