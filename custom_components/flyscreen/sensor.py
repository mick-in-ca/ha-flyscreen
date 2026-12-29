"""Panel speed, versions and the tablet's own sensors."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import TIMING_KINDS
from .entity import PanelEntity
from .panel import Panel, percentile

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry

VERSIONS = ("webview", "os_version")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlyscreenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the fixed sensors now, and one per tablet sensor as it is first reported."""
    panel = entry.runtime_data
    async_add_entities(
        [TimingSensor(panel, kind) for kind in TIMING_KINDS] + [VersionSensor(panel, key) for key in VERSIONS]
    )
    known: set[str] = set()

    @callback
    def add_readings() -> None:
        new = panel.readings.keys() - known
        if new:
            known.update(new)
            async_add_entities(ReadingSensor(panel, key) for key in sorted(new))

    entry.async_on_unload(panel.async_listen(add_readings))


class TimingSensor(PanelEntity, SensorEntity):
    """The median of a panel's recent timings, with the slow end as an attribute."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_suggested_display_precision = 0
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, panel: Panel, kind: str) -> None:
        """Follow one kind of timing."""
        super().__init__(panel, kind)
        self._attr_translation_key = kind
        self._samples = panel.timings[kind]

    @property
    def native_value(self) -> float | None:
        """Return the median, or nothing before the first timing."""
        return percentile(list(self._samples), 50) if self._samples else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the 95th percentile and how many timings there are."""
        slowest = percentile(list(self._samples), 95) if self._samples else None
        return {"slowest_5_percent": slowest, "samples": len(self._samples)}


class VersionSensor(PanelEntity, SensorEntity):
    """A software version reported by the tablet."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, panel: Panel, key: str) -> None:
        """Follow one version."""
        super().__init__(panel, key)
        self._attr_translation_key = key
        self._key = key

    @property
    def native_value(self) -> str | None:
        """Return the version, or nothing before the first report."""
        return self.panel.info.get(self._key)


class ReadingSensor(PanelEntity, SensorEntity):
    """The live value of one of the tablet's own sensors."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, panel: Panel, key: str) -> None:
        """Follow one tablet sensor, named as the tablet names it."""
        super().__init__(panel, f"reading_{key}")
        self._key = key
        self._attr_name = panel.readings[key]["name"]
        self._attr_native_unit_of_measurement = panel.readings[key].get("unit") or None

    @property
    def native_value(self) -> float:
        """Return the latest value."""
        return self.panel.readings[self._key]["value"]
