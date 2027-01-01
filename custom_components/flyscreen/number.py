"""Per-panel numeric settings."""

from typing import TYPE_CHECKING

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_BRIGHTNESS,
    CONF_IDLE_TIMEOUT,
    CONF_RETURN_AFTER,
    SETTING_RANGES,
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
    """Add brightness, idle timeout and return-to-panel settings."""
    panel = entry.runtime_data
    async_add_entities(
        [
            SettingNumber(panel, CONF_BRIGHTNESS, *SETTING_RANGES[CONF_BRIGHTNESS], 5, PERCENTAGE, NumberMode.SLIDER),
            SettingNumber(
                panel, CONF_IDLE_TIMEOUT, *SETTING_RANGES[CONF_IDLE_TIMEOUT], 10, UnitOfTime.SECONDS, NumberMode.BOX
            ),
            SettingNumber(
                panel, CONF_RETURN_AFTER, *SETTING_RANGES[CONF_RETURN_AFTER], 5, UnitOfTime.SECONDS, NumberMode.BOX
            ),
        ]
    )


class SettingNumber(PanelEntity, NumberEntity):
    """A numeric setting persisted on the panel entry and pushed live."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        panel: Panel,
        key: str,
        min_value: float,
        max_value: float,
        step: float,
        unit: str,
        mode: NumberMode,
    ) -> None:
        """Attach one numeric setting to a panel."""
        super().__init__(panel, key)
        self._key = key
        self._attr_translation_key = key
        self._attr_native_min_value = min_value
        self._attr_native_max_value = max_value
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = unit
        self._attr_mode = mode

    @property
    def native_value(self) -> float:
        """Return the current setting value."""
        return float(self.panel.settings[self._key])

    async def async_set_native_value(self, value: float) -> None:
        """Save and broadcast the new setting value."""
        self.panel.async_update_settings(**{self._key: round(value)})
