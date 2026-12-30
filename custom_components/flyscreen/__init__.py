"""Flyscreen: wall panels that are set up from Home Assistant."""

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .compiler import async_load_lovelace_dashboard, compile_lovelace_dashboard
from .const import CONF_DASHBOARD, CONF_THEME, DEFAULT_THEME, DOMAIN, THEMES
from .http import async_serve_page
from .layout import async_load_layout, async_load_theme
from .panel import Panel, compiled_layout_or_empty, dashboard_url_path
from .preview import async_remove_sidebar_panel, async_setup_preview, async_sync_sidebar_panel

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.TEXT,
]

type FlyscreenConfigEntry = ConfigEntry[Panel]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the page, its connection and the authenticated HA preview."""
    await async_serve_page(hass)
    await async_setup_preview(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Start one paired panel."""
    raw_dashboard = entry.options.get(CONF_DASHBOARD, "")
    dashboard_id = raw_dashboard if isinstance(raw_dashboard, str) else ""
    version = str((await async_get_integration(hass, DOMAIN)).version)
    compiled: dict[str, Any] | None = None
    raw_config: dict[str, Any] | None = None

    if dashboard_id:
        url_path = dashboard_url_path(dashboard_id)
        theme_id = entry.options.get(CONF_THEME, DEFAULT_THEME)
        if theme_id not in THEMES:
            theme_id = DEFAULT_THEME
        try:
            loaded_config = await async_load_lovelace_dashboard(hass, url_path, force=False)
            loaded_compiled = compile_lovelace_dashboard(loaded_config, state_getter=hass.states.get, theme=theme_id)
            theme = await async_load_theme(hass, theme_id)
            layout = compiled_layout_or_empty(loaded_compiled, theme_id)
        except Exception as err:
            _LOGGER.warning(
                "Could not load or compile bound dashboard %r for %s (%s); falling back to disk/area layout",
                dashboard_id,
                entry.title,
                err,
            )
            layout, theme = await async_load_layout(hass, entry)
        else:
            raw_config = loaded_config
            compiled = loaded_compiled
    else:
        layout, theme = await async_load_layout(hass, entry)

    panel = Panel(
        hass,
        entry,
        layout=layout,
        theme=theme,
        page_version=version,
        dashboard=dashboard_id,
        compiled=compiled,
        raw_dashboard_config=raw_config,
    )
    entry.runtime_data = panel
    entry.async_on_unload(panel.async_start())
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_sync_sidebar_panel(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Stop one panel and drop its connections, so a removed panel loses access at once."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        async_remove_sidebar_panel(hass, entry)
        entry.runtime_data.async_disconnect_all()
    return unloaded
