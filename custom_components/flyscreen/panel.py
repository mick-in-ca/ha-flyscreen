"""One paired panel: its layout, settings, live connections and what it reports."""

import asyncio
import logging
import math
from collections import deque
from collections.abc import Callable
from datetime import date
from typing import Any

from aiohttp import web
from homeassistant.components.climate import ATTR_CURRENT_TEMPERATURE, ATTR_HVAC_MODES, ATTR_MAX_TEMP, ATTR_MIN_TEMP
from homeassistant.components.cover import ATTR_CURRENT_POSITION
from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.util import dt as dt_util

from .const import (
    COLOR_MODES,
    CONF_BRIGHTNESS,
    CONF_COLOR_MODE,
    CONF_EFFECTS,
    CONF_IDLE_TIMEOUT,
    CONF_RETURN_AFTER,
    CONF_SEASON,
    CONF_SHORTCUT_PACKAGE,
    CONF_THEME,
    CONF_WAKE_SENSOR,
    DEFAULT_BRIGHTNESS,
    DEFAULT_COLOR_MODE,
    DEFAULT_EFFECTS,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_RETURN_AFTER,
    DEFAULT_SEASON,
    DEFAULT_VIEWPORT_HEIGHT,
    DEFAULT_VIEWPORT_WIDTH,
    EFFECT_MODES,
    SEASONS,
    THEMES,
    TIMING_KINDS,
)
from .layout import async_load_layout, async_save_layout, default_layout, resolve_tile_names

_LOGGER = logging.getLogger(__name__)

MAX_SAMPLES = 200
MAX_READINGS = 32
MAX_QUEUED = 100
DEFAULT_MIN_TEMP = 5.0
DEFAULT_MAX_TEMP = 40.0
COVER_ACTIONS = ("open_cover", "close_cover", "stop_cover")


def _safe_int(value: Any, default: int) -> int:
    """Return int(value) or default when stored options contain a bad value."""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except TypeError, ValueError:
        return default


def resolve_season(setting: str, today: date | None = None) -> str:
    """Resolve `auto` season setting from Home Assistant's local date."""
    if setting != "auto":
        return setting if setting in SEASONS else "off"
    current = today or dt_util.now().date()
    if current.month == 12:
        return "xmas"
    if current.month == 10 and current.day >= 15:
        return "halloween"
    if current.month == 4 and current.day <= 21:
        return "easter"
    return "off"


def resolve_color_mode(hass: HomeAssistant, setting: str) -> str:
    """Resolve `auto` color mode from Home Assistant's sun.sun entity.

    Defaults to `dark` when sun.sun is missing or unavailable so a wall panel
    does not flash bright at night during startup or without the sun integration.
    """
    if setting in ("light", "dark"):
        return setting
    sun = hass.states.get("sun.sun")
    if sun is not None and sun.state == "above_horizon":
        return "light"
    return "dark"


def percentile(samples: list[float], percent: int) -> float:
    """Return the nearest-rank percentile of a non-empty list."""
    return sorted(samples)[max(0, math.ceil(len(samples) * percent / 100) - 1)]


def describe(state: State | None, tile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return what the page needs to draw an entity state."""
    if state is None:
        return {"state": STATE_UNAVAILABLE}
    domain = state.domain
    attrs = state.attributes
    if domain == "scene":
        return {"state": state.state if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) else "ready"}
    drawn: dict[str, Any] = {"state": state.state}
    if domain == "light":
        if (brightness := attrs.get(ATTR_BRIGHTNESS)) is not None:
            drawn["brightness"] = max(1, round(brightness / 255 * 100))
    elif domain == "cover":
        if (position := attrs.get(ATTR_CURRENT_POSITION)) is not None:
            drawn["position"] = position
    elif domain == "climate":
        for src, dst in (
            (ATTR_CURRENT_TEMPERATURE, "current_temperature"),
            (ATTR_TEMPERATURE, "temperature"),
            (ATTR_MIN_TEMP, "min_temp"),
            (ATTR_MAX_TEMP, "max_temp"),
        ):
            if type(value := attrs.get(src)) in (int, float) and math.isfinite(value):
                drawn[dst] = value
        if isinstance(modes := attrs.get(ATTR_HVAC_MODES), list):
            drawn["hvac_modes"] = modes
    elif domain == "sensor":
        unit = tile.get("unit") if tile and "unit" in tile else attrs.get(ATTR_UNIT_OF_MEASUREMENT)
        if unit:
            drawn["unit"] = str(unit)
    return drawn


class Connection:
    """One open page. Messages are queued so a slow panel cannot hold up Home Assistant."""

    def __init__(self, socket: web.WebSocketResponse) -> None:
        """Wrap a socket that has already said hello."""
        self.socket = socket
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(MAX_QUEUED)

    @callback
    def send(self, message: dict[str, Any]) -> None:
        """Queue a message, or give up on a page that has stopped reading."""
        try:
            self._queue.put_nowait(message)
        except asyncio.QueueFull:
            self.close()

    @callback
    def close(self) -> None:
        """End the connection, dropping whatever is still queued."""
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)

    async def async_write(self) -> None:
        """Send queued messages until the connection is closed."""
        try:
            while (message := await self._queue.get()) is not None:
                await self.socket.send_json(message)
        except ConnectionError:
            _LOGGER.debug("Panel went away while sending")
        await self.socket.close()


class Panel:
    """What one panel may see and do, its settings, and its latest measurements."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        layout: dict[str, Any] | None = None,
        theme: dict[str, Any] | None = None,
        page_version: str = "0.3.0",
    ) -> None:
        """Prepare the panel described by a config entry and layout."""
        self.hass = hass
        self.entry = entry
        self.layout = layout if layout is not None else default_layout(entry)
        self.theme = theme if theme is not None else {"id": self.layout["theme"], "name": "Minimal dark", "version": 1}
        self.page_version = page_version
        self._tiles_by_entity = {tile["entity"]: tile for tile in self.layout["tiles"]}
        self.entities = list(self._tiles_by_entity.keys())
        self.info: dict[str, str] = {}
        self.readings: dict[str, dict[str, Any]] = {}
        self.timings: dict[str, deque[float]] = {kind: deque(maxlen=MAX_SAMPLES) for kind in TIMING_KINDS}
        self.timing_meta: dict[str, dict[str, Any]] = {}
        self.slow_frames: int = 0
        self.memory_mb: float | None = None
        saved_vp = entry.options.get("viewport")
        if (
            isinstance(saved_vp, dict)
            and type(saved_vp.get("width")) is int
            and type(saved_vp.get("height")) is int
            and 100 <= saved_vp["width"] <= 10_000
            and 100 <= saved_vp["height"] <= 10_000
        ):
            self.viewport: dict[str, int] = {"width": saved_vp["width"], "height": saved_vp["height"]}
        else:
            self.viewport = {"width": DEFAULT_VIEWPORT_WIDTH, "height": DEFAULT_VIEWPORT_HEIGHT}
        self._connections: set[Connection] = set()
        self._listeners: set[CALLBACK_TYPE] = set()
        self._unsub_states: CALLBACK_TYPE | None = None
        self._unsub_wake: CALLBACK_TYPE | None = None
        self._unsub_sun: CALLBACK_TYPE | None = None
        self._unsub_season: CALLBACK_TYPE | None = None
        self._last_season: str | None = None

    @property
    def connected(self) -> bool:
        """Whether a page is open."""
        return bool(self._connections)

    @property
    def settings(self) -> dict[str, Any]:
        """Return effective per-panel settings merged from entry options and defaults."""
        opts = self.entry.options
        theme_id = opts.get(CONF_THEME, self.theme["id"])
        if theme_id not in THEMES:
            theme_id = self.theme["id"]
        color_mode = opts.get(CONF_COLOR_MODE, DEFAULT_COLOR_MODE)
        if color_mode not in COLOR_MODES:
            color_mode = DEFAULT_COLOR_MODE
        season = opts.get(CONF_SEASON, DEFAULT_SEASON)
        if season not in SEASONS:
            season = DEFAULT_SEASON
        effects = opts.get(CONF_EFFECTS, DEFAULT_EFFECTS)
        if effects not in EFFECT_MODES:
            effects = DEFAULT_EFFECTS
        return {
            CONF_THEME: theme_id,
            CONF_COLOR_MODE: color_mode,
            "effective_color_mode": resolve_color_mode(self.hass, color_mode),
            CONF_SEASON: season,
            "effective_season": resolve_season(season),
            CONF_EFFECTS: effects,
            CONF_BRIGHTNESS: _safe_int(opts.get(CONF_BRIGHTNESS), DEFAULT_BRIGHTNESS),
            CONF_IDLE_TIMEOUT: _safe_int(opts.get(CONF_IDLE_TIMEOUT), DEFAULT_IDLE_TIMEOUT),
            CONF_WAKE_SENSOR: str(opts.get(CONF_WAKE_SENSOR, "")),
            CONF_SHORTCUT_PACKAGE: str(opts.get(CONF_SHORTCUT_PACKAGE, "")),
            CONF_RETURN_AFTER: _safe_int(opts.get(CONF_RETURN_AFTER), DEFAULT_RETURN_AFTER),
        }

    def _subscribe_states(self) -> None:
        if self._unsub_states:
            self._unsub_states()
        self._unsub_states = async_track_state_change_event(self.hass, self.entities, self._async_state_changed)

    def _subscribe_wake(self) -> None:
        if self._unsub_wake:
            self._unsub_wake()
            self._unsub_wake = None
        sensor = self.settings[CONF_WAKE_SENSOR]
        if sensor:
            self._unsub_wake = async_track_state_change_event(self.hass, [sensor], self._async_wake_changed)

    def _subscribe_sun(self) -> None:
        if self._unsub_sun:
            self._unsub_sun()
            self._unsub_sun = None
        if self.settings[CONF_COLOR_MODE] == "auto":
            self._unsub_sun = async_track_state_change_event(self.hass, ["sun.sun"], self._async_sun_changed)

    def _subscribe_season(self) -> None:
        if self._unsub_season:
            self._unsub_season()
            self._unsub_season = None
        self._last_season = self.settings["effective_season"]
        if self.settings[CONF_SEASON] == "auto":
            self._unsub_season = async_track_time_change(self.hass, self._async_season_tick, hour=0, minute=0, second=5)

    @callback
    def _async_season_tick(self, _now: Any) -> None:
        current = self.settings["effective_season"]
        if current != self._last_season:
            self._last_season = current
            self._broadcast({"type": "settings", "settings": self.settings})
            self._async_notify()

    @callback
    def _async_sun_changed(self, event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        old_state = event.data["old_state"]
        if old_state is None or new_state is None or old_state.state != new_state.state:
            self._broadcast({"type": "settings", "settings": self.settings})
            self._async_notify()

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Follow the panel's entities, wake sensor, sun.sun and date rollovers. Returns a stop function."""
        self._subscribe_states()
        self._subscribe_wake()
        self._subscribe_sun()
        self._subscribe_season()

        def stop() -> None:
            if self._unsub_states:
                self._unsub_states()
                self._unsub_states = None
            if self._unsub_wake:
                self._unsub_wake()
                self._unsub_wake = None
            if self._unsub_sun:
                self._unsub_sun()
                self._unsub_sun = None
            if self._unsub_season:
                self._unsub_season()
                self._unsub_season = None

        return stop

    @callback
    def async_listen(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Call `listener` whenever a report, settings or connection changes."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _async_notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def _broadcast(self, message: dict[str, Any]) -> None:
        for connection in self._connections:
            connection.send(message)

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        self._broadcast(
            {
                "type": "state",
                "entity": entity_id,
                "state": describe(event.data["new_state"], self._tiles_by_entity.get(entity_id)),
            }
        )

    @callback
    def _async_wake_changed(self, event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        old_state = event.data["old_state"]
        if new_state is not None and new_state.state == STATE_ON and (old_state is None or old_state.state != STATE_ON):
            self.async_wake()

    @callback
    def async_wake(self) -> None:
        """Ask connected panels to wake their screen."""
        self._broadcast({"type": "wake"})

    def welcome_payload(self) -> dict[str, Any]:
        """Build the full state/layout/settings payload sent on connect or reload."""
        effective_settings = self.settings
        theme_payload = {**self.theme, "id": effective_settings[CONF_THEME]}
        return {
            "type": "welcome",
            "layout": resolve_tile_names(self.hass, self.layout),
            "theme": theme_payload,
            "settings": effective_settings,
            "page_version": self.page_version,
            "states": self._states(),
        }

    @callback
    def async_connect(self, connection: Connection) -> None:
        """Add a page and send it everything it needs to draw."""
        connection.send(self.welcome_payload())
        self._connections.add(connection)
        self._async_notify()

    @callback
    def async_disconnect(self, connection: Connection) -> None:
        """Forget a page that has closed."""
        self._connections.discard(connection)
        self._async_notify()

    @callback
    def async_disconnect_all(self) -> None:
        """Close every page."""
        for connection in self._connections:
            connection.close()

    def _states(self) -> dict[str, Any]:
        return {
            entity: describe(self.hass.states.get(entity), self._tiles_by_entity.get(entity))
            for entity in self.entities
        }

    @callback
    def async_update_settings(self, **changes: Any) -> None:
        """Persist setting changes into entry options and push live to connected panels."""
        effective_changes = {k: v for k, v in changes.items() if self.entry.options.get(k) != v}
        if not effective_changes:
            return
        merged = {**self.entry.options, **effective_changes}
        self.hass.config_entries.async_update_entry(self.entry, options=merged)
        if CONF_WAKE_SENSOR in effective_changes:
            self._subscribe_wake()
        if CONF_COLOR_MODE in effective_changes:
            self._subscribe_sun()
        if CONF_SEASON in effective_changes:
            self._subscribe_season()
        self._broadcast({"type": "settings", "settings": self.settings})
        self._async_notify()

    @callback
    def _async_apply_layout(self, layout: dict[str, Any], theme: dict[str, Any]) -> None:
        self.layout = layout
        self.theme = theme
        self._tiles_by_entity = {tile["entity"]: tile for tile in self.layout["tiles"]}
        self.entities = list(self._tiles_by_entity.keys())
        self._subscribe_states()
        self._broadcast(self.welcome_payload())
        self._async_notify()

    async def async_save_layout(self, raw_layout: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist and push a new layout live to connected panels."""
        layout, theme = await async_save_layout(self.hass, self.entry, raw_layout)
        if layout["theme"] != self.entry.options.get(CONF_THEME):
            self.hass.config_entries.async_update_entry(
                self.entry, options={**self.entry.options, CONF_THEME: layout["theme"]}
            )
        self._async_apply_layout(layout, theme)
        return layout

    async def async_reload_layout(self) -> bool:
        """Re-read the panel's layout file from disk and push it live to connected panels.

        Keeps the current layout and returns False if the file is missing or invalid.
        """
        loaded = await async_load_layout(self.hass, self.entry, fallback=False)
        if loaded is None:
            _LOGGER.warning("Keeping existing layout for %s after reload failed", self.entry.title)
            return False
        layout, theme = loaded
        self._async_apply_layout(layout, theme)
        return True

    def _build_service_call(
        self,
        entity: str,
        *,
        state: str | None = None,
        action: str | None = None,
        brightness_pct: int | None = None,
        temperature: float | None = None,
        hvac_mode: str | None = None,
    ) -> tuple[str, dict[str, Any]] | None:
        """Return (service, service_data) if permitted for this entity's domain."""
        domain = entity.partition(".")[0]
        data: dict[str, Any] = {ATTR_ENTITY_ID: entity}
        resolved_action = action
        if resolved_action is None and state in (STATE_ON, STATE_OFF):
            resolved_action = f"turn_{state}"

        if domain == "light":
            if resolved_action == "turn_off":
                return ("turn_off", data)
            if resolved_action == "turn_on":
                if brightness_pct is not None:
                    if type(brightness_pct) is not int or not (1 <= brightness_pct <= 100):
                        return None
                    data["brightness_pct"] = brightness_pct
                return ("turn_on", data)
            return None

        if domain == "switch":
            if resolved_action in ("turn_on", "turn_off"):
                return (resolved_action, data)
            return None

        if domain == "scene":
            return ("turn_on", data) if resolved_action == "turn_on" else None

        if domain == "cover":
            return (resolved_action, data) if resolved_action in COVER_ACTIONS else None

        if domain == "climate":
            current = self.hass.states.get(entity)
            attrs = current.attributes if current else {}
            if resolved_action == "set_temperature" and temperature is not None:
                if type(temperature) not in (int, float) or not math.isfinite(temperature):
                    return None
                min_temp = attrs.get(ATTR_MIN_TEMP, DEFAULT_MIN_TEMP)
                max_temp = attrs.get(ATTR_MAX_TEMP, DEFAULT_MAX_TEMP)
                if not (float(min_temp) <= float(temperature) <= float(max_temp)):
                    return None
                data[ATTR_TEMPERATURE] = float(temperature)
                return ("set_temperature", data)
            if resolved_action == "set_hvac_mode" and hvac_mode is not None:
                modes = attrs.get(ATTR_HVAC_MODES)
                if not isinstance(modes, list) or hvac_mode not in modes:
                    return None
                data["hvac_mode"] = hvac_mode
                return ("set_hvac_mode", data)
            return None

        return None

    async def async_set(
        self,
        entity: str,
        state: str | None = None,
        *,
        action: str | None = None,
        brightness_pct: int | None = None,
        temperature: float | None = None,
        hvac_mode: str | None = None,
    ) -> bool:
        """Run an allowed action on one of this panel's entities. Returns whether it worked.

        Entities and actions outside the panel's allowlist are refused, because
        the panel key is weaker than a login.
        """
        if entity not in self._tiles_by_entity:
            return False
        call = self._build_service_call(
            entity,
            state=state,
            action=action,
            brightness_pct=brightness_pct,
            temperature=temperature,
            hvac_mode=hvac_mode,
        )
        if call is None:
            return False
        service, data = call
        try:
            await self.hass.services.async_call(
                entity.partition(".")[0],
                service,
                data,
                blocking=True,
                context=Context(),
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Panel %s could not set %s (%s): %s", self.entry.title, entity, service, err)
            return False
        return True

    @callback
    def async_add_timing(
        self,
        kind: str,
        ms: float,
        *,
        theme: str | None = None,
        layout_version: int | None = None,
    ) -> None:
        """Keep a speed measurement, tagged with the active theme and layout version."""
        self.timings[kind].append(ms)
        self.timing_meta[kind] = {
            "page_version": self.page_version,
            "theme": theme or self.settings[CONF_THEME],
            "layout_version": layout_version or self.layout["version"],
        }
        self._async_notify()

    @callback
    def async_add_metrics(
        self,
        *,
        slow_frames: int | None = None,
        memory_mb: float | None = None,
        viewport: dict[str, int] | None = None,
    ) -> None:
        """Keep page health measurements (slow frames, memory and viewport size)."""
        if slow_frames is not None:
            self.slow_frames += slow_frames
        if memory_mb is not None:
            self.memory_mb = round(memory_mb, 1)
        if viewport is not None:
            new_vp = {"width": viewport["width"], "height": viewport["height"]}
            if new_vp != self.viewport:
                self.viewport = new_vp
                self.hass.config_entries.async_update_entry(
                    self.entry, options={**self.entry.options, "viewport": new_vp}
                )
        self._async_notify()

    @callback
    def async_set_device(self, info: dict[str, str], readings: dict[str, dict[str, Any]]) -> None:
        """Keep what the tablet says about itself, ignoring sensors beyond a sane number."""
        self.info = info
        for key, reading in readings.items():
            if key in self.readings or len(self.readings) < MAX_READINGS:
                self.readings[key] = reading
        self._async_notify()
