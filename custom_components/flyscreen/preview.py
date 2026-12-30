"""Authenticated Home Assistant sidebar preview for Flyscreen panels."""

from hashlib import sha256
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.util.hass_dict import HassKey

from .const import (
    COLOR_MODES,
    CONF_COLOR_MODE,
    CONF_EFFECTS,
    CONF_SEASON,
    CONF_SIDEBAR_ADMIN_ONLY,
    CONF_SIDEBAR_ENABLED,
    CONF_SIDEBAR_ICON,
    CONF_SIDEBAR_TITLE,
    CONF_THEME,
    DEFAULT_SIDEBAR_ICON,
    DOMAIN,
    EFFECT_MODES,
    SEASONS,
    THEMES,
)
from .http import ALLOWED_ACTIONS, strict_int, strict_number
from .importer import list_dashboards
from .panel import SIDEBAR_ICON_RE, sidebar_url_path

DATA_PREVIEW: HassKey[bool] = HassKey("flyscreen_preview_setup")


def _validate_sidebar_icon(value: str) -> str:
    """Allow an empty string (reset to default) or a valid mdi:* icon identifier."""
    if value == "" or SIDEBAR_ICON_RE.fullmatch(value):
        return value
    raise vol.Invalid("icon must be empty or match ^mdi:[a-z0-9-]+$")


def _filter_views_for_read(views: list[dict[str, Any]], can_read: Any) -> list[dict[str, Any]]:
    """Filter layout views/sections/groups/items down to entities the user may read."""
    filtered_views: list[dict[str, Any]] = []
    for view in views:
        if not isinstance(view, dict):
            continue
        filtered_sections: list[dict[str, Any]] = []
        for section in view.get("sections", ()):
            if not isinstance(section, dict):
                continue
            filtered_groups: list[dict[str, Any]] = []
            for group in section.get("groups", ()):
                if not isinstance(group, dict):
                    continue
                items = [
                    item
                    for item in group.get("items", ())
                    if isinstance(item, dict) and isinstance(item.get("entity"), str) and can_read(item["entity"])
                ]
                if items:
                    filtered_groups.append({**group, "items": items})
            if filtered_groups:
                filtered_sections.append({**section, "groups": filtered_groups})
        if filtered_sections:
            filtered_views.append({**view, "sections": filtered_sections})
    return filtered_views


def _panel_summary(entry_id: str, title: str, panel: Any) -> dict[str, Any]:
    welcome = panel.welcome_payload()
    return {
        "entry_id": entry_id,
        "title": title,
        "connected": panel.connected,
        "dashboard": panel.dashboard,
        "condition_entities": list(panel.condition_entities),
        "viewport": panel.viewport,
        "sidebar": panel.sidebar_config,
        "layout": welcome["layout"],
        "theme": welcome["theme"],
        "settings": welcome["settings"],
        "page_version": welcome["page_version"],
        "states": welcome["states"],
        "trends": welcome.get("trends", {}),
    }


async def async_sync_sidebar_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register or unregister one panel's full-bleed entry in Home Assistant's left sidebar."""
    if "frontend" not in hass.config.components:
        return
    from homeassistant.components import frontend, panel_custom

    cfg = entry.runtime_data.sidebar_config
    url_path = cfg["url_path"]
    if not cfg["enabled"]:
        frontend.async_remove_panel(hass, url_path, warn_if_unknown=False)
        return

    version = str((await async_get_integration(hass, DOMAIN)).version)
    js_path = Path(__file__).parent / "frontend" / "sidebar-panel.js"
    js_hash = await hass.async_add_executor_job(lambda: sha256(js_path.read_bytes()).hexdigest()[:8])
    frontend.async_remove_panel(hass, url_path, warn_if_unknown=False)
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=url_path,
        webcomponent_name="flyscreen-sidebar-panel",
        sidebar_title=cfg["title"] or entry.title,
        sidebar_icon=cfg["icon"] or DEFAULT_SIDEBAR_ICON,
        module_url=f"/flyscreen/static/{version}/sidebar-panel.js?v={js_hash}",
        config={"entry_id": entry.entry_id},
        require_admin=cfg["admin_only"],
    )


def async_remove_sidebar_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove one panel's left-sidebar entry cleanly when unloading."""
    if "frontend" not in hass.config.components:
        return
    from homeassistant.components import frontend

    frontend.async_remove_panel(hass, sidebar_url_path(entry.entry_id), warn_if_unknown=False)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "flyscreen/panels"})
@websocket_api.callback
def ws_panels(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return every loaded panel with its layout, settings, viewport and live states."""
    panels = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            panels.append(_panel_summary(entry.entry_id, entry.title, entry.runtime_data))
    connection.send_result(msg["id"], {"panels": panels})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/reload",
        vol.Required("entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_reload(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Reload one panel's bound dashboard or disk layout and push it live to the tablet."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    panel = entry.runtime_data
    if not await panel.async_reload_layout():
        connection.send_error(msg["id"], "reload_failed", "Layout file is missing or invalid; keeping existing layout.")
        return
    connection.send_result(msg["id"], _panel_summary(entry.entry_id, entry.title, panel))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/set_theme",
        vol.Required("entry_id"): str,
        vol.Required("theme"): vol.In(THEMES),
    }
)
@websocket_api.callback
def ws_set_theme(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change a panel's theme in HA and push it live to connected tablets."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    panel = entry.runtime_data
    panel.async_update_settings(**{CONF_THEME: msg["theme"]})
    connection.send_result(msg["id"], _panel_summary(entry.entry_id, entry.title, panel))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/set_appearance",
        vol.Required("entry_id"): str,
        vol.Optional(CONF_THEME): vol.In(THEMES),
        vol.Optional(CONF_COLOR_MODE): vol.In(COLOR_MODES),
        vol.Optional(CONF_SEASON): vol.In(SEASONS),
        vol.Optional(CONF_EFFECTS): vol.In(EFFECT_MODES),
    }
)
@websocket_api.callback
def ws_set_appearance(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update theme, color mode, season or effects and push live to connected panels."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    changes = {key: msg[key] for key in (CONF_THEME, CONF_COLOR_MODE, CONF_SEASON, CONF_EFFECTS) if key in msg}
    panel = entry.runtime_data
    if changes:
        panel.async_update_settings(**changes)
    connection.send_result(msg["id"], _panel_summary(entry.entry_id, entry.title, panel))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "flyscreen/dashboards"})
@websocket_api.callback
def ws_dashboards(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List Lovelace dashboards available to bind."""
    connection.send_result(msg["id"], {"dashboards": list_dashboards(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/bind_dashboard",
        vol.Required("entry_id"): str,
        vol.Required("dashboard"): str,
    }
)
@websocket_api.async_response
async def ws_bind_dashboard(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Bind one panel live to a Lovelace dashboard (or '' to unbind)."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    panel = entry.runtime_data
    try:
        bound = await panel.async_bind_dashboard(msg["dashboard"])
    except ValueError as err:
        connection.send_error(msg["id"], str(err), "Could not bind dashboard.")
        return
    except OSError as err:
        connection.send_error(msg["id"], "bind_failed", str(err))
        return
    if not bound:
        connection.send_error(msg["id"], "bind_cancelled", "Dashboard binding was superseded.")
        return
    connection.send_result(msg["id"], _panel_summary(entry.entry_id, entry.title, panel))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/inspect",
        vol.Required("entry_id"): str,
    }
)
@websocket_api.callback
def ws_inspect(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return read-only compiled layout YAML, allowlist and diagnostics for one panel."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    connection.send_result(msg["id"], entry.runtime_data.inspect_data())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/command",
        vol.Required("entry_id"): str,
        vol.Required("entity"): str,
        vol.Optional("state"): vol.In((STATE_ON, STATE_OFF)),
        vol.Optional("action"): vol.In(ALLOWED_ACTIONS),
        vol.Optional("brightness_pct"): vol.All(strict_int, vol.Range(min=1, max=100)),
        vol.Optional("temperature"): vol.All(strict_number, vol.Range(min=-50, max=150)),
        vol.Optional("hvac_mode"): vol.All(str, vol.Length(max=100)),
        vol.Optional("value"): vol.All(strict_number, vol.Range(min=-1e9, max=1e9)),
    }
)
@websocket_api.async_response
async def ws_command(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Run one allowed tile command from the interactive HA dashboard view."""
    if "state" not in msg and "action" not in msg:
        connection.send_error(msg["id"], "invalid_command", "Expected state or action")
        return
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    ok = await entry.runtime_data.async_set(
        msg["entity"],
        msg.get("state"),
        action=msg.get("action"),
        brightness_pct=msg.get("brightness_pct"),
        temperature=msg.get("temperature"),
        hvac_mode=msg.get("hvac_mode"),
        value=msg.get("value"),
    )
    connection.send_result(msg["id"], {"ok": ok})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/set_sidebar",
        vol.Required("entry_id"): str,
        vol.Optional("enabled"): bool,
        vol.Optional("title"): vol.All(str, vol.Length(max=40)),
        vol.Optional("icon"): vol.All(str, vol.Length(max=64), _validate_sidebar_icon),
        vol.Optional("admin_only"): bool,
    }
)
@websocket_api.async_response
async def ws_set_sidebar(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update a panel's HA left-sidebar registration settings and sync the sidebar."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    changes: dict[str, Any] = {}
    if "enabled" in msg:
        changes[CONF_SIDEBAR_ENABLED] = msg["enabled"]
    if "title" in msg:
        changes[CONF_SIDEBAR_TITLE] = msg["title"].strip()
    if "icon" in msg:
        changes[CONF_SIDEBAR_ICON] = msg["icon"] or DEFAULT_SIDEBAR_ICON
    if "admin_only" in msg:
        changes[CONF_SIDEBAR_ADMIN_ONLY] = msg["admin_only"]
    if changes:
        hass.config_entries.async_update_entry(entry, options={**entry.options, **changes})
    await async_sync_sidebar_panel(hass, entry)
    connection.send_result(msg["id"], _panel_summary(entry.entry_id, entry.title, entry.runtime_data))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/sidebar_panel",
        vol.Required("entry_id"): str,
    }
)
@websocket_api.callback
def ws_sidebar_panel(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return one sidebar-enabled panel's layout and states filtered by HA user read permissions."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    panel = entry.runtime_data
    cfg = panel.sidebar_config
    if not cfg["enabled"]:
        connection.send_error(msg["id"], "unauthorized", "Sidebar panel is not enabled")
        return
    user = connection.user
    if user is None or (cfg["admin_only"] and not user.is_admin):
        connection.send_error(msg["id"], "unauthorized", "Unauthorized")
        return

    welcome = panel.welcome_payload()
    layout = welcome["layout"]
    states = welcome["states"]
    trends = welcome.get("trends", {})
    condition_entities = list(panel.condition_entities)

    if not user.is_admin:
        perms = user.permissions

        def can_read(entity_id: str) -> bool:
            return bool(perms.check_entity(entity_id, POLICY_READ))

        states = {entity_id: state for entity_id, state in states.items() if can_read(entity_id)}
        trends = {entity_id: trend for entity_id, trend in trends.items() if can_read(entity_id)}
        filtered_layout: dict[str, Any] = {
            **layout,
            "tiles": [tile for tile in layout.get("tiles", ()) if can_read(tile["entity"])],
        }
        if "views" in layout and isinstance(layout["views"], list):
            filtered_layout["views"] = _filter_views_for_read(layout["views"], can_read)
        layout = filtered_layout
        condition_entities = [entity_id for entity_id in condition_entities if can_read(entity_id)]

    connection.send_result(
        msg["id"],
        {
            "entry_id": entry.entry_id,
            "title": cfg["title"] or entry.title,
            "dashboard": panel.dashboard,
            "condition_entities": condition_entities,
            "viewport": panel.viewport,
            "layout": layout,
            "theme": welcome["theme"],
            "settings": welcome["settings"],
            "page_version": welcome["page_version"],
            "states": states,
            "trends": trends,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/sidebar_command",
        vol.Required("entry_id"): str,
        vol.Required("entity"): str,
        vol.Optional("state"): vol.In((STATE_ON, STATE_OFF)),
        vol.Optional("action"): vol.In(ALLOWED_ACTIONS),
        vol.Optional("brightness_pct"): vol.All(strict_int, vol.Range(min=1, max=100)),
        vol.Optional("temperature"): vol.All(strict_number, vol.Range(min=-50, max=150)),
        vol.Optional("hvac_mode"): vol.All(str, vol.Length(max=100)),
        vol.Optional("value"): vol.All(strict_number, vol.Range(min=-1e9, max=1e9)),
    }
)
@websocket_api.async_response
async def ws_sidebar_command(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Run one sidebar command enforcing the intersection of HA user permissions and panel allowlist."""
    if "state" not in msg and "action" not in msg:
        connection.send_error(msg["id"], "invalid_command", "Expected state or action")
        return
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    panel = entry.runtime_data
    cfg = panel.sidebar_config
    if not cfg["enabled"]:
        connection.send_error(msg["id"], "unauthorized", "Sidebar panel is not enabled")
        return
    user = connection.user
    if user is None or (cfg["admin_only"] and not user.is_admin):
        connection.send_error(msg["id"], "unauthorized", "Unauthorized")
        return
    if not (user.is_admin or user.permissions.check_entity(msg["entity"], POLICY_CONTROL)):
        connection.send_error(msg["id"], "unauthorized", "Unauthorized to control entity")
        return

    ok = await panel.async_set(
        msg["entity"],
        msg.get("state"),
        action=msg.get("action"),
        brightness_pct=msg.get("brightness_pct"),
        temperature=msg.get("temperature"),
        hvac_mode=msg.get("hvac_mode"),
        value=msg.get("value"),
        context=connection.context(msg),
    )
    connection.send_result(msg["id"], {"ok": ok})


async def async_setup_preview(hass: HomeAssistant) -> None:
    """Register admin WebSocket commands and, when frontend is loaded, the sidebar panel."""
    if DATA_PREVIEW in hass.data:
        return
    websocket_api.async_register_command(hass, ws_panels)
    websocket_api.async_register_command(hass, ws_reload)
    websocket_api.async_register_command(hass, ws_set_theme)
    websocket_api.async_register_command(hass, ws_set_appearance)
    websocket_api.async_register_command(hass, ws_dashboards)
    websocket_api.async_register_command(hass, ws_bind_dashboard)
    websocket_api.async_register_command(hass, ws_inspect)
    websocket_api.async_register_command(hass, ws_command)
    websocket_api.async_register_command(hass, ws_set_sidebar)
    websocket_api.async_register_command(hass, ws_sidebar_panel)
    websocket_api.async_register_command(hass, ws_sidebar_command)

    if "frontend" in hass.config.components:
        from homeassistant.components import panel_custom

        version = str((await async_get_integration(hass, DOMAIN)).version)
        js_path = Path(__file__).parent / "frontend" / "preview-panel.js"
        js_hash = await hass.async_add_executor_job(lambda: sha256(js_path.read_bytes()).hexdigest()[:8])
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path="flyscreen",
            webcomponent_name="flyscreen-preview-panel",
            sidebar_title="Flyscreen",
            sidebar_icon="mdi:tablet-dashboard",
            module_url=f"/flyscreen/static/{version}/preview-panel.js?v={js_hash}",
            require_admin=True,
        )

    hass.data[DATA_PREVIEW] = True
