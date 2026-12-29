"""Per-panel action buttons (reload layout and wake screen)."""

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import PanelEntity
from .panel import Panel

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlyscreenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add reload layout and wake buttons."""
    panel = entry.runtime_data
    async_add_entities([ReloadLayoutButton(panel), WakePanelButton(panel)])


class ReloadLayoutButton(PanelEntity, ButtonEntity):
    """Re-reads layout.json and pushes it live to the panel."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "reload_layout"

    def __init__(self, panel: Panel) -> None:
        """Attach to a panel."""
        super().__init__(panel, "reload_layout")

    async def async_press(self) -> None:
        """Reload layout from disk and push to connected panels."""
        if not await self.panel.async_reload_layout():
            raise HomeAssistantError("Layout file is missing or invalid; keeping existing layout.")


class WakePanelButton(PanelEntity, ButtonEntity):
    """Sends a wake command to connected panels."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "wake"

    def __init__(self, panel: Panel) -> None:
        """Attach to a panel."""
        super().__init__(panel, "wake")

    async def async_press(self) -> None:
        """Ask the panel to wake its screen."""
        self.panel.async_wake()
