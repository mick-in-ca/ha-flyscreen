"""What all Flyscreen entities have in common."""

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .panel import Panel


class PanelEntity(Entity):
    """An entity fed by a panel's reports."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, panel: Panel, key: str) -> None:
        """Attach to a panel; `key` is unique within it."""
        self.panel = panel
        entry = panel.entry
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(entry.unique_id))},
            name=entry.title,
            manufacturer="Flyscreen",
            model=entry.data["model"],
            sw_version=entry.data["app_version"],
            configuration_url="homeassistant://flyscreen",
        )

    async def async_added_to_hass(self) -> None:
        """Follow the panel's reports."""
        self.async_on_remove(self.panel.async_listen(self._async_updated))

    @callback
    def _async_updated(self) -> None:
        self.async_write_ha_state()
