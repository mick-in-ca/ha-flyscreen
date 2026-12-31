"""Versioned layout and theme loading for a panel."""

import copy
import json
import logging
import re
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_LIGHT,
    DEFAULT_THEME,
    DOMAIN,
    GROUP_LAYOUTS,
    MAX_TILES,
    SPARKLINE_TYPES,
    TILE_STYLES,
    TILE_TYPES,
)

_LOGGER = logging.getLogger(__name__)

LAYOUT_DIR = "flyscreen"
DEFAULT_LAYOUT_FILE = "layout.json"
THEMES_DIR = Path(__file__).parent / "frontend" / "themes"
_THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_DOMAIN_ORDER = {domain: idx for idx, domain in enumerate(("climate", "light", "cover", "switch", "scene", "sensor"))}
_SENSOR_CLASSES = {"temperature", "humidity", "power", "energy", "battery", "illuminance", "carbon_dioxide", "pressure"}


def _valid_theme_id(value: Any) -> str:
    """Accept any safe lowercase theme slug."""
    if not isinstance(value, str) or not _THEME_ID_RE.fullmatch(value):
        raise vol.Invalid("expected a valid theme slug")
    return value


def _strict_int(value: Any) -> int:
    """Accept only an exact int, rejecting booleans."""
    if type(value) is not int:
        raise vol.Invalid("expected an integer")
    return value


def _strict_number(value: Any) -> float:
    """Accept only an exact int or float, rejecting booleans."""
    if type(value) not in (int, float):
        raise vol.Invalid("expected a number")
    return float(value)


def _validate_tile_domain(tile: dict[str, Any]) -> dict[str, Any]:
    """Ensure the tile type matches its entity domain."""
    domain = tile["entity"].partition(".")[0]
    if domain != tile["type"]:
        raise vol.Invalid(f"tile type {tile['type']!r} does not match entity {tile['entity']!r}")
    return tile


TILE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("entity"): cv.entity_id,
            vol.Required("type"): vol.In(TILE_TYPES),
            vol.Optional("name"): vol.All(str, vol.Length(min=1, max=80)),
            vol.Optional("icon"): vol.All(str, vol.Length(min=1, max=64)),
            vol.Optional("unit"): vol.All(str, vol.Length(max=16)),
            vol.Optional("step"): vol.All(_strict_number, vol.Range(min=0.1, max=10.0)),
            vol.Optional("span"): vol.All(_strict_int, vol.Range(min=1, max=2)),
            vol.Optional("confirm"): bool,
            vol.Optional("sparkline"): vol.In(SPARKLINE_TYPES),
            vol.Optional("style"): vol.In(TILE_STYLES),
            vol.Optional("tap_action"): dict,
        }
    ),
    _validate_tile_domain,
)

VIEW_ITEM_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("entity"): cv.entity_id,
            vol.Required("type"): vol.In(TILE_TYPES),
            vol.Optional("name"): vol.All(str, vol.Length(min=1, max=80)),
            vol.Optional("icon"): vol.All(str, vol.Length(min=1, max=64)),
            vol.Optional("span"): vol.All(_strict_int, vol.Range(min=1, max=2)),
            vol.Optional("confirm"): bool,
            vol.Optional("sparkline"): vol.In(SPARKLINE_TYPES),
            vol.Optional("style"): vol.In(TILE_STYLES),
            vol.Optional("tap_action"): dict,
            vol.Optional("icon_tap_action"): dict,
            vol.Optional("screen_conditions"): [dict],
        }
    ),
    _validate_tile_domain,
)

VIEW_GROUP_SCHEMA = vol.Schema(
    {
        vol.Required("heading"): str,
        vol.Optional("icon"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("layout"): vol.In(GROUP_LAYOUTS),
        vol.Optional("style"): vol.In(TILE_STYLES),
        vol.Required("items"): vol.All([VIEW_ITEM_SCHEMA], vol.Length(min=1)),
    }
)

VIEW_SECTION_SCHEMA = vol.Schema(
    {
        vol.Optional("title", default=""): str,
        vol.Required("groups"): vol.All([VIEW_GROUP_SCHEMA], vol.Length(min=1)),
    }
)

VIEW_SCHEMA = vol.Schema(
    {
        vol.Required("path"): str,
        vol.Required("title"): str,
        vol.Optional("max_columns"): vol.All(_strict_int, vol.Range(min=1, max=12)),
        vol.Required("sections"): [VIEW_SECTION_SCHEMA],
    }
)

LAYOUT_SCHEMA = vol.Schema(
    {
        vol.Required("version"): vol.All(_strict_int, vol.Range(min=1, max=10_000)),
        vol.Optional("theme", default=DEFAULT_THEME): _valid_theme_id,
        vol.Optional("columns"): vol.All(_strict_int, vol.Range(min=1, max=6)),
        vol.Required("tiles"): vol.All([TILE_SCHEMA], vol.Length(min=1, max=MAX_TILES)),
        vol.Optional("views"): [VIEW_SCHEMA],
    }
)

THEME_SCHEMA = vol.Schema(
    {
        vol.Required("id"): _valid_theme_id,
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=40)),
        vol.Required("version"): vol.All(_strict_int, vol.Range(min=1, max=10_000)),
    },
    extra=vol.ALLOW_EXTRA,
)


def default_layout(entry: ConfigEntry) -> dict[str, Any]:
    """Return the step 1 single-light layout when a light is configured."""
    light = entry.data.get(CONF_LIGHT)
    if not light:
        return {"version": 1, "theme": DEFAULT_THEME, "tiles": []}
    return {
        "version": 1,
        "theme": DEFAULT_THEME,
        "tiles": [{"entity": light, "type": "light"}],
    }


def _sensor_is_useful(entity_entry: Any, state: Any) -> bool:
    """Keep sensors with measurements/device classes so auto-layout skips noise."""
    if getattr(entity_entry, "unit_of_measurement", None):
        return True
    reg_class = getattr(entity_entry, "device_class", None) or getattr(entity_entry, "original_device_class", None)
    if isinstance(reg_class, str) and reg_class in _SENSOR_CLASSES:
        return True
    if state is None:
        return False
    attrs = state.attributes
    if attrs.get(ATTR_UNIT_OF_MEASUREMENT):
        return True
    device_class = attrs.get(ATTR_DEVICE_CLASS)
    return isinstance(device_class, str) and device_class in _SENSOR_CLASSES


def build_area_layout(
    hass: HomeAssistant, *, theme: str = DEFAULT_THEME, max_tiles: int = MAX_TILES
) -> dict[str, Any] | None:
    """Build a valid first layout ordered by Home Assistant area and domain."""
    area_reg = ar.async_get(hass)
    device_reg = dr.async_get(hass)
    entity_reg = er.async_get(hass)

    candidates: list[tuple[int, str, int, str, dict[str, Any]]] = []
    for entity_entry in entity_reg.entities.values():
        if (
            entity_entry.disabled_by is not None
            or entity_entry.hidden_by is not None
            or entity_entry.entity_category is not None
            or entity_entry.platform == DOMAIN
        ):
            continue
        domain = entity_entry.domain
        if domain not in _DOMAIN_ORDER:
            continue
        state = hass.states.get(entity_entry.entity_id)
        if domain == "sensor" and not _sensor_is_useful(entity_entry, state):
            continue

        area_id = entity_entry.area_id
        if area_id is None and entity_entry.device_id is not None:
            device = device_reg.async_get(entity_entry.device_id)
            if device is not None:
                area_id = device.area_id
        area = area_reg.async_get_area(area_id) if area_id is not None else None
        area_key = area.name.lower() if area is not None else ""
        unassigned = 1 if area is None else 0

        tile: dict[str, Any] = {"entity": entity_entry.entity_id, "type": domain}
        if domain == "climate":
            tile["span"] = 2
        display_name = (
            (state.name if state is not None else None)
            or entity_entry.name
            or entity_entry.original_name
            or entity_entry.entity_id
        )
        candidates.append((unassigned, area_key, _DOMAIN_ORDER[domain], display_name.lower(), tile))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[:4])
    tiles = [item[4] for item in candidates[:max_tiles]]
    resolved_theme = theme if isinstance(theme, str) and _THEME_ID_RE.fullmatch(theme) else DEFAULT_THEME
    return LAYOUT_SCHEMA({"version": 1, "theme": resolved_theme, "tiles": tiles})


def _write_layout_sync(path: Path, layout: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(layout, indent=2) + "\n", encoding="utf-8")


def _save_layout_sync(path: Path, layout: dict[str, Any]) -> None:
    try:
        _write_layout_sync(path, layout)
    except OSError as err:
        _LOGGER.warning("Could not save generated Flyscreen layout %s: %s", path, err)


def _candidate_paths(hass: HomeAssistant, entry: ConfigEntry) -> list[Path]:
    folder = Path(hass.config.path(LAYOUT_DIR))
    paths = []
    if entry.unique_id and all(ch.isalnum() or ch == "-" for ch in entry.unique_id):
        paths.append(folder / f"{entry.unique_id}.json")
    paths.append(folder / DEFAULT_LAYOUT_FILE)
    return paths


def _load_layout_sync(paths: list[Path]) -> dict[str, Any] | None:
    for path in paths:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return LAYOUT_SCHEMA(raw)
        except (OSError, ValueError, vol.Invalid) as err:
            _LOGGER.warning("Ignoring invalid Flyscreen layout %s: %s", path, err)
            return None
    return None


def _load_theme_sync(theme_id: str) -> dict[str, Any]:
    path = THEMES_DIR / f"{theme_id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return THEME_SCHEMA(raw)


async def async_load_theme(hass: HomeAssistant, theme_id: str) -> dict[str, Any]:
    """Load built-in or user-installed theme metadata (plus CSS), defaulting when unknown."""
    from .themes import async_load_theme_from_config

    return await async_load_theme_from_config(hass, theme_id)


async def async_load_layout(
    hass: HomeAssistant, entry: ConfigEntry, *, fallback: bool = True
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Load the panel's layout and theme metadata, falling back to single light or saved HA area layout."""
    paths = _candidate_paths(hass, entry)
    layout = await hass.async_add_executor_job(_load_layout_sync, paths)
    if layout is None:
        if not fallback:
            return None
        if entry.data.get(CONF_LIGHT):
            layout = default_layout(entry)
        else:
            generated = build_area_layout(hass)
            if generated is not None:
                layout = generated
                await hass.async_add_executor_job(_save_layout_sync, paths[0], generated)
            else:
                layout = default_layout(entry)
    theme = await async_load_theme(hass, layout["theme"])
    return layout, theme


async def async_save_layout(
    hass: HomeAssistant, entry: ConfigEntry, raw_layout: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and persist a panel layout to disk, returning (layout, theme)."""
    layout = LAYOUT_SCHEMA(raw_layout)
    target = _candidate_paths(hass, entry)[0]
    await hass.async_add_executor_job(_write_layout_sync, target, layout)
    theme = await async_load_theme(hass, layout["theme"])
    return layout, theme


def list_eligible_entities(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return supported HA entities with area metadata for the sidebar layout editor."""
    area_reg = ar.async_get(hass)
    device_reg = dr.async_get(hass)
    entity_reg = er.async_get(hass)

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entity_entry in entity_reg.entities.values():
        if (
            entity_entry.disabled_by is not None
            or entity_entry.hidden_by is not None
            or entity_entry.entity_category is not None
            or entity_entry.platform == DOMAIN
        ):
            continue
        domain = entity_entry.domain
        if domain not in _DOMAIN_ORDER:
            continue
        state = hass.states.get(entity_entry.entity_id)
        area_id = entity_entry.area_id
        if area_id is None and entity_entry.device_id is not None:
            device = device_reg.async_get(entity_entry.device_id)
            if device is not None:
                area_id = device.area_id
        area = area_reg.async_get_area(area_id) if area_id is not None else None
        name = (
            (state.name if state is not None else None)
            or entity_entry.name
            or entity_entry.original_name
            or entity_entry.entity_id
        )
        items.append(
            {
                "entity_id": entity_entry.entity_id,
                "name": name,
                "domain": domain,
                "area": area.name if area is not None else "",
            }
        )
        seen.add(entity_entry.entity_id)

    for state in hass.states.async_all():
        if state.entity_id in seen or state.domain not in _DOMAIN_ORDER:
            continue
        items.append(
            {
                "entity_id": state.entity_id,
                "name": state.name or state.entity_id,
                "domain": state.domain,
                "area": "",
            }
        )

    items.sort(key=lambda item: (0 if item["area"] else 1, item["area"].lower(), item["domain"], item["name"].lower()))
    return items


def resolve_tile_names(hass: HomeAssistant, layout: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the layout with missing tile and view-item names filled from Home Assistant."""
    tiles = []
    for spec in layout["tiles"]:
        tile = dict(spec)
        if "name" not in tile:
            state = hass.states.get(spec["entity"])
            tile["name"] = state.name if state else spec["entity"]
        tiles.append(tile)
    resolved = {**layout, "tiles": tiles}
    if "views" in layout and isinstance(layout["views"], list):
        views = copy.deepcopy(layout["views"])
        for view in views:
            if not isinstance(view, dict):
                continue
            for section in view.get("sections", ()):
                if not isinstance(section, dict):
                    continue
                for group in section.get("groups", ()):
                    if not isinstance(group, dict):
                        continue
                    for item in group.get("items", ()):
                        if isinstance(item, dict) and "name" not in item and "entity" in item:
                            state = hass.states.get(item["entity"])
                            item["name"] = state.name if state else item["entity"]
        resolved["views"] = views
    return resolved
