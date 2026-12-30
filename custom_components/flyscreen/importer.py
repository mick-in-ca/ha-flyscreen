"""Read-only Lovelace dashboard inspection and import into Flyscreen layouts."""

import logging
from typing import Any

from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.components.lovelace.const import MODE_AUTO, MODE_STORAGE
from homeassistant.core import HomeAssistant

from .compiler import (
    MAX_CARD_DEPTH,
    MAX_SKIPPED,
    async_load_lovelace_dashboard,
    compile_lovelace_dashboard,
    format_compiled_yaml,
    resolve_default_dashboard_url_path,
)
from .const import DEFAULT_THEME, MAX_TILES

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "MAX_CARD_DEPTH",
    "MAX_SKIPPED",
    "async_import_dashboard",
    "async_list_dashboards",
    "async_load_lovelace_dashboard",
    "compile_lovelace_dashboard",
    "extract_tiles_from_lovelace",
    "format_compiled_yaml",
]


def extract_tiles_from_lovelace(
    config: dict[str, Any],
    *,
    theme: str = DEFAULT_THEME,
    max_tiles: int = MAX_TILES,
) -> dict[str, Any]:
    """Convert a Lovelace dashboard config dict into a Flyscreen layout candidate."""
    compiled = compile_lovelace_dashboard(config, theme=theme, max_tiles=max_tiles)
    raw_layout = compiled["layout"]
    layout = (
        {
            "version": raw_layout["version"],
            "theme": raw_layout["theme"],
            "tiles": raw_layout["tiles"],
        }
        if raw_layout is not None
        else None
    )
    diagnostics = compiled["diagnostics"]
    return {
        "layout": layout,
        "imported_count": diagnostics["imported_count"],
        "skipped_entities": diagnostics["skipped_entities"],
        "skipped_cards": diagnostics["skipped_cards"],
        "truncated_count": diagnostics["truncated_count"],
    }


async def async_list_dashboards(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return available Lovelace dashboards, marking unconfigured storage dashboards as auto-gen."""
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None:
        return []
    default_url_path = resolve_default_dashboard_url_path(hass)
    dashboards: list[dict[str, Any]] = []
    for url_path, dashboard in lovelace.dashboards.items():
        if url_path is None and default_url_path is not None:
            continue
        cfg = getattr(dashboard, "config", None) or {}
        if url_path is None:
            title = str(cfg.get("title") or "Overview")
        else:
            title = str(cfg.get("title") or url_path)
        mode = getattr(dashboard, "mode", MODE_STORAGE)
        if mode == MODE_STORAGE and callable(getattr(dashboard, "async_get_info", None)):
            try:
                info = await dashboard.async_get_info()
            except Exception as err:
                _LOGGER.debug(
                    "Could not read Lovelace dashboard info for %r: %s",
                    url_path,
                    str(err) or type(err).__name__,
                )
                info = None
            if isinstance(info, dict) and info.get("mode") == MODE_AUTO:
                mode = MODE_AUTO
        dashboards.append(
            {
                "url_path": url_path,
                "title": title,
                "mode": mode,
            }
        )
    return dashboards


async def async_import_dashboard(
    hass: HomeAssistant,
    url_path: str | None,
    *,
    theme: str = DEFAULT_THEME,
) -> dict[str, Any]:
    """Load one Lovelace dashboard and convert supported entities to a Flyscreen layout."""
    config = await async_load_lovelace_dashboard(hass, url_path, force=False)
    return extract_tiles_from_lovelace(config, theme=theme)
