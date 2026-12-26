"""Load and save dashboards safely: locking, conflict detection and backups."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from .backups import BackupStore
from .config_utils import check_hash, config_hash, normalize
from .const import DASHBOARD_BACKUP_KEY, DOMAIN
from .context import ToolContext
from .errors import InvalidInput, MCPBridgeError, NotAllowed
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


async def async_hidden_dashboards(
    context: ToolContext, url_paths: list[str | None]
) -> set[str | None]:
    """Those dashboards that are marked as visible to administrators only.

    Home Assistant leaves them out of a normal user's sidebar and does not open
    them, so they are not readable here either.
    """
    if context.user.is_admin:
        return set()
    panels = await context.ws.call("get_panels")
    return {path for path in url_paths if (path or LOVELACE_DOMAIN) not in panels}


async def async_check_visible(context: ToolContext, url_path: str | None) -> None:
    """Raise if the dashboard is hidden from this user."""
    if await async_hidden_dashboards(context, [url_path]):
        raise NotAllowed(
            f"There is no dashboard with url_path {url_path!r}, or it is for administrators only."
        )


@dataclass(slots=True)
class DashboardStore:
    """One dashboard, as resolved from its url_path."""

    context: ToolContext
    url_path: str | None
    mode: str
    #: Home Assistant's own id of the dashboard; None for the default one.
    dashboard_id: str | None

    @staticmethod
    def _loaded(context: ToolContext) -> dict[str | None, Any]:
        """Home Assistant's dashboards by url_path; None is the default one."""
        data = context.hass.data.get(LOVELACE_DOMAIN)
        # Before 2025.2 this was a plain dict.
        dashboards = (
            data.get("dashboards") if isinstance(data, dict) else getattr(data, "dashboards", None)
        )
        if dashboards is None:
            raise MCPBridgeError("The lovelace integration is not loaded")
        return dashboards

    @classmethod
    def url_paths(cls, context: ToolContext) -> list[str | None]:
        """The url_path of every dashboard, each dashboard once."""
        try:
            dashboards = cls._loaded(context)
        except MCPBridgeError:
            return []
        return [path for path in dashboards if path is not None or LOVELACE_DOMAIN not in dashboards]

    @classmethod
    def resolve(cls, context: ToolContext, url_path: str | None) -> DashboardStore:
        """Find a dashboard the way Home Assistant does."""
        dashboards = cls._loaded(context)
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

    @staticmethod
    def check_hash(current: Any, expected_hash: str | None) -> None:
        """Raise unless `current` is the version the client last read."""
        check_hash(
            current, expected_hash, what="dashboard", read_with="get_dashboard_config"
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
            backup_id = await self.async_backup(current)
            # The lock does not cover the dashboard editor in the frontend, which
            # may have saved while the backup was being written.
            self.check_hash(await self.async_load(), config_hash(current))
        await self.context.ws.call(
            "lovelace/config/save", {"url_path": self.url_path, "config": config}
        )
        return {"config_hash": config_hash(config), "backup_id": backup_id}

    # Backups -----------------------------------------------------------------
    @property
    def _backups(self) -> BackupStore:
        """The backup file, named like Home Assistant's file for the dashboard."""
        key = DASHBOARD_BACKUP_KEY
        if self.dashboard_id is not None:
            key = f"{key}.{self.dashboard_id}"
        return BackupStore(self.context.hass, key)

    async def async_backups(self) -> list[dict[str, Any]]:
        """Every backup including its config, newest first."""
        return await self._backups.async_list()

    async def async_backup(self, config: Any) -> str:
        """Store a backup and drop the oldest ones. Call with the lock held."""
        return await self._backups.async_add(config)
