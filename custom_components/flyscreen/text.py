"""Per-panel text settings (wake motion sensor and app shortcut package)."""

import re
from typing import TYPE_CHECKING

from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_SHORTCUT_PACKAGE,
    CONF_WAKE_SENSOR,
    MAX_SETTING_TEXT,
)
from .entity import PanelEntity
from .panel import Panel

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry

WAKE_SENSOR_RE = re.compile(r"^binary_sensor\.[a-z0-9_]+$")
PACKAGE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlyscreenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add wake sensor and app shortcut settings."""
    panel = entry.runtime_data
    async_add_entities(
        [
            SettingText(panel, CONF_WAKE_SENSOR, WAKE_SENSOR_RE, MAX_SETTING_TEXT),
            SettingText(panel, CONF_SHORTCUT_PACKAGE, PACKAGE_RE, MAX_SETTING_TEXT),
        ]
    )


class SettingText(PanelEntity, TextEntity):
    """A validated text setting persisted on the panel entry and pushed live."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, panel: Panel, key: str, pattern: re.Pattern[str], max_len: int) -> None:
        """Attach one text setting to a panel."""
        super().__init__(panel, key)
        self._key = key
        self._pattern = pattern
        self._attr_translation_key = key
        self._attr_native_max = max_len

    @property
    def native_value(self) -> str:
        """Return the current setting value."""
        return str(self.panel.settings[self._key])

    async def async_set_value(self, value: str) -> None:
        """Validate, save and broadcast the new setting value."""
        cleaned = value.strip()
        if cleaned and not self._pattern.match(cleaned):
            raise HomeAssistantError(f"Invalid value for {self._key}: {cleaned!r}")
        self.panel.async_update_settings(**{self._key: cleaned})
