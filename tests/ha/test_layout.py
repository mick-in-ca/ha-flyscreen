"""Versioned layout and theme loading."""

import json
from pathlib import Path

import pytest
import voluptuous as vol

from custom_components.flyscreen.layout import LAYOUT_SCHEMA, async_load_layout, resolve_tile_names


async def test_falls_back_to_single_light_without_layout_file(hass, entry):
    """Existing step 1 entries keep working when no layout JSON is present."""
    layout, theme = await async_load_layout(hass, entry)
    assert layout["version"] == 1
    assert layout["theme"] == "minimal"
    assert layout["tiles"] == [{"entity": "light.sofa", "type": "light"}]
    assert theme["id"] == "minimal"
    assert theme["name"] == "Minimal dark"
    assert theme["version"] == 1
    assert theme["builtin"] is True


async def test_loads_layout_file_and_theme(hass, entry, tmp_path):
    """A layout file overrides the default light and picks the comic theme."""
    hass.config.config_dir = str(tmp_path)
    folder = tmp_path / "flyscreen"
    folder.mkdir()
    (folder / "layout.json").write_text(
        json.dumps(
            {
                "version": 3,
                "theme": "comic",
                "tiles": [
                    {"entity": "light.sofa", "type": "light"},
                    {"entity": "switch.fan", "type": "switch", "name": "Desk fan"},
                    {"entity": "climate.room", "type": "climate", "step": 1, "span": 2},
                ],
            }
        ),
        encoding="utf-8",
    )
    hass.states.async_set("light.sofa", "off", {"friendly_name": "Sofa lamp"})
    layout, theme = await async_load_layout(hass, entry)
    assert layout["version"] == 3
    assert theme["id"] == "comic"
    assert theme["name"] == "Comic"
    assert theme["version"] == 1
    assert theme["builtin"] is True
    resolved = resolve_tile_names(hass, layout)
    assert resolved["tiles"][0]["name"] == "Sofa lamp"
    assert resolved["tiles"][1]["name"] == "Desk fan"


async def test_invalid_layout_falls_back_safely(hass, entry, tmp_path):
    """Broken JSON does not stop Home Assistant from loading the panel."""
    hass.config.config_dir = str(tmp_path)
    folder = tmp_path / "flyscreen"
    folder.mkdir()
    (folder / "layout.json").write_text("{not valid json", encoding="utf-8")
    layout, _ = await async_load_layout(hass, entry)
    assert layout["tiles"] == [{"entity": "light.sofa", "type": "light"}]


async def test_legacy_flat_views_layout_falls_back_safely(hass, entry, tmp_path):
    """A stored layout using the old flat views shape fails schema cleanly and falls back."""
    hass.config.config_dir = str(tmp_path)
    folder = tmp_path / "flyscreen"
    folder.mkdir()
    (folder / "layout.json").write_text(
        json.dumps(
            {
                "version": 1,
                "theme": "minimal",
                "tiles": [{"entity": "switch.fan", "type": "switch"}],
                "views": [
                    {
                        "path": "home",
                        "title": "Home",
                        "sections": [{"heading": "Main", "items": [{"entity": "switch.fan", "type": "switch"}]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    layout, _ = await async_load_layout(hass, entry)
    assert layout["tiles"] == [{"entity": "light.sofa", "type": "light"}]


@pytest.mark.parametrize(
    "bad",
    [
        {"version": True, "tiles": [{"entity": "light.sofa", "type": "light"}]},
        {"version": 1, "theme": "../escape", "tiles": [{"entity": "light.sofa", "type": "light"}]},
        {"version": 1, "tiles": [{"entity": "switch.fan", "type": "light"}]},
        {"version": 1, "tiles": []},
    ],
)
def test_layout_schema_rejects_bad_definitions(bad):
    """Mismatched domains, unknown themes, empty tiles and boolean versions are rejected."""
    with pytest.raises(vol.Invalid):
        LAYOUT_SCHEMA(bad)


def test_resolve_tile_names_fills_views_without_mutating(hass):
    """resolve_tile_names fills missing names in views[].sections[].groups[].items[] without mutating input."""
    hass.states.async_set("light.sofa", "off", {"friendly_name": "Sofa lamp"})
    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [
            {"entity": "light.sofa", "type": "light"},
            {"entity": "switch.fan", "type": "switch"},
        ],
        "views": [
            {
                "path": "home",
                "title": "Home",
                "sections": [
                    {
                        "title": "Main",
                        "groups": [
                            {
                                "heading": "Lights",
                                "items": [
                                    {
                                        "entity": "light.sofa",
                                        "type": "light",
                                        "tap_action": {"action": "toggle"},
                                    },
                                    {
                                        "entity": "switch.fan",
                                        "type": "switch",
                                    },
                                    {
                                        "entity": "light.sofa",
                                        "type": "light",
                                        "name": "Custom Sofa",
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }

    resolved = resolve_tile_names(hass, layout)
    items = resolved["views"][0]["sections"][0]["groups"][0]["items"]
    assert items[0]["name"] == "Sofa lamp"
    assert items[1]["name"] == "switch.fan"
    assert items[2]["name"] == "Custom Sofa"

    # Original layout and nested dicts remain untouched
    orig_items = layout["views"][0]["sections"][0]["groups"][0]["items"]
    assert "name" not in orig_items[0]
    assert "name" not in orig_items[1]
    assert orig_items[2]["name"] == "Custom Sofa"
    items[0]["tap_action"]["action"] = "none"
    assert orig_items[0]["tap_action"]["action"] == "toggle"


def test_bundled_layout_example_is_valid():
    """The checked-in dev showcase layout matches the schema."""
    path = Path(__file__).parents[2] / "dev/config/flyscreen/layout.json"
    data = LAYOUT_SCHEMA(json.loads(path.read_text(encoding="utf-8")))
    assert {tile["type"] for tile in data["tiles"]} == {"light", "switch", "scene", "climate", "sensor", "cover"}


def test_layout_schema_accepts_group_layout_and_style_fields():
    """TILE_SCHEMA, VIEW_ITEM_SCHEMA, and VIEW_GROUP_SCHEMA accept overlay style and layout fields."""
    raw = {
        "version": 1,
        "theme": "comic",
        "tiles": [{"entity": "cover.blinds", "type": "cover", "style": "alert"}],
        "views": [
            {
                "path": "home",
                "title": "Home",
                "sections": [
                    {
                        "title": "Blinds",
                        "groups": [
                            {
                                "heading": "Blinds",
                                "layout": "chips",
                                "style": "alert",
                                "items": [{"entity": "cover.blinds", "type": "cover", "style": "default"}],
                            }
                        ],
                    }
                ],
            }
        ],
    }
    validated = LAYOUT_SCHEMA(raw)
    group = validated["views"][0]["sections"][0]["groups"][0]
    assert group["layout"] == "chips"
    assert group["style"] == "alert"
    assert group["items"][0]["style"] == "default"
    assert validated["tiles"][0]["style"] == "alert"

    with pytest.raises(vol.Invalid):
        LAYOUT_SCHEMA({**raw, "tiles": [{"entity": "cover.blinds", "type": "cover", "style": "neon"}]})
