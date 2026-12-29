"""Flyscreen: wall panels that are set up from Home Assistant."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .http import async_serve_page
from .panel import Panel

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

type FlyscreenConfigEntry = ConfigEntry[Panel]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the page and its connection, which every panel shares."""
    await async_serve_page(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Start one paired panel."""
    panel = Panel(hass, entry)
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
