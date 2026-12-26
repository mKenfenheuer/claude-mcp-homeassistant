"""Per-request context handed to every tool implementation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from homeassistant.auth.models import RefreshToken, User
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.core import Context, HomeAssistant

from .config_utils import compact
from .const import CONF_MAX_CHARS, CONF_MAX_RESULTS, DEFAULT_MAX_CHARS, DEFAULT_MAX_RESULTS
from .errors import InvalidInput, NotAllowed, NotExposed
from .exposure import Exposure
from .ws import WebSocketInvoker


@dataclass(slots=True)
class ToolContext:
    """Everything a tool needs to do its job."""

    hass: HomeAssistant
    user: User
    refresh_token: RefreshToken
    options: dict[str, Any]
    exposure: Exposure
    ws: WebSocketInvoker
    scopes: frozenset[str]
    #: The issued token this request came in on; None for Home Assistant tokens.
    token_id: str | None = None
    #: Flow id -> "config" | "options", so a flow can be resumed by the right manager.
    runtime_flows: dict[str, str] = field(default_factory=dict)

    @property
    def ha_context(self) -> Context:
        """A Home Assistant context attributing actions to the real user."""
        return Context(user_id=self.user.id)

    @property
    def max_results(self) -> int:
        """Cap on list-shaped responses."""
        return int(self.options.get(CONF_MAX_RESULTS, DEFAULT_MAX_RESULTS))

    @property
    def max_chars(self) -> int:
        """Cap on the length of an answer; 0 means unlimited."""
        return int(self.options.get(CONF_MAX_CHARS, DEFAULT_MAX_CHARS))

    def page(
        self, items: list[Any], args: dict[str, Any], *, share: float = 0.9
    ) -> tuple[list[Any], dict[str, Any]]:
        """Pick the items to return, and the fields telling the client what is missing.

        Stops at the configured number of items, or when they fill `share` of the
        longest allowed answer. At least one item is always returned.
        """
        for name in ("limit", "offset"):
            value = args.get(name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise InvalidInput(f"`{name}` must be a non-negative integer")
        offset = args.get("offset") or 0
        cap = min(args.get("limit") or self.max_results, self.max_results)
        budget = self.max_chars * share if self.max_chars else float("inf")
        selected: list[Any] = []
        for item in items[offset : offset + cap]:
            budget -= len(compact(item)) + 1
            if selected and budget < 0:
                break
            selected.append(item)
        end = offset + len(selected)
        info: dict[str, Any] = {"total_matching": len(items), "truncated": end < len(items)}
        if end < len(items):
            info["next_offset"] = end
        return selected, info

    # Permissions -------------------------------------------------------------
    def check_exposed(self, *entity_ids: str) -> None:
        """Raise unless every entity is exposed to MCP clients."""
        blocked = self.exposure.blocked([eid for eid in entity_ids if eid])
        if blocked:
            raise NotExposed(
                "Not exposed to MCP clients: "
                + ", ".join(sorted(blocked))
                + ". Adjust the entity filter in the MCP Bridge options to allow it."
            )

    def check_read(self, *entity_ids: str) -> None:
        """Raise unless the user may read every entity."""
        self.check_exposed(*entity_ids)
        if self.user.is_admin:
            return
        for entity_id in entity_ids:
            if not self.user.permissions.check_entity(entity_id, POLICY_READ):
                raise NotAllowed(f"User {self.user.name!r} may not read {entity_id}")

    def can_read(self, entity_id: str) -> bool:
        """Whether an entity is exposed and the user may read it, for filtering lists."""
        return self.exposure.is_exposed(entity_id) and (
            self.user.is_admin or self.user.permissions.check_entity(entity_id, POLICY_READ)
        )

    def check_include_config(self, args: dict[str, Any]) -> bool:
        """Whether a list should contain configs, which only administrators may read."""
        if not args.get("include_config"):
            return False
        if not self.user.is_admin:
            raise NotAllowed("`include_config` needs a Home Assistant administrator account.")
        return True

    def check_control(self, *entity_ids: str) -> None:
        """Raise unless the user may control every entity."""
        self.check_exposed(*entity_ids)
        if self.user.is_admin:
            return
        for entity_id in entity_ids:
            if not self.user.permissions.check_entity(entity_id, POLICY_CONTROL):
                raise NotAllowed(f"User {self.user.name!r} may not control {entity_id}")

    def check_admin(self) -> None:
        """Raise unless the user is a Home Assistant administrator."""
        if not self.user.is_admin:
            raise NotAllowed(
                f"User {self.user.name!r} is not an administrator; this tool needs admin rights."
            )
