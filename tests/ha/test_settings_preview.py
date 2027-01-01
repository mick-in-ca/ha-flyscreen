"""Device-page settings, live push, wake trigger and authenticated preview commands."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
import yaml
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.flyscreen.const import DASHBOARD_DEFAULT, DOMAIN
from custom_components.flyscreen.packs import OCCASION, active_occasion, load_catalog
from custom_components.flyscreen.panel import Panel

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
    """Admin WebSocket commands return panels (with dashboard) and switch theme live."""
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "flyscreen/panels"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert len(res["result"]["panels"]) == 1
    assert res["result"]["panels"][0]["viewport"] == {"width": 1280, "height": 800}
    assert res["result"]["panels"][0]["dashboard"] == ""
    assert res["result"]["panels"][0]["condition_entities"] == []
    assert res["result"]["panels"][0]["sidebar"] == {
        "enabled": False,
        "title": "",
        "icon": "mdi:tablet-dashboard",
        "admin_only": True,
        "url_path": entry.runtime_data.sidebar_config["url_path"],
    }

    await ws.send_json({"id": 2, "type": "flyscreen/set_theme", "entry_id": entry.entry_id, "theme": "comic"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["settings"]["theme"] == "comic"


async def test_removed_editor_ws_commands_rejected(hass, entry, hass_ws_client):
    """Removed tile-editor WS commands are no longer registered."""
    ws = await hass_ws_client(hass)
    for req_id, cmd in enumerate(
        (
            {"type": "flyscreen/entities"},
            {"type": "flyscreen/save_layout", "entry_id": entry.entry_id, "layout": {}},
            {"type": "flyscreen/import_dashboard", "url_path": None},
            {"type": "flyscreen/generate_layout"},
        ),
        start=1,
    ):
        await ws.send_json({"id": req_id, **cmd})
        res = await ws.receive_json()
        assert res["success"] is False
        assert res["error"]["code"] == "unknown_command"


async def test_command_ws_enforces_allowlist(hass, entry, hass_ws_client):
    """Interactive WS commands only run allowlisted entities with valid state or action."""
    calls = []

    async def handle_call(call):
        calls.append((call.domain, call.service, dict(call.data)))

    hass.services.async_register("light", "turn_on", handle_call)
    ws = await hass_ws_client(hass)

    await ws.send_json(
        {"id": 1, "type": "flyscreen/command", "entry_id": entry.entry_id, "entity": "light.sofa", "state": "on"}
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("light", "turn_on", {"entity_id": "light.sofa"})]

    await ws.send_json(
        {"id": 2, "type": "flyscreen/command", "entry_id": entry.entry_id, "entity": "light.other", "state": "on"}
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": False}

    await ws.send_json({"id": 3, "type": "flyscreen/command", "entry_id": entry.entry_id, "entity": "light.sofa"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_command"


async def test_bind_dashboard_and_inspect_ws_commands(
    hass, entry, tmp_path, hass_ws_client, hass_client_no_auth, hass_read_only_access_token
):
    """Admin WS commands bind named/default dashboards, unbind, inspect YAML and reject non-admins."""
    hass.config.config_dir = str(tmp_path)

    class FakeDashboard:
        def __init__(self, title, mode, data, *, fail=False):
            self.config = {"title": title}
            self.mode = mode
            self._data = data
            self._fail = fail

        async def async_load(self, force=False):
            if self._fail:
                raise RuntimeError("boom")
            return self._data

    wall_data = {
        "views": [
            {
                "path": "home",
                "title": "Wall",
                "max_columns": 2,
                "sections": [
                    {
                        "title": "Living",
                        "cards": [
                            {"type": "tile", "entity": "light.sofa", "name": "Sofa"},
                            {
                                "type": "tile",
                                "entity": "switch.alert",
                                "visibility": [{"condition": "state", "entity": "binary_sensor.door", "state": "on"}],
                            },
                            {"type": "tile", "entity": "media_player.tv"},
                            {"type": "markdown", "content": "note"},
                        ],
                    }
                ],
            }
        ]
    }
    overview_data = {
        "views": [
            {
                "path": "overview",
                "title": "Overview",
                "sections": [{"title": "Main", "cards": [{"type": "tile", "entity": "switch.porch"}]}],
            }
        ]
    }
    hass.data[LOVELACE_DATA] = SimpleNamespace(
        dashboards={
            None: FakeDashboard("Overview", "storage", overview_data),
            "wall": FakeDashboard("Wall", "yaml", wall_data),
            "broken": FakeDashboard("Broken", "storage", {}, fail=True),
        }
    )
    hass.states.async_set("binary_sensor.door", "off")
    hass.states.async_set("switch.porch", "on")

    ws = await hass_ws_client(hass)
    socket, _ = await _connect(hass_client_no_auth)

    # Bind named dashboard
    await ws.send_json({"id": 1, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "wall"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["dashboard"] == "wall"
    assert res["result"]["layout"]["tiles"] == [{"entity": "light.sofa", "type": "light", "name": "Sofa"}]
    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"
    assert pushed["layout"]["views"][0]["title"] == "Wall"

    # Panels summary reports the bound dashboard and condition_entities
    await ws.send_json({"id": 2, "type": "flyscreen/panels"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["panels"][0]["dashboard"] == "wall"
    assert res["result"]["panels"][0]["condition_entities"] == ["binary_sensor.door"]

    # Inspect returns YAML, allowlist, condition_entities and diagnostics
    await ws.send_json({"id": 3, "type": "flyscreen/inspect", "entry_id": entry.entry_id})
    res = await ws.receive_json()
    assert res["success"] is True
    inspect = res["result"]
    assert inspect["dashboard"] == "wall"
    assert inspect["allowed_entities"] == ["light.sofa"]
    assert inspect["condition_entities"] == ["binary_sensor.door"]
    assert inspect["diagnostics"]["skipped_entities"] == ["media_player.tv"]
    assert inspect["diagnostics"]["skipped_cards"] == ["markdown"]
    assert inspect["yaml"].startswith("# Compiled from: wall\n")
    parsed = yaml.safe_load(inspect["yaml"])
    assert parsed["allowed_entities"] == ["light.sofa"]
    assert parsed["condition_entities"] == ["binary_sensor.door"]

    # Bind default Overview (__default__)
    await ws.send_json(
        {"id": 4, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": DASHBOARD_DEFAULT}
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["dashboard"] == DASHBOARD_DEFAULT
    assert res["result"]["layout"]["tiles"] == [{"entity": "switch.porch", "type": "switch", "name": "porch"}]
    await socket.receive_json()

    # Invalid and failing dashboards return clear WS errors
    await ws.send_json(
        {"id": 5, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "missing"}
    )
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "dashboard_not_found"

    await ws.send_json({"id": 6, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "broken"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "dashboard_load_failed"

    # Auto-generated storage dashboard returns actionable error explaining Take control
    from homeassistant.components.lovelace.const import ConfigNotFound

    class AutoGenDashboard:
        config = None
        mode = "storage"

        async def async_load(self, force=False):
            raise ConfigNotFound

    hass.data[LOVELACE_DATA].dashboards[None] = AutoGenDashboard()
    await ws.send_json(
        {"id": 7, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": DASHBOARD_DEFAULT}
    )
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "dashboard_auto_generated"
    assert "Take control" in res["error"]["message"]

    # Strategy-only dashboard returns actionable error instead of blanking the panel
    hass.data[LOVELACE_DATA].dashboards["map"] = FakeDashboard("Map", "storage", {"strategy": {"type": "map"}})
    await ws.send_json({"id": 8, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "map"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "dashboard_strategy_only"
    assert "strategy" in res["error"]["message"].lower()

    # Unbind back to disk/area fallback
    await ws.send_json({"id": 9, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": ""})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["dashboard"] == ""
    assert res["result"]["dashboard_url_path"] is None
    await socket.receive_json()

    # Unknown entry_id returns not_found
    await ws.send_json({"id": 10, "type": "flyscreen/bind_dashboard", "entry_id": "nope", "dashboard": ""})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "not_found"

    await ws.send_json({"id": 11, "type": "flyscreen/inspect", "entry_id": "nope"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "not_found"

    # Non-admin user is rejected for bind_dashboard and inspect
    ro_ws = await hass_ws_client(hass, access_token=hass_read_only_access_token)
    await ro_ws.send_json(
        {"id": 1, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "wall"}
    )
    res = await ro_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    await ro_ws.send_json({"id": 2, "type": "flyscreen/inspect", "entry_id": entry.entry_id})
    res = await ro_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"


def test_builtin_occasions_keep_their_date_windows(tmp_path):
    """Christmas and Halloween keep fixed dates; Easter follows Easter Sunday."""
    catalog = load_catalog(tmp_path, OCCASION)
    for today, expected in (
        (date(2026, 12, 25), "xmas"),
        (date(2026, 10, 20), "halloween"),
        (date(2026, 10, 14), "off"),
        (date(2027, 3, 28), "easter"),  # Easter Sunday 2027
        (date(2027, 4, 10), "off"),
        (date(2026, 7, 1), "off"),
    ):
        assert active_occasion(catalog, today, lambda _entity: None) == expected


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


async def test_set_device_saves_pushes_and_rejects_bad_values(hass, entry, hass_client_no_auth, hass_ws_client):
    """The settings page can change screen and wake settings, and wake the tablet."""
    admin = await hass_ws_client(hass)
    socket, _welcome = await _connect(hass_client_no_auth)

    await admin.send_json_auto_id(
        {"type": "flyscreen/set_device", "entry_id": entry.entry_id, "brightness": 35, "idle_timeout": 300}
    )
    assert (await admin.receive_json())["result"]["settings"]["brightness"] == 35
    assert (await socket.receive_json())["settings"]["idle_timeout"] == 300
    assert entry.options["idle_timeout"] == 300

    for bad in ({"brightness": 0}, {"wake_sensor": "light.sofa"}, {"shortcut_package": "not a package"}):
        await admin.send_json_auto_id({"type": "flyscreen/set_device", "entry_id": entry.entry_id, **bad})
        assert not (await admin.receive_json())["success"]
    assert entry.options["brightness"] == 35

    await admin.send_json_auto_id({"type": "flyscreen/wake", "entry_id": entry.entry_id})
    assert (await admin.receive_json())["success"]
    assert (await socket.receive_json())["type"] == "wake"


async def test_set_device_limits_clearing_and_access(
    hass, entry, hass_client_no_auth, hass_ws_client, hass_read_only_access_token
):
    """Boundary values and blanks save; unknown panels and non-admins are refused."""
    admin = await hass_ws_client(hass)
    viewer = await hass_ws_client(hass, hass_read_only_access_token)
    await _connect(hass_client_no_auth)

    async def send(client, command, **data):
        await client.send_json_auto_id({"type": command, "entry_id": entry.entry_id, **data})
        return await client.receive_json()

    assert (await send(admin, "flyscreen/set_device", brightness=5, return_after=600))["success"]
    assert (await send(admin, "flyscreen/set_device", brightness=100, return_after=0))["success"]
    assert entry.options["return_after"] == 0
    assert not (await send(admin, "flyscreen/set_device", return_after=601))["success"]
    assert (await send(admin, "flyscreen/set_device", shortcut_package="com.example.app"))["success"]
    assert (await send(admin, "flyscreen/set_device", shortcut_package=" "))["success"]
    assert entry.options["shortcut_package"] == ""

    for command in ("flyscreen/set_device", "flyscreen/wake"):
        assert (await send(viewer, command))["error"]["code"] == "unauthorized"
        await admin.send_json_auto_id({"type": command, "entry_id": "missing"})
        assert (await admin.receive_json())["error"]["code"] == "not_found"
