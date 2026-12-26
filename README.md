# MCP Bridge for Home Assistant

A Model Context Protocol server for Home Assistant that exposes the whole instance —
not just a handful of intents — to MCP clients like Claude, and lets you decide
exactly how much of it each client may touch.

Home Assistant's built-in [`mcp_server`](https://www.home-assistant.io/integrations/mcp_server/)
exposes only the Assist intents: turning things on and off, and reading a few states.
It cannot read or write an automation, look at a trace, create a helper, touch the
registry, or add an integration. This can.

**109 tools across 17 groups**, including the automation editor, the script and scene
editors, the area/device/entity registries, config flows, history and statistics,
dashboards, add-ons, ESPHome devices and a raw WebSocket escape hatch for anything not covered.

Everything is gated: per tool group, per individual tool, per entity domain, per
entity, per area and per label — configured in the Home Assistant UI.

> **Status:** v0.4.1, still new code. The core tools are exercised end to end against
> Home Assistant 2026.12, and everything that edits configuration is covered by automated
> tests. The ESPHome tools are only tested against a stand-in for the add-on. Read
> [Security](#security) before you point anything at a production instance.

---

## Why this exists

| | Built-in `mcp_server` | MCP Bridge |
| --- | --- | --- |
| Read states | yes | yes |
| Control devices | Assist intents only | every service, with full parameter schemas |
| Read an automation | no | yes |
| Create / edit / delete automations | no | yes, validated, in parts, with backups, stays UI-editable |
| Automation traces (why did it not run?) | no | yes |
| Scripts, scenes, helpers | no | full CRUD |
| Areas, floors, labels, devices, entity registry | no | full CRUD |
| Add or reconfigure an integration | no | yes, via config flows |
| History, logbook, long-term statistics | no | yes |
| Templates | no | yes, render and analyse |
| Dashboards | no | read, search and patch in parts, with backups |
| ESPHome device configs, firmware and logs | no | yes, via the Device Builder add-on |
| Add-ons, backups, error log, repairs | no | yes |
| Anything else Home Assistant can do | no | `websocket_command` escape hatch |
| Auth | long-lived token | OAuth 2.1 + PKCE + dynamic registration, or a token |
| Configurable scope | expose entities | tools, groups, domains, entities, areas, labels |

---

## Install

### HACS (recommended)

1. HACS → ⋮ → **Custom repositories**
2. Add `https://github.com/mkenfenheuer/claude-mcp-homeassistant`, category **Integration**
3. Install **MCP Bridge**, then restart Home Assistant
4. **Settings → Devices & services → Add integration → MCP Bridge**

### Manual

Copy `custom_components/mcp_bridge` into your Home Assistant `config/custom_components/`
directory, restart, then add the integration.

---

## Connect a client

The server URL is:

```
https://your-home-assistant/mcp_bridge/mcp
```

It speaks **Streamable HTTP** (the current MCP transport). There is also a legacy
HTTP+SSE endpoint at `/mcp_bridge/sse` for older clients and proxies.

### With OAuth (recommended)

Point the client at the URL and let it discover the rest. It will register itself,
open a consent page, send you to Home Assistant's own login, and store the token it
gets back. Nothing needs to be configured by hand, and your password never reaches
the integration.

```bash
claude mcp add --transport http home-assistant https://your-home-assistant/mcp_bridge/mcp
```

For Claude Desktop, or any client that only speaks stdio:

```json
{
  "mcpServers": {
    "home-assistant": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://your-home-assistant/mcp_bridge/mcp"]
    }
  }
}
```

### With a long-lived access token

For clients that do not do OAuth, create a token under your Home Assistant profile
and send it as a bearer token:

```json
{
  "mcpServers": {
    "home-assistant": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote", "https://your-home-assistant/mcp_bridge/mcp",
        "--header", "Authorization: Bearer YOUR_LONG_LIVED_TOKEN"
      ]
    }
  }
}
```

You can turn this off entirely with **allow_ha_tokens** if you want OAuth to be the
only way in.

> Home Assistant must be reachable by the client over HTTPS for OAuth to work in most
> clients. Behind a reverse proxy, set `use_x_forwarded_for` and `trusted_proxies` in
> your `http:` config so the issued URLs carry the right hostname.

---

## Configure

**Settings → Devices & services → MCP Bridge → Configure.**

| Screen | What it controls |
| --- | --- |
| **Tool groups** | Switch whole capabilities on or off. A disabled group is not advertised at all. |
| **Individual tools** | Every one of the 109 tools, individually. Unchecked tools disappear even if their group is on. |
| **Entity exposure** | Which entities clients can see and control: allow or deny by domain, by entity, by area, by label. An explicit include always wins. |
| **Security** | Read-only mode, disruptive tools, admin-only access, whether long-lived tokens are accepted, how many items and characters an answer may have. |
| **Connected clients** | Which clients hold a token, when they last used it, and a switch to revoke any of them. |

### Defaults

Everything is on except:

- **Disruptive tools** are off: `restart_home_assistant`, `set_state`,
  `manage_addon` and `install_esphome_firmware` are hidden until you enable them.
- `tts`, `stt`, `conversation` and `wake_word` entities are excluded as noise.
- Hidden and disabled entities are excluded.

### Suggested starting points

**Cautious** — read-only mode on. The client can explore and explain everything, and
change nothing.

**Day to day** — defaults, plus exclude anything safety-related from entity exposure:
locks, alarm panels, garage doors, cameras.

**Full workshop access** — enable disruptive tools and the `raw` group. Appropriate
for a test instance you are happy to break.

---

## Security

**This is a powerful integration. Read this part.**

- Every tool call runs **as the Home Assistant user who authorised the client**, with
  that user's own permissions. What Home Assistant reserves for administrators, such as
  reading or editing automation configs and firing events, needs an administrator here too.
  Other users only see the entities and dashboards Home Assistant shows them, and entity
  permissions are enforced per call.
- User authentication is **delegated to Home Assistant's own login page** —
  IndieAuth, the same flow the frontend uses. Credentials and MFA never pass through
  this integration.
- Tokens issued here are backed by a real Home Assistant refresh token. Revoking the
  session in Home Assistant, or the client in the options, kills access immediately.
- OAuth is **OAuth 2.1**: PKCE (S256) is mandatory, authorization codes are
  single-use and expire in five minutes, refresh tokens rotate on every use, and
  redirect URIs are verified against registration or IndieAuth discovery.
- Entity exposure is enforced on **resolved** targets, so a call aimed at an area or a
  label cannot reach an entity you excluded.
- Stored tokens are hashed. The store is a private Home Assistant storage file.

What this cannot protect you from: an MCP client you have given full access to is, by
design, able to edit automations, remove integrations and change your registry. The
model driving it can make mistakes. Use read-only mode, the entity filter and the
per-tool switches to decide how much you are comfortable delegating, and take a
backup before letting one loose on a live instance.

---

## How the authentication works

```
MCP client                  MCP Bridge                     Home Assistant
    |                            |                                |
    |-- discover metadata ------>|  /.well-known/oauth-*          |
    |-- register (RFC 7591) ---->|  issues a client_id URL        |
    |-- /authorize + PKCE ------>|  consent page                  |
    |                            |-- redirect to HA login ------->|
    |                            |                     you sign in (IndieAuth)
    |                            |<-- authorization code ---------|
    |                            |-- exchange for refresh token ->|
    |<-- authorization code -----|                                |
    |-- /token + verifier ------>|  issues access + refresh       |
    |-- Bearer token ----------->|  validates, resolves your user |
    |                            |-- acts as you ---------------->|
```

Home Assistant 2026.9 serves its own `/.well-known/oauth-authorization-server`, so
this server publishes its metadata at the issuer-scoped paths
`/.well-known/oauth-authorization-server/mcp_bridge` and
`/.well-known/oauth-protected-resource/mcp_bridge/mcp`. Clients find them from the
`WWW-Authenticate` header on a 401, exactly as the MCP spec describes.

The reason this server acts as its own authorization server, rather than pointing
clients straight at Home Assistant, is that Home Assistant's OAuth endpoint offers
neither dynamic client registration nor PKCE — which most MCP clients require.

---

## Editing safely

- **Change parts, not everything.** The `patch_*` tools take a JSON Patch, so a client sends
  only what changes. All operations apply, or none.
- **No lost updates.** Reading returns a `config_hash`. Passed back as `expected_hash`, it makes
  the change fail if someone else saved in the meantime. Patches require it.
- **Backups.** The last 10 versions of every automation, script, scene, helper and dashboard
  replaced or deleted through this server are kept in Home Assistant's storage, at most 500 per
  kind. The `restore_*` tools list them and bring them back. Changes made in the Home Assistant UI are not backed up.
- **References.** `find_references` shows what uses an entity before you rename or delete it.

Long lists come in pages (`next_offset`), and other answers longer than the limit, 40,000
characters by default, are refused with a hint on how to ask for less. A change that was carried
out never turns into an error over this; its answer is shortened. Only `get_dashboard_config`
without `path` and `outline`, and `get_esphome_config`, may be longer.

---

## Tool reference

Tools marked **write** change something. **admin** needs a Home Assistant
administrator. **disruptive** tools are hidden until you enable them.

### Automations (incl. create/edit/delete)

| Tool | Notes | What it does |
| --- | --- | --- |
| `create_automation` | write, admin | Create a new automation in automations.yaml and reload it so it takes effect immediately. The config is validated first and nothing is written if… |
| `delete_automation` | write, admin | Remove an automation from automations.yaml and drop its entity. The config is backed up; restore_automation brings it back. Confirm with the… |
| `get_automation` | admin | The stored config of one automation, by entity id, automation id or alias, and its `config_hash`. Read this before changing it: patch_automation… |
| `get_automation_traces` | admin | The recent runs of an automation. This is the fastest way to find out why one did not do what was expected: each trace shows which trigger fired,… |
| `list_automations` | read | Every automation with its state, mode, when it last ran, and whether it is editable. `editable` is false for automations defined in… |
| `list_device_automations` | read | The device triggers, conditions and actions Home Assistant offers for a device - the same list the UI automation editor shows under "Device". |
| `patch_automation` | write, admin | Change parts of an automation without sending the rest. This is the preferred way to edit an existing one: read it with get_automation, then… |
| `reload_automations` | write, admin | Re-read automations.yaml. The editing tools reload automatically, so you only need this after the file was changed outside Home Assistant, or to… |
| `restore_automation` | write, admin | Bring back an earlier version of an automation, or one that was deleted. The last 10 versions replaced or deleted through this server are kept… |
| `set_automation_enabled` | write | Turn an automation on or off. A disabled automation keeps its config but stops reacting to triggers. This is reversible and is usually the right… |
| `trigger_automation` | write | Run an automation's actions immediately, as if it had been triggered. By default its conditions are skipped, which is what you want for testing;… |
| `update_automation` | write, admin | Replace an existing automation's config. To change only part of it, use patch_automation. Read it with get_automation first, send the complete… |
| `validate_automation_config` | read | Check an automation config without saving it. Run this before create_automation or update_automation: it catches unknown triggers, bad templates… |

### Service calls & device control

| Tool | Notes | What it does |
| --- | --- | --- |
| `call_service` | write | Call any Home Assistant service. This is the general-purpose way to control the home: turn things on and off, set temperatures, send… |
| `list_services` | read | The service catalog: every callable service with its description, its fields and what it can target. This is the authoritative reference for what… |
| `set_state` | write, admin, disruptive | Write a state into the state machine without going through the integration that owns the entity. This is a debugging tool: the real integration… |

### Lovelace dashboards

| Tool | Notes | What it does |
| --- | --- | --- |
| `get_dashboard_config` | read | The card configuration of a dashboard, whole or in part: `outline` returns only the structure, `path` only the part at a JSON Pointer. |
| `list_dashboards` | read | Every Lovelace dashboard, plus the custom resources (JavaScript modules) that are loaded. The default dashboard has no url_path; others are… |
| `manage_dashboard` | write, admin | Manage dashboards themselves. `create` needs a title and a url_path containing a hyphen (Home Assistant requires one). Deleting a dashboard… |
| `patch_dashboard_config` | write, admin | Change parts of a dashboard without sending the rest. This is the preferred way to edit one: read the structure with get_dashboard_config and… |
| `restore_dashboard_config` | write, admin | Bring back an earlier version of a dashboard. The last 10 versions replaced by patch_dashboard_config, save_dashboard_config or this tool are… |
| `save_dashboard_config` | write, admin | Replace a dashboard's whole configuration. This overwrites everything, so use it for new or small dashboards. To change part of an existing one,… |
| `search_dashboard` | read | Find where a dashboard uses an entity or a text, without reading all of it. Covers nested cards, badges, conditions, actions and templates. |

Large dashboards are best edited in parts: `get_dashboard_config` with `outline`, then
with `path`, then `patch_dashboard_config` with the `config_hash` from that read. If the
dashboard changed in the meantime, nothing is saved. The last 10 versions replaced through
these tools are kept per dashboard for `restore_dashboard_config`.

### ESPHome devices (config, firmware, logs)

| Tool | Notes | What it does |
| --- | --- | --- |
| `add_esphome_component` | write, admin | Add a component from ESPHome's catalog to a device's YAML and save it. Find the id with search_esphome_components and its fields with… |
| `cancel_esphome_job` | write, admin | Cancel a queued or running firmware job. A running one may still finish, so check it with get_esphome_job. |
| `compile_esphome_firmware` | write, admin | Build a device's firmware without installing it. Builds take minutes, so this returns a `job_id` at once; follow it with get_esphome_job. |
| `create_esphome_device` | write, admin | Create the YAML for a new ESPHome device. Find `board_id` with search_esphome_boards. Wi-Fi is taken from the secrets `wifi_ssid` and… |
| `edit_esphome_config` | write, admin | Change parts of a device's YAML by exact text replacement. This is the preferred way to edit one: read it with get_esphome_config, then pass… |
| `get_esphome_component` | admin | The config fields of an ESPHome component, with types, defaults and allowed values. Read this rather than writing component YAML from memory. |
| `get_esphome_config` | admin | The YAML of an ESPHome device and its `sha256`, which edit_esphome_config and update_esphome_config need. Secrets files cannot be read; use… |
| `get_esphome_job` | admin | Status, progress and the last output lines of a firmware build or upload. |
| `get_esphome_logs` | admin | Listen to a device's live log for a few seconds and return what it printed. Use it to check a device after an installation or to see why a… |
| `install_esphome_firmware` | write, admin, disruptive | Build a device's firmware and flash it onto the device. Returns `job_id` for the build and `upload_job_id` for the upload; follow both with… |
| `list_esphome_devices` | admin | Every device configured in the ESPHome Device Builder, with its YAML file name (`configuration`), whether it is online, its address and its… |
| `list_esphome_secret_names` | admin | The names defined in ESPHome's secrets.yaml, without their values. Use one in a config as `!secret <name>`. |
| `search_esphome_boards` | admin | Search the boards ESPHome knows, by name or chip, for create_esphome_device. |
| `search_esphome_components` | admin | Search ESPHome's component catalog, e.g. for a sensor model. |
| `set_esphome_secret` | write, admin | Add a secret to ESPHome's secrets.yaml. Replacing an existing one needs `overwrite`, and the old value is then lost. |
| `update_esphome_config` | write, admin | Replace a device's whole YAML. Use edit_esphome_config for anything smaller than a rewrite. Read the file with get_esphome_config first and… |
| `validate_esphome_config` | admin | Check a device's saved YAML with ESPHome itself, without building anything. Run this after every change and before installing. It can take a… |

These tools work through the ESPHome Device Builder add-on, which must be running. Changing a
config only saves the YAML; the device changes with `install_esphome_firmware`, a disruptive
tool that is off by default. If a file changed since it was read, nothing is saved. The values
in `secrets.yaml` cannot be read, only added or replaced.

### Event bus (fire & listen)

| Tool | Notes | What it does |
| --- | --- | --- |
| `fire_event` | write, admin | Fire a custom event on the event bus. Mainly useful for testing an automation that triggers on an event, and for the `custom_event` pattern where… |
| `list_event_listeners` | read | Every event type something is currently listening for, with the number of listeners. This is how you discover what event an integration fires so… |
| `listen_for_events` | read | Wait for events of a given type and return the ones that arrive, up to a limit or a timeout. This is the way to find out what a physical control… |

### Helpers (input_*, counter, timer, schedule)

| Tool | Notes | What it does |
| --- | --- | --- |
| `create_helper` | write, admin | Create a helper entity. Helpers are the usual way to give an automation state of its own: a toggle to enable a feature, a number to hold a… |
| `delete_helper` | write, admin | Remove a helper. Anything referring to it - automations, scripts, dashboards, templates - will break, so check with find_references first. The… |
| `list_helpers` | read | Every helper entity grouped by type, with its stored config and `config_hash`. Only helpers created through the UI or this API are editable;… |
| `restore_helper` | write, admin | Bring back an earlier config of a helper, or a helper that was deleted. The last 10 versions replaced or deleted through this server are kept… |
| `update_helper` | write, admin | Change a helper's configuration. Pass the complete set of fields: a helper update replaces the stored config, so omitted optional fields fall… |

### History, logbook & statistics

| Tool | Notes | What it does |
| --- | --- | --- |
| `get_history` | read | How entities changed over a period. Use this to answer "when did X last happen", to check whether a sensor is reporting, or to see the state an… |
| `get_logbook` | read | The human-readable event log: what happened, when, and what caused it. Logbook entries name the automation or user behind a change, which makes… |
| `get_statistics` | read | Aggregated values over time for entities that record statistics. Pick the period to match the question: `hour` for a day, `day` for a month,… |
| `list_statistics` | read | Which entities have long-term statistics, and in what unit. Statistics are hourly and daily aggregates kept forever, unlike state history which is… |

### Config entries & integration setup flows

| Tool | Notes | What it does |
| --- | --- | --- |
| `abort_flow` | write, admin | Cancel a config or options flow that is in progress. |
| `continue_flow` | write, admin | Submit values for the current step of a config or options flow. The result is either the next step, or `create_entry`/`abort` when the flow has… |
| `list_available_integrations` | read | Every integration domain that supports a UI setup flow, i.e. everything you could add with start_config_flow. Filter with `search` - the full list… |
| `list_flows_in_progress` | admin | Config flows waiting for input, including ones Home Assistant started itself from discovery. A discovered device usually only needs a confirmation… |
| `list_integrations` | read | Every configured integration (config entry) with its state, options and whether it loaded. Check `state` and `error_reason_translation_key` when… |
| `manage_integration` | write, admin | Act on a configured integration: `reload` re-reads it (the usual fix after changing something), `disable`/`enable` keep the configuration but stop… |
| `start_config_flow` | write, admin | Begin setting up a new integration. The result describes the first step and the fields it wants; fill them in with continue_flow. |
| `start_options_flow` | write, admin | Open the options (or reconfigure) flow of an existing config entry - the UI's "Configure" button. Use this to change an integration's settings;… |

### Camera snapshots & media browsing

| Tool | Notes | What it does |
| --- | --- | --- |
| `browse_media` | read | Browse what a media player can play, or the media sources Home Assistant knows about (local media, TTS, radio). Walk down the tree by passing a… |
| `get_camera_snapshot` | read | Fetch a still image from a camera and return it as an image you can look at. Use it to answer questions about what is actually happening - whether… |

### Raw WebSocket API escape hatch

| Tool | Notes | What it does |
| --- | --- | --- |
| `list_websocket_commands` | read | Every WebSocket API command this instance supports. Anything the Home Assistant frontend can do is in here, so when no dedicated tool covers what… |
| `websocket_command` | write, admin | Call any Home Assistant WebSocket API command directly, as the signed-in user. This reaches everything the frontend can do, including corners with… |

### Areas, floors, labels, devices, entity registry

| Tool | Notes | What it does |
| --- | --- | --- |
| `find_references` | admin | Everything that uses an entity: automations, scripts, scenes, dashboards, groups, persons and the options of integrations such as template or… |
| `list_areas` | read | The organisational structure of the home: floors, the areas on them, and the labels in use. Area and label ids are what the other tools and… |
| `list_devices` | read | Physical devices and the entities they provide. Use this when a request is about a thing rather than a reading - one device usually owns several… |
| `manage_area` | write, admin | Manage areas. `create` needs a name; `update` and `delete` need an area_id. Deleting an area does not delete the devices in it, it only unassigns… |
| `manage_floor` | write, admin | Manage floors. `create` needs a name; `level` orders them (ground floor is 0). |
| `manage_label` | write, admin | Manage labels. Labels cut across areas - "battery powered", "holiday lighting", "critical" - and can be used as a service target, so one call… |
| `remove_entity` | write, admin | Delete an entity's registry entry. This only works for entities whose integration allows removal; for most, the entity comes back as soon as the… |
| `update_device` | write, admin | Rename a device, move it to an area, label it, or disable it. Renaming a device can rename its entities too - Home Assistant asks about that in… |
| `update_entity` | write, admin | Change how an entity is registered: rename it, change its entity id, assign it to an area, label it, hide or disable it, or set options such as a… |

### Scenes (incl. create/edit/delete)

| Tool | Notes | What it does |
| --- | --- | --- |
| `apply_scene` | write | Activate a scene, optionally with a transition in seconds. `apply_states` applies a set of states directly without saving a scene first, which is… |
| `create_scene` | write, admin | Create a scene in scenes.yaml. `entities` maps entity ids to the state they should take, either as a plain state (`"on"`) or an object with… |
| `delete_scene` | write, admin | Remove a scene from scenes.yaml. The config is backed up; restore_scene brings it back. |
| `get_scene` | admin | The stored config of one scene, including the state it sets per entity, and its `config_hash`. Read this before changing it with patch_scene or… |
| `list_scenes` | read | Every scene, when it was last applied, and whether it is editable. |
| `patch_scene` | write, admin | Change parts of a scene without sending the rest. This is the preferred way to edit an existing one: read it with get_scene, then pass its… |
| `restore_scene` | write, admin | Bring back an earlier version of a scene, or one that was deleted. The last 10 versions replaced or deleted through this server are kept per… |
| `update_scene` | write, admin | Replace a scene's config, or individual keys of it with `merge`. To change single entities, use patch_scene. Read it with get_scene first and… |

### Scripts (incl. create/edit/delete)

| Tool | Notes | What it does |
| --- | --- | --- |
| `create_script` | write, admin | Create a script in scripts.yaml and reload it. The config is validated first. `sequence` is required. The entity becomes `script.<script_id>`; if… |
| `delete_script` | write, admin | Remove a script from scripts.yaml. The config is backed up; restore_script brings it back. Check with find_references whether anything calls… |
| `get_script` | admin | The stored config of one script and its `config_hash`. Read this before changing it with patch_script or update_script. |
| `list_scripts` | read | Every script with its state, mode and last run. `editable` is false for scripts defined in configuration.yaml. |
| `patch_script` | write, admin | Change parts of a script without sending the rest. This is the preferred way to edit an existing one: read it with get_script, then pass its… |
| `restore_script` | write, admin | Bring back an earlier version of a script, or one that was deleted. The last 10 versions replaced or deleted through this server are kept per… |
| `run_script` | write | Run a script now. Pass `variables` for a script that declares fields. By default this waits for the script to finish, so failures surface and any… |
| `update_script` | write, admin | Replace a script's config. To change only part of it, use patch_script. Read it with get_script first, send the complete new version and pass… |

### Entities & states (read)

| Tool | Notes | What it does |
| --- | --- | --- |
| `describe_entity` | read | Everything Home Assistant knows about one entity: its state, its registry entry, the device and area it belongs to, which integration provides it,… |
| `get_overview` | read | A compact map of the home: floors, areas, how many entities of each domain sit in them, and counts of anything unavailable. Start here when you do… |
| `get_state` | read | Read the full state of one or more entities, including all attributes. Use this before changing anything so you work from real values rather than… |
| `list_entities` | read | Find entities. Every filter is optional and they combine with AND; with no filters you get everything exposed to you, which can be a lot - prefer… |

### Supervisor & add-ons

| Tool | Notes | What it does |
| --- | --- | --- |
| `create_backup` | write, admin | Start a backup. Worth doing before any risky change - removing an integration, editing many automations at once, or restarting into a new version. |
| `get_supervisor_info` | admin | Supervisor, host and operating system information, plus the installed add-ons. Use it to see what the installation actually is before suggesting… |
| `list_addons` | admin | Installed add-ons with their version, state and whether an update is available. |
| `list_backups` | admin | Existing backups with their date, size and what they contain. |
| `manage_addon` | write, admin, disruptive | Control an installed add-on. `info` returns its full state and options, `logs` returns its recent output - which is where to look when an add-on… |

### System info, logs, repairs, restart

| Tool | Notes | What it does |
| --- | --- | --- |
| `check_config` | admin | Validate the whole Home Assistant configuration without restarting. Always run this after editing YAML by hand, and before restarting - a restart… |
| `clear_error_log` | write, admin | Discard the collected warnings and errors, so new ones stand out. |
| `get_config` | read | Core configuration: version, timezone, location, unit system, config directory and which integrations are loaded. Check the version here before… |
| `get_error_log` | admin | Recent warnings and errors. Start here when something does not work and the cause is not obvious - a failed integration, a template error or a… |
| `get_system_info` | read | Installation details: Home Assistant and Python versions, operating system, whether it runs in a container or on Home Assistant OS, and the… |
| `list_repairs` | read | Open repair issues: deprecations, misconfigurations and problems Home Assistant has noticed about itself. Worth checking whenever something… |
| `list_users` | admin | Home Assistant user accounts with their groups and whether they are administrators. Useful for working out whose context an automation runs in, or… |
| `reload_config` | write, admin | Reload YAML configuration without restarting. With no domain this reloads everything that supports it (`homeassistant.reload_all`); with a domain… |
| `restart_home_assistant` | write, admin, disruptive | Restart or stop Home Assistant. This disconnects everything, including this MCP session, for a minute or more. |

### Template rendering

| Tool | Notes | What it does |
| --- | --- | --- |
| `list_template_entities` | read | Which entities a template depends on, without rendering it. Useful for checking that a template listens to what you expect before using it as a… |
| `render_template` | read | Evaluate a Jinja template against the live state machine and return the result. |
---

## Resources and prompts

Besides tools, the server exposes read-only **resources** —
`homeassistant://overview`, `://entities`, `://services`, `://config`, plus
`://entity/{entity_id}` and `://area/{area_id}` templates — and four **prompts**:
`home_overview`, `create_automation`, `debug_automation` and `audit_exposure`.

---

## Worth knowing

- **Automations defined in `configuration.yaml` cannot be edited**, only read and
  triggered. The `editable` flag in `list_automations` tells you which is which.
  Anything created here lands in `automations.yaml` and stays editable in the UI.
- **Configs are validated before they are written**, with Home Assistant's own
  validator, so a bad automation is rejected rather than saved broken.
  `validate_automation_config` lets a client check its work first.
- **`websocket_command` reaches anything not covered by a dedicated tool** — every
  command the frontend uses. It is admin-only; disable the `raw` group to remove it.
- **`render_template` doubles as a query language.** One template can filter and
  aggregate across hundreds of entities far more cheaply than listing them all.
- **Add-on tools only work on Home Assistant OS and Supervised installs.** On
  Container or Core they report that clearly instead of failing obscurely.

---

## Troubleshooting

**The client cannot authenticate.** Check that the client reaches Home Assistant on
the same hostname it will be redirected back to. Behind a proxy, set
`use_x_forwarded_for` and `trusted_proxies`. Watch the log with
`custom_components.mcp_bridge: debug`.

**A tool is missing.** It is almost certainly switched off. The error message says
which setting is responsible — group disabled, tool disabled, read-only mode,
disruptive tools, or admin required.

**An entity is invisible.** Check **Entity exposure**. Hidden and disabled entities
are excluded by default, as are `tts`, `stt`, `conversation` and `wake_word`.

**An automation will not save.** The validator's message is returned verbatim; it is
the same message the UI editor would show. Entity ids are the usual culprit.

**Browser-based clients and CORS.** Home Assistant's CORS policy does not allow the
`Mcp-Session-Id` request header, so browser clients may pass it as a `?session_id=`
query parameter instead. Add the client's origin to `http.cors_allowed_origins`.

---

## Development

A full dev instance in Podman or Docker:

```bash
git clone https://github.com/mkenfenheuer/claude-mcp-homeassistant
cd claude-mcp-homeassistant

podman run -d --name ha-mcp-dev -p 8123:8123 \
  -v "$PWD/dev/config:/config:z" \
  -v "$PWD/custom_components/mcp_bridge:/config/custom_components/mcp_bridge:z,ro" \
  ghcr.io/home-assistant/home-assistant:stable

./dev/scripts/onboard.sh          # creates user dev / devpassword123, writes dev/.token
python3 dev/scripts/mcp.py        # initialise a session
python3 dev/scripts/mcp.py list_entities '{"domain":"light"}'
python3 dev/scripts/oauth_test.py # the whole OAuth flow, step by step
python3 dev/scripts/pkce_test.py  # PKCE and redirect_uri enforcement
python3 dev/scripts/sse_test.py   # the legacy SSE transport
python3 dev/scripts/options.py show
```

The automated tests need no running instance (Python 3.14):

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest
```

The integration is laid out as:

```
custom_components/mcp_bridge/
  auth/        OAuth 2.1 + IndieAuth: token store, client resolution, endpoints
  mcp/         protocol dispatch, transports, sessions, resources, prompts
  tools/       the tool implementations, one module per group
  ws.py        runs Home Assistant WebSocket commands in-process as the user
  yaml_store.py  automations.yaml / scripts.yaml / scenes.yaml editing
  dashboard_store.py   dashboard locking, conflict detection, backups
  dashboard_config.py  dashboard outline and search
  config_utils.py      config hash, conflict check, text search, entity references
  backups.py           earlier versions of replaced and deleted configs
  esphome_client.py    calls to the ESPHome Device Builder add-on
  json_patch.py        JSON Pointer and JSON Patch
  exposure.py  entity visibility rules
  registry.py  the tool registry the options UI reads
```

Adding a tool is a `@tool(...)` decorator in a `tools/` module; it shows up in the
MCP tool list and in the options UI automatically.

---

## License

MIT
