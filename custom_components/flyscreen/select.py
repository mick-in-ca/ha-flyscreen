"""Per-panel appearance and seasonal selection entities."""

from typing import TYPE_CHECKING

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    COLOR_MODES,
    CONF_COLOR_MODE,
    CONF_EFFECTS,
    CONF_SEASON,
    CONF_THEME,
    EFFECT_MODES,
    SEASONS,
    THEMES,
)
from .entity import PanelEntity
from .panel import Panel

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlyscreenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add theme, color mode, season and effects selectors for a panel."""
    panel = entry.runtime_data
    async_add_entities(
        [
            PanelThemeSelect(panel),
            PanelSettingSelect(panel, CONF_COLOR_MODE, COLOR_MODES),
            PanelSettingSelect(panel, CONF_SEASON, SEASONS),
            PanelSettingSelect(panel, CONF_EFFECTS, EFFECT_MODES),
        ]
    )


class PanelSettingSelect(PanelEntity, SelectEntity):
    """Picks one appearance setting for a panel and pushes it live."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, panel: Panel, key: str, options: tuple[str, ...]) -> None:
        """Attach one select setting to a panel."""
        super().__init__(panel, key)
        self._key = key
        self._attr_options = list(options)
        self._attr_translation_key = key

    @property
    def current_option(self) -> str:
        """Return the panel's active value."""
        return str(self.panel.settings[self._key])

    async def async_select_option(self, option: str) -> None:
        """Update and broadcast the chosen option."""
        self.panel.async_update_settings(**{self._key: option})


class PanelThemeSelect(PanelSettingSelect):
    """Dynamic theme selector listing built-in and installed custom themes."""

    def __init__(self, panel: Panel) -> None:
        """Attach the dynamic theme selector to a panel."""
        super().__init__(panel, CONF_THEME, THEMES)

    @property
    def options(self) -> list[str]:
        """Return all built-in and user-installed theme IDs."""
        ids = self.panel.available_theme_ids
        current = self.current_option
        if current and current not in ids:
            ids.append(current)
        return ids
