"""Tests for uploaded artwork: storage guards, CSS substitution, services and serving."""

import base64
import json

import pytest
import voluptuous as vol
from homeassistant.core import Context

from custom_components.flyscreen.art import apply_art, delete_art, list_art, read_art, save_art, scan_art
from custom_components.flyscreen.const import DOMAIN, MAX_ART_BYTES
from custom_components.flyscreen.http import async_serve_page
from custom_components.flyscreen.overlay import validate_custom_css

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
JPG = b"\xff\xd8\xff" + b"0" * 16


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Home Assistant integration tests leave harmless internal timers."""
    return True


def _b64(data):
    return base64.b64encode(data).decode()


def test_save_replace_delete_and_guards(tmp_path):
    """One image per slot, content-hashed URL, and only real images at safe paths."""
    first = save_art(tmp_path, "character-ninja", "scene", "data:image/png;base64," + _b64(PNG))["url"]
    assert first.startswith("/flyscreen/art/character-ninja/scene.png?v=")
    second = save_art(tmp_path, "character-ninja", "scene", _b64(JPG))["url"]
    assert second != first
    assert scan_art(tmp_path) == {"character-ninja": {"scene": second}}
    assert read_art(tmp_path, "character-ninja", "scene.jpg") == (JPG, "image/jpeg")
    for pack, filename in (("..", "scene.png"), ("character-ninja", "../x.png"), ("character-ninja", "scene.svg")):
        assert read_art(tmp_path, pack, filename) is None

    for pack, slot, data in (
        ("../up", "scene", _b64(PNG)),
        ("ninja", "scene", _b64(PNG)),
        ("character-ninja", "../x", _b64(PNG)),
        ("character-ninja", "scene", _b64(b"<svg/>")),
        ("character-ninja", "scene", "not base64!"),
        ("character-ninja", "scene", _b64(PNG + b"0" * MAX_ART_BYTES)),
    ):
        with pytest.raises(vol.Invalid):
            save_art(tmp_path, pack, slot, data)

    assert delete_art(tmp_path, "character-ninja", "scene") is True
    assert delete_art(tmp_path, "character-ninja", "scene") is False


def test_css_art_references_are_rewritten_or_dropped():
    """A missing image drops its declaration so the earlier fallback stands."""
    css = 'a { background-image: url("data:image/png;base64,AA"); background-image: url("art:scene"); color: red }'
    assert 'url("/x.png")' in apply_art(css, {"scene": "/x.png"})
    empty = apply_art(css, {})
    assert "art:" not in empty
    assert 'url("data:image/png;base64,AA")' in empty
    assert "color: red" in empty
    commented = 'a { /* url("art:scene") */ color: red }'
    assert "color: red" in apply_art(commented, {})
    assert validate_custom_css('a { background: url("art:x") }')[0] is None


def test_list_art_names_every_declared_slot(tmp_path):
    """Built-in packs and page type manifests declare slots with prompts."""
    page_types = tmp_path / "page_types"
    page_types.mkdir()
    (page_types / "chart.js").write_text("window.Flyscreen.registerPageType('chart', {});")
    spec = {"id": "sticker", "label": "Sticker", "prompt": "A gold star."}
    (page_types / "chart.json").write_text(json.dumps({"art_slots": [spec]}))
    slots = {(slot["pack"], slot["slot"]) for slot in list_art(tmp_path)}
    assert ("page-type-chart", "sticker") in slots
    assert ("character-ninja", "scene") in slots
    assert ("occasion-xmas", "banner") in slots


async def test_uploaded_art_reaches_panel_and_is_served(
    hass, entry, tmp_path, hass_admin_user, hass_client_no_auth, hass_client
):
    """Saving through the service updates the welcome payload, the CSS and the image route."""
    hass.config.config_dir = str(tmp_path)
    admin = Context(user_id=hass_admin_user.id)
    panel = entry.runtime_data
    panel.async_update_settings(season="xmas")
    assert "art:" not in panel.welcome_payload()["season_css"]

    data = {"pack": "occasion-xmas", "slot": "banner", "data": _b64(PNG)}
    await hass.services.async_call(DOMAIN, "save_art", data, blocking=True, context=admin)
    welcome = panel.welcome_payload()
    url = welcome["art"]["occasion-xmas"]["banner"]
    assert url in welcome["season_css"]

    await async_serve_page(hass)
    client = await hass_client_no_auth()
    response = await client.get(url)
    assert response.status == 200
    assert await response.read() == PNG
    assert "max-age" in response.headers["Cache-Control"]
    assert "authSig=" in url
    # Neither the bare path nor another file's signature opens it.
    assert (await client.get(url.split("?")[0])).status == 401
    assert (await client.get(url.replace("banner.png", "other.png"))).status == 401
    logged_in = await hass_client()
    assert (await logged_in.get(url.split("?")[0])).headers["Cache-Control"] == "no-cache"
    assert (await logged_in.get("/flyscreen/art/occasion-xmas/missing.png")).status == 404
    assert panel.welcome_payload()["art"]["occasion-xmas"]["banner"] == url

    await hass.services.async_call(
        DOMAIN, "delete_art", {"pack": "occasion-xmas", "slot": "banner"}, blocking=True, context=admin
    )
    assert "art" not in panel.welcome_payload()
