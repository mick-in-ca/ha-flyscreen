"""Per-panel theme selection."""

from typing import TYPE_CHECKING

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_THEME, THEMES
from .entity import PanelEntity
from .panel import Panel

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlyscreenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the theme selector for a panel."""
    async_add_entities([ThemeSelect(entry.runtime_data)])


class ThemeSelect(PanelEntity, SelectEntity):
    """Picks the active theme for a panel and pushes it live."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(THEMES)
    _attr_translation_key = "theme"

    def __init__(self, panel: Panel) -> None:
        """Attach to a panel."""
        super().__init__(panel, CONF_THEME)

    @property
    def current_option(self) -> str:
        """Return the panel's active theme."""
        return self.panel.settings[CONF_THEME]

    async def async_select_option(self, option: str) -> None:
        """Update and broadcast the chosen theme."""
        self.panel.async_update_settings(**{CONF_THEME: option})
