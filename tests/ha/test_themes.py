"""Tests for pluggable user themes (storage, validation, services, WS, select, and live push)."""

import json
import re
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.flyscreen import packs as packs_mod
from custom_components.flyscreen.const import DOMAIN
from custom_components.flyscreen.services import (
    SERVICE_DELETE_THEME,
    SERVICE_GET_THEME,
    SERVICE_LIST_THEMES,
    SERVICE_SAVE_THEME,
    SERVICE_SET_OVERLAY,
)
from custom_components.flyscreen.themes import (
    FRONTEND_DIR,
    ThemeSourceError,
    delete_theme_sync,
    extract_builtin_theme_css,
    list_themes_sync,
    load_theme_catalog_sync,
    load_theme_sync,
    read_theme_source_sync,
    save_theme_sync,
)

from .conftest import KEY

HELLO = {"type": "hello", "protocol": 1, "key": KEY}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Home Assistant integration tests leave harmless internal timers."""
    return True


def test_builtin_themes_list_and_extract_css(tmp_path):
    """Built-in comic and minimal themes are listed with extracted read-only CSS."""
    base_dir = tmp_path / "flyscreen"
    listed = list_themes_sync(base_dir)
    ids = [t["id"] for t in listed]
    assert ids == ["comic", "minimal"]
    assert all(t["builtin"] is True for t in listed)

    comic = read_theme_source_sync(base_dir, "comic")
    assert comic["builtin"] is True
    assert comic["id"] == "comic"
    assert "body.theme-comic" in comic["css"]

    minimal = read_theme_source_sync(base_dir, "minimal")
    assert minimal["builtin"] is True
    assert "body.theme-minimal" in minimal["css"]
    assert extract_builtin_theme_css("unknown") == ""


def test_builtin_theme_rules_are_not_nested_in_at_rules():
    """extract_builtin_theme_css drops at-rule wrappers, so panel.css must not nest theme rules."""
    css = (FRONTEND_DIR / "panel.css").read_text(encoding="utf-8")
    nested = re.findall(r"@[^{};]*\{(?:[^{}]*\{[^{}]*\})*\s*\}", css)
    assert nested
    assert not [block for block in nested if "body.theme-" in block]


def test_custom_theme_crud_version_bump_and_art_slots(tmp_path):
    """Saving, reading, updating, listing, and deleting custom themes works atomically."""
    base_dir = tmp_path / "flyscreen"
    saved = save_theme_sync(
        base_dir,
        "ocean-breeze",
        name="Ocean Breeze",
        base="minimal",
        description="Cool coastal palette",
        css="body.theme-ocean-breeze { background: #0c1926; }",
        art_slots=[
            {
                "id": "corner-wave",
                "label": "Corner wave",
                "prompt": "Flat geometric ocean wave corner accent",
                "size": "512x512",
                "transparent": True,
            }
        ],
    )
    assert saved["id"] == "ocean-breeze"
    assert saved["version"] == 1
    assert saved["base"] == "minimal"
    assert saved["warnings"] == []
    assert len(saved["art_slots"]) == 1

    # Re-saving bumps version and accepts art_slots as JSON string.
    updated = save_theme_sync(
        base_dir,
        "ocean-breeze",
        name="Ocean Breeze v2",
        base="comic",
        css="body.theme-ocean-breeze { background: #0a2239; display: grid; gap: 8px; }",
        art_slots=json.dumps([{"id": "banner", "label": "Banner", "prompt": "Wave header"}]),
    )
    assert updated["version"] == 2
    assert updated["base"] == "comic"
    assert updated["warnings"]
    assert "display: grid" in updated["warnings"][0]
    assert "gap:" in updated["warnings"][0]

    listed = list_themes_sync(base_dir)
    assert [t["id"] for t in listed] == ["comic", "minimal", "ocean-breeze"]

    src = read_theme_source_sync(base_dir, "ocean-breeze")
    assert src["builtin"] is False
    assert src["name"] == "Ocean Breeze v2"
    assert src["base"] == "comic"
    assert "#0a2239" in src["css"]
    assert src["art_slots"][0]["id"] == "banner"

    catalog = load_theme_catalog_sync(base_dir)
    assert "ocean-breeze" in catalog
    assert catalog["comic"]["css"] == ""
    assert "#0a2239" in catalog["ocean-breeze"]["css"]

    assert delete_theme_sync(base_dir, "ocean-breeze") is True
    assert delete_theme_sync(base_dir, "ocean-breeze") is False
    assert load_theme_sync(base_dir, "ocean-breeze")["id"] == "minimal"
    with pytest.raises(ThemeSourceError) as err:
        read_theme_source_sync(base_dir, "ocean-breeze")
    assert err.value.code == "theme_not_found"


def test_custom_theme_validation_and_security_guards(tmp_path):
    """Built-in overwrite/delete, bad slugs, bad CSS, bad art_slots, and symlink escapes are rejected."""
    base_dir = tmp_path / "flyscreen"

    for builtin in ("comic", "minimal"):
        with pytest.raises(vol.Invalid, match="Built-in themes"):
            save_theme_sync(base_dir, builtin, name="Hijack", css="body {}")
        with pytest.raises(vol.Invalid, match="Built-in themes"):
            delete_theme_sync(base_dir, builtin)

    for bad_id in ("../escape", "Bad Name", "", "-leading", "a/b"):
        with pytest.raises(vol.Invalid):
            save_theme_sync(base_dir, bad_id, name="Bad", css="")
        with pytest.raises(ThemeSourceError) as err:
            read_theme_source_sync(base_dir, bad_id)
        assert err.value.code == "invalid_theme_id"

    # External URL / @import / </style rejected.
    with pytest.raises(vol.Invalid, match="@import"):
        save_theme_sync(base_dir, "bad-css", name="Bad", css='@import url("https://evil.example/a.css");')
    with pytest.raises(vol.Invalid, match="disallowed url"):
        save_theme_sync(base_dir, "bad-url", name="Bad", css="body { background: url(https://evil.example/a.png); }")
    with pytest.raises(vol.Invalid, match="</style"):
        save_theme_sync(base_dir, "bad-style", name="Bad", css="</style><script>alert(1)</script>")

    # Same-origin /flyscreen/art/... URL is allowed.
    ok = save_theme_sync(
        base_dir,
        "art-ready",
        name="Art Ready",
        css="body.theme-art-ready { background-image: url('/flyscreen/art/art-ready/bg.png'); }",
    )
    assert ok["id"] == "art-ready"

    # Bad art_slots rejected (bad ID, duplicate ID, bad size).
    with pytest.raises(vol.Invalid, match="art slot id"):
        save_theme_sync(
            base_dir,
            "dup-art",
            name="Dup",
            art_slots=[
                {"id": "Hero", "label": "A", "prompt": "p"},
            ],
        )
    with pytest.raises(vol.Invalid, match="duplicate art_slot"):
        save_theme_sync(
            base_dir,
            "dup-art-2",
            name="Dup",
            art_slots=[
                {"id": "hero", "label": "A", "prompt": "p"},
                {"id": "hero", "label": "B", "prompt": "q"},
            ],
        )
    with pytest.raises(vol.Invalid):
        save_theme_sync(
            base_dir,
            "bad-size",
            name="Bad Size",
            art_slots=[{"id": "hero", "label": "A", "prompt": "p", "size": "big"}],
        )

    # Symlink themes directory or file is rejected.
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.json"
    outside_file.write_text('{"id":"sym","name":"Sym"}', encoding="utf-8")
    themes_dir = base_dir / "themes"
    themes_dir.mkdir(parents=True, exist_ok=True)
    (themes_dir / "sym.json").symlink_to(outside_file)
    assert "sym" not in load_theme_catalog_sync(base_dir)
    with pytest.raises(vol.Invalid, match="symlink"):
        save_theme_sync(base_dir, "sym", name="Sym", css="")
    with pytest.raises(vol.Invalid, match="symlink"):
        delete_theme_sync(base_dir, "sym")


def test_save_theme_rolls_back_on_write_failure(tmp_path, monkeypatch):
    """If writing metadata fails after CSS is updated, previous theme files are restored."""
    base_dir = tmp_path / "flyscreen"
    save_theme_sync(base_dir, "rollback-t", name="V1", base="minimal", css="body.theme-rollback-t { color: #111; }")

    real_write = packs_mod._atomic_write_text

    def fail_on_json(target: Path, text: str, resolved_base: Path) -> None:
        if target.name == "rollback-t.json":
            raise OSError("disk full")
        real_write(target, text, resolved_base)

    monkeypatch.setattr(packs_mod, "_atomic_write_text", fail_on_json)
    with pytest.raises(OSError, match="disk full"):
        save_theme_sync(
            base_dir,
            "rollback-t",
            name="V2",
            base="comic",
            css="body.theme-rollback-t { color: #222; }",
        )

    monkeypatch.setattr(packs_mod, "_atomic_write_text", real_write)
    restored = read_theme_source_sync(base_dir, "rollback-t")
    assert restored["name"] == "V1"
    assert "#111" in restored["css"]


async def test_theme_services_select_live_push_http_and_fallback(
    hass, entry, tmp_path, hass_admin_user, hass_client_no_auth, hass_client
):
    """Admin services manage custom themes, update select options, push live, serve CSS, and fall back on delete."""
    hass.config.config_dir = str(tmp_path)
    admin_ctx = Context(user_id=hass_admin_user.id)

    registry = er.async_get(hass)
    theme_entity_id = registry.async_get_entity_id("select", DOMAIN, "panel-0001_theme")
    assert theme_entity_id is not None

    # Open a live tablet socket before creating the custom theme.
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json(HELLO)
    welcome = await socket.receive_json()
    assert welcome["type"] == "welcome"
    assert [t["id"] for t in welcome["available_themes"]] == ["comic", "minimal"]

    # Create a custom theme via flyscreen.save_theme.
    save_res = await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_THEME,
        {
            "id": "sunset-comic",
            "name": "Sunset Comic",
            "base": "comic",
            "description": "Warm sunset tones",
            "css": "body.theme-sunset-comic { background: #fff3e0; }",
        },
        blocking=True,
        return_response=True,
        context=admin_ctx,
    )
    assert save_res["id"] == "sunset-comic"
    assert save_res["base"] == "comic"
    assert save_res["warnings"] == []
    assert entry.entry_id in save_res["reloaded_panels"]

    # Tablet receives updated available_themes over WS.
    msg = await socket.receive_json()
    assert msg["type"] == "settings"
    assert any(t["id"] == "sunset-comic" for t in msg["available_themes"])

    # HA select entity dynamically exposes the custom theme.
    await hass.async_block_till_done()
    select_state = hass.states.get(theme_entity_id)
    assert "Sunset Comic" in select_state.attributes["options"]

    # Switch panel to custom theme via HA select service.
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": theme_entity_id, "option": "Sunset Comic"},
        blocking=True,
    )
    switched = await socket.receive_json()
    assert switched["type"] == "settings"
    assert switched["settings"]["theme"] == "sunset-comic"
    assert switched["theme"]["id"] == "sunset-comic"
    assert switched["theme"]["base"] == "comic"
    assert switched["theme"]["builtin"] is False
    assert "#fff3e0" in switched["theme_css"]

    # /flyscreen/themes/<id>.css serves validated custom theme CSS and 404s for built-in/missing.
    signed = {item["id"]: item.get("url") for item in switched["available_themes"]}["sunset-comic"]
    assert (await client.get("/flyscreen/themes/sunset-comic.css")).status == 401
    css_resp = await client.get(signed)
    assert css_resp.status == 200
    assert css_resp.headers["Cache-Control"] == "no-cache"
    assert css_resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "#fff3e0" in await css_resp.text()
    logged_in = await hass_client()
    assert (await logged_in.get("/flyscreen/themes/comic.css")).status == 404
    assert (await logged_in.get("/flyscreen/themes/does-not-exist.css")).status == 404

    # List & get services return the custom theme.
    list_res = await hass.services.async_call(
        DOMAIN, SERVICE_LIST_THEMES, {}, blocking=True, return_response=True, context=admin_ctx
    )
    assert [t["id"] for t in list_res["themes"]] == ["comic", "minimal", "sunset-comic"]

    get_res = await hass.services.async_call(
        DOMAIN, SERVICE_GET_THEME, {"id": "sunset-comic"}, blocking=True, return_response=True, context=admin_ctx
    )
    assert get_res["name"] == "Sunset Comic"
    assert "#fff3e0" in get_res["css"]

    # Editing the active custom theme pushes updated CSS live immediately.
    await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_THEME,
        {
            "id": "sunset-comic",
            "name": "Sunset Comic",
            "base": "comic",
            "css": "body.theme-sunset-comic { background: #ffe0b2; }",
        },
        blocking=True,
        context=admin_ctx,
    )
    edited_push = await socket.receive_json()
    assert edited_push["type"] == "settings"
    assert "#ffe0b2" in edited_push["theme_css"]

    # Deleting the active custom theme gracefully falls back to minimal and clears theme_css.
    del_res = await hass.services.async_call(
        DOMAIN,
        SERVICE_DELETE_THEME,
        {"id": "sunset-comic"},
        blocking=True,
        return_response=True,
        context=admin_ctx,
    )
    assert del_res["deleted"] is True
    assert entry.entry_id in del_res["reloaded_panels"]

    fallback_push = await socket.receive_json()
    assert fallback_push["type"] == "settings"
    assert fallback_push["settings"]["theme"] == "minimal"
    assert fallback_push["theme"]["id"] == "minimal"
    assert fallback_push["theme_css"] == ""
    assert [t["id"] for t in fallback_push["available_themes"]] == ["comic", "minimal"]

    await hass.async_block_till_done()
    select_state_after = hass.states.get(theme_entity_id)
    assert select_state_after.state == "minimal"
    assert "sunset-comic" not in select_state_after.attributes["options"]
    assert (await client.get(signed)).status == 404

    # Attempting to delete a built-in theme raises ServiceValidationError.
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, SERVICE_DELETE_THEME, {"id": "comic"}, blocking=True, context=admin_ctx)

    await socket.close()


async def test_overlay_can_activate_custom_theme(hass, entry, tmp_path, hass_admin_user):
    """Overlay YAML can reference a custom theme slug and load its CSS."""
    hass.config.config_dir = str(tmp_path)
    admin_ctx = Context(user_id=hass_admin_user.id)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_THEME,
        {
            "id": "forest-panel",
            "name": "Forest",
            "base": "minimal",
            "css": "body.theme-forest-panel { background: #102418; }",
        },
        blocking=True,
        context=admin_ctx,
    )
    await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_OVERLAY,
        {"entry_id": entry.entry_id, "overlay_yaml": "version: 1\ntheme: forest-panel\n"},
        blocking=True,
        context=admin_ctx,
    )
    welcome = entry.runtime_data.welcome_payload()
    assert welcome["theme"]["id"] == "forest-panel"
    assert welcome["theme"]["base"] == "minimal"
    assert "#102418" in welcome["theme_css"]


async def test_theme_ws_commands_and_permissions(hass, entry, tmp_path, hass_ws_client, hass_read_only_access_token):
    """Admin WS theme commands manage custom themes, set_theme validates catalog, and non-admins are blocked."""
    hass.config.config_dir = str(tmp_path)

    # Non-admin blocked from all 4 theme WS commands.
    non_admin_client = await hass_ws_client(hass, access_token=hass_read_only_access_token)
    for idx, cmd in enumerate(
        (
            {"type": "flyscreen/list_themes"},
            {"type": "flyscreen/get_theme", "theme_id": "comic"},
            {"type": "flyscreen/save_theme", "theme_id": "nope", "name": "Nope", "css": ""},
            {"type": "flyscreen/delete_theme", "theme_id": "nope"},
        ),
        start=1,
    ):
        await non_admin_client.send_json({"id": idx, **cmd})
        res = await non_admin_client.receive_json()
        assert res["success"] is False
        assert res["error"]["code"] == "unauthorized"

    admin_client = await hass_ws_client(hass)

    # Setting an unknown theme fails cleanly.
    await admin_client.send_json(
        {"id": 10, "type": "flyscreen/set_theme", "entry_id": entry.entry_id, "theme": "ghost"}
    )
    unknown_res = await admin_client.receive_json()
    assert unknown_res["success"] is False
    assert unknown_res["error"]["code"] == "unknown_theme"

    # Save custom theme via WS.
    await admin_client.send_json(
        {
            "id": 11,
            "type": "flyscreen/save_theme",
            "theme_id": "mint-clean",
            "name": "Mint Clean",
            "base": "minimal",
            "css": "body.theme-mint-clean { background: #0f2421; }",
            "entry_id": entry.entry_id,
        }
    )
    saved_res = await admin_client.receive_json()
    assert saved_res["success"] is True
    assert saved_res["result"]["saved"]["id"] == "mint-clean"
    assert any(t["id"] == "mint-clean" for t in saved_res["result"]["themes"])
    assert any(t["id"] == "mint-clean" for t in saved_res["result"]["panel"]["available_themes"])

    # Get theme via WS.
    await admin_client.send_json({"id": 12, "type": "flyscreen/get_theme", "theme_id": "mint-clean"})
    got_res = await admin_client.receive_json()
    assert got_res["success"] is True
    assert got_res["result"]["name"] == "Mint Clean"
    assert "#0f2421" in got_res["result"]["css"]

    # Switch panel to custom theme via WS set_appearance.
    await admin_client.send_json(
        {"id": 13, "type": "flyscreen/set_appearance", "entry_id": entry.entry_id, "theme": "mint-clean"}
    )
    set_res = await admin_client.receive_json()
    assert set_res["success"] is True
    assert set_res["result"]["theme"]["id"] == "mint-clean"
    assert set_res["result"]["theme"]["base"] == "minimal"
    assert "#0f2421" in set_res["result"]["theme_css"]

    # List themes via WS.
    await admin_client.send_json({"id": 14, "type": "flyscreen/list_themes"})
    list_res = await admin_client.receive_json()
    assert list_res["success"] is True
    assert [t["id"] for t in list_res["result"]["themes"]] == ["comic", "minimal", "mint-clean"]

    # Delete custom theme via WS falls back the panel to minimal.
    await admin_client.send_json(
        {"id": 15, "type": "flyscreen/delete_theme", "theme_id": "mint-clean", "entry_id": entry.entry_id}
    )
    del_res = await admin_client.receive_json()
    assert del_res["success"] is True
    assert del_res["result"]["deleted"] is True
    assert del_res["result"]["panel"]["settings"]["theme"] == "minimal"
    assert del_res["result"]["panel"]["theme_css"] == ""
