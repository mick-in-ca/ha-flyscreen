"""Tests for the pure Lovelace Sections compiler and visibility evaluator."""

from types import SimpleNamespace

import pytest
import yaml
from homeassistant.components.lovelace import LOVELACE_DATA

from custom_components.flyscreen.compiler import (
    async_load_lovelace_dashboard,
    compile_lovelace_dashboard,
    format_compiled_yaml,
)
from custom_components.flyscreen.importer import (
    async_load_lovelace_dashboard as importer_async_load,
)
from custom_components.flyscreen.importer import (
    compile_lovelace_dashboard as importer_compile,
)
from custom_components.flyscreen.importer import (
    format_compiled_yaml as importer_format_yaml,
)
from custom_components.flyscreen.layout import LAYOUT_SCHEMA


def _make_state_getter(states: dict[str, str]):
    def get_state(entity_id: str):
        value = states.get(entity_id)
        if value is None:
            return None
        return SimpleNamespace(entity_id=entity_id, state=value)

    return get_state


def test_importer_reexports_compiler_api():
    """Compiler functions are re-exported from importer.py for callers."""
    assert importer_compile is compile_lovelace_dashboard
    assert importer_format_yaml is format_compiled_yaml
    assert importer_async_load is async_load_lovelace_dashboard


def test_compile_multiview_sections_metadata_and_actions():
    """Multi-view Sections YAML preserves headings, spans, icons, actions and validates LAYOUT_SCHEMA."""
    config = {
        "views": [
            {
                "title": "Home",
                "path": "home",
                "max_columns": 3,
                "sections": [
                    {
                        "type": "grid",
                        "title": "Main",
                        "cards": [
                            {"type": "heading", "heading": "Lighting", "icon": "mdi:lightbulb-group"},
                            {
                                "type": "tile",
                                "entity": "light.kitchen",
                                "name": "Kitchen",
                                "icon": "mdi:ceiling-light",
                                "grid_options": {"columns": 6},
                                "tap_action": {"action": "toggle"},
                                "icon_tap_action": {"action": "more-info"},
                            },
                            {
                                "type": "tile",
                                "entity": "climate.living",
                                "grid_options": {"columns": 6},  # overrides climate default span 2
                            },
                            {
                                "type": "tile",
                                "entity": "switch.coffee",
                                "grid_options": {"columns": 12},
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "switch.turn_on",
                                    "confirmation": True,
                                    "extra_ignored": "drop-me",
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "cover.garage",
                                "grid_options": {"columns": "full"},
                                "tap_action": {
                                    "action": "call-service",
                                    "service": "cover.toggle",
                                    "confirmation": {"text": "Open garage?"},
                                },
                            },
                        ],
                    }
                ],
            },
            {
                "title": "Climate",
                "path": "climate",
                "sections": [
                    {
                        "type": "grid",
                        "cards": [
                            {"type": "thermostat", "entity": "climate.bedroom"},
                            {
                                "type": "entities",
                                "entities": [
                                    {
                                        "entity": "sensor.hall_temp",
                                        "name": "Hall",
                                        "icon": "mdi:thermometer",
                                        "tap_action": {"action": "none"},
                                    },
                                    {
                                        "entity": "scene.night",
                                        "tap_action": {"action": "navigate", "navigation_path": "/bad"},
                                    },
                                ],
                            },
                        ],
                    }
                ],
            },
        ]
    }

    result = compile_lovelace_dashboard(config, theme="comic")
    assert result["layout"] is not None
    # Result layout must remain valid under LAYOUT_SCHEMA
    validated = LAYOUT_SCHEMA(result["layout"])
    assert validated["theme"] == "comic"
    assert result["layout"]["views"] == result["views"]
    assert result["tiles"] == result["layout"]["tiles"]
    assert result["condition_entities"] == []
    assert result["allowed_entities"] == [
        "climate.bedroom",
        "climate.living",
        "cover.garage",
        "light.kitchen",
        "scene.night",
        "sensor.hall_temp",
        "switch.coffee",
    ]

    assert len(result["views"]) == 2
    home_view = result["views"][0]
    assert home_view["title"] == "Home"
    assert home_view["path"] == "home"
    assert home_view["max_columns"] == 3
    assert home_view["sections"] == [
        {
            "title": "Main",
            "groups": [
                {
                    "heading": "Lighting",
                    "icon": "mdi:lightbulb-group",
                    "items": [
                        {
                            "entity": "light.kitchen",
                            "type": "light",
                            "name": "Kitchen",
                            "icon": "mdi:ceiling-light",
                            "span": 1,
                            "tap_action": {"action": "toggle"},
                            "icon_tap_action": {"action": "more-info"},
                        },
                        {"entity": "climate.living", "type": "climate", "span": 1},
                        {
                            "entity": "switch.coffee",
                            "type": "switch",
                            "span": 2,
                            "confirm": True,
                            "tap_action": {
                                "action": "perform-action",
                                "perform_action": "switch.turn_on",
                                "confirmation": True,
                            },
                        },
                        {
                            "entity": "cover.garage",
                            "type": "cover",
                            "span": 2,
                            "confirm": True,
                            "tap_action": {
                                "action": "call-service",
                                "service": "cover.toggle",
                                "confirmation": True,
                            },
                        },
                    ],
                }
            ],
        }
    ]

    climate_view = result["views"][1]
    assert "max_columns" not in climate_view
    assert climate_view["sections"] == [
        {
            "title": "",
            "groups": [
                {
                    "heading": "",
                    "items": [
                        {"entity": "climate.bedroom", "type": "climate", "span": 2},
                        {
                            "entity": "sensor.hall_temp",
                            "type": "sensor",
                            "name": "Hall",
                            "icon": "mdi:thermometer",
                            "tap_action": {"action": "none"},
                        },
                        {"entity": "scene.night", "type": "scene"},
                    ],
                }
            ],
        }
    ]

    # Flat tiles stay strictly compatible with TILE_SCHEMA (carrying compiled icon, no screen_conditions)
    assert result["tiles"] == [
        {"entity": "light.kitchen", "type": "light", "name": "Kitchen", "icon": "mdi:ceiling-light", "span": 1},
        {"entity": "climate.living", "type": "climate", "span": 1},
        {"entity": "switch.coffee", "type": "switch", "span": 2, "confirm": True},
        {"entity": "cover.garage", "type": "cover", "span": 2, "confirm": True},
        {"entity": "climate.bedroom", "type": "climate", "span": 2},
        {"entity": "sensor.hall_temp", "type": "sensor", "name": "Hall", "icon": "mdi:thermometer"},
        {"entity": "scene.night", "type": "scene"},
    ]


def test_compile_visibility_conditions_and_allowlist_isolation():
    """Visibility rules evaluate server-side; hidden entities stay out of allowlist while condition entities stay in."""
    screen_cond = {"condition": "screen", "media_query": "(min-width: 768px)"}
    config = {
        "views": [
            {
                "title": "Status",
                "path": "status",
                "sections": [
                    {
                        "title": "Checks",
                        "cards": [
                            # Visible: state list match
                            {
                                "type": "tile",
                                "entity": "light.state_list_show",
                                "visibility": [
                                    {"condition": "state", "entity": "person.alex", "state": ["home", "work"]}
                                ],
                            },
                            # Hidden: state single mismatch
                            {
                                "type": "tile",
                                "entity": "light.state_hidden",
                                "visibility": [{"condition": "state", "entity": "input_boolean.guest", "state": "on"}],
                            },
                            # Visible: state_not via state condition
                            {
                                "type": "tile",
                                "entity": "switch.not_off",
                                "visibility": [
                                    {
                                        "condition": "state",
                                        "entity": "alarm_control_panel.home",
                                        "state_not": ["armed_away", "triggered"],
                                    }
                                ],
                            },
                            # Hidden: shorthand state_not
                            {
                                "type": "tile",
                                "entity": "switch.shorthand_hidden",
                                "visibility": [{"condition": "state_not", "entity": "light.hall", "state_not": "on"}],
                            },
                            # Visible: numeric_state above & below
                            {
                                "type": "tile",
                                "entity": "sensor.temp_ok",
                                "visibility": [
                                    {
                                        "condition": "numeric_state",
                                        "entity": "sensor.room_temp",
                                        "above": 18,
                                        "below": 26,
                                    }
                                ],
                            },
                            # Hidden: numeric_state unavailable / non-numeric
                            {
                                "type": "tile",
                                "entity": "sensor.temp_bad",
                                "visibility": [
                                    {"condition": "numeric_state", "entity": "sensor.broken_num", "above": 10}
                                ],
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.temp_unavail",
                                "visibility": [
                                    {"condition": "numeric_state", "entity": "sensor.offline_num", "below": 50}
                                ],
                            },
                            # Visible: nested and/or
                            {
                                "type": "tile",
                                "entity": "light.nested_show",
                                "visibility": [
                                    {
                                        "condition": "and",
                                        "conditions": [
                                            {"condition": "state", "entity": "sun.sun", "state": "below_horizon"},
                                            {
                                                "condition": "or",
                                                "conditions": [
                                                    {
                                                        "condition": "state",
                                                        "entity": "binary_sensor.motion",
                                                        "state": "on",
                                                    },
                                                    {
                                                        "condition": "state",
                                                        "entity": "binary_sensor.door",
                                                        "state": "on",
                                                    },
                                                ],
                                            },
                                        ],
                                    }
                                ],
                            },
                            # Hidden conditional wrapping card with its own visibility condition
                            {
                                "type": "conditional",
                                "conditions": [{"condition": "state", "entity": "input_boolean.party", "state": "on"}],
                                "card": {
                                    "type": "tile",
                                    "entity": "scene.party",
                                    "visibility": [
                                        {"condition": "state", "entity": "input_boolean.nested_child", "state": "on"}
                                    ],
                                },
                            },
                            # Visible conditional with screen passthrough
                            {
                                "type": "conditional",
                                "conditions": [
                                    {"condition": "state", "entity": "input_boolean.show_panel", "state": "on"}
                                ],
                                "card": {
                                    "type": "tile",
                                    "entity": "cover.blinds",
                                    "visibility": [screen_cond],
                                },
                            },
                            # Hidden: user condition fails closed on anonymous wall panels
                            {
                                "type": "tile",
                                "entity": "switch.admin_only",
                                "visibility": [{"condition": "user", "users": ["abc123"]}],
                            },
                            # Hidden: unknown condition type fails closed
                            {
                                "type": "tile",
                                "entity": "switch.unknown_cond",
                                "visibility": [{"condition": "future_custom", "foo": "bar"}],
                            },
                        ],
                    }
                ],
            }
        ]
    }

    states = _make_state_getter(
        {
            "person.alex": "home",
            "input_boolean.guest": "off",
            "alarm_control_panel.home": "disarmed",
            "light.hall": "on",
            "sensor.room_temp": "22.5",
            "sensor.broken_num": "not-a-number",
            "sensor.offline_num": "unavailable",
            "sun.sun": "below_horizon",
            "binary_sensor.motion": "off",
            "binary_sensor.door": "on",
            "input_boolean.party": "off",
            "input_boolean.nested_child": "on",
            "input_boolean.show_panel": "on",
        }
    )

    result = compile_lovelace_dashboard(config, state_getter=states)
    assert result["allowed_entities"] == [
        "cover.blinds",
        "light.nested_show",
        "light.state_list_show",
        "sensor.temp_ok",
        "switch.not_off",
    ]
    assert result["diagnostics"]["skipped_cards"] == []

    # Every entity referenced in visibility conditions is collected even when hidden
    assert result["condition_entities"] == [
        "alarm_control_panel.home",
        "binary_sensor.door",
        "binary_sensor.motion",
        "input_boolean.guest",
        "input_boolean.nested_child",
        "input_boolean.party",
        "input_boolean.show_panel",
        "light.hall",
        "person.alex",
        "sensor.broken_num",
        "sensor.offline_num",
        "sensor.room_temp",
        "sun.sun",
    ]

    # Screen condition passed through unmodified
    blinds_item = next(
        item for item in result["views"][0]["sections"][0]["groups"][0]["items"] if item["entity"] == "cover.blinds"
    )
    assert blinds_item["screen_conditions"] == [screen_cond]

    # Warnings recorded for user and unknown condition types
    warnings = result["diagnostics"]["warnings"]
    assert any("user" in w for w in warnings)
    assert any("future_custom" in w for w in warnings)


def test_compile_static_without_state_getter_keeps_all_tiles():
    """When state_getter is None, state-based conditions evaluate True while still collecting condition_entities."""
    config = {
        "views": [
            {
                "cards": [
                    {
                        "type": "tile",
                        "entity": "light.sofa",
                        "visibility": [{"condition": "state", "entity": "binary_sensor.away", "state": "on"}],
                    }
                ]
            }
        ]
    }
    result = compile_lovelace_dashboard(config, state_getter=None)
    assert result["allowed_entities"] == ["light.sofa"]
    assert result["condition_entities"] == ["binary_sensor.away"]


def test_compile_diagnostics_truncation_and_yaml_formatting():
    """Skipped cards/entities, truncation and YAML formatting all work together."""
    config = {
        "views": [
            {
                "title": "Main",
                "path": "main",
                "cards": [
                    {"type": "markdown", "content": "Hello"},
                    {"type": "tile", "entity": "media_player.tv"},
                    {"type": "tile", "entity": "light.one"},
                    {"type": "tile", "entity": "light.two"},
                    {"type": "tile", "entity": "light.three"},
                ],
            }
        ]
    }
    result = compile_lovelace_dashboard(config, theme="minimal", max_tiles=2)
    assert result["diagnostics"] == {
        "imported_count": 2,
        "truncated_count": 1,
        "skipped_cards": ["markdown"],
        "skipped_entities": ["media_player.tv"],
        "warnings": [],
    }
    assert result["allowed_entities"] == ["light.one", "light.two"]

    rendered = format_compiled_yaml(result, dashboard_label="Living Wall\nInjected")
    assert rendered.startswith("# Compiled from: Living Wall Injected\n")
    parsed = yaml.safe_load(rendered)
    assert parsed["version"] == 1
    assert parsed["theme"] == "minimal"
    assert parsed["allowed_entities"] == ["light.one", "light.two"]
    assert parsed["condition_entities"] == []
    assert parsed["diagnostics"]["truncated_count"] == 1
    assert parsed["diagnostics"]["skipped_cards"] == ["markdown"]
    assert parsed["diagnostics"]["skipped_entities"] == ["media_player.tv"]


def test_compile_all_hidden_returns_none_layout():
    """If every tile is hidden, layout is None while condition_entities remain populated."""
    config = {
        "views": [
            {
                "title": "Alerts",
                "cards": [
                    {
                        "type": "tile",
                        "entity": "light.alert",
                        "visibility": [{"condition": "state", "entity": "binary_sensor.leak", "state": "on"}],
                    }
                ],
            }
        ]
    }
    result = compile_lovelace_dashboard(config, state_getter=_make_state_getter({"binary_sensor.leak": "off"}))
    assert result["layout"] is None
    assert result["views"] == []
    assert result["tiles"] == []
    assert result["allowed_entities"] == []
    assert result["condition_entities"] == ["binary_sensor.leak"]


def test_compile_duplicate_visible_entity_dedupes_flat_and_keeps_view_items():
    """Duplicate visible entities deduplicate flat tiles/allowlist while remaining in each view."""
    config = {
        "views": [
            {"title": "Home", "path": "home", "cards": [{"type": "tile", "entity": "light.sofa"}]},
            {"title": "Lounge", "path": "lounge", "cards": [{"type": "tile", "entity": "light.sofa", "name": "Sofa"}]},
        ]
    }
    result = compile_lovelace_dashboard(config)
    assert result["tiles"] == [{"entity": "light.sofa", "type": "light"}]
    assert result["allowed_entities"] == ["light.sofa"]
    assert result["diagnostics"]["imported_count"] == 1
    assert result["diagnostics"]["truncated_count"] == 0
    assert len(result["views"]) == 2
    assert result["views"][1]["sections"][0]["groups"][0]["items"][0]["name"] == "Sofa"


def test_compile_hidden_duplicate_does_not_block_later_visible_card():
    """A hidden instance of an entity must not suppress a later visible card for the same entity."""
    config = {
        "views": [
            {
                "cards": [
                    {
                        "type": "tile",
                        "entity": "light.sofa",
                        "visibility": [{"condition": "state", "entity": "input_boolean.a", "state": "on"}],
                    },
                    {"type": "tile", "entity": "light.sofa", "name": "Visible Sofa"},
                ]
            }
        ]
    }
    result = compile_lovelace_dashboard(config, state_getter=_make_state_getter({"input_boolean.a": "off"}))
    assert result["allowed_entities"] == ["light.sofa"]
    assert result["condition_entities"] == ["input_boolean.a"]
    assert result["tiles"] == [{"entity": "light.sofa", "type": "light", "name": "Visible Sofa"}]


async def test_async_load_lovelace_dashboard_handles_force_and_errors(hass):
    """async_load_lovelace_dashboard forwards force and reports missing/broken dashboards."""
    calls = []

    class FakeDashboard:
        async def async_load(self, force=False):
            calls.append(force)
            return {"views": []}

    class BrokenDashboard:
        async def async_load(self, force=False):
            raise RuntimeError("boom")

    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": FakeDashboard(), "broken": BrokenDashboard()})

    loaded = await async_load_lovelace_dashboard(hass, "wall", force=True)
    assert loaded == {"views": []}
    assert calls == [True]

    with pytest.raises(ValueError, match="dashboard_not_found"):
        await async_load_lovelace_dashboard(hass, "missing")

    with pytest.raises(ValueError, match="dashboard_load_failed"):
        await async_load_lovelace_dashboard(hass, "broken")


def test_compile_screen_inside_or_not_flattened_and_warns():
    """Screen conditions under 'or' must not be flattened as AND conditions."""
    config = {
        "views": [
            {
                "title": "Home",
                "cards": [
                    {
                        "type": "tile",
                        "entity": "light.sofa",
                        "visibility": [
                            {
                                "condition": "or",
                                "conditions": [
                                    {"condition": "state", "entity": "binary_sensor.guest", "state": "on"},
                                    {"condition": "screen", "media_query": "(min-width: 768px)"},
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }
    result = compile_lovelace_dashboard(config, state_getter=_make_state_getter({"binary_sensor.guest": "off"}))
    assert result["allowed_entities"] == ["light.sofa"]
    assert result["condition_entities"] == ["binary_sensor.guest"]
    item = result["views"][0]["sections"][0]["groups"][0]["items"][0]
    assert "screen_conditions" not in item
    assert any("screen" in w and "or" in w for w in result["diagnostics"]["warnings"])


def test_compile_warns_on_deep_nesting_and_non_dict_cards():
    """Deeply nested and non-object cards emit warnings instead of dropping silently."""
    deep = {"type": "tile", "entity": "light.deep"}
    for _ in range(20):
        deep = {"type": "vertical-stack", "cards": [deep]}
    result = compile_lovelace_dashboard({"views": [{"cards": ["not-a-dict", deep]}]})
    assert result["layout"] is None
    warnings = result["diagnostics"]["warnings"]
    assert any("non-object card" in w for w in warnings)
    assert any("nesting deeper" in w for w in warnings)


def test_compile_catches_layout_schema_errors(monkeypatch):
    """If LAYOUT_SCHEMA raises vol.Invalid, compiler returns layout None with a warning."""
    import voluptuous as vol

    import custom_components.flyscreen.compiler as compiler_mod

    def fail_schema(_data):
        raise vol.Invalid("boom")

    monkeypatch.setattr(compiler_mod, "LAYOUT_SCHEMA", fail_schema)
    result = compile_lovelace_dashboard({"views": [{"cards": [{"type": "tile", "entity": "light.sofa"}]}]})
    assert result["layout"] is None
    assert any("failed validation" in w for w in result["diagnostics"]["warnings"])


def test_compile_preserves_ha_section_boundaries_with_multiple_headings():
    """Multiple heading cards in one HA Section stay grouped inside 1 section; separate sections stay separate."""
    config = {
        "views": [
            {
                "title": "Home",
                "path": "home",
                "max_columns": 2,
                "sections": [
                    {
                        "title": "Left",
                        "cards": [
                            {"type": "tile", "entity": "sensor.status"},
                            {"type": "heading", "heading": "Empty heading"},
                            {"type": "heading", "heading": "Security", "icon": "mdi:shield"},
                            {"type": "tile", "entity": "switch.alarm"},
                            {"type": "heading", "heading": "Quick controls"},
                            {"type": "tile", "entity": "light.porch"},
                            {"type": "heading", "heading": "Trailing empty"},
                        ],
                    },
                    {
                        "title": "Empty section",
                        "cards": [{"type": "heading", "heading": "Nothing here"}],
                    },
                    {
                        "title": "Right",
                        "cards": [
                            {"type": "tile", "entity": "light.sofa"},
                        ],
                    },
                ],
            }
        ]
    }
    result = compile_lovelace_dashboard(config)
    assert result["layout"] is not None
    sections = result["views"][0]["sections"]
    assert len(sections) == 2
    assert sections == [
        {
            "title": "Left",
            "groups": [
                {"heading": "Left", "items": [{"entity": "sensor.status", "type": "sensor"}]},
                {"heading": "Security", "icon": "mdi:shield", "items": [{"entity": "switch.alarm", "type": "switch"}]},
                {"heading": "Quick controls", "items": [{"entity": "light.porch", "type": "light"}]},
            ],
        },
        {
            "title": "Right",
            "groups": [
                {"heading": "Right", "items": [{"entity": "light.sofa", "type": "light"}]},
            ],
        },
    ]


def test_layout_schema_validates_views_shape():
    """LAYOUT_SCHEMA rejects malformed views, legacy flat sections and empty groups/items."""
    import voluptuous as vol

    base = {
        "version": 1,
        "theme": "minimal",
        "tiles": [{"entity": "light.sofa", "type": "light"}],
    }
    with pytest.raises(vol.Invalid):
        LAYOUT_SCHEMA({**base, "views": [{"path": "home"}]})
    with pytest.raises(vol.Invalid):
        LAYOUT_SCHEMA(
            {
                **base,
                "views": [
                    {
                        "path": "home",
                        "title": "Home",
                        "sections": [{"heading": "Old", "items": [{"entity": "light.sofa", "type": "light"}]}],
                    }
                ],
            }
        )
    with pytest.raises(vol.Invalid):
        LAYOUT_SCHEMA(
            {
                **base,
                "views": [{"path": "home", "title": "Home", "sections": [{"title": "", "groups": []}]}],
            }
        )
    with pytest.raises(vol.Invalid):
        LAYOUT_SCHEMA(
            {
                **base,
                "views": [
                    {
                        "path": "home",
                        "title": "Home",
                        "sections": [{"title": "", "groups": [{"heading": "Empty", "items": []}]}],
                    }
                ],
            }
        )


def test_compile_new_domains_and_confirmation_metadata():
    """All 5 extra domains compile cleanly and tap_action.confirmation sets confirm: True."""
    config = {
        "views": [
            {
                "title": "Controls",
                "path": "controls",
                "sections": [
                    {
                        "title": "Helpers",
                        "cards": [
                            {
                                "type": "tile",
                                "entity": "input_boolean.guest_mode",
                                "name": "Guest mode",
                                "tap_action": {"action": "toggle", "confirmation": True},
                            },
                            {
                                "type": "tile",
                                "entity": "input_number.target_humidity",
                                "name": "Humidity",
                                "tap_action": {"action": "none", "confirmation": False},
                            },
                            {"type": "tile", "entity": "timer.tea", "name": "Tea timer"},
                            {"type": "tile", "entity": "binary_sensor.front_door", "name": "Front door"},
                            {
                                "type": "tile",
                                "entity": "script.goodnight",
                                "name": "Goodnight",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "script.goodnight",
                                    "confirmation": True,
                                },
                            },
                        ],
                    }
                ],
            }
        ]
    }

    result = compile_lovelace_dashboard(config)
    assert result["layout"] is not None
    assert LAYOUT_SCHEMA(result["layout"]) == result["layout"]
    assert result["diagnostics"]["skipped_entities"] == []
    assert result["diagnostics"]["skipped_cards"] == []
    assert result["allowed_entities"] == [
        "binary_sensor.front_door",
        "input_boolean.guest_mode",
        "input_number.target_humidity",
        "script.goodnight",
        "timer.tea",
    ]
    assert result["tiles"] == [
        {"entity": "input_boolean.guest_mode", "type": "input_boolean", "name": "Guest mode", "confirm": True},
        {"entity": "input_number.target_humidity", "type": "input_number", "name": "Humidity"},
        {"entity": "timer.tea", "type": "timer", "name": "Tea timer"},
        {"entity": "binary_sensor.front_door", "type": "binary_sensor", "name": "Front door"},
        {
            "entity": "script.goodnight",
            "type": "script",
            "name": "Goodnight",
            "confirm": True,
            "tap_action": {
                "action": "perform-action",
                "perform_action": "script.goodnight",
                "confirmation": True,
                "executable": True,
            },
        },
    ]

    items = result["views"][0]["sections"][0]["groups"][0]["items"]
    assert items[0]["confirm"] is True
    assert items[0]["tap_action"] == {"action": "toggle", "confirmation": True}
    assert "confirm" not in items[1]
    assert items[1]["tap_action"] == {"action": "none", "confirmation": False}
    assert "confirm" not in items[2]
    assert "confirm" not in items[3]
    assert items[4]["confirm"] is True
    assert items[4]["tap_action"] == {
        "action": "perform-action",
        "perform_action": "script.goodnight",
        "confirmation": True,
        "executable": True,
    }


def test_compile_duplicate_entity_ors_confirm_into_flat_tile():
    """If a later visible card sets confirmation: true for an entity, the deduplicated flat tile gets confirm: True."""
    config = {
        "views": [
            {"title": "Home", "path": "home", "cards": [{"type": "tile", "entity": "switch.boiler"}]},
            {
                "title": "Utility",
                "path": "utility",
                "cards": [
                    {
                        "type": "tile",
                        "entity": "switch.boiler",
                        "tap_action": {"action": "toggle", "confirmation": True},
                    }
                ],
            },
        ]
    }
    result = compile_lovelace_dashboard(config)
    assert result["tiles"] == [{"entity": "switch.boiler", "type": "switch", "confirm": True}]
    assert "confirm" not in result["views"][0]["sections"][0]["groups"][0]["items"][0]
    assert result["views"][1]["sections"][0]["groups"][0]["items"][0]["confirm"] is True


def test_layout_schema_validates_confirm_flag():
    """TILE_SCHEMA and VIEW_ITEM_SCHEMA accept boolean confirm and reject non-booleans."""
    import voluptuous as vol

    valid = LAYOUT_SCHEMA(
        {
            "version": 1,
            "theme": "minimal",
            "tiles": [{"entity": "script.goodnight", "type": "script", "confirm": True}],
            "views": [
                {
                    "path": "home",
                    "title": "Home",
                    "sections": [
                        {
                            "title": "",
                            "groups": [
                                {
                                    "heading": "Scripts",
                                    "items": [{"entity": "script.goodnight", "type": "script", "confirm": False}],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )
    assert valid["tiles"][0]["confirm"] is True
    assert valid["views"][0]["sections"][0]["groups"][0]["items"][0]["confirm"] is False

    for bad_confirm in (1, "true", None):
        with pytest.raises(vol.Invalid):
            LAYOUT_SCHEMA(
                {
                    "version": 1,
                    "theme": "minimal",
                    "tiles": [{"entity": "script.goodnight", "type": "script", "confirm": bad_confirm}],
                }
            )
        with pytest.raises(vol.Invalid):
            LAYOUT_SCHEMA(
                {
                    "version": 1,
                    "theme": "minimal",
                    "tiles": [{"entity": "script.goodnight", "type": "script"}],
                    "views": [
                        {
                            "path": "home",
                            "title": "Home",
                            "sections": [
                                {
                                    "title": "",
                                    "groups": [
                                        {
                                            "heading": "Scripts",
                                            "items": [
                                                {
                                                    "entity": "script.goodnight",
                                                    "type": "script",
                                                    "confirm": bad_confirm,
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            )


def test_compile_sparkline_defaults_for_sensor_and_statistics_graph():
    """Built-in sensor line graphs and statistics-graph cards compile with sparkline defaults."""
    config = {
        "views": [
            {
                "title": "Energy",
                "path": "energy",
                "sections": [
                    {
                        "title": "Solar",
                        "cards": [
                            {"type": "sensor", "entity": "sensor.solar_power", "name": "Solar", "graph": "line"},
                            {"type": "sensor", "entity": "sensor.temp_plain", "graph": "none"},
                            {"type": "sensor", "entity": "sensor.temp_default"},
                            {
                                "type": "statistics-graph",
                                "period": "day",
                                "entities": ["sensor.daily_kwh", {"entity": "sensor.export_kwh", "name": "Export"}],
                            },
                            {
                                "type": "statistics-graph",
                                "period": "hour",
                                "stat_types": ["change"],
                                "entities": ["sensor.hourly_change_kwh"],
                            },
                            {
                                "type": "statistics-graph",
                                "period": "hour",
                                "stat_types": ["mean"],
                                "entities": ["sensor.grid_power", "light.kitchen"],
                            },
                        ],
                    }
                ],
            }
        ]
    }

    result = compile_lovelace_dashboard(config)
    assert result["layout"] is not None
    assert LAYOUT_SCHEMA(result["layout"]) == result["layout"]
    assert result["tiles"] == [
        {"entity": "sensor.solar_power", "type": "sensor", "name": "Solar", "sparkline": "hourly_line"},
        {"entity": "sensor.temp_plain", "type": "sensor"},
        {"entity": "sensor.temp_default", "type": "sensor"},
        {"entity": "sensor.daily_kwh", "type": "sensor", "sparkline": "daily_bars"},
        {"entity": "sensor.export_kwh", "type": "sensor", "name": "Export", "sparkline": "daily_bars"},
        {"entity": "sensor.hourly_change_kwh", "type": "sensor", "sparkline": "daily_bars"},
        {"entity": "sensor.grid_power", "type": "sensor", "sparkline": "hourly_line"},
        {"entity": "light.kitchen", "type": "light"},
    ]
    items = result["views"][0]["sections"][0]["groups"][0]["items"]
    assert items[0]["sparkline"] == "hourly_line"
    assert "sparkline" not in items[1]
    assert "sparkline" not in items[2]
    assert items[3]["sparkline"] == "daily_bars"
    assert items[4]["sparkline"] == "daily_bars"
    assert items[5]["sparkline"] == "daily_bars"
    assert items[6]["sparkline"] == "hourly_line"
    assert "sparkline" not in items[7]


def test_compile_duplicate_entity_merges_sparkline_and_resolve_tile_names_preserves_it(hass):
    """Duplicate sensor merges sparkline onto flat tile, and resolve_tile_names keeps sparkline intact."""
    from custom_components.flyscreen.layout import resolve_tile_names

    config = {
        "views": [
            {"title": "Home", "path": "home", "cards": [{"type": "tile", "entity": "sensor.power"}]},
            {
                "title": "Energy",
                "path": "energy",
                "cards": [{"type": "sensor", "entity": "sensor.power", "graph": "line"}],
            },
        ]
    }
    result = compile_lovelace_dashboard(config)
    assert result["tiles"] == [{"entity": "sensor.power", "type": "sensor", "sparkline": "hourly_line"}]
    assert "sparkline" not in result["views"][0]["sections"][0]["groups"][0]["items"][0]
    assert result["views"][1]["sections"][0]["groups"][0]["items"][0]["sparkline"] == "hourly_line"

    hass.states.async_set("sensor.power", "420", {"friendly_name": "House Power"})
    resolved = resolve_tile_names(hass, result["layout"])
    assert resolved["tiles"][0]["name"] == "House Power"
    assert resolved["tiles"][0]["sparkline"] == "hourly_line"
    assert resolved["views"][1]["sections"][0]["groups"][0]["items"][0]["name"] == "House Power"
    assert resolved["views"][1]["sections"][0]["groups"][0]["items"][0]["sparkline"] == "hourly_line"


def test_layout_schema_validates_sparkline():
    """TILE_SCHEMA and VIEW_ITEM_SCHEMA accept valid sparkline types and reject unknown values."""
    import voluptuous as vol

    valid = LAYOUT_SCHEMA(
        {
            "version": 1,
            "theme": "minimal",
            "tiles": [{"entity": "sensor.power", "type": "sensor", "sparkline": "hourly_line"}],
            "views": [
                {
                    "path": "home",
                    "title": "Home",
                    "sections": [
                        {
                            "title": "",
                            "groups": [
                                {
                                    "heading": "Energy",
                                    "items": [{"entity": "sensor.power", "type": "sensor", "sparkline": "daily_bars"}],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )
    assert valid["tiles"][0]["sparkline"] == "hourly_line"
    assert valid["views"][0]["sections"][0]["groups"][0]["items"][0]["sparkline"] == "daily_bars"

    for bad in ("weekly", "", True, 123):
        with pytest.raises(vol.Invalid):
            LAYOUT_SCHEMA(
                {
                    "version": 1,
                    "theme": "minimal",
                    "tiles": [{"entity": "sensor.power", "type": "sensor", "sparkline": bad}],
                }
            )
        with pytest.raises(vol.Invalid):
            LAYOUT_SCHEMA(
                {
                    "version": 1,
                    "theme": "minimal",
                    "tiles": [{"entity": "sensor.power", "type": "sensor"}],
                    "views": [
                        {
                            "path": "home",
                            "title": "Home",
                            "sections": [
                                {
                                    "title": "",
                                    "groups": [
                                        {
                                            "heading": "Energy",
                                            "items": [{"entity": "sensor.power", "type": "sensor", "sparkline": bad}],
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            )


async def test_async_load_lovelace_dashboard_auto_generated_and_migrated_default(hass):
    """Auto-generated storage Overview raises dashboard_auto_generated; migrated 'lovelace' resolves for None."""
    from homeassistant.components.lovelace.const import ConfigNotFound

    class AutoGenDashboard:
        mode = "storage"

        async def async_load(self, force=False):
            raise ConfigNotFound

    class MissingYamlDashboard:
        mode = "yaml"

        async def async_load(self, force=False):
            raise ConfigNotFound

    class NamedDefaultDashboard:
        mode = "storage"

        async def async_load(self, force=False):
            return {"views": [{"title": "Migrated Overview"}]}

    hass.data[LOVELACE_DATA] = SimpleNamespace(
        dashboards={None: AutoGenDashboard(), "yaml-missing": MissingYamlDashboard()}
    )

    with pytest.raises(ValueError, match="dashboard_auto_generated"):
        await async_load_lovelace_dashboard(hass, None, force=True)

    with pytest.raises(ValueError, match="dashboard_load_failed"):
        await async_load_lovelace_dashboard(hass, "yaml-missing", force=True)

    # When HA has migrated default Overview to url_path='lovelace', url_path=None resolves to it
    hass.data[LOVELACE_DATA] = SimpleNamespace(
        dashboards={None: AutoGenDashboard(), "lovelace": NamedDefaultDashboard()}
    )
    loaded = await async_load_lovelace_dashboard(hass, None, force=True)
    assert loaded == {"views": [{"title": "Migrated Overview"}]}

    # Strategy-only dashboard without static views raises dashboard_strategy_only
    class StrategyDashboard:
        mode = "storage"

        async def async_load(self, force=False):
            return {"strategy": {"type": "map"}}

    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"map": StrategyDashboard()})
    with pytest.raises(ValueError, match="dashboard_strategy_only"):
        await async_load_lovelace_dashboard(hass, "map", force=True)


def test_compile_strategy_only_dashboard_warns():
    """A strategy-only dashboard without static views records a clear warning."""
    result = compile_lovelace_dashboard({"strategy": {"type": "map"}})
    assert result["layout"] is None
    assert result["tiles"] == []
    assert any("strategy" in w and "map" in w for w in result["diagnostics"]["warnings"])


def test_compile_camera_and_alarm_control_panel_status_domains():
    """Camera and alarm_control_panel cards compile as supported read-only status tiles."""
    config = {
        "views": [
            {
                "path": "home",
                "title": "Home",
                "sections": [
                    {
                        "type": "grid",
                        "cards": [
                            {"type": "heading", "heading": "Needs attention"},
                            {
                                "type": "tile",
                                "entity": "camera.front_door",
                                "name": "Front door offline",
                                "visibility": [
                                    {"condition": "state", "entity": "camera.front_door", "state": "unavailable"}
                                ],
                            },
                            {
                                "type": "tile",
                                "entity": "alarm_control_panel.nvr",
                                "name": "NVR offline",
                                "visibility": [
                                    {
                                        "condition": "state",
                                        "entity": "alarm_control_panel.nvr",
                                        "state": "unavailable",
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        ]
    }
    state_getter = _make_state_getter(
        {
            "camera.front_door": "unavailable",
            "alarm_control_panel.nvr": "unavailable",
        }
    )
    result = compile_lovelace_dashboard(config, state_getter=state_getter)
    assert [t["entity"] for t in result["tiles"]] == ["camera.front_door", "alarm_control_panel.nvr"]
    assert [t["type"] for t in result["tiles"]] == ["camera", "alarm_control_panel"]
    assert result["diagnostics"]["skipped_entities"] == []


def test_compile_executable_tap_actions_and_reject_unsafe():
    """Safe perform-action/call-service tap_actions compile as executable; unsafe ones warn and fail closed."""
    config = {
        "views": [
            {
                "path": "home",
                "title": "Home",
                "sections": [
                    {
                        "type": "grid",
                        "cards": [
                            {
                                "type": "tile",
                                "entity": "climate.living",
                                "name": "Living",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "script.living_heating",
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "binary_sensor.upstairs_heating",
                                "name": "Upstairs",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "script.turn_on",
                                    "target": {"entity_id": "script.upstairs_heating_on"},
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "climate.heat_pump",
                                "name": "All off",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "climate.turn_off",
                                    "target": {"entity_id": ["climate.heat_pump", "climate.living"]},
                                    "confirmation": True,
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "switch.legacy",
                                "tap_action": {
                                    "action": "call-service",
                                    "service": "script.turn_on",
                                    "service_data": {"entity_id": "script.goodnight"},
                                },
                            },
                            # Unsafe / disallowed tap actions must not become executable
                            {
                                "type": "tile",
                                "entity": "sensor.bad_shell",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "shell_command.reboot",
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.bad_reload",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "script.reload",
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.bad_area",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "climate.turn_off",
                                    "target": {"area_id": "living_room"},
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.bad_wildcard",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "light.turn_off",
                                    "target": {"entity_id": "all"},
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.bad_mismatch",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "climate.turn_off",
                                    "target": {"entity_id": "light.sofa"},
                                },
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.bad_conflict",
                                "tap_action": {
                                    "action": "perform-action",
                                    "perform_action": "script.turn_on",
                                    "data": {"entity_id": "script.a"},
                                    "target": {"entity_id": "script.b"},
                                },
                            },
                        ],
                    }
                ],
            }
        ]
    }
    result = compile_lovelace_dashboard(config)
    by_entity = {t["entity"]: t for t in result["tiles"]}

    # Climate with executable tap_action defaults to compact 1-col (no forced span=2)
    assert "span" not in by_entity["climate.living"]
    assert by_entity["climate.living"]["tap_action"]["executable"] is True
    assert by_entity["climate.living"]["tap_action"]["perform_action"] == "script.living_heating"

    assert by_entity["binary_sensor.upstairs_heating"]["tap_action"]["executable"] is True
    assert by_entity["binary_sensor.upstairs_heating"]["tap_action"]["data"] == {
        "entity_id": "script.upstairs_heating_on"
    }

    assert by_entity["climate.heat_pump"]["confirm"] is True
    assert by_entity["climate.heat_pump"]["tap_action"]["executable"] is True
    assert by_entity["climate.heat_pump"]["tap_action"]["data"] == {
        "entity_id": ["climate.heat_pump", "climate.living"]
    }

    assert by_entity["switch.legacy"]["tap_action"]["executable"] is True
    assert by_entity["switch.legacy"]["tap_action"]["data"] == {"entity_id": "script.goodnight"}

    # Unsafe tap actions are NOT marked executable on tiles or view items and produce warnings
    for bad_eid in (
        "sensor.bad_shell",
        "sensor.bad_reload",
        "sensor.bad_area",
        "sensor.bad_wildcard",
        "sensor.bad_mismatch",
        "sensor.bad_conflict",
    ):
        assert "tap_action" not in by_entity[bad_eid]
    warnings = result["diagnostics"]["warnings"]
    assert any("shell_command.reboot" in w for w in warnings)
    assert any("script.reload" in w for w in warnings)
    assert any("climate.turn_off" in w for w in warnings)
    assert any("light.turn_off" in w for w in warnings)


def test_view_badges_become_chips_above_the_first_section():
    """Dashboard badges compile to a chip row, honouring visibility."""
    hidden = {"condition": "state", "entity": "input_boolean.guest", "state": "on"}
    config = {
        "views": [
            {
                "badges": [
                    "cover.study",
                    {"type": "entity", "entity": "cover.kitchen", "name": "Kitchen"},
                    {"type": "entity", "entity": "cover.guest", "visibility": [hidden]},
                ],
                "sections": [{"type": "grid", "cards": [{"type": "tile", "entity": "light.hall"}]}],
            }
        ]
    }

    result = compile_lovelace_dashboard(config, state_getter=_make_state_getter({"input_boolean.guest": "off"}))

    chips, tiles = result["views"][0]["sections"][0]["groups"]
    assert chips["layout"] == "chips"
    assert [item["entity"] for item in chips["items"]] == ["cover.study", "cover.kitchen"]
    assert chips["items"][1]["name"] == "Kitchen"
    assert [item["entity"] for item in tiles["items"]] == ["light.hall"]
    assert "cover.study" in result["allowed_entities"]
    assert "input_boolean.guest" in result["condition_entities"]


def test_a_view_with_only_badges_still_compiles():
    """Badges need no sections or cards to be shown."""
    result = compile_lovelace_dashboard({"views": [{"badges": ["cover.study"]}]})

    assert result["views"][0]["sections"][0]["groups"][0]["layout"] == "chips"


def test_badges_split_by_a_heading_stay_in_one_row():
    """A heading among the badges does not drop the ones after it."""
    badges = ["cover.study", {"type": "heading", "heading": "Blinds"}, "cover.kitchen"]

    result = compile_lovelace_dashboard({"views": [{"badges": badges}]})

    (chips,) = result["views"][0]["sections"][0]["groups"]
    assert [item["entity"] for item in chips["items"]] == ["cover.study", "cover.kitchen"]


def test_badges_cannot_push_cards_past_the_tile_limit():
    """Cards claim the tile limit first; a badge repeating a card costs nothing."""
    config = {
        "views": [
            {
                "badges": ["cover.study", "light.hall"],
                "cards": [{"type": "tile", "entity": "light.hall"}],
            }
        ]
    }

    result = compile_lovelace_dashboard(config, max_tiles=1)

    assert [tile["entity"] for tile in result["tiles"]] == ["light.hall"]
    assert result["diagnostics"]["truncated_count"] == 1
    chips = result["views"][0]["sections"][0]["groups"][0]
    assert [item["entity"] for item in chips["items"]] == ["light.hall"]
