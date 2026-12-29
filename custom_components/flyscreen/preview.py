"""Authenticated Home Assistant sidebar preview for Flyscreen panels."""

from hashlib import sha256
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.util.hass_dict import HassKey

from .const import (
    COLOR_MODES,
    CONF_COLOR_MODE,
    CONF_EFFECTS,
    CONF_SEASON,
    CONF_THEME,
    DEFAULT_THEME,
    DOMAIN,
    EFFECT_MODES,
    SEASONS,
    THEMES,
)
from .http import ALLOWED_ACTIONS, strict_int, strict_number
from .importer import async_import_dashboard, list_dashboards
from .layout import build_area_layout, list_eligible_entities

DATA_PREVIEW: HassKey[bool] = HassKey("flyscreen_preview_setup")


def _panel_summary(entry_id: str, title: str, panel: Any) -> dict[str, Any]:
    welcome = panel.welcome_payload()
    return {
        "entry_id": entry_id,
        "title": title,
        "connected": panel.connected,
        "viewport": panel.viewport,
        "layout": welcome["layout"],
        "theme": welcome["theme"],
        "settings": welcome["settings"],
        "page_version": welcome["page_version"],
        "states": welcome["states"],
    }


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
    """Reload one panel's layout from disk and push it live to the tablet."""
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
    """List Lovelace dashboards available to import."""
    connection.send_result(msg["id"], {"dashboards": list_dashboards(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/import_dashboard",
        vol.Optional("url_path", default=None): vol.Any(str, None),
        vol.Optional("theme", default=DEFAULT_THEME): vol.In(THEMES),
    }
)
@websocket_api.async_response
async def ws_import_dashboard(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Import supported tiles from a Lovelace dashboard without overwriting disk."""
    try:
        result = await async_import_dashboard(hass, msg["url_path"], theme=msg["theme"])
    except ValueError as err:
        connection.send_error(msg["id"], str(err), "Could not import dashboard.")
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/generate_layout",
        vol.Optional("theme", default=DEFAULT_THEME): vol.In(THEMES),
    }
)
@websocket_api.callback
def ws_generate_layout(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Generate a candidate first layout from Home Assistant areas."""
    connection.send_result(msg["id"], {"layout": build_area_layout(hass, theme=msg["theme"])})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "flyscreen/entities"})
@websocket_api.callback
def ws_entities(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List eligible entities for the sidebar layout editor."""
    connection.send_result(msg["id"], {"entities": list_eligible_entities(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "flyscreen/save_layout",
        vol.Required("entry_id"): str,
        vol.Required("layout"): dict,
    }
)
@websocket_api.async_response
async def ws_save_layout(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Validate, persist and push a panel layout live to connected tablets."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], "not_found", "Panel not found or not loaded")
        return
    panel = entry.runtime_data
    try:
        await panel.async_save_layout(msg["layout"])
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid_layout", str(err))
        return
    except OSError as err:
        connection.send_error(msg["id"], "save_failed", str(err))
        return
    connection.send_result(msg["id"], _panel_summary(entry.entry_id, entry.title, panel))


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
    websocket_api.async_register_command(hass, ws_import_dashboard)
    websocket_api.async_register_command(hass, ws_generate_layout)
    websocket_api.async_register_command(hass, ws_entities)
    websocket_api.async_register_command(hass, ws_save_layout)
    websocket_api.async_register_command(hass, ws_command)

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
