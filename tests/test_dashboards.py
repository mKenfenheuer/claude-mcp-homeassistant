"""Dashboard tools. The numbers refer to the acceptance criteria."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.mcp_bridge.dashboard_store import DashboardStore

from .conftest import Bridge


def big_config() -> dict:
    """A dashboard of more than 100,000 characters."""
    return {
        "views": [
            {
                "title": f"Raum {v}",
                "path": f"raum-{v}",
                "type": "sections",
                "sections": [
                    {
                        "type": "grid",
                        "cards": [
                            {"type": "heading", "heading": f"Bereich {v}.{s} – Übersicht"},
                            *(
                                {
                                    "type": "tile",
                                    "entity": f"light.raum_{v}_{s}_{c}",
                                    "name": f"Leuchte {c}",
                                    "tap_action": {
                                        "action": "perform-action",
                                        "perform_action": "light.toggle",
                                        "target": {"entity_id": f"light.raum_{v}_{s}_{c}"},
                                    },
                                }
                                for c in range(12)
                            ),
                        ],
                    }
                    for s in range(6)
                ],
            }
            for v in range(8)
        ]
    }


NESTED = {
    "views": [
        {
            "title": "Home",
            "badges": [{"type": "entity", "entity": "sensor.badge"}, "sensor.plain_badge"],
            "cards": [
                {
                    "type": "vertical-stack",
                    "cards": [
                        {
                            "type": "conditional",
                            "conditions": [
                                {"condition": "state", "entity": "binary_sensor.door", "state": "on"}
                            ],
                            "card": {"type": "tile", "entity": "light.desk", "name": "Schreibtisch"},
                        }
                    ],
                },
                {
                    "type": "button",
                    "name": "Alles aus",
                    "tap_action": {
                        "action": "perform-action",
                        "perform_action": "script.turn_on",
                        "target": {"entity_id": ["script.all_off"]},
                    },
                },
                {"type": "markdown", "content": "Es sind {{ states('sensor.temp') }} Grad"},
                {"type": "tile", "entity": "light.desk_2"},
            ],
        }
    ]
}


@pytest.fixture
async def big(bridge) -> dict:
    """The large dashboard, saved as the default one."""
    config = big_config()
    assert len(json.dumps(config, ensure_ascii=False, separators=(",", ":"))) > 100_000
    await bridge.ok("save_dashboard_config", config=config)
    return config


async def current_hash(bridge, **args) -> str:
    return (await bridge.ok("get_dashboard_config", outline=True, **args))["config_hash"]


# Reading ---------------------------------------------------------------------
async def test_outline_is_small(bridge, big):
    """1. The outline of a 100,000 character dashboard stays below 10,000."""
    text = await bridge.text("get_dashboard_config", outline=True)
    assert len(text) < 10_000
    views = json.loads(text)["outline"]["views"]
    assert len(views) == 8
    assert views[1]["title"] == "Raum 1"
    assert views[1]["path"] == "raum-1"
    assert views[1]["sections"][3] == {
        "pointer": "/views/1/sections/3",
        "heading": "Bereich 1.3 – Übersicht",
        "cards": 13,
    }


async def test_read_part(bridge, big):
    answer = await bridge.ok("get_dashboard_config", path="/views/1/sections/3")
    part = big["views"][1]["sections"][3]
    assert answer["config"] == part
    assert answer["size"] == len(json.dumps(part, ensure_ascii=False, separators=(",", ":")))
    assert answer["config_hash"] == await current_hash(bridge)


async def test_max_chars(bridge, big):
    whole = await bridge.ok("get_dashboard_config")
    assert whole["config"] == big
    assert whole["size"] > 100_000

    for args in ({"path": ""}, {"max_chars": 40_000}, {"path": "/views/0", "max_chars": 500}):
        message = await bridge.error("get_dashboard_config", **args)
        assert "outline" in message
        assert "path" in message
    assert (await bridge.ok("get_dashboard_config", path="", max_chars=500_000))["config"] == big


async def test_read_errors(bridge, big):
    assert "out of range" in await bridge.error("get_dashboard_config", path="/views/99")
    assert "only one of" in await bridge.error("get_dashboard_config", path="/views", outline=True)
    await bridge.error("get_dashboard_config", max_chars=0)
    await bridge.error("get_dashboard_config", outline="true")


async def test_auto_generated_dashboard(bridge):
    answer = await bridge.ok("get_dashboard_config")
    assert answer["config"] is None
    assert answer["stored_config"] is False
    assert answer["config_hash"] is None
    assert "auto-generated" in await bridge.error(
        "patch_dashboard_config",
        operations=[{"op": "add", "path": "/views/-", "value": {}}],
        expected_hash="x",
    )


# Search ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("query", "pointer", "kind", "type_", "name", "match"),
    [
        # 6. An entity inside a conditional card, and one in its conditions.
        ("light.desk", "/views/0/cards/0/cards/0/card", "card", "tile", "Schreibtisch", "/entity"),
        (
            "binary_sensor.door", "/views/0/cards/0/cards/0", "card", "conditional", None,
            "/conditions/0/entity",
        ),
        ("sensor.badge", "/views/0/badges/0", "badge", "entity", "sensor.badge", "/entity"),
        ("sensor.plain_badge", "/views/0/badges/1", "badge", None, None, ""),
        (
            "script.all_off", "/views/0/cards/1", "card", "button", "Alles aus",
            "/tap_action/target/entity_id/0",
        ),
        ("sensor.temp", "/views/0/cards/2", "card", "markdown", None, "/content"),
        ("ALLES", "/views/0/cards/1", "card", "button", "Alles aus", "/name"),
    ],
)
async def test_search(bridge, query, pointer, kind, type_, name, match):
    await bridge.ok("save_dashboard_config", config=NESTED)
    answer = await bridge.ok("search_dashboard", query=query)
    assert answer["config_hash"] == await current_hash(bridge)
    assert answer["hits"] == [
        {
            "pointer": pointer,
            "kind": kind,
            "type": type_,
            "name": name,
            "match_count": 1,
            "matches": [pointer + match],
        }
    ]


async def test_search_answer_is_bounded(bridge, big):
    answer = await bridge.ok("search_dashboard", query="light")
    assert answer["total"] == 8 * 6 * 12
    assert answer["truncated"] is True
    assert len(json.dumps(answer)) < 45_000


# Patching --------------------------------------------------------------------
async def test_insert_section(bridge, big):
    """2. Insert a section; everything else stays identical."""
    section = {"type": "grid", "cards": [{"type": "heading", "heading": "Neu"}]}
    text = await bridge.text(
        "patch_dashboard_config",
        operations=[{"op": "add", "path": "/views/1/sections/3", "value": section}],
        expected_hash=await current_hash(bridge),
    )
    assert len(text) < 1_000
    answer = json.loads(text)
    assert answer["saved"] is True
    assert answer["changed_paths"] == ["/views/1/sections/3"]
    assert answer["backup_id"]
    assert answer["config_hash"] == await current_hash(bridge)

    stored = await bridge.stored()
    assert stored["views"][1]["sections"].pop(3) == section
    assert json.dumps(stored) == json.dumps(big)


async def test_stale_hash(bridge, big):
    """3. A stale hash saves nothing, in every tool that writes."""
    stale = await current_hash(bridge)
    operations = [{"op": "replace", "path": "/views/0/title", "value": "A"}]
    patched = await bridge.ok("patch_dashboard_config", operations=operations, expected_hash=stale)
    before = await bridge.stored()

    for name, args in (
        ("patch_dashboard_config", {"operations": operations}),
        ("save_dashboard_config", {"config": {"views": []}}),
        ("restore_dashboard_config", {"backup_id": patched["backup_id"]}),
    ):
        message = await bridge.error(name, expected_hash=stale, **args)
        assert "Conflict" in message
        assert patched["config_hash"] in message
    assert await bridge.stored() == before
    assert len((await bridge.ok("restore_dashboard_config"))["backups"]) == 1


async def test_failed_operation_changes_nothing(bridge, big):
    """4. The third of five operations is invalid."""
    message = await bridge.error(
        "patch_dashboard_config",
        operations=[
            {"op": "replace", "path": "/views/0/title", "value": "A"},
            {"op": "remove", "path": "/views/1"},
            {"op": "remove", "path": "/views/99"},
            {"op": "replace", "path": "/views/2/title", "value": "B"},
            {"op": "remove", "path": "/views/3"},
        ],
        expected_hash=await current_hash(bridge),
    )
    assert "operations[2]" in message
    assert await bridge.stored() == big
    assert (await bridge.ok("restore_dashboard_config"))["backups"] == []


async def test_dry_run(bridge, big):
    """5. A dry run shows the result and saves nothing."""
    args = {
        "operations": [{"op": "replace", "path": "/views/0/title", "value": "A"}],
        "expected_hash": await current_hash(bridge),
    }
    answer = await bridge.ok("patch_dashboard_config", dry_run=True, **args)
    assert answer["saved"] is False
    assert answer["preview"] == [{"path": "/views/0/title", "value": "A"}]
    assert await bridge.stored() == big
    assert (await bridge.ok("restore_dashboard_config"))["backups"] == []
    await bridge.error("patch_dashboard_config", **{**args, "dry_run": "true"})

    saved = await bridge.ok("patch_dashboard_config", **args)
    assert saved["config_hash"] == answer["resulting_hash"]


async def test_concurrent_patches(bridge, big):
    """Of two patches based on the same version only one is saved."""
    expected = await current_hash(bridge)
    answers = await asyncio.gather(
        *(
            bridge.rpc(
                "patch_dashboard_config",
                operations=[{"op": "add", "path": "/title", "value": title}],
                expected_hash=expected,
            )
            for title in ("A", "B")
        )
    )
    assert sorted(a["result"]["isError"] for a in answers) == [False, True]


async def test_frontend_save_during_patch_is_not_lost(bridge, big, monkeypatch):
    """The dashboard editor does not know our lock."""
    expected = await current_hash(bridge)
    backup = DashboardStore.async_backup

    async def backup_while_user_saves(self, config):
        await bridge.context.ws.call("lovelace/config/save", {"config": NESTED})
        return await backup(self, config)

    monkeypatch.setattr(DashboardStore, "async_backup", backup_while_user_saves)
    assert "Conflict" in await bridge.error(
        "patch_dashboard_config",
        operations=[{"op": "remove", "path": "/views/0"}],
        expected_hash=expected,
    )
    assert await bridge.stored() == NESTED


async def test_patch_needs_hash_and_views(bridge, big):
    operations = [{"op": "remove", "path": "/views"}]
    assert "expected_hash" in await bridge.error("patch_dashboard_config", operations=operations)
    assert "views" in await bridge.error(
        "patch_dashboard_config", operations=operations, expected_hash=await current_hash(bridge)
    )
    assert await bridge.stored() == big


async def test_missing_entities_are_reported(bridge, lovelace):
    lovelace.states.async_set("light.real", "on")
    er.async_get(lovelace).async_get_or_create("sensor", "x", "1", suggested_object_id="registered")
    await bridge.ok(
        "save_dashboard_config",
        config={"views": [{"cards": [{"type": "tile", "entity": "light.old_ghost"}]}]},
    )
    cards = [
        {"type": "tile", "entity": "light.real"},
        {"type": "tile", "entity": "sensor.registered"},
        {"type": "tile", "entity": "light.ghost"},
        {"type": "picture", "image": "floor.png"},
        {"type": "markdown", "content": "{{ states('sensor.ghost') }}"},
        {"type": "button", "tap_action": {"action": "x", "perform_action": "light.toggle"}},
    ]
    answer = await bridge.ok(
        "patch_dashboard_config",
        operations=[{"op": "add", "path": "/views/0/cards/-", "value": card} for card in cards],
        expected_hash=await current_hash(bridge),
    )
    assert answer["saved"] is True
    assert answer["warnings"] == [
        "Entity light.ghost does not exist (used at /views/0/cards/3/entity)",
        "Entity sensor.ghost does not exist (used at /views/0/cards/5/content)",
    ]


# Backups ---------------------------------------------------------------------
async def test_restore(bridge, big):
    """7. Restoring brings back exactly the previous version."""
    original_hash = await current_hash(bridge)
    patched = await bridge.ok(
        "patch_dashboard_config",
        operations=[{"op": "remove", "path": "/views/2"}],
        expected_hash=original_hash,
    )
    listed = await bridge.ok("restore_dashboard_config")
    assert listed["config_hash"] == patched["config_hash"]
    (backup,) = listed["backups"]
    assert backup["backup_id"] == patched["backup_id"]
    assert backup["size"] > 100_000
    assert backup["created_at"]
    assert "config" not in backup

    assert "expected_hash" in await bridge.error(
        "restore_dashboard_config", backup_id=backup["backup_id"]
    )
    assert "no backup" in await bridge.error(
        "restore_dashboard_config", backup_id="nope", expected_hash=patched["config_hash"]
    )
    restored = await bridge.ok(
        "restore_dashboard_config",
        backup_id=backup["backup_id"],
        expected_hash=patched["config_hash"],
    )
    assert restored["config_hash"] == original_hash
    assert json.dumps(await bridge.stored()) == json.dumps(big)
    assert len((await bridge.ok("restore_dashboard_config"))["backups"]) == 2


async def test_last_ten_backups_per_dashboard(bridge):
    await bridge.ok("manage_dashboard", action="create", title="Other", url_path="other-one")
    for number in range(13):
        await bridge.ok("save_dashboard_config", config={"title": str(number), "views": []})
    await bridge.ok("save_dashboard_config", url_path="other-one", config={"views": []})

    backups = (await bridge.ok("restore_dashboard_config"))["backups"]
    assert len(backups) == 10
    assert (await bridge.ok("restore_dashboard_config", url_path="other-one"))["backups"] == []

    oldest = backups[-1]["backup_id"]
    await bridge.ok(
        "restore_dashboard_config", backup_id=oldest, expected_hash=await current_hash(bridge)
    )
    assert (await bridge.stored())["title"] == "2"


async def test_deleted_dashboard_can_be_restored(bridge):
    args = {"action": "create", "title": "Other", "url_path": "other-one"}
    created = await bridge.ok("manage_dashboard", **args)
    await bridge.ok("save_dashboard_config", url_path="other-one", config=NESTED)
    deleted = await bridge.ok(
        "manage_dashboard", action="delete", dashboard_id=created["dashboard"]["id"]
    )
    assert deleted["dashboard"]["title"] == "Other"
    assert "no dashboard" in await bridge.error("restore_dashboard_config", url_path="other-one")

    await bridge.ok("manage_dashboard", **args)
    listed = await bridge.ok("restore_dashboard_config", url_path="other-one")
    assert [b["backup_id"] for b in listed["backups"]] == [deleted["backup_id"]]
    await bridge.ok(
        "restore_dashboard_config", url_path="other-one", backup_id=deleted["backup_id"]
    )
    assert await bridge.stored("other-one") == NESTED


# Saving and permissions ------------------------------------------------------
async def test_save_stays_compatible(bridge):
    config = copy.deepcopy(NESTED)
    first = await bridge.ok("save_dashboard_config", config=config)
    assert first["saved"] is True
    assert first["view_count"] == 1
    assert first["backup_id"] is None
    second = await bridge.ok(
        "save_dashboard_config", config={"views": []}, expected_hash=first["config_hash"]
    )
    assert second["backup_id"]
    assert await bridge.stored() == {"views": []}


async def test_yaml_dashboard_is_read_only(bridge):
    args = {"url_path": "from-yaml"}
    outline = await bridge.ok("get_dashboard_config", outline=True, **args)
    assert outline["outline"]["views"][0]["title"] == "From YAML"
    assert (await bridge.ok("search_dashboard", query="light.desk", **args))["total"] == 1

    args["expected_hash"] = outline["config_hash"]
    for name, more in (
        ("patch_dashboard_config", {"operations": [{"op": "remove", "path": "/views/0"}]}),
        ("save_dashboard_config", {"config": {"views": []}}),
        ("restore_dashboard_config", {"backup_id": "x"}),
    ):
        assert "YAML mode" in await bridge.error(name, **args, **more)


async def test_writing_needs_admin(bridge, big, lovelace):
    guest = await Bridge(lovelace).login(is_owner=False)
    assert (await guest.ok("search_dashboard", query="light.raum_0_0_0"))["total"] == 1
    for name in ("patch_dashboard_config", "restore_dashboard_config", "save_dashboard_config"):
        assert "administrator" in (await guest.rpc(name))["error"]["message"]


async def test_read_only_mode_hides_writing_tools(lovelace):
    reader = await Bridge(lovelace, {"read_only": True}).login(is_owner=True)
    names = {tool.name for tool in reader.runtime.available_tools(reader.context.user)}
    assert {"get_dashboard_config", "search_dashboard"} <= names
    assert not {"patch_dashboard_config", "restore_dashboard_config"} & names
