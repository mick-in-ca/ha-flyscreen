"""Read-only Lovelace dashboard inspection and import into Flyscreen layouts."""

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import DEFAULT_THEME, MAX_TILES, THEMES, TILE_TYPES
from .layout import LAYOUT_SCHEMA

_LOGGER = logging.getLogger(__name__)
_TILE_TYPE_SET = set(TILE_TYPES)
MAX_CARD_DEPTH = 16
MAX_SKIPPED = 200


def _valid_entity_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return cv.entity_id(value.strip())
    except vol.Invalid:
        return None


def _clean_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if 1 <= len(trimmed) <= 80:
        return trimmed
    return None


def _walk_card(
    card: Any,
    seen: set[str],
    tiles: list[dict[str, Any]],
    skipped_entities: list[str],
    skipped_cards: list[str],
    depth: int = 0,
) -> bool:
    """Extract entities recursively from one Lovelace card.

    Returns True if any supported tile was added. For `conditional` cards, only
    the displayed `card` is inspected (`conditions[].entity` is not imported).
    """
    if not isinstance(card, dict) or depth > MAX_CARD_DEPTH:
        return False

    card_type = str(card.get("type", "unknown"))
    added_any = False

    def record(raw_entity: Any, raw_name: Any = None) -> None:
        nonlocal added_any
        entity_id = _valid_entity_id(raw_entity)
        if entity_id is None:
            return
        if entity_id in seen:
            if entity_id.partition(".")[0] in _TILE_TYPE_SET:
                added_any = True
            return
        seen.add(entity_id)
        domain = entity_id.partition(".")[0]
        if domain not in _TILE_TYPE_SET:
            if len(skipped_entities) < MAX_SKIPPED:
                skipped_entities.append(entity_id)
            return
        tile: dict[str, Any] = {"entity": entity_id, "type": domain}
        name = _clean_name(raw_name)
        if name is not None:
            tile["name"] = name
        if domain == "climate":
            tile["span"] = 2
        tiles.append(tile)
        added_any = True

    if "entity" in card:
        record(card.get("entity"), card.get("name"))

    raw_entities = card.get("entities")
    if isinstance(raw_entities, list):
        for item in raw_entities:
            if isinstance(item, str):
                record(item)
            elif isinstance(item, dict):
                record(item.get("entity"), item.get("name"))

    if isinstance(card.get("card"), dict):
        if _walk_card(card["card"], seen, tiles, skipped_entities, skipped_cards, depth + 1):
            added_any = True

    for key in ("cards", "elements"):
        children = card.get(key)
        if isinstance(children, list):
            for child in children:
                if _walk_card(child, seen, tiles, skipped_entities, skipped_cards, depth + 1):
                    added_any = True

    if (
        not added_any
        and card_type not in ("vertical-stack", "horizontal-stack", "grid", "conditional")
        and len(skipped_cards) < MAX_SKIPPED
    ):
        skipped_cards.append(card_type)
    return added_any


def extract_tiles_from_lovelace(
    config: dict[str, Any],
    *,
    theme: str = DEFAULT_THEME,
    max_tiles: int = MAX_TILES,
) -> dict[str, Any]:
    """Convert a Lovelace dashboard config dict into a Flyscreen layout candidate."""
    seen: set[str] = set()
    tiles: list[dict[str, Any]] = []
    skipped_entities: list[str] = []
    skipped_cards: list[str] = []

    views = config.get("views")
    if isinstance(views, list):
        for view in views:
            if not isinstance(view, dict):
                continue
            sections = view.get("sections")
            if isinstance(sections, list):
                for section in sections:
                    if isinstance(section, dict) and isinstance(section.get("cards"), list):
                        for card in section["cards"]:
                            _walk_card(card, seen, tiles, skipped_entities, skipped_cards)
            cards = view.get("cards")
            if isinstance(cards, list):
                for card in cards:
                    _walk_card(card, seen, tiles, skipped_entities, skipped_cards)

    truncated = max(0, len(tiles) - max_tiles)
    kept = tiles[:max_tiles]
    resolved_theme = theme if theme in THEMES else DEFAULT_THEME
    layout = LAYOUT_SCHEMA({"version": 1, "theme": resolved_theme, "tiles": kept}) if kept else None
    return {
        "layout": layout,
        "imported_count": len(kept),
        "skipped_entities": skipped_entities,
        "skipped_cards": skipped_cards,
        "truncated_count": truncated,
    }


def list_dashboards(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return metadata for available Lovelace dashboards without modifying them."""
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None:
        return []
    dashboards: list[dict[str, Any]] = []
    for url_path, dashboard in lovelace.dashboards.items():
        cfg = getattr(dashboard, "config", None) or {}
        if url_path is None:
            title = str(cfg.get("title") or "Overview")
        else:
            title = str(cfg.get("title") or url_path)
        dashboards.append(
            {
                "url_path": url_path,
                "title": title,
                "mode": getattr(dashboard, "mode", "storage"),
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
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None or url_path not in lovelace.dashboards:
        raise ValueError("dashboard_not_found")
    dashboard = lovelace.dashboards[url_path]
    try:
        config = await dashboard.async_load(force=False)
    except Exception as err:
        _LOGGER.warning("Could not load Lovelace dashboard %r: %s", url_path, err)
        raise ValueError("dashboard_load_failed") from err
    if not isinstance(config, dict):
        raise ValueError("dashboard_load_failed")
    return extract_tiles_from_lovelace(config, theme=theme)
