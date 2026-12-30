"""One paired panel: its layout, settings, live connections and what it reports."""

import asyncio
import logging
import math
import re
from collections import deque
from collections.abc import Callable
from datetime import date, timedelta
from hashlib import sha256
from typing import Any

from aiohttp import web
from homeassistant.components.climate import ATTR_CURRENT_TEMPERATURE, ATTR_HVAC_MODES, ATTR_MAX_TEMP, ATTR_MIN_TEMP
from homeassistant.components.cover import ATTR_CURRENT_POSITION
from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_SUPPORTED_COLOR_MODES
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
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
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .compiler import (
    async_load_lovelace_dashboard,
    compile_lovelace_dashboard,
    format_compiled_yaml,
    resolve_dashboard_url_path,
)
from .const import (
    COLOR_MODES,
    CONF_BRIGHTNESS,
    CONF_COLOR_MODE,
    CONF_DASHBOARD,
    CONF_EFFECTS,
    CONF_IDLE_TIMEOUT,
    CONF_RETURN_AFTER,
    CONF_SEASON,
    CONF_SHORTCUT_PACKAGE,
    CONF_SIDEBAR_ADMIN_ONLY,
    CONF_SIDEBAR_ENABLED,
    CONF_SIDEBAR_ICON,
    CONF_SIDEBAR_TITLE,
    CONF_THEME,
    CONF_WAKE_SENSOR,
    DASHBOARD_DEFAULT,
    DEFAULT_BRIGHTNESS,
    DEFAULT_COLOR_MODE,
    DEFAULT_EFFECTS,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_RETURN_AFTER,
    DEFAULT_SEASON,
    DEFAULT_SIDEBAR_ADMIN_ONLY,
    DEFAULT_SIDEBAR_ENABLED,
    DEFAULT_SIDEBAR_ICON,
    DEFAULT_SIDEBAR_TITLE,
    DEFAULT_THEME,
    DEFAULT_VIEWPORT_HEIGHT,
    DEFAULT_VIEWPORT_WIDTH,
    EFFECT_MODES,
    SEASONS,
    SPARKLINE_TYPES,
    THEMES,
    TIMING_KINDS,
)
from .layout import async_load_layout, async_load_theme, async_save_layout, default_layout, resolve_tile_names
from .overlay import apply_overlay, async_load_overlay, export_recipe
from .trends import async_fetch_trends

_LOGGER = logging.getLogger(__name__)

MAX_SAMPLES = 200
MAX_READINGS = 32
MAX_QUEUED = 100
DEFAULT_MIN_TEMP = 5.0
DEFAULT_MAX_TEMP = 40.0
COVER_ACTIONS = ("open_cover", "close_cover", "stop_cover")
TIMER_ACTIONS = ("start", "cancel")
DIMMABLE_COLOR_MODES = frozenset({"brightness", "color_temp", "hs", "rgb", "rgbw", "rgbww", "xy"})
EVENT_LOVELACE_UPDATED = "lovelace_updated"
SIDEBAR_ICON_RE = re.compile(r"^mdi:[a-z0-9-]+$")


def sidebar_url_path(entry_id: str) -> str:
    """Derive a deterministic, safe HA sidebar url_path that never collides with 'flyscreen'."""
    slug = re.sub(r"[^a-z0-9_-]", "", entry_id.lower())[:24]
    if not slug:
        slug = sha256(entry_id.encode("utf-8")).hexdigest()[:12]
    return f"flyscreen-{slug}"


def dashboard_url_path(dashboard_id: str) -> str | None:
    """Convert a stored dashboard ID into Lovelace's url_path key."""
    return None if dashboard_id == DASHBOARD_DEFAULT else dashboard_id


def _empty_diagnostics() -> dict[str, Any]:
    return {
        "skipped_cards": [],
        "skipped_entities": [],
        "warnings": [],
        "imported_count": 0,
        "truncated_count": 0,
    }


def _copy_diagnostics(diagnostics: dict[str, Any]) -> dict[str, Any]:
    return {
        "skipped_cards": list(diagnostics.get("skipped_cards", ())),
        "skipped_entities": list(diagnostics.get("skipped_entities", ())),
        "warnings": list(diagnostics.get("warnings", ())),
        "imported_count": int(diagnostics.get("imported_count", 0)),
        "truncated_count": int(diagnostics.get("truncated_count", 0)),
    }


def _merge_warnings(diagnostics: dict[str, Any], extra_warnings: list[str]) -> dict[str, Any]:
    merged = _copy_diagnostics(diagnostics)
    seen = set(merged["warnings"])
    for warning in extra_warnings:
        if warning not in seen:
            seen.add(warning)
            merged["warnings"].append(warning)
    return merged


def explicit_entry_theme(entry: ConfigEntry) -> str | None:
    """Return CONF_THEME from entry.options only when explicitly set to a valid theme."""
    raw = entry.options.get(CONF_THEME)
    return raw if isinstance(raw, str) and raw in THEMES else None


def effective_overlay_for_entry(entry: ConfigEntry, overlay: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return overlay with theme omitted when CONF_THEME is explicitly set in entry.options."""
    if not overlay or explicit_entry_theme(entry) is None or "theme" not in overlay:
        return overlay
    return {k: v for k, v in overlay.items() if k != "theme"}


def resolve_theme_id(
    entry: ConfigEntry,
    eff_overlay: dict[str, Any] | None,
    compiled: dict[str, Any] | None,
    *,
    fallback: str = DEFAULT_THEME,
) -> str:
    """Resolve active theme: explicit CONF_THEME -> compiled layout -> overlay -> fallback."""
    explicit = explicit_entry_theme(entry)
    if explicit is not None:
        return explicit
    if isinstance(compiled, dict):
        compiled_layout = compiled.get("layout")
        if isinstance(compiled_layout, dict):
            layout_theme = compiled_layout.get("theme")
            if isinstance(layout_theme, str) and layout_theme in THEMES:
                return layout_theme
    if isinstance(eff_overlay, dict):
        overlay_theme = eff_overlay.get("theme")
        if isinstance(overlay_theme, str) and overlay_theme in THEMES:
            return overlay_theme
    return fallback if fallback in THEMES else DEFAULT_THEME


def apply_overlay_to_standalone_layout(
    layout: dict[str, Any],
    overlay: dict[str, Any] | None,
    *,
    explicit_theme: str | None = None,
) -> tuple[dict[str, Any], list[str], list[str], list[str]]:
    """Apply an overlay to an unbound disk/area layout, preserving empty layouts safely."""
    tiles = layout.get("tiles", [])
    views = layout.get("views", [])
    compiled_stub: dict[str, Any] = {
        "layout": layout if tiles else None,
        "tiles": list(tiles),
        "views": list(views) if isinstance(views, list) else [],
        "allowed_entities": [t["entity"] for t in tiles if isinstance(t, dict) and isinstance(t.get("entity"), str)],
        "condition_entities": [],
        "diagnostics": _empty_diagnostics(),
    }
    applied = apply_overlay(compiled_stub, overlay)
    if isinstance(applied.get("layout"), dict):
        next_layout = applied["layout"]
    else:
        next_layout = dict(layout)
        overlay_theme = overlay.get("theme") if isinstance(overlay, dict) else None
        if explicit_theme is None and isinstance(overlay_theme, str) and overlay_theme in THEMES:
            next_layout["theme"] = overlay_theme
    if explicit_theme is not None:
        next_layout["theme"] = explicit_theme
    return (
        next_layout,
        list(applied.get("matched_rules", ())),
        list(applied.get("unmatched_rules", ())),
        list(applied.get("diagnostics", {}).get("warnings", ())),
    )


def compiled_layout_or_empty(compiled: dict[str, Any], theme_id: str) -> dict[str, Any]:
    """Return the validated compiled layout or an empty bound layout when all cards are hidden."""
    raw_layout = compiled.get("layout")
    if isinstance(raw_layout, dict):
        return raw_layout
    return {
        "version": 1,
        "theme": theme_id if theme_id in THEMES else DEFAULT_THEME,
        "tiles": [],
        "views": compiled.get("views", []),
    }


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


def _finite_number(value: Any) -> float | None:
    """Return float(value) when value is a finite int or float (excluding booleans)."""
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def describe(state: State | None, tile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return what the page needs to draw an entity state."""
    if state is None:
        return {"state": STATE_UNAVAILABLE}
    domain = state.domain
    attrs = state.attributes
    if domain in ("scene", "script"):
        return {"state": state.state if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) else "ready"}
    drawn: dict[str, Any] = {"state": state.state}
    if domain == "light":
        brightness = attrs.get(ATTR_BRIGHTNESS)
        if type(brightness) in (int, float) and math.isfinite(brightness):
            drawn["brightness"] = max(1, round(brightness / 255 * 100))
            drawn["dimmable"] = True
        else:
            modes = attrs.get(ATTR_SUPPORTED_COLOR_MODES)
            if isinstance(modes, (list, set, tuple, frozenset)) and any(
                isinstance(mode, str) and mode in DIMMABLE_COLOR_MODES for mode in modes
            ):
                drawn["dimmable"] = True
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
    elif domain == "binary_sensor":
        dc = attrs.get(ATTR_DEVICE_CLASS)
        if isinstance(dc, str) and dc.strip():
            drawn["device_class"] = str(dc)
    elif domain == "input_number":
        for key in ("min", "max"):
            if (num := _finite_number(attrs.get(key))) is not None:
                drawn[key] = num
        step_val = _finite_number(attrs.get("step"))
        drawn["step"] = step_val if step_val is not None and step_val > 0 else 1.0
        unit = tile.get("unit") if tile and "unit" in tile else attrs.get(ATTR_UNIT_OF_MEASUREMENT)
        if unit:
            drawn["unit"] = str(unit)
        try:
            parsed = float(state.state)
        except TypeError, ValueError:
            parsed = None
        if parsed is not None and math.isfinite(parsed):
            drawn["value"] = parsed
    elif domain == "timer":
        finishes_at = attrs.get("finishes_at")
        if isinstance(finishes_at, str) and finishes_at:
            drawn["finishes_at"] = str(finishes_at)
        for key in ("remaining", "duration"):
            val = attrs.get(key)
            if val is not None and str(val):
                drawn[key] = str(val)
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
        *,
        dashboard: str | None = None,
        compiled: dict[str, Any] | None = None,
        raw_dashboard_config: dict[str, Any] | None = None,
        overlay: dict[str, Any] | None = None,
        overlay_path: str | None = None,
        custom_css: str = "",
        overlay_warnings: list[str] | None = None,
        matched_rules: list[str] | None = None,
        unmatched_rules: list[str] | None = None,
    ) -> None:
        """Prepare the panel described by a config entry and layout."""
        self.hass = hass
        self.entry = entry
        if dashboard is not None:
            self.dashboard = dashboard
        else:
            raw_dashboard = entry.options.get(CONF_DASHBOARD, "")
            self.dashboard = raw_dashboard if isinstance(raw_dashboard, str) else ""
        self._overlay: dict[str, Any] | None = overlay
        self._overlay_path: str | None = overlay_path
        self._custom_css: str = custom_css
        self._overlay_warnings: list[str] = list(overlay_warnings) if overlay_warnings else []
        self._matched_rules: list[str] = list(matched_rules) if matched_rules else []
        self._unmatched_rules: list[str] = list(unmatched_rules) if unmatched_rules else []
        self._compiled_views: list[dict[str, Any]] = list(compiled.get("views", ())) if compiled is not None else []
        base_diag = compiled.get("diagnostics", {}) if compiled is not None else _empty_diagnostics()
        self._diagnostics: dict[str, Any] = _merge_warnings(base_diag, self._overlay_warnings)
        self._condition_entities: list[str] = (
            list(compiled.get("condition_entities", ())) if compiled is not None else []
        )
        self._raw_dashboard_config: dict[str, Any] | None = raw_dashboard_config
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
        self._unsub_condition_states: CALLBACK_TYPE | None = None
        self._unsub_lovelace: CALLBACK_TYPE | None = None
        self._unsub_wake: CALLBACK_TYPE | None = None
        self._unsub_sun: CALLBACK_TYPE | None = None
        self._unsub_season: CALLBACK_TYPE | None = None
        self._unsub_trends: CALLBACK_TYPE | None = None
        self._trends_task: asyncio.Task[None] | None = None
        self._trends: dict[str, dict[str, Any]] = {}
        self._trends_generation: int = 0
        self._trends_warned: bool = False
        self._started: bool = False
        self._last_season: str | None = None
        self._dashboard_generation: int = 0

    @property
    def connected(self) -> bool:
        """Whether a page is open."""
        return bool(self._connections)

    @property
    def condition_entities(self) -> list[str]:
        """Return entities referenced by visibility conditions on the bound dashboard."""
        return list(self._condition_entities)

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

    @property
    def sidebar_config(self) -> dict[str, Any]:
        """Return effective Home Assistant left-sidebar registration settings for this panel."""
        opts = self.entry.options
        enabled = opts.get(CONF_SIDEBAR_ENABLED, DEFAULT_SIDEBAR_ENABLED) is True
        raw_title = opts.get(CONF_SIDEBAR_TITLE, DEFAULT_SIDEBAR_TITLE)
        title = raw_title.strip() if isinstance(raw_title, str) else DEFAULT_SIDEBAR_TITLE
        raw_icon = opts.get(CONF_SIDEBAR_ICON, DEFAULT_SIDEBAR_ICON)
        icon = raw_icon if isinstance(raw_icon, str) and SIDEBAR_ICON_RE.fullmatch(raw_icon) else DEFAULT_SIDEBAR_ICON
        raw_admin = opts.get(CONF_SIDEBAR_ADMIN_ONLY, DEFAULT_SIDEBAR_ADMIN_ONLY)
        admin_only = raw_admin if isinstance(raw_admin, bool) else DEFAULT_SIDEBAR_ADMIN_ONLY
        return {
            "enabled": enabled,
            "title": title,
            "icon": icon,
            "admin_only": admin_only,
            "url_path": sidebar_url_path(self.entry.entry_id),
        }

    def _subscribe_states(self) -> None:
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None
        if self.entities:
            self._unsub_states = async_track_state_change_event(self.hass, self.entities, self._async_state_changed)

    def _subscribe_condition_states(self) -> None:
        if self._unsub_condition_states:
            self._unsub_condition_states()
            self._unsub_condition_states = None
        if self._condition_entities:
            self._unsub_condition_states = async_track_state_change_event(
                self.hass, self._condition_entities, self._async_condition_state_changed
            )

    def _subscribe_lovelace(self) -> None:
        if self._unsub_lovelace:
            self._unsub_lovelace()
            self._unsub_lovelace = None
        if self.dashboard:
            self._unsub_lovelace = self.hass.bus.async_listen(EVENT_LOVELACE_UPDATED, self._async_lovelace_updated)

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

    def _sparkline_specs(self) -> dict[str, str]:
        return {
            entity_id: tile["sparkline"]
            for entity_id, tile in self._tiles_by_entity.items()
            if isinstance(tile.get("sparkline"), str) and tile["sparkline"] in SPARKLINE_TYPES
        }

    def _cancel_trends_task(self) -> None:
        if self._trends_task is not None and not self._trends_task.done():
            self._trends_task.cancel()
        self._trends_task = None

    def _subscribe_trends(self) -> None:
        if self._unsub_trends:
            self._unsub_trends()
            self._unsub_trends = None
        specs = self._sparkline_specs()
        self._trends = {
            entity_id: trend
            for entity_id, trend in self._trends.items()
            if entity_id in specs and trend.get("kind") == specs[entity_id]
        }
        if not specs:
            self._trends_generation += 1
            self._cancel_trends_task()
            return
        if not self._started:
            return
        self._unsub_trends = async_track_time_interval(self.hass, self._async_trends_interval, timedelta(hours=1))
        self._schedule_trends_refresh()

    @callback
    def _async_trends_interval(self, _now: Any) -> None:
        self._schedule_trends_refresh()

    @callback
    def _schedule_trends_refresh(self) -> None:
        specs = self._sparkline_specs()
        if not specs or not self._started:
            return
        self._trends_generation += 1
        expected_gen = self._trends_generation
        self._cancel_trends_task()
        self._trends_task = self.hass.async_create_task(
            self._async_refresh_trends(specs, expected_gen),
            f"flyscreen trends {self.entry.entry_id}",
        )

    async def _async_refresh_trends(self, specs: dict[str, str], expected_gen: int) -> None:
        try:
            trends = await async_fetch_trends(self.hass, specs)
            if not self._started or self._trends_generation != expected_gen:
                return
            if trends is None:
                if not self._trends_warned:
                    self._trends_warned = True
                    _LOGGER.warning(
                        "Could not refresh Flyscreen trends for %s; keeping cached sparklines",
                        self.entry.title,
                    )
                return
            self._trends_warned = False
            if trends != self._trends:
                self._trends = trends
                self._broadcast({"type": "trends", "trends": dict(self._trends)})
                self._async_notify()
        finally:
            if self._trends_task is asyncio.current_task():
                self._trends_task = None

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
        """Follow the panel's entities, dashboard updates, wake sensor, sun.sun, date rollovers and trends."""
        self._started = True
        self._subscribe_states()
        self._subscribe_condition_states()
        self._subscribe_lovelace()
        self._subscribe_wake()
        self._subscribe_sun()
        self._subscribe_season()
        self._subscribe_trends()

        def stop() -> None:
            self._started = False
            self._dashboard_generation += 1
            self._trends_generation += 1
            self._cancel_trends_task()
            if self._unsub_states:
                self._unsub_states()
                self._unsub_states = None
            if self._unsub_condition_states:
                self._unsub_condition_states()
                self._unsub_condition_states = None
            if self._unsub_lovelace:
                self._unsub_lovelace()
                self._unsub_lovelace = None
            if self._unsub_wake:
                self._unsub_wake()
                self._unsub_wake = None
            if self._unsub_sun:
                self._unsub_sun()
                self._unsub_sun = None
            if self._unsub_season:
                self._unsub_season()
                self._unsub_season = None
            if self._unsub_trends:
                self._unsub_trends()
                self._unsub_trends = None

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
        if entity_id not in self._tiles_by_entity:
            return
        self._broadcast(
            {
                "type": "state",
                "entity": entity_id,
                "state": describe(event.data["new_state"], self._tiles_by_entity[entity_id]),
            }
        )

    @callback
    def _async_condition_state_changed(self, _event: Event[EventStateChangedData]) -> None:
        # Visibility flips recompile in memory (reusing cached self._overlay without disk I/O)
        # and push an updated `welcome` only when tiles or views change.
        if not self.dashboard or self._raw_dashboard_config is None:
            return
        explicit_theme = explicit_entry_theme(self.entry)
        base_theme = explicit_theme or DEFAULT_THEME
        eff_overlay = effective_overlay_for_entry(self.entry, self._overlay)
        try:
            compiled = compile_lovelace_dashboard(
                self._raw_dashboard_config, state_getter=self.hass.states.get, theme=base_theme
            )
            compiled = apply_overlay(compiled, eff_overlay)
        except Exception as err:
            _LOGGER.warning(
                "Keeping existing layout for %s after visibility re-evaluation of %r failed: %s",
                self.entry.title,
                self.dashboard,
                err,
            )
            return
        resolved_theme = resolve_theme_id(self.entry, eff_overlay, compiled, fallback=base_theme)
        new_layout = compiled_layout_or_empty(compiled, resolved_theme)
        new_views = list(compiled.get("views", ()))
        new_condition_entities = list(compiled.get("condition_entities", ()))
        self._diagnostics = _merge_warnings(compiled.get("diagnostics", {}), self._overlay_warnings)
        self._matched_rules = list(compiled.get("matched_rules", ()))
        self._unmatched_rules = list(compiled.get("unmatched_rules", ()))
        condition_entities_changed = new_condition_entities != self._condition_entities
        if condition_entities_changed:
            self._condition_entities = new_condition_entities
            self._subscribe_condition_states()
        if new_layout["tiles"] == self.layout.get("tiles") and new_views == self._compiled_views:
            return
        self._compiled_views = new_views
        self._async_apply_layout(new_layout, self.theme)

    @property
    def dashboard_event_url_path(self) -> str | None:
        """Return the Lovelace url_path key that matches this panel's bound dashboard."""
        return resolve_dashboard_url_path(self.hass, dashboard_url_path(self.dashboard))

    async def _async_lovelace_updated(self, event: Event[dict[str, Any]]) -> None:
        if not self.dashboard or "url_path" not in event.data:
            return
        if event.data["url_path"] != self.dashboard_event_url_path:
            return
        await self._async_reload_bound_dashboard(self.dashboard, expected_gen=self._dashboard_generation)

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
        layout_payload = resolve_tile_names(self.hass, self.layout)
        if self._compiled_views and "views" not in layout_payload:
            layout_payload["views"] = self._compiled_views
        payload: dict[str, Any] = {
            "type": "welcome",
            "layout": layout_payload,
            "theme": theme_payload,
            "settings": effective_settings,
            "page_version": self.page_version,
            "states": self._states(),
        }
        if self._trends:
            payload["trends"] = dict(self._trends)
        if self._custom_css:
            payload["custom_css"] = self._custom_css
        return payload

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
        old_specs = self._sparkline_specs()
        self.layout = layout
        self.theme = theme
        self._tiles_by_entity = {tile["entity"]: tile for tile in self.layout["tiles"]}
        self.entities = list(self._tiles_by_entity.keys())
        new_specs = self._sparkline_specs()
        self._trends = {
            entity_id: trend
            for entity_id, trend in self._trends.items()
            if entity_id in new_specs and trend.get("kind") == new_specs[entity_id]
        }
        self._subscribe_states()
        self._broadcast(self.welcome_payload())
        if new_specs != old_specs:
            self._subscribe_trends()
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

    @callback
    def _set_overlay_state(
        self,
        overlay_result: dict[str, Any],
        *,
        matched_rules: list[str],
        unmatched_rules: list[str],
    ) -> None:
        self._overlay = overlay_result["overlay"]
        self._overlay_path = overlay_result["path"]
        self._custom_css = overlay_result["custom_css"]
        self._overlay_warnings = list(overlay_result["warnings"])
        self._matched_rules = list(matched_rules)
        self._unmatched_rules = list(unmatched_rules)

    @callback
    def _async_apply_compiled(
        self,
        raw_config: dict[str, Any],
        compiled: dict[str, Any],
        theme: dict[str, Any],
    ) -> None:
        theme_id = theme["id"]
        self._raw_dashboard_config = raw_config
        self._compiled_views = list(compiled.get("views", ()))
        self._diagnostics = _merge_warnings(compiled.get("diagnostics", {}), self._overlay_warnings)
        self._condition_entities = list(compiled.get("condition_entities", ()))
        layout = compiled_layout_or_empty(compiled, theme_id)
        self._subscribe_condition_states()
        self._async_apply_layout(layout, theme)

    async def _async_reload_bound_dashboard(self, dashboard_id: str, *, expected_gen: int) -> bool:
        url_path = dashboard_url_path(dashboard_id)
        try:
            raw_config = await async_load_lovelace_dashboard(self.hass, url_path, force=True)
        except ValueError as err:
            _LOGGER.warning(
                "Keeping existing layout for %s after dashboard %r reload failed: %s",
                self.entry.title,
                dashboard_id,
                err,
            )
            return False
        if self._dashboard_generation != expected_gen or self.dashboard != dashboard_id:
            return False
        overlay_result = await async_load_overlay(self.hass, self.entry)
        if self._dashboard_generation != expected_gen or self.dashboard != dashboard_id:
            return False
        explicit_theme = explicit_entry_theme(self.entry)
        base_theme = explicit_theme or DEFAULT_THEME
        eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"])
        try:
            compiled = compile_lovelace_dashboard(raw_config, state_getter=self.hass.states.get, theme=base_theme)
            compiled = apply_overlay(compiled, eff_overlay)
            resolved_theme = resolve_theme_id(self.entry, eff_overlay, compiled, fallback=base_theme)
            theme = await async_load_theme(self.hass, resolved_theme)
        except Exception as err:
            _LOGGER.warning(
                "Keeping existing layout for %s after dashboard %r compile failed: %s",
                self.entry.title,
                dashboard_id,
                err,
            )
            return False
        if self._dashboard_generation != expected_gen or self.dashboard != dashboard_id:
            return False
        self._set_overlay_state(
            overlay_result,
            matched_rules=list(compiled.get("matched_rules", ())),
            unmatched_rules=list(compiled.get("unmatched_rules", ())),
        )
        self._async_apply_compiled(raw_config, compiled, theme)
        return True

    async def async_bind_dashboard(self, dashboard_id: str) -> bool:
        """Bind this panel live to a Lovelace dashboard, or pass '' to unbind to disk/area fallback."""
        if not isinstance(dashboard_id, str):
            raise ValueError("invalid_dashboard")

        expected_gen = self._dashboard_generation
        explicit_theme = explicit_entry_theme(self.entry)

        if dashboard_id == "":
            layout, _theme = await async_load_layout(self.hass, self.entry)
            if self._dashboard_generation != expected_gen:
                return False
            overlay_result = await async_load_overlay(self.hass, self.entry)
            if self._dashboard_generation != expected_gen:
                return False
            eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"])
            layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
                layout, eff_overlay, explicit_theme=explicit_theme
            )
            theme = await async_load_theme(self.hass, explicit_theme or layout["theme"])
            if self._dashboard_generation != expected_gen:
                return False
            self.hass.config_entries.async_update_entry(self.entry, options={**self.entry.options, CONF_DASHBOARD: ""})
            self._dashboard_generation += 1
            self.dashboard = ""
            self._raw_dashboard_config = None
            self._compiled_views = []
            self._condition_entities = []
            self._set_overlay_state(
                overlay_result,
                matched_rules=matched_rules,
                unmatched_rules=unmatched_rules,
            )
            self._diagnostics = _merge_warnings(_empty_diagnostics(), [*self._overlay_warnings, *extra_warnings])
            self._subscribe_lovelace()
            self._subscribe_condition_states()
            self._async_apply_layout(layout, theme)
            return True

        url_path = dashboard_url_path(dashboard_id)
        raw_config = await async_load_lovelace_dashboard(self.hass, url_path, force=True)
        if self._dashboard_generation != expected_gen:
            return False
        overlay_result = await async_load_overlay(self.hass, self.entry)
        if self._dashboard_generation != expected_gen:
            return False
        base_theme = explicit_theme or DEFAULT_THEME
        eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"])
        try:
            compiled = compile_lovelace_dashboard(raw_config, state_getter=self.hass.states.get, theme=base_theme)
            compiled = apply_overlay(compiled, eff_overlay)
            resolved_theme = resolve_theme_id(self.entry, eff_overlay, compiled, fallback=base_theme)
            theme = await async_load_theme(self.hass, resolved_theme)
        except Exception as err:
            _LOGGER.warning("Could not compile dashboard %r for %s: %s", dashboard_id, self.entry.title, err)
            raise ValueError("dashboard_compile_failed") from err
        if self._dashboard_generation != expected_gen:
            return False

        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_DASHBOARD: dashboard_id}
        )
        self._dashboard_generation += 1
        self.dashboard = dashboard_id
        self._set_overlay_state(
            overlay_result,
            matched_rules=list(compiled.get("matched_rules", ())),
            unmatched_rules=list(compiled.get("unmatched_rules", ())),
        )
        self._subscribe_lovelace()
        self._async_apply_compiled(raw_config, compiled, theme)
        return True

    def _dashboard_label(self) -> str:
        if not self.dashboard:
            return "unbound (disk/area layout)"
        if self.dashboard == DASHBOARD_DEFAULT:
            return "Overview (__default__)"
        return self.dashboard

    def _current_compiled_snapshot(self) -> dict[str, Any]:
        views = self._compiled_views or (
            list(self.layout["views"]) if isinstance(self.layout.get("views"), list) else []
        )
        return {
            "layout": {
                "version": self.layout.get("version", 1),
                "theme": self.settings[CONF_THEME],
                "tiles": self.layout.get("tiles", []),
                "views": views,
            },
            "views": views,
            "tiles": self.layout.get("tiles", []),
            "allowed_entities": list(self.entities),
            "condition_entities": list(self._condition_entities),
            "diagnostics": _copy_diagnostics(self._diagnostics),
        }

    def inspect_data(self) -> dict[str, Any]:
        """Return compiled layout YAML, allowlist, condition entities, overlay rules and diagnostics."""
        compiled = self._current_compiled_snapshot()
        return {
            "dashboard": self.dashboard,
            "yaml": format_compiled_yaml(compiled, dashboard_label=self._dashboard_label()),
            "allowed_entities": list(self.entities),
            "condition_entities": list(self._condition_entities),
            "diagnostics": _copy_diagnostics(self._diagnostics),
            "overlay_path": self._overlay_path,
            "matched_rules": list(self._matched_rules),
            "unmatched_rules": list(self._unmatched_rules),
            "has_custom_css": bool(self._custom_css),
        }

    def export_recipe_data(self) -> dict[str, Any]:
        """Return a privacy-scrubbed shareable recipe YAML and optional sanitized custom CSS."""
        return export_recipe(
            self._current_compiled_snapshot(),
            self._overlay,
            custom_css=self._custom_css,
        )

    async def async_reload_layout(self) -> bool:
        """Reload the bound Lovelace dashboard (force=True) or disk layout and push live.

        Keeps the current layout and returns False if the source is missing or invalid.
        """
        if self.dashboard:
            return await self._async_reload_bound_dashboard(self.dashboard, expected_gen=self._dashboard_generation)
        expected_gen = self._dashboard_generation
        loaded = await async_load_layout(self.hass, self.entry, fallback=False)
        if loaded is None:
            _LOGGER.warning("Keeping existing layout for %s after reload failed", self.entry.title)
            return False
        if self._dashboard_generation != expected_gen or self.dashboard:
            return False
        layout, _theme = loaded
        try:
            overlay_result = await async_load_overlay(self.hass, self.entry)
            if self._dashboard_generation != expected_gen or self.dashboard:
                return False
            explicit_theme = explicit_entry_theme(self.entry)
            eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"])
            layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
                layout, eff_overlay, explicit_theme=explicit_theme
            )
            theme = await async_load_theme(self.hass, explicit_theme or layout["theme"])
        except Exception as err:
            _LOGGER.warning("Keeping existing layout for %s after overlay reload failed: %s", self.entry.title, err)
            return False
        if self._dashboard_generation != expected_gen or self.dashboard:
            return False
        self._set_overlay_state(
            overlay_result,
            matched_rules=matched_rules,
            unmatched_rules=unmatched_rules,
        )
        self._diagnostics = _merge_warnings(_empty_diagnostics(), [*self._overlay_warnings, *extra_warnings])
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
        value: float | None = None,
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

        if domain in ("switch", "input_boolean"):
            if resolved_action in ("turn_on", "turn_off"):
                return (resolved_action, data)
            return None

        if domain in ("scene", "script"):
            return ("turn_on", data) if resolved_action == "turn_on" else None

        if domain == "cover":
            return (resolved_action, data) if resolved_action in COVER_ACTIONS else None

        if domain == "timer":
            return (resolved_action, data) if resolved_action in TIMER_ACTIONS else None

        if domain == "input_number":
            if resolved_action != "set_value" or value is None:
                return None
            if type(value) not in (int, float) or not math.isfinite(value):
                return None
            current = self.hass.states.get(entity)
            if current is None or current.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                return None
            attrs = current.attributes
            min_val = _finite_number(attrs.get("min"))
            max_val = _finite_number(attrs.get("max"))
            if min_val is None or max_val is None:
                return None
            numeric_value = float(value)
            if not (min_val <= numeric_value <= max_val):
                return None
            data["value"] = numeric_value
            return ("set_value", data)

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
        value: float | None = None,
        context: Context | None = None,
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
            value=value,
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
                context=context or Context(),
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
