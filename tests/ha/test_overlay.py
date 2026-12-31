"""Unit tests for the pure overlay engine, CSS sanitizer, and recipe exporter."""

import copy
from pathlib import Path

import pytest
import voluptuous as vol
import yaml

from custom_components.flyscreen.compiler import compile_lovelace_dashboard
from custom_components.flyscreen.const import MAX_CUSTOM_CSS_BYTES
from custom_components.flyscreen.overlay import (
    MAX_OVERLAY_YAML_BYTES,
    OVERLAY_SCHEMA,
    apply_overlay,
    export_recipe,
    load_overlay_sync,
    overlay_candidate_paths,
    validate_custom_css,
)


def _sample_compiled() -> dict:
    """Compile a multi-section Lovelace dashboard matching real wall-panel structure."""
    dashboard = {
        "views": [
            {
                "path": "Home",
                "title": "Family Room",
                "max_columns": 3,
                "sections": [
                    {
                        "title": "Living Room",
                        "cards": [
                            {"type": "heading", "heading": "Blinds"},
                            {
                                "type": "tile",
                                "entity": "cover.living_blinds",
                                "name": "Living Blinds",
                                "tap_action": {"action": "toggle", "confirmation": True},
                            },
                            {"type": "tile", "entity": "light.sofa_lamp", "name": "Sofa Lamp"},
                        ],
                    },
                    {
                        "title": "Energy",
                        "cards": [
                            {
                                "type": "sensor",
                                "entity": "sensor.electricity_cost_this_month",
                                "name": "Grid Cost",
                                "graph": "line",
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.solar_power",
                                "name": "Solar Power",
                            },
                        ],
                    },
                ],
            },
            {
                "path": "alerts",
                "title": "Security Alerts",
                "sections": [
                    {
                        "title": "Doors",
                        "cards": [
                            {"type": "tile", "entity": "binary_sensor.front_door", "name": "Front Door"},
                        ],
                    }
                ],
            },
        ]
    }
    return compile_lovelace_dashboard(dashboard)


def test_overlay_schema_accepts_full_valid_document():
    """A full overlay document with every supported field validates cleanly."""
    doc = {
        "version": 1,
        "theme": "comic",
        "css": "custom.css",
        "defaults": {"confirm_style": "double_tap"},
        "views": {"home": {"max_columns": 2}},
        "sections": {
            "Blinds": {
                "layout": "chips",
                "style": "alert",
                "sparkline": "hourly_line",
                "confirm": True,
            }
        },
        "entities": {
            "sensor.electricity_cost_this_month": {
                "sparkline": "daily_bars",
                "style": "alert",
                "confirm": True,
                "span": 2,
                "name": "Monthly cost",
            }
        },
    }
    validated = OVERLAY_SCHEMA(doc)
    assert validated["version"] == 1
    assert validated["theme"] == "comic"
    assert validated["views"]["home"]["max_columns"] == 2
    assert validated["entities"]["sensor.electricity_cost_this_month"]["name"] == "Monthly cost"


@pytest.mark.parametrize(
    "bad_doc",
    [
        {"version": 2},
        {"version": True},
        {"version": 1, "token": "secret-token"},
        {"version": 1, "pairing_key": "abc123"},
        {"version": 1, "key_hash": "deadbeef"},
        {"version": 1, "unknown_key": 1},
        {"version": 1, "theme": "Bad Theme!"},
        {"version": 1, "css": "   "},
        {"version": 1, "defaults": {"confirm_style": "always"}},
        {"version": 1, "defaults": {"secret": "x"}},
        {"version": 1, "views": {"home": {"max_columns": 5}}},
        {"version": 1, "views": {"home": {"max_columns": True}}},
        {"version": 1, "views": {"Home": {"max_columns": 2}, "home": {"max_columns": 3}}},
        {"version": 1, "sections": {"Blinds": {"layout": "grid"}}},
        {"version": 1, "sections": {"Blinds": {"style": "danger"}}},
        {"version": 1, "sections": {"Blinds": {"confirm": "yes"}}},
        {"version": 1, "sections": {"Blinds": {"extra": True}}},
        {"version": 1, "entities": {"not_an_entity": {"span": 2}}},
        {"version": 1, "entities": {"light.sofa": {"span": 3}}},
        {"version": 1, "entities": {"light.sofa": {"span": False}}},
        {"version": 1, "entities": {"light.sofa": {"name": "   "}}},
        {"version": 1, "entities": {"light.sofa": {"name": "x" * 81}}},
        {"version": 1, "entities": {"light.sofa": {"api_key": "nope"}}},
    ],
)
def test_overlay_schema_rejects_secrets_unknown_keys_and_bad_values(bad_doc):
    """Strict schema rejects secrets, unknown keys, booleans as ints, and out-of-range values."""
    with pytest.raises(vol.Invalid):
        OVERLAY_SCHEMA(bad_doc)


def test_overlay_candidate_paths():
    """Candidate paths include unique_id.yaml only for safe IDs, falling back to overlay.yaml."""
    cfg = Path("/config")
    assert overlay_candidate_paths(cfg, "tablet_1-a") == [
        Path("/config/flyscreen/tablet_1-a.yaml"),
        Path("/config/flyscreen/overlay.yaml"),
    ]
    assert overlay_candidate_paths(cfg, None) == [Path("/config/flyscreen/overlay.yaml")]
    assert overlay_candidate_paths(cfg, "") == [Path("/config/flyscreen/overlay.yaml")]
    assert overlay_candidate_paths(cfg, "../escape") == [Path("/config/flyscreen/overlay.yaml")]
    assert overlay_candidate_paths(cfg, "panel.1") == [Path("/config/flyscreen/overlay.yaml")]
    assert overlay_candidate_paths(cfg, "overlay") == [Path("/config/flyscreen/overlay.yaml")]


def test_load_overlay_sync_missing_is_clean_noop(tmp_path):
    """Missing overlay files return a clean no-op with zero warnings."""
    base = tmp_path / "flyscreen"
    result = load_overlay_sync(overlay_candidate_paths(tmp_path, "panel1"), base)
    assert result == {"overlay": None, "path": None, "custom_css": "", "warnings": []}


def test_load_overlay_sync_bad_yaml_and_bad_schema(tmp_path):
    """Malformed YAML and invalid schemas produce warnings and overlay=None."""
    base = tmp_path / "flyscreen"
    base.mkdir()
    overlay_path = base / "overlay.yaml"

    overlay_path.write_text("version: [unclosed", encoding="utf-8")
    bad_yaml = load_overlay_sync([overlay_path], base)
    assert bad_yaml["overlay"] is None
    assert bad_yaml["path"] == str(overlay_path)
    assert bad_yaml["custom_css"] == ""
    assert len(bad_yaml["warnings"]) == 1

    overlay_path.write_text("version: 1\nsecret_token: hunter2\n", encoding="utf-8")
    bad_schema = load_overlay_sync([overlay_path], base)
    assert bad_schema["overlay"] is None
    assert bad_schema["path"] == str(overlay_path)
    assert len(bad_schema["warnings"]) == 1


def test_load_overlay_sync_loads_valid_css_and_blocks_escapes(tmp_path):
    """Valid CSS loads cleanly; traversal, non-.css, symlink escapes, bad UTF-8, and oversized files are blocked."""
    base = tmp_path / "flyscreen"
    base.mkdir()
    outside = tmp_path / "outside.css"
    outside.write_text(".tile { color: red; }\n", encoding="utf-8")

    # Valid CSS
    (base / "custom.css").write_text(
        ".tile { background-image: url('/flyscreen/bg.png'); }\n",
        encoding="utf-8",
    )
    overlay_path = base / "panel1.yaml"
    overlay_path.write_text("version: 1\ncss: custom.css\n", encoding="utf-8")
    loaded = load_overlay_sync([overlay_path], base)
    assert loaded["overlay"] == {"version": 1, "css": "custom.css"}
    assert loaded["custom_css"] == ".tile { background-image: url('/flyscreen/bg.png'); }\n"
    assert loaded["warnings"] == []

    # Traversal via ..
    overlay_path.write_text("version: 1\ncss: ../outside.css\n", encoding="utf-8")
    res = load_overlay_sync([overlay_path], base)
    assert res["overlay"] is not None
    assert res["custom_css"] == ""
    assert res["warnings"]

    # Absolute path
    overlay_path.write_text(f"version: 1\ncss: {outside}\n", encoding="utf-8")
    res = load_overlay_sync([overlay_path], base)
    assert res["custom_css"] == ""
    assert res["warnings"]

    # Non-.css extension
    (base / "note.txt").write_text(".tile { color: blue; }", encoding="utf-8")
    overlay_path.write_text("version: 1\ncss: note.txt\n", encoding="utf-8")
    res = load_overlay_sync([overlay_path], base)
    assert res["custom_css"] == ""
    assert res["warnings"]

    # Symlink escape outside base_dir
    escape_link = base / "escape.css"
    escape_link.symlink_to(outside)
    overlay_path.write_text("version: 1\ncss: escape.css\n", encoding="utf-8")
    res = load_overlay_sync([overlay_path], base)
    assert res["custom_css"] == ""
    assert res["warnings"]

    # Invalid UTF-8
    (base / "badutf8.css").write_bytes(b"\xff\xfe\x00.tile {}")
    overlay_path.write_text("version: 1\ncss: badutf8.css\n", encoding="utf-8")
    res = load_overlay_sync([overlay_path], base)
    assert res["custom_css"] == ""
    assert res["warnings"]

    # Oversized CSS
    (base / "huge.css").write_text("a" * (MAX_CUSTOM_CSS_BYTES + 1), encoding="utf-8")
    overlay_path.write_text("version: 1\ncss: huge.css\n", encoding="utf-8")
    res = load_overlay_sync([overlay_path], base)
    assert res["custom_css"] == ""
    assert res["warnings"]

    # Oversized overlay YAML
    big_yaml = base / "big.yaml"
    big_yaml.write_text(
        "version: 1\n" + ("# " + "a" * 100 + "\n") * (MAX_OVERLAY_YAML_BYTES // 100 + 2), encoding="utf-8"
    )
    res = load_overlay_sync([big_yaml], base)
    assert res["overlay"] is None
    assert res["warnings"]

    # Symlinked overlay YAML escaping base_dir
    outside_yaml = tmp_path / "outside.yaml"
    outside_yaml.write_text("version: 1\ntheme: comic\n", encoding="utf-8")
    yaml_link = base / "link.yaml"
    yaml_link.symlink_to(outside_yaml)
    res = load_overlay_sync([yaml_link], base)
    assert res["overlay"] is None
    assert res["warnings"]


def test_validate_custom_css_accepts_safe_local_and_data_image_urls():
    """Safe CSS rules, local /flyscreen/ URLs, and inline SVG/PNG/WebP data URIs pass validation."""
    safe_css = """
    /* Custom wall panel styling */
    .tile.is-alert { border-color: #d93025; }
    .bg-local { background-image: url("/flyscreen/assets/paper.png"); }
    .bg-svg { background-image: url("data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg'></svg>"); }
    .bg-png { background-image: url('data:image/png;base64,iVBORw0KGgo='); }
    .bg-webp { background-image: url(data:image/webp;base64,UklGRh4AAABXRUJQ); }
    """
    validated, warnings = validate_custom_css(safe_css)
    assert validated == safe_css
    assert warnings == []


@pytest.mark.parametrize(
    "attack_css",
    [
        "@import url('/flyscreen/a.css');",
        "@IMPORT 'https://evil.example/a.css';",
        "@\\69mport 'https://evil.example/a.css';",
        "@\\69 mport url('/flyscreen/a.css');",
        "@im/*comment*/port 'a.css';",
        ".x { color: red; }</style><script>alert(1)</script>",
        "/* </style><script>alert(1)</script> */ .x { color: red; }",
        ".x { content: '<\\2f style>'; }",
        ".x { width: expression(alert(1)); }",
        ".x { width: ex/*x*/pression (alert(1)); }",
        ".x { width: \\65xpression(1); }",
        ".x { -moz-binding: url('/flyscreen/x.xml'); }",
        ".x { behavior: url('/flyscreen/x.htc'); }",
        ".x { behavior : url('/flyscreen/x.htc'); }",
        ".x { background: url(https://evil.example/t.png); }",
        ".x { background: url('http://evil.example/t.png'); }",
        ".x { background: url(//evil.example/t.png); }",
        ".x { background: url(/flyscreen/../secrets.yaml); }",
        ".x { background: url(/flyscreen//evil.png); }",
        ".x { background: url(/flyscreen/%2e%2e/secrets.yaml); }",
        ".x { background: url(/local/other.png); }",
        ".x { background: \\75rl('https://evil.example/t.png'); }",
        ".x { background: url('https:\\2f\\2fevil.example/t.png'); }",
        ".x { background: url(data:text/html,<script>alert(1)</script>); }",
        ".x { background: url(data:image/jpeg;base64,AAAA); }",
        ".x { background: url(javascript:alert(1)); }",
        ".x { background: image-set('https://evil.example/x.png' 1x); }",
        ".x { background: -webkit-image-set('https://evil.example/x.png' 1x); }",
        ".x { background: image('https://evil.example/x.png'); }",
        ".x { background: cross-fade('https://evil.example/a.png', 'https://evil.example/b.png'); }",
        "@font-face { src: src('https://evil.example/font.woff2'); }",
        "@namespace svg 'http://www.w3.org/2000/svg';",
        ".x { background: url(); }",
        ".x { background: url('/flyscreen/unclosed.png; }",
        ".x { color: red; }\x00",
        "a" * (MAX_CUSTOM_CSS_BYTES + 1),
    ],
)
def test_validate_custom_css_rejects_attacks_and_obfuscations(attack_css):
    """Forbidden CSS constructs, escape obfuscations, and unsafe URLs are rejected."""
    validated, warnings = validate_custom_css(attack_css)
    assert validated is None
    assert warnings


def test_apply_overlay_precedence_matching_and_no_allowlist_widening():
    """Overlay follows 4f -> defaults -> views -> sections -> entities without mutating or widening allowlist."""
    compiled = _sample_compiled()
    original_snapshot = copy.deepcopy(compiled)

    overlay = OVERLAY_SCHEMA(
        {
            "version": 1,
            "theme": "comic",
            "defaults": {"confirm_style": "off"},
            "views": {
                "  home  ": {"max_columns": 2},
                "missing_view": {"max_columns": 1},
            },
            "sections": {
                "blinds": {
                    "layout": "chips",
                    "style": "alert",
                    "sparkline": "hourly_line",
                    "confirm": True,
                },
                "Energy": {
                    "sparkline": "daily_bars",
                },
                "Nonexistent Section": {"layout": "chips"},
            },
            "entities": {
                "light.sofa_lamp": {
                    "style": "default",
                    "confirm": False,
                    "span": 2,
                    "name": "Main Sofa",
                },
                "sensor.electricity_cost_this_month": {
                    "sparkline": "none",
                    "style": "alert",
                    "name": "Monthly Cost",
                },
                "sensor.solar_power": {
                    "sparkline": "hourly_line",
                },
                "switch.not_on_dashboard": {
                    "style": "alert",
                    "confirm": True,
                },
            },
        }
    )

    applied = apply_overlay(compiled, overlay)

    # Non-mutating
    assert compiled == original_snapshot

    # Never widens allowlist or adds uncompiled entities
    assert applied["allowed_entities"] == original_snapshot["allowed_entities"]
    assert "switch.not_on_dashboard" not in applied["allowed_entities"]
    assert all(t["entity"] != "switch.not_on_dashboard" for t in applied["tiles"])

    # Theme & view max_columns
    assert applied["layout"]["theme"] == "comic"
    home_view = applied["views"][0]
    assert home_view["max_columns"] == 2

    # Blinds group: chips layout, group alert style; cover keeps confirm=True & style=alert (no sparkline on cover!)
    blinds_group = home_view["sections"][0]["groups"][0]
    assert blinds_group["layout"] == "chips"
    assert blinds_group["style"] == "alert"
    cover_item = blinds_group["items"][0]
    assert cover_item["entity"] == "cover.living_blinds"
    assert cover_item["style"] == "alert"
    assert cover_item["confirm"] is True
    assert "sparkline" not in cover_item

    # Entity override beats section rule on light.sofa_lamp
    sofa_item = blinds_group["items"][1]
    assert sofa_item["style"] == "default"
    assert "confirm" not in sofa_item
    assert sofa_item["span"] == 2
    assert sofa_item["name"] == "Main Sofa"

    # Energy section + entity sparkline overrides (including "none" removing 4f sparkline)
    energy_items = home_view["sections"][1]["groups"][0]["items"]
    cost_item = energy_items[0]
    assert "sparkline" not in cost_item
    assert cost_item["style"] == "alert"
    assert cost_item["name"] == "Monthly Cost"

    solar_item = energy_items[1]
    assert solar_item["sparkline"] == "hourly_line"

    # Flat tiles stay in sync with views
    tiles_by_id = {t["entity"]: t for t in applied["tiles"]}
    assert tiles_by_id["cover.living_blinds"]["style"] == "alert"
    assert tiles_by_id["cover.living_blinds"]["confirm"] is True
    assert "sparkline" not in tiles_by_id["cover.living_blinds"]
    assert tiles_by_id["light.sofa_lamp"]["style"] == "default"
    assert "confirm" not in tiles_by_id["light.sofa_lamp"]
    assert tiles_by_id["light.sofa_lamp"]["span"] == 2
    assert tiles_by_id["light.sofa_lamp"]["name"] == "Main Sofa"
    assert "sparkline" not in tiles_by_id["sensor.electricity_cost_this_month"]
    assert tiles_by_id["sensor.electricity_cost_this_month"]["style"] == "alert"
    assert tiles_by_id["sensor.solar_power"]["sparkline"] == "hourly_line"

    # Matched vs unmatched rules recorded accurately
    assert "theme: comic" in applied["matched_rules"]
    assert "defaults.confirm_style: off" in applied["matched_rules"]
    assert "view: home" in applied["matched_rules"]
    assert "section: blinds" in applied["matched_rules"]
    assert "section: Energy" in applied["matched_rules"]
    assert "entity: light.sofa_lamp" in applied["matched_rules"]
    assert "entity: sensor.electricity_cost_this_month" in applied["matched_rules"]
    assert "entity: sensor.solar_power" in applied["matched_rules"]

    assert "view: missing_view" in applied["unmatched_rules"]
    assert "section: Nonexistent Section" in applied["unmatched_rules"]
    assert "entity: switch.not_on_dashboard" in applied["unmatched_rules"]


def test_apply_overlay_defaults_confirm_style_off_clears_4f_confirmation():
    """defaults.confirm_style: off clears 4f HA confirmation unless re-enabled by section/entity."""
    compiled = _sample_compiled()
    assert compiled["tiles"][0]["confirm"] is True

    applied = apply_overlay(compiled, OVERLAY_SCHEMA({"version": 1, "defaults": {"confirm_style": "off"}}))
    assert "confirm" not in applied["tiles"][0]
    assert "confirm" not in applied["views"][0]["sections"][0]["groups"][0]["items"][0]


def test_apply_overlay_none_is_noop():
    """Passing overlay=None returns a deep copy with empty rule lists."""
    compiled = _sample_compiled()
    applied = apply_overlay(compiled, None)
    assert applied["layout"] == compiled["layout"]
    assert applied["matched_rules"] == []
    assert applied["unmatched_rules"] == []


def test_export_recipe_scrubs_all_personal_identifiers_consistently():
    """Exported recipe deterministically replaces entities, views, sections, headings, and names."""
    compiled = _sample_compiled()
    overlay = OVERLAY_SCHEMA(
        {
            "version": 1,
            "theme": "comic",
            "css": "mikes-house-secret.css",
            "views": {"home": {"max_columns": 2}, "private_office": {"max_columns": 1}},
            "sections": {"Blinds": {"layout": "chips"}, "Doors": {"style": "alert"}},
            "entities": {
                "sensor.electricity_cost_this_month": {
                    "sparkline": "daily_bars",
                    "name": "Mike Monthly Bill",
                },
                "light.sofa_lamp": {"name": "Mike Sofa"},
            },
        }
    )
    applied = apply_overlay(compiled, overlay)
    safe_css = ".tile.is-alert { border-color: #d93025; }"

    exported = export_recipe(applied, overlay, custom_css=safe_css)
    assert exported["warnings"] == []
    assert exported["custom_css"] == safe_css

    # Round-trip YAML parses cleanly and matches recipe dict
    parsed_yaml = yaml.safe_load(exported["yaml"])
    assert parsed_yaml == exported["recipe"]

    # Zero personal names, paths, entity IDs, or CSS filenames survive anywhere in the YAML
    yaml_text = exported["yaml"]
    for leaked in (
        "living_blinds",
        "sofa_lamp",
        "electricity_cost_this_month",
        "solar_power",
        "front_door",
        "Family Room",
        "Living Room",
        "Blinds",
        "Energy",
        "Security Alerts",
        "Doors",
        "Mike",
        "private_office",
        "mikes-house-secret",
        "home",
        "alerts",
    ):
        assert leaked not in yaml_text

    # Placeholders are deterministic and consistent across overlay and reference_dashboard
    ref_views = exported["recipe"]["reference_dashboard"]["views"]
    ov = exported["recipe"]["overlay"]
    assert ref_views[0]["path"] == "view_1"
    assert ref_views[0]["title"] == "View 1"
    assert "view_1" in ov["views"]
    assert ov["views"]["view_1"] == {"max_columns": 2}
    assert ov["css"] == "custom.css"

    # Section/group heading consistency between overlay and reference dashboard
    blinds_group_heading = ref_views[0]["sections"][0]["groups"][0]["heading"]
    assert blinds_group_heading in ov["sections"]
    assert ov["sections"][blinds_group_heading] == {"layout": "chips"}

    doors_section_title = ref_views[1]["sections"][0]["title"]
    assert doors_section_title in ov["sections"]
    assert ov["sections"][doors_section_title] == {"style": "alert"}

    # Entity IDs and name overrides follow <domain>.example_<domain>_<n> and Example <Domain> <n>
    assert "sensor.example_sensor_1" in ov["entities"]
    assert ov["entities"]["sensor.example_sensor_1"]["name"] == "Example Sensor 1"
    assert "light.example_light_1" in ov["entities"]
    assert ov["entities"]["light.example_light_1"]["name"] == "Example Light 1"

    # Re-running produces identical output
    exported_again = export_recipe(applied, overlay, custom_css=safe_css)
    assert exported_again == exported


def test_export_recipe_rejects_unsafe_custom_css():
    """Unsafe custom CSS is excluded from recipe export with warnings."""
    compiled = _sample_compiled()
    exported = export_recipe(compiled, None, custom_css="@import 'https://evil.example/a.css';")
    assert exported["custom_css"] == ""
    assert "css" not in exported["recipe"]["overlay"]
    assert exported["warnings"]


def test_export_recipe_scrubs_css_comments_entities_and_warns_on_names():
    """Exported CSS strips comments, replaces entity IDs, and warns if personal section/view names remain."""
    compiled = _sample_compiled()
    css = (
        "/* Mike's secret house styling */\n"
        '[data-entity="light.sofa_lamp"] { border-color: red; }\n'
        '.blinds-header::after { content: "Blinds"; }\n'
    )
    exported = export_recipe(compiled, None, custom_css=css)
    assert "Mike" not in exported["custom_css"]
    assert "sofa_lamp" not in exported["custom_css"]
    assert '[data-entity="light.example_light_1"]' in exported["custom_css"]
    assert any("personal view or section names" in w for w in exported["warnings"])


def test_apply_overlay_validates_non_layout_tiles_branch():
    """When compiled lacks a layout dict, apply_overlay still validates tiles/views with LAYOUT_SCHEMA."""
    compiled = {
        "layout": None,
        "tiles": [{"entity": "light.sofa", "type": "light"}],
        "views": [],
        "allowed_entities": ["light.sofa"],
        "condition_entities": [],
        "diagnostics": {"warnings": []},
    }
    overlay = OVERLAY_SCHEMA({"version": 1, "entities": {"light.sofa": {"name": "Sofa", "style": "alert"}}})
    applied = apply_overlay(compiled, overlay)
    assert applied["tiles"] == [{"entity": "light.sofa", "type": "light", "name": "Sofa", "style": "alert"}]

    # Invalid tile shape in non-layout branch is caught and discarded safely
    bad_compiled = {
        "layout": None,
        "tiles": [{"entity": "switch.fan", "type": "light"}],
        "views": [],
        "allowed_entities": ["switch.fan"],
        "condition_entities": [],
        "diagnostics": {"warnings": []},
    }
    discarded = apply_overlay(bad_compiled, OVERLAY_SCHEMA({"version": 1}))
    assert discarded["matched_rules"] == []
    assert any("discarded" in w for w in discarded["diagnostics"]["warnings"])
