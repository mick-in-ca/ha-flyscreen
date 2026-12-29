"""Versioned layout and theme loading for a panel."""

import json
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import CONF_LIGHT, DEFAULT_THEME, MAX_TILES, THEMES, TILE_TYPES

_LOGGER = logging.getLogger(__name__)

LAYOUT_DIR = "flyscreen"
DEFAULT_LAYOUT_FILE = "layout.json"
THEMES_DIR = Path(__file__).parent / "frontend" / "themes"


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
            vol.Optional("unit"): vol.All(str, vol.Length(max=16)),
            vol.Optional("step"): vol.All(_strict_number, vol.Range(min=0.1, max=10.0)),
            vol.Optional("span"): vol.All(_strict_int, vol.Range(min=1, max=2)),
        }
    ),
    _validate_tile_domain,
)

LAYOUT_SCHEMA = vol.Schema(
    {
        vol.Required("version"): vol.All(_strict_int, vol.Range(min=1, max=10_000)),
        vol.Optional("theme", default=DEFAULT_THEME): vol.In(THEMES),
        vol.Optional("columns"): vol.All(_strict_int, vol.Range(min=1, max=6)),
        vol.Required("tiles"): vol.All([TILE_SCHEMA], vol.Length(min=1, max=MAX_TILES)),
    }
)

THEME_SCHEMA = vol.Schema(
    {
        vol.Required("id"): vol.In(THEMES),
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=40)),
        vol.Required("version"): vol.All(_strict_int, vol.Range(min=1, max=10_000)),
    }
)


def default_layout(entry: ConfigEntry) -> dict[str, Any]:
    """Return the step 1 single-light layout when no layout file exists."""
    light = entry.data[CONF_LIGHT]
    return {
        "version": 1,
        "theme": DEFAULT_THEME,
        "tiles": [{"entity": light, "type": "light"}],
    }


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


async def async_load_layout(
    hass: HomeAssistant, entry: ConfigEntry, *, fallback: bool = True
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Load the panel's layout and theme metadata, optionally falling back to the single configured light."""
    layout = await hass.async_add_executor_job(_load_layout_sync, _candidate_paths(hass, entry))
    if layout is None:
        if not fallback:
            return None
        layout = default_layout(entry)
    theme = await hass.async_add_executor_job(_load_theme_sync, layout["theme"])
    return layout, theme


def resolve_tile_names(hass: HomeAssistant, layout: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the layout with missing tile names filled from Home Assistant."""
    tiles = []
    for spec in layout["tiles"]:
        tile = dict(spec)
        if "name" not in tile:
            state = hass.states.get(spec["entity"])
            tile["name"] = state.name if state else spec["entity"]
        tiles.append(tile)
    resolved = {**layout, "tiles": tiles}
    return resolved
