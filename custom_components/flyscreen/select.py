"""Per-panel appearance and wake sensor selection entities."""

from typing import TYPE_CHECKING

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_added_domain, async_track_state_removed_domain

from .const import (
    BUILTIN_CHARACTERS,
    BUILTIN_OCCASIONS,
    COLOR_MODES,
    CONF_CHARACTER,
    CONF_COLOR_MODE,
    CONF_EFFECTS,
    CONF_SEASON,
    CONF_THEME,
    CONF_WAKE_SENSOR,
    DOMAIN,
    EFFECT_MODES,
    NO_CHARACTER,
    SEASON_MODES,
    THEMES,
)
from .entity import PanelEntity
from .panel import Panel

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry

# Options with a translated name in strings.json; anything else is shown under its own name.
_TRANSLATED = {*THEMES, *BUILTIN_CHARACTERS, *BUILTIN_OCCASIONS, *SEASON_MODES, NO_CHARACTER}
_WAKE_CLASSES = ("motion", "occupancy", "presence")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FlyscreenConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add theme, color mode, season, effects, character and wake sensor selectors for a panel."""
    panel = entry.runtime_data
    # The wake sensor used to be a free-text entity; drop it so it does not linger as unavailable.
    registry = er.async_get(hass)
    if old := registry.async_get_entity_id(Platform.TEXT, DOMAIN, f"{entry.unique_id}_{CONF_WAKE_SENSOR}"):
        registry.async_remove(old)
    async_add_entities(
        [
            PanelThemeSelect(panel),
            PanelSettingSelect(panel, CONF_COLOR_MODE, COLOR_MODES),
            PanelSeasonSelect(panel),
            PanelSettingSelect(panel, CONF_EFFECTS, EFFECT_MODES),
            PanelCharacterSelect(panel),
            PanelWakeSensorSelect(panel),
        ]
    )


class PanelSettingSelect(PanelEntity, SelectEntity):
    """Picks one appearance setting for a panel and pushes it live.

    Home Assistant can only translate option names known in advance, so options the household
    added are offered by their own name and mapped back to the stored ID.
    """

    def __init__(self, panel: Panel, key: str, values: tuple[str, ...]) -> None:
        """Attach one select setting to a panel."""
        super().__init__(panel, key)
        # Looks are set on the Flyscreen page; enable an entity to change one from an automation.
        self._attr_entity_registry_enabled_default = key == CONF_WAKE_SENSOR
        self._key = key
        self._fixed = values
        self._attr_translation_key = key

    def _choices(self) -> list[tuple[str, str]]:
        """Return each accepted value with the name to use when it has no translation."""
        return [(value, value) for value in self._fixed]

    def _labelled(self) -> dict[str, str]:
        """Return stored values keyed by the option string offered for them."""
        choices = dict(self._choices())
        current = str(self.panel.settings[self._key])
        choices.setdefault(current or NO_CHARACTER, current)
        labels: dict[str, str] = {}
        for value, name in choices.items():
            label = value or NO_CHARACTER
            if label not in _TRANSLATED:
                label = f"{name} ({value})" if name in labels or name in _TRANSLATED else name
            labels[label] = "" if value == NO_CHARACTER and self._key == CONF_WAKE_SENSOR else value
        return labels

    @property
    def options(self) -> list[str]:
        """Return the option strings currently on offer."""
        return list(self._labelled())

    @property
    def current_option(self) -> str | None:
        """Return the option standing for the panel's stored value."""
        current = str(self.panel.settings[self._key])
        return next((label for label, value in self._labelled().items() if value == current), None)

    async def async_select_option(self, option: str) -> None:
        """Update and broadcast the chosen option."""
        self.panel.async_update_settings(**{self._key: self._labelled()[option]})


class PanelThemeSelect(PanelSettingSelect):
    """Theme selector listing built-in and installed custom themes."""

    def __init__(self, panel: Panel) -> None:
        """Attach the dynamic theme selector to a panel."""
        super().__init__(panel, CONF_THEME, THEMES)

    def _choices(self) -> list[tuple[str, str]]:
        return [(item["id"], item["name"]) for item in self.panel.available_themes_summary()]


class PanelSeasonSelect(PanelSettingSelect):
    """Season selector listing every installed occasion."""

    def __init__(self, panel: Panel) -> None:
        """Attach the dynamic season selector to a panel."""
        super().__init__(panel, CONF_SEASON, SEASON_MODES)

    def _choices(self) -> list[tuple[str, str]]:
        return [*super()._choices(), *((item["id"], item["name"]) for item in self.panel.available_occasions())]


class PanelCharacterSelect(PanelSettingSelect):
    """Character selector listing every installed character."""

    def __init__(self, panel: Panel) -> None:
        """Attach the dynamic character selector to a panel."""
        super().__init__(panel, CONF_CHARACTER, (NO_CHARACTER,))

    def _choices(self) -> list[tuple[str, str]]:
        return [*super()._choices(), *((item["id"], item["name"]) for item in self.panel.available_characters())]


class PanelWakeSensorSelect(PanelSettingSelect):
    """Picks the motion sensor that wakes the screen, if any."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, panel: Panel) -> None:
        """Attach the wake sensor selector to a panel."""
        super().__init__(panel, CONF_WAKE_SENSOR, (NO_CHARACTER,))

    async def async_added_to_hass(self) -> None:
        """Refresh the list when a binary sensor appears or goes away."""
        await super().async_added_to_hass()

        @callback
        def _sensors_changed(_event: Event) -> None:
            self.async_write_ha_state()

        for track in (async_track_state_added_domain, async_track_state_removed_domain):
            self.async_on_remove(track(self.hass, "binary_sensor", _sensors_changed))

    def _choices(self) -> list[tuple[str, str]]:
        sensors = self.panel.hass.states.async_all("binary_sensor")
        return [
            *super()._choices(),
            *(
                (state.entity_id, state.name)
                for state in sensors
                if state.attributes.get("device_class") in _WAKE_CLASSES
            ),
        ]
