"""Tests for pluggable characters: storage, payload, services, WebSocket and built-ins."""

import json
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.core import Context

from custom_components.flyscreen.const import DOMAIN
from custom_components.flyscreen.overlay import (
    BUILT_IN_PAGE_TYPES,
    check_page_type_chrome44_compat,
    export_recipe,
    validate_custom_css,
)
from custom_components.flyscreen.packs import (
    CHARACTER,
    PackSourceError,
    apply_characters,
    delete_pack,
    load_catalog,
    read_pack,
    save_pack,
)

EXAMPLES = Path(__file__).parents[2] / "examples" / "page_types"


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Home Assistant integration tests leave harmless internal timers."""
    return True


def test_builtin_characters_load_and_are_protected(tmp_path):
    """Ninja and dollhouse ship valid, scoped to their own class, and cannot be changed."""
    catalog = load_catalog(tmp_path, CHARACTER)
    assert sorted(catalog) == ["dollhouse", "ninja"]
    for pack_id, pack in catalog.items():
        assert pack["builtin"] is True
        assert f".character-{pack_id}" in pack["css"]
        assert check_page_type_chrome44_compat("window.Flyscreen.registerPageType('x', {});", pack["css"]) == []
    with pytest.raises(vol.Invalid, match="Built-in"):
        save_pack(tmp_path, CHARACTER, "ninja", name="Mine")
    with pytest.raises(vol.Invalid, match="Built-in"):
        delete_pack(tmp_path, CHARACTER, "ninja")


def test_custom_character_round_trip_and_guards(tmp_path):
    """A saved character is listed, versioned, validated and deletable."""
    data = json.dumps({"accent": "#00aa88", "words": {"title": "{name}'s ship"}, "ranks": ["Cadet"]})
    assert (
        save_pack(tmp_path, CHARACTER, "space", name="Space", data=data, css="body .character-space { color: red; }")[
            "version"
        ]
        == 1
    )
    assert save_pack(tmp_path, CHARACTER, "space", name="Space 2", data=data)["version"] == 2
    pack = read_pack(tmp_path, CHARACTER, "space")
    assert (pack["name"], pack["css"], pack["ranks"]) == ("Space 2", "", ["Cadet"])

    for bad in (
        {"css": "@import 'https://example.com/a.css';"},
        {"css": "body { background: url(https://example.com/a.png); }"},
        {"data": {"accent": "red"}},
        {"data": {"script": "alert(1)"}},
        {"data": {"id": "other"}},
        {"data": "[]"},
    ):
        with pytest.raises(vol.Invalid):
            save_pack(tmp_path, CHARACTER, "bad", name="Bad", **bad)
    with pytest.raises(vol.Invalid):
        save_pack(tmp_path, CHARACTER, "../escape", name="Bad")

    assert delete_pack(tmp_path, CHARACTER, "space") is True
    with pytest.raises(PackSourceError):
        read_pack(tmp_path, CHARACTER, "space")


def test_apply_characters_only_touches_custom_pages_that_name_one(tmp_path):
    """Views get the character's data, and only the CSS in use is returned once."""
    views = [
        {"path": "a", "page_type": "w", "config": {"character": "ninja"}},
        {"path": "b", "page_type": "w", "config": {"character": "ninja"}},
        {"path": "c", "page_type": "w", "config": {"character": "nobody"}},
        {"path": "d", "sections": []},
    ]
    result, css = apply_characters(views, load_catalog(tmp_path, CHARACTER))
    assert result[0]["character"]["words"]["title"] == "{name}'s dojo"
    assert "css" not in result[0]["character"]
    assert result[2] == views[2] and result[3] == views[3]
    assert "character" not in views[0]
    assert css.count("/* ninja:") == 1
    assert "dollhouse" not in css


def test_apply_characters_gives_the_panel_character_to_views_that_name_none(tmp_path):
    """A view's own character wins, and the panel's CSS is returned even with no page type view."""
    catalog = load_catalog(tmp_path, CHARACTER)
    views = [{"page_type": "w", "config": {}}, {"page_type": "w", "config": {"character": "ninja"}}]
    result, css = apply_characters(views, catalog, "dollhouse")
    assert [view["character"]["id"] for view in result] == ["dollhouse", "ninja"]
    assert "/* dollhouse:" in css and "/* ninja:" in css
    assert "/* dollhouse:" in apply_characters([], catalog, "dollhouse")[1]
    empty = [{"page_type": "w", "config": {"character": None}}]
    assert apply_characters(empty, catalog, "dollhouse")[0][0]["character"]["id"] == "dollhouse"


async def test_panel_character_setting(hass, entry):
    """Choosing a character sends it, and its CSS, to the panel's screens."""
    panel = entry.runtime_data
    assert panel.settings["character"] == "none"
    assert "character" not in panel.welcome_payload()["layout"]
    assert panel.character_options == ["none", "dollhouse", "ninja"]

    panel.async_update_settings(character="ninja")
    welcome = panel.welcome_payload()
    assert welcome["layout"]["character"] == "ninja"
    assert ".character-ninja" in welcome["page_type_css"]
    assert ".character-ninja" in panel.default_character_css()


async def test_preview_sets_and_lists_characters(hass, entry, hass_ws_client):
    """The preview page's picker sets an installed character and refuses any other."""
    client = await hass_ws_client(hass)
    message = {"type": "flyscreen/set_appearance", "entry_id": entry.entry_id}
    await client.send_json_auto_id({**message, "character": "ninja"})
    result = (await client.receive_json())["result"]
    assert result["settings"]["character"] == "ninja"
    assert [item["id"] for item in result["available_characters"]] == ["dollhouse", "ninja"]

    await client.send_json_auto_id({**message, "character": "nobody"})
    assert (await client.receive_json())["error"]["code"] == "unknown_character"


async def test_character_services_and_ws(hass, entry, tmp_path, hass_ws_client, hass_admin_user):
    """An admin can save, list and delete characters by service and WebSocket."""
    hass.config.config_dir = str(tmp_path)
    admin = Context(user_id=hass_admin_user.id)
    saved = await hass.services.async_call(
        DOMAIN, "save_character", {"id": "space", "name": "Space"}, blocking=True, return_response=True, context=admin
    )
    assert saved["reloaded_panels"] == [entry.entry_id]
    listed = await hass.services.async_call(
        DOMAIN, "list_characters", {}, blocking=True, return_response=True, context=admin
    )
    assert [item["id"] for item in listed["characters"]] == ["dollhouse", "ninja", "space"]

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "flyscreen/get_pack", "kind": "character", "pack_id": "space"})
    assert (await client.receive_json())["result"]["name"] == "Space"
    await client.send_json_auto_id(
        {"type": "flyscreen/save_pack", "kind": "character", "pack_id": "ninja", "name": "x"}
    )
    assert (await client.receive_json())["error"]["code"] == "invalid_pack"
    await client.send_json_auto_id({"type": "flyscreen/delete_pack", "kind": "character", "pack_id": "space"})
    assert (await client.receive_json())["result"]["deleted"] is True


def test_example_page_type_is_chrome44_safe():
    """The shipped example passes the same checks as an installed page type."""
    js = (EXAMPLES / "star-chart.js").read_text(encoding="utf-8")
    css = (EXAMPLES / "star-chart.css").read_text(encoding="utf-8")
    assert validate_custom_css(css)[0] is not None
    assert check_page_type_chrome44_compat(js, css) == []


def test_built_in_page_types_are_chrome44_safe():
    """Built-in page types reach the old tablet WebView too."""
    for path in BUILT_IN_PAGE_TYPES.glob("*.js"):
        css = path.with_suffix(".css").read_text(encoding="utf-8")
        assert validate_custom_css(css)[0] is not None
        assert check_page_type_chrome44_compat(path.read_text(encoding="utf-8"), css) == []


def test_recipe_keeps_builtin_character_ids_only():
    """A shared recipe keeps a built-in character but redacts a household's own."""
    overlay = {
        "version": 1,
        "custom_pages": [
            {"path": "a", "title": "A", "page_type": "w", "config": {"character": "ninja", "name": "Sky"}},
            {"path": "b", "title": "B", "page_type": "w", "config": {"character": "our-dog"}},
        ],
    }
    recipe = export_recipe({"layout": {"version": 1, "tiles": []}}, overlay)["yaml"]
    assert "ninja" in recipe
    assert "our-dog" not in recipe and "Sky" not in recipe


def test_character_css_cannot_reach_outside_its_own_view(tmp_path):
    """Selectors that could restyle other views or the panel are refused."""
    for css in (
        "body .fs-card { display: none; }",
        "body .character-space, body .view-nav { color: red; }",
        "body .character-spaceship { color: red; }",
        "body .character-space ~ * { color: red; }",
        "@media (max-width: 600px) { .tile { color: red; } }",
    ):
        with pytest.raises(vol.Invalid, match="must start with"):
            save_pack(tmp_path, CHARACTER, "space", name="Space", css=css)
    ok = (
        '/* { */ body.theme-comic .character-space .fs-title::after { content: "}"; }\n'
        "@keyframes drift { from { opacity: 0; } to { opacity: 1; } }\n"
        "@media (max-width: 600px) { .character-space { color: red; } }"
    )
    assert save_pack(tmp_path, CHARACTER, "space", name="Space", css=ok)["version"] == 1
