"""Flyscreen: wall panels that are set up from Home Assistant."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import DOMAIN
from .http import async_serve_page
from .layout import async_load_layout
from .panel import Panel
from .preview import async_setup_preview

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
    layout, theme = await async_load_layout(hass, entry)
    version = str((await async_get_integration(hass, DOMAIN)).version)
    panel = Panel(hass, entry, layout=layout, theme=theme, page_version=version)
    entry.runtime_data = panel
    entry.async_on_unload(panel.async_start())
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Stop one panel and drop its connections, so a removed panel loses access at once."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        entry.runtime_data.async_disconnect_all()
    return unloaded
