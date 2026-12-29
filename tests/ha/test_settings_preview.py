"""Device-page settings, live push, wake trigger and authenticated preview commands."""

import json
from datetime import date

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.flyscreen.const import DOMAIN
from custom_components.flyscreen.panel import Panel, resolve_season

from .conftest import KEY

HELLO = {"type": "hello", "protocol": 1, "key": KEY}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow the one heartbeat timer aiohttp leaves behind when the server closes a socket."""
    return True


async def _connect(hass_client_no_auth):
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json(HELLO)
    welcome = await socket.receive_json()
    return socket, welcome


def _entity_id(hass, platform, key):
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"panel-0001_{key}")


async def test_settings_entities_push_live_and_persist(hass, entry, hass_client_no_auth):
    """Changing theme or brightness updates entry options and pushes live to the panel."""
    socket, welcome = await _connect(hass_client_no_auth)
    assert welcome["settings"]["theme"] == "minimal"
    assert welcome["settings"]["brightness"] == 80

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _entity_id(hass, "select", "theme"), "option": "comic"},
        blocking=True,
    )
    msg = await socket.receive_json()
    assert msg["type"] == "settings"
    assert msg["settings"]["theme"] == "comic"
    assert entry.options["theme"] == "comic"

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _entity_id(hass, "number", "brightness"), "value": 45},
        blocking=True,
    )
    msg = await socket.receive_json()
    assert msg["settings"]["brightness"] == 45
    assert entry.options["brightness"] == 45


async def test_text_settings_validate_input(hass, entry):
    """Wake sensor and shortcut package reject malformed values."""
    wake_id = _entity_id(hass, "text", "wake_sensor")
    pkg_id = _entity_id(hass, "text", "shortcut_package")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "text", "set_value", {"entity_id": wake_id, "value": "light.sofa"}, blocking=True
        )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "text", "set_value", {"entity_id": pkg_id, "value": "not a package"}, blocking=True
        )

    await hass.services.async_call(
        "text", "set_value", {"entity_id": wake_id, "value": "binary_sensor.hall_motion"}, blocking=True
    )
    await hass.services.async_call(
        "text", "set_value", {"entity_id": pkg_id, "value": "com.example.music"}, blocking=True
    )
    assert entry.options["wake_sensor"] == "binary_sensor.hall_motion"
    assert entry.options["shortcut_package"] == "com.example.music"


async def test_wake_sensor_and_button_send_wake(hass, entry, hass_client_no_auth):
    """Configured motion sensor turning on or pressing wake button pushes wake."""
    socket, _ = await _connect(hass_client_no_auth)
    await hass.services.async_call(
        "text",
        "set_value",
        {"entity_id": _entity_id(hass, "text", "wake_sensor"), "value": "binary_sensor.hall_motion"},
        blocking=True,
    )
    assert (await socket.receive_json())["type"] == "settings"

    hass.states.async_set("binary_sensor.hall_motion", "on")
    assert await socket.receive_json() == {"type": "wake"}

    await hass.services.async_call("button", "press", {"entity_id": _entity_id(hass, "button", "wake")}, blocking=True)
    assert await socket.receive_json() == {"type": "wake"}


async def test_reload_layout_button_pushes_new_welcome(hass, entry, tmp_path, hass_client_no_auth):
    """Editing layout.json and pressing Reload layout updates connected panels live."""
    hass.config.config_dir = str(tmp_path)
    socket, welcome = await _connect(hass_client_no_auth)
    assert len(welcome["layout"]["tiles"]) == 1

    folder = tmp_path / "flyscreen"
    folder.mkdir()
    (folder / "layout.json").write_text(
        json.dumps(
            {
                "version": 2,
                "theme": "comic",
                "tiles": [
                    {"entity": "light.sofa", "type": "light", "name": "Sofa"},
                    {"entity": "switch.fan", "type": "switch", "name": "Fan"},
                ],
            }
        ),
        encoding="utf-8",
    )
    await hass.services.async_call(
        "button", "press", {"entity_id": _entity_id(hass, "button", "reload_layout")}, blocking=True
    )
    updated = await socket.receive_json()
    assert updated["type"] == "welcome"
    assert updated["layout"]["version"] == 2
    assert len(updated["layout"]["tiles"]) == 2


async def test_viewport_metric_stored(hass, entry, hass_client_no_auth):
    """Reported viewport dimensions are stored for the HA preview; invalid values are ignored."""
    socket, _ = await _connect(hass_client_no_auth)
    for bad in (
        {"width": 50, "height": 800},
        {"width": 20_000, "height": 800},
        {"width": True, "height": 800},
    ):
        await socket.send_json({"type": "metrics", "viewport": bad})
    await socket.send_json({"type": "metrics", "viewport": {"width": 1024, "height": 600}})
    hass.states.async_set("light.sofa", "on")
    await socket.receive_json()
    assert entry.runtime_data.viewport == {"width": 1024, "height": 600}
    assert entry.options["viewport"] == {"width": 1024, "height": 600}


async def test_viewport_restore_and_invalid_fallback(hass, entry):
    """Saved viewport restores on startup; bad stored values fall back to 1280x800."""
    hass.config_entries.async_update_entry(entry, options={"viewport": {"width": 1024, "height": 600}})
    assert Panel(hass, entry).viewport == {"width": 1024, "height": 600}

    hass.config_entries.async_update_entry(entry, options={"viewport": {"width": True, "height": 600}})
    assert Panel(hass, entry).viewport == {"width": 1280, "height": 800}


async def test_reload_layout_keeps_existing_when_file_invalid(hass, entry, tmp_path):
    """A typo in layout.json keeps the previous working layout instead of resetting it."""
    hass.config.config_dir = str(tmp_path)
    folder = tmp_path / "flyscreen"
    folder.mkdir()
    layout_path = folder / "layout.json"
    layout_path.write_text(
        json.dumps(
            {
                "version": 2,
                "theme": "comic",
                "tiles": [
                    {"entity": "light.sofa", "type": "light", "name": "Sofa"},
                    {"entity": "switch.fan", "type": "switch", "name": "Fan"},
                ],
            }
        ),
        encoding="utf-8",
    )
    panel = entry.runtime_data
    assert await panel.async_reload_layout() is True
    assert len(panel.layout["tiles"]) == 2

    layout_path.write_text("{broken json", encoding="utf-8")
    assert await panel.async_reload_layout() is False
    assert len(panel.layout["tiles"]) == 2
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {"entity_id": _entity_id(hass, "button", "reload_layout")}, blocking=True
        )


async def test_preview_ws_commands(hass, entry, hass_ws_client):
    """Admin WebSocket commands return panels and switch theme live."""
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "flyscreen/panels"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert len(res["result"]["panels"]) == 1
    assert res["result"]["panels"][0]["viewport"] == {"width": 1280, "height": 800}

    await ws.send_json({"id": 2, "type": "flyscreen/set_theme", "entry_id": entry.entry_id, "theme": "comic"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["settings"]["theme"] == "comic"


async def test_editor_ws_entities_save_and_command(hass, entry, tmp_path, hass_ws_client, hass_client_no_auth):
    """Editor WS commands list entities, save/push layouts and run allowlisted dashboard commands."""
    hass.config.config_dir = str(tmp_path)
    calls = []

    async def handle_call(call):
        calls.append((call.domain, call.service, dict(call.data)))

    hass.services.async_register("light", "turn_on", handle_call)
    hass.states.async_set("switch.fan", "off", {"friendly_name": "Desk fan"})

    ws = await hass_ws_client(hass)
    socket, _ = await _connect(hass_client_no_auth)

    await ws.send_json({"id": 1, "type": "flyscreen/entities"})
    res = await ws.receive_json()
    assert res["success"] is True
    ids = {item["entity_id"] for item in res["result"]["entities"]}
    assert {"light.sofa", "switch.fan"} <= ids

    new_layout = {
        "version": 2,
        "theme": "comic",
        "tiles": [
            {"entity": "light.sofa", "type": "light", "name": "Sofa"},
            {"entity": "switch.fan", "type": "switch", "name": "Fan"},
        ],
    }
    await ws.send_json({"id": 2, "type": "flyscreen/save_layout", "entry_id": entry.entry_id, "layout": new_layout})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["layout"]["version"] == 2
    assert res["result"]["settings"]["theme"] == "comic"
    assert (tmp_path / "flyscreen" / "panel-0001.json").is_file()
    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"
    assert len(pushed["layout"]["tiles"]) == 2

    await ws.send_json(
        {
            "id": 3,
            "type": "flyscreen/save_layout",
            "entry_id": entry.entry_id,
            "layout": {"version": 3, "tiles": []},
        }
    )
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_layout"

    await ws.send_json(
        {"id": 4, "type": "flyscreen/command", "entry_id": entry.entry_id, "entity": "light.sofa", "state": "on"}
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("light", "turn_on", {"entity_id": "light.sofa"})]

    await ws.send_json(
        {"id": 5, "type": "flyscreen/command", "entry_id": entry.entry_id, "entity": "light.other", "state": "on"}
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": False}

    await ws.send_json({"id": 6, "type": "flyscreen/command", "entry_id": entry.entry_id, "entity": "light.sofa"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_command"


async def test_save_layout_reports_write_errors(hass, entry, tmp_path, monkeypatch, hass_ws_client):
    """Disk write failures return save_failed instead of falsely reporting success."""
    hass.config.config_dir = str(tmp_path)

    def fail_write(_path, _layout):
        raise OSError("disk full")

    monkeypatch.setattr("custom_components.flyscreen.layout._write_layout_sync", fail_write)
    ws = await hass_ws_client(hass)
    await ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/save_layout",
            "entry_id": entry.entry_id,
            "layout": {"version": 2, "tiles": [{"entity": "light.sofa", "type": "light"}]},
        }
    )
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "save_failed"


def test_resolve_season_dates_and_overrides():
    """Auto season follows date windows; explicit choices override the calendar."""
    assert resolve_season("auto", date(2026, 12, 25)) == "xmas"
    assert resolve_season("auto", date(2026, 10, 20)) == "halloween"
    assert resolve_season("auto", date(2026, 4, 10)) == "easter"
    assert resolve_season("auto", date(2026, 7, 1)) == "off"
    assert resolve_season("halloween", date(2026, 12, 25)) == "halloween"
    assert resolve_season("off", date(2026, 12, 25)) == "off"


async def test_color_mode_follows_sun_and_appearance_ws(hass, entry, hass_ws_client, hass_client_no_auth):
    """Auto color mode defaults dark when sun is missing/unavailable and tracks sun.sun live."""
    ws = await hass_ws_client(hass)
    socket, welcome = await _connect(hass_client_no_auth)
    assert welcome["settings"]["color_mode"] == "auto"
    assert welcome["settings"]["effective_color_mode"] == "dark"

    hass.states.async_set("sun.sun", "above_horizon")
    msg = await socket.receive_json()
    assert msg["type"] == "settings"
    assert msg["settings"]["effective_color_mode"] == "light"

    hass.states.async_set("sun.sun", "below_horizon")
    msg = await socket.receive_json()
    assert msg["type"] == "settings"
    assert msg["settings"]["effective_color_mode"] == "dark"

    await ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/set_appearance",
            "entry_id": entry.entry_id,
            "theme": "comic",
            "color_mode": "light",
            "season": "xmas",
            "effects": "off",
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["settings"]["effective_color_mode"] == "light"
    assert res["result"]["settings"]["effective_season"] == "xmas"
    assert res["result"]["settings"]["effects"] == "off"
    pushed = await socket.receive_json()
    assert pushed["type"] == "settings"
    assert pushed["settings"]["theme"] == "comic"
    assert pushed["settings"]["effective_season"] == "xmas"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _entity_id(hass, "select", "season"), "option": "halloween"},
        blocking=True,
    )
    assert entry.options["season"] == "halloween"


async def test_season_tick_broadcasts_on_change(hass, entry, hass_client_no_auth):
    """Midnight season tick pushes updated settings when auto season flips."""
    socket, _ = await _connect(hass_client_no_auth)
    panel = entry.runtime_data
    panel._last_season = "off" if panel.settings["effective_season"] != "off" else "xmas"
    panel._async_season_tick(None)
    msg = await socket.receive_json()
    assert msg["type"] == "settings"
    assert msg["settings"]["effective_season"] == panel.settings["effective_season"]
