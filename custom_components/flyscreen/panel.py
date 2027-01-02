"""One paired panel: its layout, settings, live connections and what it reports."""

import asyncio
import copy
import itertools
import json
import logging
import math
import re
from collections import deque
from collections.abc import Callable, Collection, Mapping
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import voluptuous as vol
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
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .art import apply_art, scan_art
from .compiler import (
    async_load_lovelace_dashboard,
    compile_lovelace_dashboard,
    format_compiled_yaml,
    resolve_compiled_tap_action,
    resolve_dashboard_url_path,
)
from .const import (
    BUILTIN_THEMES,
    COLOR_MODES,
    CONF_BRIGHTNESS,
    CONF_CHARACTER,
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
    DOMAIN,
    EFFECT_MODES,
    MAX_PAGE_TYPE_CALL_DATA_BYTES,
    MAX_PAGE_TYPE_ENTITIES,
    MAX_PAGE_TYPE_STATE_BYTES,
    MAX_PAGE_TYPE_STATES_TOTAL_BYTES,
    NO_CHARACTER,
    SEASON_MODES,
    SPARKLINE_TYPES,
    TIMING_KINDS,
)
from .layout import async_load_layout, async_save_layout, default_layout, resolve_tile_names
from .overlay import PAGE_TYPE_NAME_RE, apply_overlay, async_load_overlay, export_recipe
from .packs import CHARACTER, OCCASION, active_occasion, apply_characters, async_load_catalog, occasion_entities
from .signing import async_signed
from .themes import async_load_theme_catalog, builtin_themes_catalog, is_valid_theme_id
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
_PAGE_TYPE_DOMAIN_SERVICE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_FORBIDDEN_PAGE_TYPE_TARGET_KEYS = frozenset({"area_id", "device_id", "floor_id", "label_id", "target"})
# A chore board nests records 7 deep; also bounds page type service-call data.
_MAX_PAGE_TYPE_ATTR_DEPTH = 8
_MAX_PAGE_TYPE_ATTR_KEYS = 100
_MAX_PAGE_TYPE_ATTR_ITEMS = 200
_PAGE_TYPE_LOAD_SEQ = itertools.count(1)
_THEME_LOAD_SEQ = itertools.count(1)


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


def _theme_allowed(theme_id: Any, valid_themes: Collection[str] | None = None) -> bool:
    """Return True if theme_id is a valid slug and present in valid_themes when provided."""
    if not is_valid_theme_id(theme_id):
        return False
    return valid_themes is None or theme_id in valid_themes


def explicit_entry_theme(entry: ConfigEntry, valid_themes: Collection[str] | None = None) -> str | None:
    """Return CONF_THEME from entry.options only when explicitly set to a valid theme."""
    raw = entry.options.get(CONF_THEME)
    return raw if isinstance(raw, str) and _theme_allowed(raw, valid_themes) else None


def effective_overlay_for_entry(
    entry: ConfigEntry,
    overlay: dict[str, Any] | None,
    valid_themes: Collection[str] | None = None,
) -> dict[str, Any] | None:
    """Return overlay with theme omitted when CONF_THEME is explicitly set in entry.options."""
    if not overlay or explicit_entry_theme(entry, valid_themes) is None or "theme" not in overlay:
        return overlay
    return {k: v for k, v in overlay.items() if k != "theme"}


def resolve_theme_id(
    entry: ConfigEntry,
    eff_overlay: dict[str, Any] | None,
    compiled: dict[str, Any] | None,
    *,
    fallback: str = DEFAULT_THEME,
    valid_themes: Collection[str] | None = None,
) -> str:
    """Resolve active theme: explicit CONF_THEME -> compiled layout -> overlay -> fallback."""
    explicit = explicit_entry_theme(entry, valid_themes)
    if explicit is not None:
        return explicit
    if isinstance(compiled, dict):
        compiled_layout = compiled.get("layout")
        if isinstance(compiled_layout, dict):
            layout_theme = compiled_layout.get("theme")
            if isinstance(layout_theme, str) and _theme_allowed(layout_theme, valid_themes):
                return layout_theme
    if isinstance(eff_overlay, dict):
        overlay_theme = eff_overlay.get("theme")
        if isinstance(overlay_theme, str) and _theme_allowed(overlay_theme, valid_themes):
            return overlay_theme
    return fallback if _theme_allowed(fallback, valid_themes) else DEFAULT_THEME


def apply_overlay_to_standalone_layout(
    layout: dict[str, Any],
    overlay: dict[str, Any] | None,
    *,
    explicit_theme: str | None = None,
    valid_themes: Collection[str] | None = None,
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
        if explicit_theme is None and isinstance(overlay_theme, str) and _theme_allowed(overlay_theme, valid_themes):
            next_layout["theme"] = overlay_theme
    if explicit_theme is not None:
        next_layout["theme"] = explicit_theme
    elif not _theme_allowed(next_layout.get("theme"), valid_themes):
        next_layout["theme"] = DEFAULT_THEME
    return (
        next_layout,
        list(applied.get("matched_rules", ())),
        list(applied.get("unmatched_rules", ())),
        list(applied.get("diagnostics", {}).get("warnings", ())),
    )


def compiled_layout_or_empty(
    compiled: dict[str, Any],
    theme_id: str,
    *,
    valid_themes: Collection[str] | None = None,
) -> dict[str, Any]:
    """Return the validated compiled layout or an empty bound layout when all cards are hidden."""
    raw_layout = compiled.get("layout")
    if isinstance(raw_layout, dict):
        if _theme_allowed(raw_layout.get("theme"), valid_themes):
            return raw_layout
        return {**raw_layout, "theme": theme_id if _theme_allowed(theme_id, valid_themes) else DEFAULT_THEME}
    return {
        "version": 1,
        "theme": theme_id if _theme_allowed(theme_id, valid_themes) else DEFAULT_THEME,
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
        drawn_btn: dict[str, Any] = {"state": STATE_UNAVAILABLE if state.state == STATE_UNAVAILABLE else "ready"}
        if isinstance(raw_icon := attrs.get("icon"), str) and raw_icon.strip():
            drawn_btn["icon"] = raw_icon.strip()
        return drawn_btn
    drawn: dict[str, Any] = {"state": state.state}
    if isinstance(raw_icon := attrs.get("icon"), str) and raw_icon.strip():
        drawn["icon"] = raw_icon.strip()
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
        dc = attrs.get(ATTR_DEVICE_CLASS)
        if isinstance(dc, str) and dc.strip():
            drawn["device_class"] = str(dc)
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
        dc = attrs.get(ATTR_DEVICE_CLASS)
        if isinstance(dc, str) and dc.strip():
            drawn["device_class"] = str(dc)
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


def _sanitize_page_type_value(value: Any, *, depth: int = 0) -> Any:
    """Convert an arbitrary Home Assistant attribute value into a bounded JSON-safe value."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if depth >= _MAX_PAGE_TYPE_ATTR_DEPTH:
        return str(value)[:200]
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= _MAX_PAGE_TYPE_ATTR_KEYS:
                break
            out[str(k)] = _sanitize_page_type_value(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        items: list[Any] = []
        for idx, item in enumerate(value):
            if idx >= _MAX_PAGE_TYPE_ATTR_ITEMS:
                break
            items.append(_sanitize_page_type_value(item, depth=depth + 1))
        return items
    return str(value)[:200]


def describe_page_type_state(state: State | None) -> dict[str, Any]:
    """Return a JSON-safe, size-capped {state, attributes} dict for page type entities."""
    if state is None:
        return {"state": STATE_UNAVAILABLE, "attributes": {}}
    raw_state = str(state.state)[:256]
    sanitized_attrs = _sanitize_page_type_value(state.attributes, depth=0)
    if not isinstance(sanitized_attrs, dict):
        sanitized_attrs = {}
    candidate = {"state": raw_state, "attributes": sanitized_attrs}
    try:
        encoded = json.dumps(candidate, allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except TypeError, ValueError:
        return {"state": raw_state, "attributes": {}}
    if len(encoded) <= MAX_PAGE_TYPE_STATE_BYTES:
        return candidate

    kept: dict[str, Any] = {}
    for key, val in sanitized_attrs.items():
        trial = {"state": raw_state, "attributes": {**kept, key: val}}
        try:
            trial_bytes = json.dumps(trial, allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        except TypeError, ValueError:
            continue
        if len(trial_bytes) <= MAX_PAGE_TYPE_STATE_BYTES:
            kept[key] = val
    return {"state": raw_state, "attributes": kept}


def _is_valid_call_json(value: Any, *, depth: int = 0) -> bool:
    """Validate that a page type service call payload is strictly JSON-safe with bounded depth."""
    if depth > _MAX_PAGE_TYPE_ATTR_DEPTH:
        return False
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_valid_call_json(item, depth=depth + 1) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_valid_call_json(v, depth=depth + 1) for k, v in value.items())
    return False


def _validate_single_target_entity(raw: Any) -> str | None:
    """Validate one explicit entity_id string (rejecting 'all', commas, and whitespace tricks)."""
    if not isinstance(raw, str):
        return None
    if not raw or raw != raw.strip() or "," in raw:
        return None
    lowered = raw.lower()
    if lowered in ("all", "none"):
        return None
    try:
        return cv.entity_id(raw)
    except vol.Invalid:
        return None


def extract_page_type_call_entities(data: Any) -> tuple[list[str] | None, dict[str, Any] | None]:
    """Validate page_type_call data and return (target_entities, sanitized_data), or (None, None) if invalid."""
    if data is None:
        return [], {}
    if not isinstance(data, dict):
        return None, None
    if any(key in _FORBIDDEN_PAGE_TYPE_TARGET_KEYS for key in data):
        return None, None
    if not _is_valid_call_json(data, depth=0):
        return None, None
    try:
        encoded = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except TypeError, ValueError:
        return None, None
    if len(encoded) > MAX_PAGE_TYPE_CALL_DATA_BYTES:
        return None, None

    clean_data = copy.deepcopy(data)
    if ATTR_ENTITY_ID not in clean_data:
        return [], clean_data

    raw_target = clean_data[ATTR_ENTITY_ID]
    if isinstance(raw_target, str):
        validated = _validate_single_target_entity(raw_target)
        if validated is None:
            return None, None
        clean_data[ATTR_ENTITY_ID] = validated
        return [validated], clean_data

    if isinstance(raw_target, list):
        if not raw_target or len(raw_target) > MAX_PAGE_TYPE_ENTITIES:
            return None, None
        validated_list: list[str] = []
        for item in raw_target:
            validated = _validate_single_target_entity(item)
            if validated is None:
                return None, None
            validated_list.append(validated)
        clean_data[ATTR_ENTITY_ID] = validated_list
        return validated_list, clean_data

    return None, None


class Connection:
    """One open page. Messages are queued so a slow panel cannot hold up Home Assistant."""

    def __init__(self, socket: web.WebSocketResponse) -> None:
        """Wrap a socket that has already said hello."""
        self.socket = socket
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(MAX_QUEUED)
        self._inflight_page_type_calls: int = 0

    def acquire_page_type_call_slot(self, limit: int) -> bool:
        """Reserve an in-flight page_type_call slot if below limit."""
        if self._inflight_page_type_calls >= limit:
            return False
        self._inflight_page_type_calls += 1
        return True

    def release_page_type_call_slot(self) -> None:
        """Release a previously reserved in-flight page_type_call slot."""
        if self._inflight_page_type_calls > 0:
            self._inflight_page_type_calls -= 1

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
        page_types: list[dict[str, Any]] | None = None,
        custom_pages: list[dict[str, Any]] | None = None,
        page_type_css: str = "",
        theme_catalog: dict[str, dict[str, Any]] | None = None,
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
        self._theme_catalog: dict[str, dict[str, Any]] = (
            copy.deepcopy(theme_catalog) if theme_catalog is not None else builtin_themes_catalog()
        )
        self._theme_catalog_rev: int = next(_THEME_LOAD_SEQ)
        if theme is not None:
            self.theme = dict(theme)
            tid = self.theme.get("id")
            if isinstance(tid, str) and tid and tid not in self._theme_catalog:
                self._theme_catalog[tid] = {
                    "id": tid,
                    "name": str(self.theme.get("name", tid)),
                    "version": int(self.theme.get("version", 1)),
                    "base": str(self.theme.get("base", "none")),
                    "builtin": bool(self.theme.get("builtin", tid in BUILTIN_THEMES)),
                    "css": str(self.theme.get("css", "")),
                    "art_slots": copy.deepcopy(self.theme.get("art_slots", [])),
                }
        else:
            default_id = self.layout.get("theme", DEFAULT_THEME)
            fallback_entry = self._theme_catalog.get(default_id) or self._theme_catalog[DEFAULT_THEME]
            self.theme = dict(fallback_entry)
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
        self._unsub_page_type_states: CALLBACK_TYPE | None = None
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
        self._page_type_specs: list[dict[str, Any]] = []
        self._custom_pages: list[dict[str, Any]] = []
        self._page_type_scripts: dict[str, str] = {}
        self._page_type_scripts_rev: int = 0
        self._page_type_css: str = ""
        self._characters: dict[str, dict[str, Any]] = {}
        self._occasions: dict[str, dict[str, Any]] = {}
        self._art: dict[str, dict[str, str]] = {}
        self._last_addresses: list[str] = []
        self._page_type_entities: list[str] = []
        self._page_type_entities_set: frozenset[str] = frozenset()
        self._apply_page_types_state(page_types, custom_pages, page_type_css)

    @property
    def connected(self) -> bool:
        """Whether a page is open."""
        return bool(self._connections)

    @property
    def condition_entities(self) -> list[str]:
        """Return entities referenced by visibility conditions on the bound dashboard."""
        return list(self._condition_entities)

    @property
    def page_type_entities(self) -> list[str]:
        """Return allowlisted entities subscribed for drop-in page types on this panel."""
        return list(self._page_type_entities)

    @property
    def available_theme_ids(self) -> list[str]:
        """Return all built-in and installed custom theme IDs."""
        return list(self._theme_catalog.keys())

    def has_theme(self, theme_id: str) -> bool:
        """Return True if theme_id exists in the loaded theme catalog."""
        return isinstance(theme_id, str) and theme_id in self._theme_catalog

    def available_themes_summary(self) -> list[dict[str, Any]]:
        """Return compact metadata for every built-in and custom theme."""
        summary = []
        for item in self._theme_catalog.values():
            builtin = bool(item.get("builtin", item["id"] in BUILTIN_THEMES))
            entry = {
                "id": item["id"],
                "name": item["name"],
                "version": int(item.get("version", 1)),
                "base": str(item.get("base", "none")),
                "builtin": builtin,
            }
            if not builtin:
                entry["url"] = async_signed(self.hass, f"/flyscreen/themes/{item['id']}.css")
            summary.append(entry)
        return summary

    def _signed_addresses(self) -> list[str]:
        """Return every signed address a page could be holding."""
        return [
            *(async_signed(self.hass, f"/flyscreen/page_types/{name}.js") for name in self._page_type_scripts),
            *(url for pack in self._art for url in self._art_urls(pack).values()),
            *(item["url"] for item in self.available_themes_summary() if "url" in item),
        ]

    def _art_urls(self, pack: str) -> dict[str, str]:
        return {slot: async_signed(self.hass, url) for slot, url in self._art.get(pack, {}).items()}

    def custom_theme_css_info(self, theme_id: str) -> tuple[int, str] | None:
        """Return (catalog_revision, css) for an installed custom theme, or None."""
        item = self._theme_catalog.get(theme_id)
        if item is None or item.get("builtin"):
            return None
        return (self._theme_catalog_rev, self._with_art(str(item.get("css", "")), f"theme-{theme_id}"))

    def _with_art(self, css: str, pack: str) -> str:
        return apply_art(css, self._art_urls(pack))

    def _active_theme_entry(self) -> dict[str, Any]:
        theme_id = self.settings[CONF_THEME]
        entry = self._theme_catalog.get(theme_id)
        if entry is not None:
            return entry
        return self._theme_catalog[DEFAULT_THEME]

    def _theme_payload(self) -> dict[str, Any]:
        entry = self._active_theme_entry()
        return {
            "id": entry["id"],
            "name": entry["name"],
            "version": int(entry.get("version", 1)),
            "base": str(entry.get("base", "none")),
            "builtin": bool(entry.get("builtin", entry["id"] in BUILTIN_THEMES)),
        }

    def _active_theme_css(self) -> str:
        entry = self._active_theme_entry()
        if entry.get("builtin"):
            return ""
        return self._with_art(str(entry.get("css", "")), f"theme-{entry['id']}")

    def _settings_message(self) -> dict[str, Any]:
        return {
            "type": "settings",
            "settings": self.settings,
            "theme": self._theme_payload(),
            "theme_css": self._active_theme_css(),
            "season_css": self._season_css(),
            "available_themes": self.available_themes_summary(),
        }

    def page_type_script(self, name: str) -> str | None:
        """Return validated JS source for an actively enabled page type on this panel, or None."""
        return self._page_type_scripts.get(name)

    def page_type_script_info(self, name: str) -> tuple[int, str] | None:
        """Return (load_revision, js_source) for an actively enabled page type, or None."""
        script = self._page_type_scripts.get(name)
        if script is None:
            return None
        return (self._page_type_scripts_rev, script)

    def custom_page_entities(self, path: str, page_type: str | None = None) -> list[str]:
        """Return effective allowed entities for one page type view (matching path and optional page type name)."""
        for spec in self._page_type_specs:
            if spec["path"] == path and (page_type is None or spec["page_type"] == page_type):
                return list(spec["entities"])
        if page_type is not None:
            for spec in self._page_type_specs:
                if spec["page_type"] == page_type and f"{spec['path']}-page_type" == path:
                    return list(spec["entities"])
        return []

    def _apply_page_types_state(
        self,
        page_types: list[dict[str, Any]] | None,
        custom_pages: list[dict[str, Any]] | None,
        page_type_css: str = "",
    ) -> None:
        specs: list[dict[str, Any]] = []
        scripts: dict[str, str] = {}
        entities: list[str] = []
        seen_entities: set[str] = set()
        for raw in page_types or ():
            if not isinstance(raw, dict):
                continue
            w_entities = list(raw.get("entities", ()))
            w_services = list(raw.get("services", ()))
            spec = {
                "path": str(raw.get("path", "")),
                "title": str(raw.get("title", "")),
                "page_type": str(raw.get("page_type", "")),
                "config": copy.deepcopy(raw.get("config", {})),
                "entities": w_entities,
                "entities_set": frozenset(w_entities),
                "services": w_services,
                "services_set": frozenset(w_services),
                "js": str(raw.get("js", "")),
                "css": str(raw.get("css", "")),
                "has_manifest": bool(raw.get("has_manifest", False)),
            }
            specs.append(spec)
            if spec["page_type"] and spec["js"]:
                scripts[spec["page_type"]] = spec["js"]
            for eid in w_entities:
                if eid not in seen_entities:
                    seen_entities.add(eid)
                    entities.append(eid)
        self._page_type_specs = specs
        self._custom_pages = copy.deepcopy(list(custom_pages)) if custom_pages else []
        self._page_type_scripts = scripts
        self._page_type_scripts_rev = next(_PAGE_TYPE_LOAD_SEQ)
        self._page_type_css = page_type_css if isinstance(page_type_css, str) else ""
        self._page_type_entities = entities
        self._page_type_entities_set = frozenset(entities)

    @property
    def settings(self) -> dict[str, Any]:
        """Return effective per-panel settings merged from entry options and defaults."""
        opts = self.entry.options
        theme_id = opts.get(CONF_THEME, self.theme["id"])
        if not isinstance(theme_id, str) or theme_id not in self._theme_catalog:
            theme_id = self.theme["id"] if self.theme["id"] in self._theme_catalog else DEFAULT_THEME
        color_mode = opts.get(CONF_COLOR_MODE, DEFAULT_COLOR_MODE)
        if color_mode not in COLOR_MODES:
            color_mode = DEFAULT_COLOR_MODE
        season = opts.get(CONF_SEASON, DEFAULT_SEASON)
        if not self.has_season(season):
            season = DEFAULT_SEASON
        character = opts.get(CONF_CHARACTER, NO_CHARACTER)
        if character not in self._characters:
            character = NO_CHARACTER
        effects = opts.get(CONF_EFFECTS, DEFAULT_EFFECTS)
        if effects not in EFFECT_MODES:
            effects = DEFAULT_EFFECTS
        return {
            CONF_THEME: theme_id,
            CONF_COLOR_MODE: color_mode,
            "effective_color_mode": resolve_color_mode(self.hass, color_mode),
            CONF_SEASON: season,
            "effective_season": self._effective_season(season),
            CONF_EFFECTS: effects,
            CONF_CHARACTER: character,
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

    def _subscribe_page_type_states(self) -> None:
        if self._unsub_page_type_states:
            self._unsub_page_type_states()
            self._unsub_page_type_states = None
        if self._page_type_entities and self._started:
            self._unsub_page_type_states = async_track_state_change_event(
                self.hass, self._page_type_entities, self._async_page_type_state_changed
            )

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
        if self.settings[CONF_SEASON] != "auto":
            return
        unsubs = [async_track_time_change(self.hass, self._async_season_tick, hour=0, minute=0, second=5)]
        entities = occasion_entities(self._occasions)
        if entities:
            unsubs.append(async_track_state_change_event(self.hass, entities, self._async_season_tick))

        @callback
        def _unsubscribe() -> None:
            for unsub in unsubs:
                unsub()

        self._unsub_season = _unsubscribe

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
            self._broadcast(self._settings_message())
            self._async_notify()

    @callback
    def _async_sun_changed(self, event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        old_state = event.data["old_state"]
        if old_state is None or new_state is None or old_state.state != new_state.state:
            self._broadcast(self._settings_message())
            self._async_notify()

    @callback
    def _async_resign_tick(self, _now: Any) -> None:
        """Push new file addresses only when they changed, as a welcome redraws the page."""
        addresses = self._signed_addresses()
        if addresses != self._last_addresses:
            self._last_addresses = addresses
            self._broadcast(self.welcome_payload())

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Follow panel entities, page type entities, dashboard updates, wake sensor, sun, date and trends."""
        self._started = True
        self._subscribe_states()
        self._subscribe_page_type_states()
        self._subscribe_condition_states()
        self._subscribe_lovelace()
        self._subscribe_wake()
        self._subscribe_sun()
        self._subscribe_season()
        self._subscribe_trends()
        # Pages stay open for weeks, so hand them new signatures before the old ones expire.
        self._last_addresses = self._signed_addresses()
        unsub_resign = async_track_time_change(self.hass, self._async_resign_tick, hour=3, minute=0, second=0)

        def stop() -> None:
            unsub_resign()
            self._started = False
            self._dashboard_generation += 1
            self._trends_generation += 1
            self._cancel_trends_task()
            if self._unsub_states:
                self._unsub_states()
                self._unsub_states = None
            if self._unsub_page_type_states:
                self._unsub_page_type_states()
                self._unsub_page_type_states = None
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
    def _async_page_type_state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        if entity_id not in self._page_type_entities_set:
            return
        self._broadcast(
            {
                "type": "page_type_state",
                "entity": entity_id,
                "state": describe_page_type_state(event.data["new_state"]),
            }
        )

    @callback
    def _async_condition_state_changed(self, _event: Event[EventStateChangedData]) -> None:
        # Visibility flips recompile in memory (reusing cached self._overlay without disk I/O)
        # and push an updated `welcome` only when tiles or views change.
        if not self.dashboard or self._raw_dashboard_config is None:
            return
        explicit_theme = explicit_entry_theme(self.entry, self._theme_catalog)
        base_theme = explicit_theme or DEFAULT_THEME
        eff_overlay = effective_overlay_for_entry(self.entry, self._overlay, self._theme_catalog)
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
        resolved_theme = resolve_theme_id(
            self.entry, eff_overlay, compiled, fallback=base_theme, valid_themes=self._theme_catalog
        )
        new_layout = compiled_layout_or_empty(compiled, resolved_theme, valid_themes=self._theme_catalog)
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

    def _merged_views(self, base_views: list[dict[str, Any]], tiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Combine compiled/layout views with enabled overlay page type views."""
        views = copy.deepcopy(base_views) if base_views else []
        if not self._custom_pages:
            return views
        if not views and tiles:
            page_type_paths = {str(wv.get("path", "")).strip().lower() for wv in self._custom_pages}
            default_path = "panel" if "home" in page_type_paths else "home"
            views.append(
                {
                    "path": default_path,
                    "title": "Home",
                    "sections": [
                        {
                            "title": "",
                            "groups": [{"heading": "", "items": copy.deepcopy(tiles)}],
                        }
                    ],
                }
            )
        seen_paths = {str(v.get("path", "")).strip().lower() for v in views if isinstance(v, dict)}
        for wv in self._custom_pages:
            entry = copy.deepcopy(wv)
            path_key = str(entry.get("path", "")).strip().lower()
            if path_key in seen_paths:
                entry["path"] = f"{entry['path']}-page_type"
                path_key = entry["path"].lower()
            seen_paths.add(path_key)
            views.append(entry)
        return views

    def welcome_payload(self) -> dict[str, Any]:
        """Build the full state/layout/settings payload sent on connect or reload."""
        effective_settings = self.settings
        theme_payload = self._theme_payload()
        theme_css = self._active_theme_css()
        layout_payload = resolve_tile_names(self.hass, self.layout)
        base_views = (
            layout_payload["views"]
            if isinstance(layout_payload.get("views"), list) and layout_payload["views"]
            else self._compiled_views
        )
        merged_views = self._merged_views(base_views, layout_payload.get("tiles", []))
        characters = {
            key: {**pack, "css": self._with_art(pack["css"], f"character-{key}")}
            for key, pack in self._characters.items()
        }
        merged_views, character_css = apply_characters(merged_views, characters, effective_settings[CONF_CHARACTER])
        if effective_settings[CONF_CHARACTER] != NO_CHARACTER:
            # In the layout, not only the settings, so that previews redraw when it changes.
            layout_payload["character"] = effective_settings[CONF_CHARACTER]
        if merged_views:
            layout_payload["views"] = merged_views
        payload: dict[str, Any] = {
            "type": "welcome",
            "layout": layout_payload,
            "theme": theme_payload,
            "available_themes": self.available_themes_summary(),
            "settings": effective_settings,
            "page_version": self.page_version,
            "states": self._states(),
            "season_css": self._season_css(),
        }
        if theme_css:
            payload["theme_css"] = theme_css
        if self._art:
            payload["art"] = {pack: self._art_urls(pack) for pack in self._art}
        if self._trends:
            payload["trends"] = dict(self._trends)
        if self._custom_css:
            payload["custom_css"] = self._custom_css
        if self._page_type_scripts:
            payload["page_type_urls"] = {
                name: async_signed(self.hass, f"/flyscreen/page_types/{name}.js") for name in self._page_type_scripts
            }
        if self._page_type_entities:
            payload["page_type_states"] = self._page_type_states()
        page_type_css = "\n".join(css for css in (self._page_type_css, character_css) if css)
        if page_type_css:
            payload["page_type_css"] = page_type_css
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

    def _page_type_states(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        total_bytes = 2
        for entity in self._page_type_entities:
            described = describe_page_type_state(self.hass.states.get(entity))
            encoded = json.dumps({entity: described}, separators=(",", ":")).encode("utf-8")
            if total_bytes + len(encoded) <= MAX_PAGE_TYPE_STATES_TOTAL_BYTES:
                out[entity] = described
                total_bytes += len(encoded)
            else:
                minimal = {"state": described["state"], "attributes": {}, "truncated": True}
                out[entity] = minimal
                total_bytes += len(json.dumps({entity: minimal}, separators=(",", ":")).encode("utf-8"))
        return out

    @callback
    def async_update_settings(self, **changes: Any) -> None:
        """Persist setting changes into entry options and push live to connected panels."""
        if CONF_THEME in changes and not self.has_theme(changes[CONF_THEME]):
            changes = {k: v for k, v in changes.items() if k != CONF_THEME}
        effective_changes = {k: v for k, v in changes.items() if self.entry.options.get(k) != v}
        if not effective_changes:
            return
        merged = {**self.entry.options, **effective_changes}
        self.hass.config_entries.async_update_entry(self.entry, options=merged)
        if CONF_THEME in effective_changes:
            self.theme = dict(self._theme_catalog[effective_changes[CONF_THEME]])
        if CONF_WAKE_SENSOR in effective_changes:
            self._subscribe_wake()
        if CONF_COLOR_MODE in effective_changes:
            self._subscribe_sun()
        if CONF_SEASON in effective_changes:
            self._subscribe_season()
        # A settings message cannot redraw screens or carry character CSS.
        redraw = CONF_CHARACTER in effective_changes
        self._broadcast(self.welcome_payload() if redraw else self._settings_message())
        self._async_notify()

    @property
    def character_options(self) -> list[str]:
        """Return "none" and the ID of every installed character."""
        return [NO_CHARACTER, *sorted(self._characters)]

    def default_character_css(self) -> str:
        """Return the CSS of the panel's own character, or "" when it has none."""
        character = self.settings[CONF_CHARACTER]
        pack = self._characters.get(character)
        return self._with_art(pack["css"], f"character-{character}") if pack else ""

    def has_season(self, season: Any) -> bool:
        """Return True for "auto", "off" or the ID of an installed occasion."""
        return isinstance(season, str) and (season in SEASON_MODES or season in self._occasions)

    @property
    def season_options(self) -> list[str]:
        """Return every value the season setting accepts."""
        return [*SEASON_MODES, *sorted(self._occasions)]

    def available_occasions(self) -> list[dict[str, str]]:
        """Return the ID and name of every installed occasion."""
        return [{"id": key, "name": pack["name"]} for key, pack in sorted(self._occasions.items())]

    def available_characters(self) -> list[dict[str, str]]:
        """Return the ID and name of every installed character."""
        return [{"id": key, "name": pack["name"]} for key, pack in sorted(self._characters.items())]

    def _effective_season(self, setting: str) -> str:
        """Return the occasion to show: the setting itself, or for "auto" the one scheduled now."""
        if setting != "auto":
            return setting

        def state_of(entity_id: str) -> str | None:
            state = self.hass.states.get(entity_id)
            return state.state if state is not None else None

        return active_occasion(self._occasions, dt_util.now().date(), state_of)

    def _season_css(self) -> str:
        pack = self._occasions.get(self.settings["effective_season"])
        return self._with_art(pack["css"], f"occasion-{pack['id']}") if pack else ""

    async def async_load_packs(self) -> bool:
        """Read characters, occasions and uploaded art from disk. Returns False, keeping the old ones, if that fails."""
        try:
            characters = await async_load_catalog(self.hass, CHARACTER)
            occasions = await async_load_catalog(self.hass, OCCASION)
            art = await self.hass.async_add_executor_job(scan_art, Path(self.hass.config.path(DOMAIN)))
        except Exception as err:
            _LOGGER.warning("Could not load Flyscreen characters and occasions for %s: %s", self.entry.title, err)
            return False
        self._characters = characters
        self._occasions, self._art = occasions, art
        if self._started:
            self._subscribe_season()
        return True

    async def async_reload_packs(self) -> bool:
        """Reload installed characters, occasions and art and push the result to connected pages."""
        if not await self.async_load_packs():
            return False
        self._broadcast(self.welcome_payload())
        self._async_notify()
        return True

    async def async_reload_themes(self) -> bool:
        """Reload installed custom themes from disk, handle deleted active themes, and push live."""
        try:
            catalog = await async_load_theme_catalog(self.hass)
        except Exception as err:
            _LOGGER.warning("Could not reload Flyscreen themes for %s: %s", self.entry.title, err)
            return False
        self._theme_catalog = catalog
        self._theme_catalog_rev = next(_THEME_LOAD_SEQ)

        opts = dict(self.entry.options)
        raw_opt_theme = opts.get(CONF_THEME)
        if isinstance(raw_opt_theme, str) and raw_opt_theme not in catalog:
            opts.pop(CONF_THEME, None)
            self.hass.config_entries.async_update_entry(self.entry, options=opts)

        eff_overlay = effective_overlay_for_entry(self.entry, self._overlay, catalog)
        resolved = resolve_theme_id(
            self.entry,
            eff_overlay,
            {"layout": self.layout},
            fallback=DEFAULT_THEME,
            valid_themes=catalog,
        )
        self.theme = dict(catalog[resolved])
        if self.layout.get("theme") not in catalog:
            self.layout = {**self.layout, "theme": resolved}
        self._broadcast(self._settings_message())
        self._async_notify()
        return True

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
        self._theme_catalog = await async_load_theme_catalog(self.hass)
        self._theme_catalog_rev = next(_THEME_LOAD_SEQ)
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
        self._apply_page_types_state(
            overlay_result.get("page_types"),
            overlay_result.get("custom_pages"),
            overlay_result.get("page_type_css", ""),
        )
        self._subscribe_page_type_states()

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
        layout = compiled_layout_or_empty(compiled, theme_id, valid_themes=self._theme_catalog)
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
        catalog = await async_load_theme_catalog(self.hass)
        if self._dashboard_generation != expected_gen or self.dashboard != dashboard_id:
            return False
        self._theme_catalog = catalog
        self._theme_catalog_rev = next(_THEME_LOAD_SEQ)
        explicit_theme = explicit_entry_theme(self.entry, catalog)
        base_theme = explicit_theme or DEFAULT_THEME
        eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"], catalog)
        try:
            compiled = compile_lovelace_dashboard(raw_config, state_getter=self.hass.states.get, theme=base_theme)
            compiled = apply_overlay(compiled, eff_overlay)
            resolved_theme = resolve_theme_id(
                self.entry, eff_overlay, compiled, fallback=base_theme, valid_themes=catalog
            )
            theme = dict(catalog[resolved_theme])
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
        catalog = await async_load_theme_catalog(self.hass)
        if self._dashboard_generation != expected_gen:
            return False
        self._theme_catalog = catalog
        self._theme_catalog_rev = next(_THEME_LOAD_SEQ)
        explicit_theme = explicit_entry_theme(self.entry, catalog)

        if dashboard_id == "":
            layout, _theme = await async_load_layout(self.hass, self.entry)
            if self._dashboard_generation != expected_gen:
                return False
            overlay_result = await async_load_overlay(self.hass, self.entry)
            if self._dashboard_generation != expected_gen:
                return False
            eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"], catalog)
            layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
                layout, eff_overlay, explicit_theme=explicit_theme, valid_themes=catalog
            )
            resolved_theme = explicit_theme or layout["theme"]
            theme = dict(catalog.get(resolved_theme, catalog[DEFAULT_THEME]))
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
        eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"], catalog)
        try:
            compiled = compile_lovelace_dashboard(raw_config, state_getter=self.hass.states.get, theme=base_theme)
            compiled = apply_overlay(compiled, eff_overlay)
            resolved_theme = resolve_theme_id(
                self.entry, eff_overlay, compiled, fallback=base_theme, valid_themes=catalog
            )
            theme = dict(catalog[resolved_theme])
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
        base_views = self._compiled_views or (
            list(self.layout["views"]) if isinstance(self.layout.get("views"), list) else []
        )
        tiles = self.layout.get("tiles", [])
        views = self._merged_views(base_views, tiles)
        return {
            "layout": {
                "version": self.layout.get("version", 1),
                "theme": self.settings[CONF_THEME],
                "tiles": tiles,
                "views": views,
            },
            "views": views,
            "tiles": tiles,
            "allowed_entities": list(self.entities),
            "condition_entities": list(self._condition_entities),
            "diagnostics": _copy_diagnostics(self._diagnostics),
        }

    def _sparkline_warnings(self) -> list[str]:
        """Return actionable warnings when configured sparklines have no recorder data."""
        specs = self._sparkline_specs()
        if not specs:
            return []
        warnings: list[str] = []
        recorder_loaded = "recorder" in self.hass.config.components
        if not recorder_loaded:
            warnings.append(
                "Sparklines are configured, but Home Assistant 'recorder' is not loaded; "
                "sparklines require recorder long-term statistics"
            )
        for entity_id in specs:
            if entity_id in self._trends:
                continue
            state = self.hass.states.get(entity_id)
            if state is None:
                warnings.append(f"Sparkline for {entity_id} has no data: entity not found")
                continue
            state_class = state.attributes.get("state_class")
            if not state_class:
                warnings.append(
                    f"Sparkline for {entity_id} has no state_class "
                    "(Home Assistant only records long-term statistics for sensors with a state_class)"
                )
            elif recorder_loaded:
                warnings.append(f"Sparkline for {entity_id} has no hourly recorder statistics yet")
        return warnings

    def inspect_data(self) -> dict[str, Any]:
        """Return compiled layout YAML, allowlist, condition entities, overlay rules, page types, and diagnostics."""
        compiled = self._current_compiled_snapshot()
        diagnostics = _merge_warnings(_copy_diagnostics(self._diagnostics), self._sparkline_warnings())
        compiled["diagnostics"] = diagnostics
        return {
            "dashboard": self.dashboard,
            "yaml": format_compiled_yaml(compiled, dashboard_label=self._dashboard_label()),
            "allowed_entities": list(self.entities),
            "condition_entities": list(self._condition_entities),
            "diagnostics": diagnostics,
            "overlay_path": self._overlay_path,
            "matched_rules": list(self._matched_rules),
            "unmatched_rules": list(self._unmatched_rules),
            "has_custom_css": bool(self._custom_css),
            "page_types": [
                {
                    "page_type": spec["page_type"],
                    "path": spec["path"],
                    "title": spec["title"],
                    "entities": list(spec["entities"]),
                    "services": list(spec["services"]),
                    "has_css": bool(spec["css"]),
                    "has_manifest": bool(spec["has_manifest"]),
                }
                for spec in self._page_type_specs
            ],
            "page_type_entities": list(self._page_type_entities),
            "has_page_type_css": bool(self._page_type_css),
        }

    def export_recipe_data(self) -> dict[str, Any]:
        """Return a privacy-scrubbed shareable recipe YAML and optional sanitized custom CSS."""
        return export_recipe(
            self._current_compiled_snapshot(),
            self._overlay,
            custom_css=self._custom_css,
        )

    async def async_reload_overlay(self) -> bool:
        """Reload overlay YAML, custom CSS and drop-in page types for this panel and push live.

        Works for both dashboard-bound panels and unbound fallback panels.
        """
        await self.async_load_packs()
        if self.dashboard:
            return await self._async_reload_bound_dashboard(self.dashboard, expected_gen=self._dashboard_generation)
        expected_gen = self._dashboard_generation
        loaded = await async_load_layout(self.hass, self.entry, fallback=True)
        if loaded is None or self._dashboard_generation != expected_gen or self.dashboard:
            return False
        layout, _theme = loaded
        try:
            overlay_result = await async_load_overlay(self.hass, self.entry)
            catalog = await async_load_theme_catalog(self.hass)
            if self._dashboard_generation != expected_gen or self.dashboard:
                return False
            self._theme_catalog = catalog
            self._theme_catalog_rev = next(_THEME_LOAD_SEQ)
            explicit_theme = explicit_entry_theme(self.entry, catalog)
            eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"], catalog)
            layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
                layout, eff_overlay, explicit_theme=explicit_theme, valid_themes=catalog
            )
            resolved_theme = explicit_theme or layout["theme"]
            theme = dict(catalog.get(resolved_theme, catalog[DEFAULT_THEME]))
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
            catalog = await async_load_theme_catalog(self.hass)
            if self._dashboard_generation != expected_gen or self.dashboard:
                return False
            self._theme_catalog = catalog
            self._theme_catalog_rev = next(_THEME_LOAD_SEQ)
            explicit_theme = explicit_entry_theme(self.entry, catalog)
            eff_overlay = effective_overlay_for_entry(self.entry, overlay_result["overlay"], catalog)
            layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
                layout, eff_overlay, explicit_theme=explicit_theme, valid_themes=catalog
            )
            resolved_theme = explicit_theme or layout["theme"]
            theme = dict(catalog.get(resolved_theme, catalog[DEFAULT_THEME]))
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

    def compiled_tap_action(self, entity: str) -> tuple[str, str, dict[str, Any], list[str]] | None:
        """Return validated (domain, service, data, targets) for a tile's compiled tap_action."""
        tile = self._tiles_by_entity.get(entity)
        if not isinstance(tile, dict):
            return None
        return resolve_compiled_tap_action(tile.get("tap_action"))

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
        if action == "tap_action":
            if any(param is not None for param in (state, brightness_pct, temperature, hvac_mode, value)):
                return False
            resolved = self.compiled_tap_action(entity)
            if resolved is None:
                return False
            target_domain, target_service, target_data, _target_entities = resolved
            try:
                await self.hass.services.async_call(
                    target_domain,
                    target_service,
                    target_data,
                    blocking=True,
                    context=context or Context(),
                )
            except (HomeAssistantError, vol.Invalid) as err:
                _LOGGER.warning(
                    "Panel %s could not run tap_action for %s (%s.%s): %s",
                    self.entry.title,
                    entity,
                    target_domain,
                    target_service,
                    err,
                )
                return False
            return True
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

    async def async_page_type_call(
        self,
        page_type: str,
        domain: str,
        service: str,
        data: dict[str, Any] | None = None,
        *,
        context: Context | None = None,
    ) -> bool:
        """Execute a page type service call strictly bounded by the page type's effective allowlist."""
        if not isinstance(page_type, str) or not PAGE_TYPE_NAME_RE.fullmatch(page_type):
            return False
        if not isinstance(domain, str) or not _PAGE_TYPE_DOMAIN_SERVICE_RE.fullmatch(domain):
            return False
        if not isinstance(service, str) or not _PAGE_TYPE_DOMAIN_SERVICE_RE.fullmatch(service):
            return False

        target_entities, clean_data = extract_page_type_call_entities(data)
        if target_entities is None or clean_data is None:
            return False

        full_service = f"{domain}.{service}"
        permitted = False
        for spec in self._page_type_specs:
            if spec["page_type"] != page_type:
                continue
            if full_service not in spec["services_set"]:
                continue
            if all(entity_id in spec["entities_set"] for entity_id in target_entities):
                permitted = True
                break
        if not permitted:
            return False

        try:
            await self.hass.services.async_call(
                domain,
                service,
                clean_data,
                blocking=True,
                context=context or Context(),
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning(
                "Panel %s page type %r could not call %s.%s: %s",
                self.entry.title,
                page_type,
                domain,
                service,
                err,
            )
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
