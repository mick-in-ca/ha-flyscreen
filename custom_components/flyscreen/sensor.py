"""Panel speed, health, versions and the tablet's own sensors."""

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfInformation, UnitOfTime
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
        [TimingSensor(panel, kind) for kind in TIMING_KINDS]
        + [SlowFramesSensor(panel), MemorySensor(panel)]
        + [VersionSensor(panel, key) for key in VERSIONS]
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
    """The median of a panel's recent timings, with slow end and version tags as attributes."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_suggested_display_precision = 0
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, panel: Panel, kind: str) -> None:
        """Follow one kind of timing."""
        super().__init__(panel, kind)
        self._attr_translation_key = kind
        self._kind = kind
        self._samples = panel.timings[kind]

    @property
    def native_value(self) -> float | None:
        """Return the median, or nothing before the first timing."""
        return percentile(list(self._samples), 50) if self._samples else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the 95th percentile, sample count, and version/theme tags."""
        slowest = percentile(list(self._samples), 95) if self._samples else None
        meta = self.panel.timing_meta.get(
            self._kind,
            {
                "page_version": self.panel.page_version,
                "theme": self.panel.theme["id"],
                "layout_version": self.panel.layout["version"],
            },
        )
        return {
            "slowest_5_percent": slowest,
            "samples": len(self._samples),
            "page_version": meta["page_version"],
            "theme": meta["theme"],
            "layout_version": meta["layout_version"],
        }


class SlowFramesSensor(PanelEntity, SensorEntity):
    """Count of slow animation frames (> 50 ms) reported by the panel page."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, panel: Panel) -> None:
        """Follow slow frame count."""
        super().__init__(panel, "slow_frames")
        self._attr_translation_key = "slow_frames"

    @property
    def native_value(self) -> int:
        """Return cumulative slow frames seen."""
        return self.panel.slow_frames


class MemorySensor(PanelEntity, SensorEntity):
    """JavaScript heap memory used by the panel page, when exposed by the WebView."""

    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfInformation.MEGABYTES
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, panel: Panel) -> None:
        """Follow JS heap usage."""
        super().__init__(panel, "memory_mb")
        self._attr_translation_key = "memory_mb"

    @property
    def native_value(self) -> float | None:
        """Return latest reported memory in MB."""
        return self.panel.memory_mb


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
