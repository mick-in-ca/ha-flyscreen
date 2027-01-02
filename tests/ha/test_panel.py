"""What a paired panel can and cannot do."""

import json
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.flyscreen.const import DOMAIN
from custom_components.flyscreen.http import _SET
from custom_components.flyscreen.panel import Panel, describe, percentile

from .conftest import KEY, LIGHT

HELLO = {"type": "hello", "protocol": 1, "key": KEY}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow the one heartbeat timer aiohttp leaves behind when the server closes a socket."""
    return True


@pytest.fixture
async def open_socket(hass_client_no_auth):
    """Return a function that connects without a Home Assistant login and says hello."""
    client = await hass_client_no_auth()

    async def connect(hello=HELLO):
        socket = await client.ws_connect("/api/flyscreen/ws")
        await socket.send_json(hello)
        return socket

    return connect


async def test_welcome_and_live_states(hass, entry, open_socket):
    """The page gets layout, theme, version and states, then every change."""
    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["layout"]["tiles"] == [{"entity": LIGHT, "type": "light", "name": "Sofa"}]
    assert welcome["theme"]["id"] == "minimal"
    assert welcome["page_version"]
    assert welcome["states"] == {LIGHT: {"state": "off"}}
    hass.states.async_set(LIGHT, "on", {"brightness": 153})
    assert await socket.receive_json() == {
        "type": "state",
        "entity": LIGHT,
        "state": {"state": "on", "brightness": 60, "dimmable": True},
    }


async def test_set_switches_the_light(hass, entry, open_socket):
    """A tap calls the service and reports the outcome."""
    calls = async_mock_service(hass, "light", "turn_on")
    socket = await open_socket()
    await socket.receive_json()
    await socket.send_json({"type": "set", "id": 7, "entity": LIGHT, "state": "on"})
    assert await socket.receive_json() == {"type": "result", "id": 7, "ok": True}
    assert calls[0].data == {"entity_id": LIGHT}


async def test_failed_service_is_reported(hass, entry, open_socket):
    """A light that refuses does not break the connection."""
    async_mock_service(hass, "light", "turn_on", raise_exception=HomeAssistantError("no"))
    socket = await open_socket()
    await socket.receive_json()
    await socket.send_json({"type": "set", "id": 1, "entity": LIGHT, "state": "on"})
    assert (await socket.receive_json())["ok"] is False


async def test_key_reaches_only_its_own_entities(hass, entry, open_socket):
    """A stolen panel key must not open the front door."""
    called = []
    hass.bus.async_listen(EVENT_CALL_SERVICE, called.append)
    hass.states.async_set("lock.front", "locked")
    socket = await open_socket()
    await socket.receive_json()
    await socket.send_json({"type": "set", "id": 1, "entity": "lock.front", "state": "off"})
    assert await socket.receive_json() == {"type": "result", "id": 1, "ok": False}
    hass.states.async_set("lock.front", "unlocked")
    hass.states.async_set(LIGHT, "on")
    assert (await socket.receive_json())["entity"] == LIGHT
    assert called == []


async def test_domain_allowlist_for_all_tile_types(hass, entry):
    """Each tile type allows only its own safe actions and bounds."""
    layout = {
        "version": 1,
        "theme": "comic",
        "tiles": [
            {"entity": "light.sofa", "type": "light"},
            {"entity": "switch.fan", "type": "switch"},
            {"entity": "scene.movie", "type": "scene"},
            {"entity": "climate.room", "type": "climate"},
            {"entity": "sensor.temp", "type": "sensor"},
            {"entity": "cover.blinds", "type": "cover"},
        ],
    }
    hass.states.async_set(
        "climate.room", "heat", {"current_temperature": 21.0, "temperature": 22.0, "min_temp": 16, "max_temp": 28}
    )
    hass.states.async_set("sensor.temp", "21.5", {"unit_of_measurement": "°C"})
    panel = Panel(hass, entry, layout=layout, theme={"id": "comic", "name": "Comic", "version": 1})

    light_on = async_mock_service(hass, "light", "turn_on")
    switch_off = async_mock_service(hass, "switch", "turn_off")
    scene_on = async_mock_service(hass, "scene", "turn_on")
    cover_open = async_mock_service(hass, "cover", "open_cover")
    climate_temp = async_mock_service(hass, "climate", "set_temperature")

    assert await panel.async_set("light.sofa", action="turn_on", brightness_pct=60)
    assert light_on[0].data == {"entity_id": "light.sofa", "brightness_pct": 60}
    assert await panel.async_set("switch.fan", action="turn_off")
    assert switch_off[0].data == {"entity_id": "switch.fan"}
    assert await panel.async_set("scene.movie", action="turn_on")
    assert scene_on[0].data == {"entity_id": "scene.movie"}
    assert await panel.async_set("cover.blinds", action="open_cover")
    assert cover_open[0].data == {"entity_id": "cover.blinds"}
    assert await panel.async_set("climate.room", action="set_temperature", temperature=23.5)
    assert climate_temp[0].data == {"entity_id": "climate.room", "temperature": 23.5}

    # Disallowed actions and out-of-range values are rejected.
    assert not await panel.async_set("sensor.temp", action="turn_on")
    assert not await panel.async_set("scene.movie", action="turn_off")
    assert not await panel.async_set("light.sofa", action="open_cover")
    assert not await panel.async_set("climate.room", action="set_temperature", temperature=99.0)
    assert not await panel.async_set("light.sofa", action="turn_on", brightness_pct=True)

    # Fahrenheit setpoints pass both the message schema and entity bounds.
    parsed = _SET({"type": "set", "id": 2, "entity": "climate.room", "action": "set_temperature", "temperature": 72.0})
    assert parsed["temperature"] == 72.0
    hass.states.async_set(
        "climate.room", "heat", {"current_temperature": 68.0, "temperature": 70.0, "min_temp": 60, "max_temp": 85}
    )
    assert await panel.async_set("climate.room", action="set_temperature", temperature=72.0)


@pytest.mark.parametrize(
    ("hello", "error"),
    [
        ({**HELLO, "key": "wrong"}, "unauthorized"),
        ({**HELLO, "protocol": 2}, "unsupported_protocol"),
    ],
)
async def test_refused_hello(hass, entry, open_socket, hello, error):
    """A refusal says why and closes, without sending any states."""
    socket = await open_socket(hello)
    assert await socket.receive_json() == {"type": "error", "error": error}
    assert (await socket.receive()).data in (1000, None)


@pytest.mark.parametrize(
    "hello",
    [
        {"type": "set", "id": 1, "entity": LIGHT, "state": "on"},
        {**HELLO, "protocol": True},
    ],
)
async def test_first_message_must_be_hello(hass, entry, open_socket, hello):
    """Nothing works before a valid hello has been checked."""
    socket = await open_socket(hello)
    assert (await socket.receive()).data == 1000


async def test_panel_that_is_not_loaded_keeps_its_pairing(hass, entry, open_socket):
    """While Home Assistant starts or the panel is disabled, the tablet must not unpair itself."""
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    socket = await open_socket()
    assert (await socket.receive_json())["error"] == "not_ready"


async def test_removing_a_panel_revokes_its_key(hass, entry, open_socket):
    """The open page is closed at once and cannot come back."""
    socket = await open_socket()
    await socket.receive_json()
    await hass.config_entries.async_remove(entry.entry_id)
    assert (await socket.receive()).data == 1000
    again = await open_socket()
    assert (await again.receive_json())["error"] == "unauthorized"


async def test_bad_messages_are_ignored(hass, entry, open_socket):
    """Malformed input neither changes anything nor closes the page."""
    socket = await open_socket()
    await socket.receive_json()
    for bad in (
        "{",
        "[]",
        '{"type":"nope"}',
        '{"type":"timing","kind":"load","ms":NaN}',
        '{"type":"timing","kind":"load","ms":-1}',
        '{"type":"timing","kind":"load","ms":Infinity}',
        '{"type":"timing","kind":"load","ms":true}',
        '{"type":"timing","kind":"load","ms":50,"theme":"../bad"}',
        '{"type":"metrics"}',
        '{"type":"metrics","slow_frames":true}',
        '{"type":"metrics","memory_mb":NaN}',
        '{"type":"device","info":{},"readings":{"a":{"name":"x","value":NaN}}}',
        '{"type":"device","info":{},"readings":{"a":{"name":"x","value":true}}}',
        '{"type":"device","info":{},"readings":{"Bad Key":{"name":"x","value":1}}}',
        f'{{"type":"set","id":true,"entity":"{LIGHT}","state":"on"}}',
        f'{{"type":"set","id":1,"entity":"{LIGHT}"}}',
    ):
        await socket.send_str(bad)
    hass.states.async_set(LIGHT, "on")
    assert (await socket.receive_json())["type"] == "state"
    assert not entry.runtime_data.timings["load"]
    assert not entry.runtime_data.readings
    assert entry.runtime_data.slow_frames == 0
    assert entry.runtime_data.memory_mb is None


async def test_reports_become_sensors(hass, entry, open_socket):
    """Speed, health, version tags and tablet sensors show up in Home Assistant."""
    registry = er.async_get(hass)

    def value(platform, key):
        entity = registry.async_get_entity_id(platform, DOMAIN, f"panel-0001_{key}")
        return hass.states.get(entity)

    assert value("binary_sensor", "connected").state == "off"
    socket = await open_socket()
    await socket.receive_json()
    for ms in (40, 60, 500):
        await socket.send_json(
            {"type": "timing", "kind": "tap_feedback", "ms": ms, "theme": "comic", "layout_version": 2}
        )
    await socket.send_json({"type": "timing", "kind": "reconnect", "ms": 1250})
    await socket.send_json({"type": "metrics", "slow_frames": 3, "memory_mb": 14.2})
    await socket.send_json(
        {
            "type": "device",
            "info": {"app_version": "0.1.0", "webview": "106.0.5249.126", "os_version": "6.0.1"},
            "readings": {"battery": {"name": "Battery", "value": 85, "unit": "%"}},
        }
    )
    hass.states.async_set(LIGHT, "on")
    await socket.receive_json()
    await hass.async_block_till_done()
    assert value("binary_sensor", "connected").state == "on"
    feedback = value("sensor", "tap_feedback")
    assert float(feedback.state) == 60
    assert feedback.attributes["slowest_5_percent"] == 500
    assert feedback.attributes["samples"] == 3
    assert feedback.attributes["theme"] == "comic"
    assert feedback.attributes["layout_version"] == 2
    assert float(value("sensor", "reconnect").state) == 1250
    assert int(value("sensor", "slow_frames").state) == 3
    assert float(value("sensor", "memory_mb").state) == 14.2
    assert value("sensor", "webview").state == "106.0.5249.126"
    assert value("sensor", "reading_battery").state == "85"
    await socket.close()
    await hass.async_block_till_done()
    assert value("binary_sensor", "connected").state == "off"


async def test_page_needs_no_login_and_is_versioned(hass, entry, hass_client_no_auth):
    """The page and the files it names load, so an update replaces cached copies."""
    client = await hass_client_no_auth()
    page = await client.get("/flyscreen/")
    assert page.status == 200
    assert page.headers["Cache-Control"] == "no-cache"
    html = await page.text()
    assert "{{" not in html
    script = await client.get(html.split('<script src="')[1].split('"')[0])
    assert script.status == 200


def test_percentile():
    """Nearest rank, including a single value."""
    assert percentile([float(n) for n in range(1, 101)], 95) == 95
    assert percentile([7.0], 50) == 7


def test_translations_match():
    """Custom integrations are read from translations/, so the two files must agree."""
    root = Path(__file__).parents[2] / "custom_components/flyscreen"
    assert json.loads((root / "strings.json").read_text()) == json.loads((root / "translations/en.json").read_text())


def test_describe_light_dimmable_and_new_domains():
    """describe() serializes light dimmable metadata and all 5 new tile domains accurately."""
    # Light: dimmable when off with brightness-capable color mode, absent for onoff
    assert describe(State("light.dimmer", "off", {"supported_color_modes": ["brightness"]})) == {
        "state": "off",
        "dimmable": True,
    }
    assert describe(State("light.rgb", "off", {"supported_color_modes": {"rgb"}})) == {
        "state": "off",
        "dimmable": True,
    }
    assert describe(State("light.relay", "off", {"supported_color_modes": ["onoff"]})) == {"state": "off"}
    assert describe(State("light.on_bright", "on", {"brightness": 128})) == {
        "state": "on",
        "brightness": 50,
        "dimmable": True,
    }

    # input_boolean: matches switch
    assert describe(State("input_boolean.guest", "on")) == {"state": "on"}
    assert describe(State("input_boolean.guest", "off")) == {"state": "off"}

    # binary_sensor: includes non-empty string device_class
    assert describe(State("binary_sensor.front_door", "on", {"device_class": "door"})) == {
        "state": "on",
        "device_class": "door",
    }
    assert describe(State("binary_sensor.plain", "off", {"device_class": ""})) == {"state": "off"}
    assert describe(State("binary_sensor.plain", "off")) == {"state": "off"}

    # script: ready unless unavailable (never-run scripts/scenes report unknown)
    assert describe(State("script.goodnight", "off")) == {"state": "ready"}
    assert describe(State("script.goodnight", "on")) == {"state": "ready"}
    assert describe(State("script.goodnight", "unavailable")) == {"state": "unavailable"}
    assert describe(State("script.goodnight", "unknown")) == {"state": "ready"}

    # input_number: value, min, max, step (defaulting to 1.0), and unit
    assert describe(
        State(
            "input_number.volume",
            "42.5",
            {"min": 0, "max": 100, "step": 0.5, "unit_of_measurement": "%"},
        )
    ) == {"state": "42.5", "min": 0.0, "max": 100.0, "step": 0.5, "unit": "%", "value": 42.5}
    assert describe(
        State("input_number.target", "10", {"min": 5, "max": 20, "unit_of_measurement": "min"}),
        tile={"entity": "input_number.target", "type": "input_number", "unit": "m"},
    ) == {"state": "10", "min": 5.0, "max": 20.0, "step": 1.0, "unit": "m", "value": 10.0}
    assert describe(State("input_number.bad", "unavailable", {"min": float("nan"), "max": True, "step": 0})) == {
        "state": "unavailable",
        "step": 1.0,
    }
    assert describe(State("input_number.nan_state", "nan")) == {"state": "nan", "step": 1.0}
    assert describe(State("input_number.inf_state", "inf")) == {"state": "inf", "step": 1.0}

    # timer: finishes_at (non-empty string), remaining, duration
    assert describe(
        State(
            "timer.tea",
            "active",
            {
                "finishes_at": "2026-12-30T13:05:00+00:00",
                "remaining": "0:05:00",
                "duration": "0:10:00",
            },
        )
    ) == {
        "state": "active",
        "finishes_at": "2026-12-30T13:05:00+00:00",
        "remaining": "0:05:00",
        "duration": "0:10:00",
    }
    assert describe(State("timer.tea", "idle", {"finishes_at": "", "duration": "0:10:00"})) == {
        "state": "idle",
        "duration": "0:10:00",
    }
    assert describe(State("timer.tea", "paused", {"finishes_at": 12345, "remaining": "0:02:30"})) == {
        "state": "paused",
        "remaining": "0:02:30",
    }


async def test_domain_allowlist_for_new_tile_types(hass, entry):
    """All 5 new domains enforce strict service allowlists and bounds validation."""
    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [
            {"entity": "input_boolean.guest", "type": "input_boolean"},
            {"entity": "input_number.level", "type": "input_number"},
            {"entity": "timer.tea", "type": "timer"},
            {"entity": "binary_sensor.door", "type": "binary_sensor"},
            {"entity": "script.goodnight", "type": "script"},
        ],
    }
    hass.states.async_set("input_number.level", "50", {"min": 10, "max": 80, "step": 5})
    hass.states.async_set("binary_sensor.door", "off", {"device_class": "door"})
    panel = Panel(hass, entry, layout=layout, theme={"id": "minimal", "name": "Minimal", "version": 1})

    ib_on = async_mock_service(hass, "input_boolean", "turn_on")
    ib_off = async_mock_service(hass, "input_boolean", "turn_off")
    in_set = async_mock_service(hass, "input_number", "set_value")
    timer_start = async_mock_service(hass, "timer", "start")
    timer_cancel = async_mock_service(hass, "timer", "cancel")
    script_on = async_mock_service(hass, "script", "turn_on")

    # input_boolean: on/off work; other actions rejected
    assert await panel.async_set("input_boolean.guest", state="on")
    assert await panel.async_set("input_boolean.guest", state="off")
    assert await panel.async_set("input_boolean.guest", action="turn_on")
    assert await panel.async_set("input_boolean.guest", action="turn_off")
    assert len(ib_on) == 2
    assert len(ib_off) == 2
    assert not await panel.async_set("input_boolean.guest", action="start")
    assert not await panel.async_set("input_boolean.guest", action="set_value", value=1)

    # script: turn_on works; turn_off and other actions rejected
    assert await panel.async_set("script.goodnight", action="turn_on")
    assert script_on[0].data == {"entity_id": "script.goodnight"}
    assert not await panel.async_set("script.goodnight", action="turn_off")
    assert not await panel.async_set("script.goodnight", state="off")
    assert not await panel.async_set("script.goodnight", action="start")

    # binary_sensor: read-only, rejects all commands
    assert not await panel.async_set("binary_sensor.door", state="on")
    assert not await panel.async_set("binary_sensor.door", action="turn_on")
    assert not await panel.async_set("binary_sensor.door", action="turn_off")
    assert not await panel.async_set("binary_sensor.door", action="start")

    # timer: start and cancel work; other actions rejected
    assert await panel.async_set("timer.tea", action="start")
    assert timer_start[0].data == {"entity_id": "timer.tea"}
    assert await panel.async_set("timer.tea", action="cancel")
    assert timer_cancel[0].data == {"entity_id": "timer.tea"}
    assert not await panel.async_set("timer.tea", action="turn_on")
    assert not await panel.async_set("timer.tea", action="pause")
    assert not await panel.async_set("timer.tea", state="on")

    # input_number: set_value within [min, max] works; rejects out-of-range, bools, NaN/inf, wrong actions
    assert await panel.async_set("input_number.level", action="set_value", value=10)
    assert await panel.async_set("input_number.level", action="set_value", value=55.5)
    assert await panel.async_set("input_number.level", action="set_value", value=80)
    assert [c.data for c in in_set] == [
        {"entity_id": "input_number.level", "value": 10.0},
        {"entity_id": "input_number.level", "value": 55.5},
        {"entity_id": "input_number.level", "value": 80.0},
    ]
    for bad_value in (9.9, 80.1, True, False, float("nan"), float("inf"), float("-inf"), None):
        assert not await panel.async_set("input_number.level", action="set_value", value=bad_value)
    assert not await panel.async_set("input_number.level", action="turn_on")
    assert not await panel.async_set("input_number.level", state="on", value=50)
    assert len(in_set) == 3

    # input_number fails closed when state is missing, unavailable/unknown, or min/max bounds are missing
    extra_panel = Panel(
        hass,
        entry,
        layout={
            "version": 1,
            "theme": "minimal",
            "tiles": [
                {"entity": "input_number.missing", "type": "input_number"},
                {"entity": "input_number.unavail", "type": "input_number"},
                {"entity": "input_number.unknown_state", "type": "input_number"},
                {"entity": "input_number.no_bounds", "type": "input_number"},
                {"entity": "input_number.only_min", "type": "input_number"},
            ],
        },
        theme={"id": "minimal", "name": "Minimal", "version": 1},
    )
    hass.states.async_set("input_number.unavail", "unavailable", {"min": 0, "max": 100})
    hass.states.async_set("input_number.unknown_state", "unknown", {"min": 0, "max": 100})
    hass.states.async_set("input_number.no_bounds", "10", {})
    hass.states.async_set("input_number.only_min", "10", {"min": 0})
    for entity_id in (
        "input_number.missing",
        "input_number.unavail",
        "input_number.unknown_state",
        "input_number.no_bounds",
        "input_number.only_min",
    ):
        assert not await extra_panel.async_set(entity_id, action="set_value", value=10)
    assert len(in_set) == 3


async def test_tablet_ws_supports_value_and_new_domain_actions(hass, entry, open_socket):
    """Tablet WebSocket accepts value/start/cancel and enforces allowlist and bounds."""
    panel = entry.runtime_data
    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [
            {"entity": "input_number.level", "type": "input_number"},
            {"entity": "timer.tea", "type": "timer"},
            {"entity": "binary_sensor.door", "type": "binary_sensor"},
            {"entity": "script.goodnight", "type": "script"},
            {"entity": "input_boolean.guest", "type": "input_boolean"},
        ],
    }
    hass.states.async_set("input_number.level", "20", {"min": 0, "max": 100, "step": 1})
    hass.states.async_set("timer.tea", "idle", {"duration": "0:05:00"})
    hass.states.async_set("binary_sensor.door", "off", {"device_class": "door"})
    hass.states.async_set("script.goodnight", "off")
    hass.states.async_set("input_boolean.guest", "off")
    panel._async_apply_layout(layout, panel.theme)

    in_set = async_mock_service(hass, "input_number", "set_value")
    timer_start = async_mock_service(hass, "timer", "start")
    timer_cancel = async_mock_service(hass, "timer", "cancel")
    script_on = async_mock_service(hass, "script", "turn_on")
    ib_on = async_mock_service(hass, "input_boolean", "turn_on")

    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["states"]["input_number.level"]["value"] == 20.0
    assert welcome["states"]["binary_sensor.door"] == {"state": "off", "device_class": "door"}
    assert welcome["states"]["script.goodnight"] == {"state": "ready"}

    # Valid commands succeed
    await socket.send_json(
        {"type": "set", "id": 1, "entity": "input_number.level", "action": "set_value", "value": 75.5}
    )
    assert await socket.receive_json() == {"type": "result", "id": 1, "ok": True}
    assert in_set[0].data == {"entity_id": "input_number.level", "value": 75.5}

    await socket.send_json({"type": "set", "id": 2, "entity": "timer.tea", "action": "start"})
    assert await socket.receive_json() == {"type": "result", "id": 2, "ok": True}
    assert timer_start[0].data == {"entity_id": "timer.tea"}

    await socket.send_json({"type": "set", "id": 3, "entity": "timer.tea", "action": "cancel"})
    assert await socket.receive_json() == {"type": "result", "id": 3, "ok": True}
    assert timer_cancel[0].data == {"entity_id": "timer.tea"}

    await socket.send_json({"type": "set", "id": 4, "entity": "script.goodnight", "action": "turn_on"})
    assert await socket.receive_json() == {"type": "result", "id": 4, "ok": True}
    assert script_on[0].data == {"entity_id": "script.goodnight"}

    await socket.send_json({"type": "set", "id": 5, "entity": "input_boolean.guest", "state": "on"})
    assert await socket.receive_json() == {"type": "result", "id": 5, "ok": True}
    assert ib_on[0].data == {"entity_id": "input_boolean.guest"}

    # Out-of-range value, read-only binary_sensor, and unallowlisted entity return ok=False
    await socket.send_json(
        {"type": "set", "id": 6, "entity": "input_number.level", "action": "set_value", "value": 150}
    )
    assert await socket.receive_json() == {"type": "result", "id": 6, "ok": False}

    await socket.send_json({"type": "set", "id": 7, "entity": "binary_sensor.door", "action": "turn_on"})
    assert await socket.receive_json() == {"type": "result", "id": 7, "ok": False}

    await socket.send_json({"type": "set", "id": 8, "entity": "input_number.other", "action": "set_value", "value": 10})
    assert await socket.receive_json() == {"type": "result", "id": 8, "ok": False}

    # Malformed value types (bool/NaN/Infinity) are rejected by _SET schema and ignored cleanly
    for bad in (
        '{"type":"set","id":9,"entity":"input_number.level","action":"set_value","value":true}',
        '{"type":"set","id":10,"entity":"input_number.level","action":"set_value","value":NaN}',
        '{"type":"set","id":11,"entity":"input_number.level","action":"set_value","value":Infinity}',
    ):
        await socket.send_str(bad)
    hass.states.async_set("input_boolean.guest", "on")
    assert await socket.receive_json() == {
        "type": "state",
        "entity": "input_boolean.guest",
        "state": {"state": "on"},
    }
    assert len(in_set) == 1


async def test_compiled_tap_action_and_readonly_status_domains(hass, entry, hass_ws_client, open_socket):
    """Compiled tap_actions execute server-side without client targets; camera/alarm are read-only."""
    hass.states.async_set("binary_sensor.upstairs_heating", "off", {"friendly_name": "Upstairs"})
    hass.states.async_set("climate.living", "cool", {"friendly_name": "Living", "current_temperature": 23.0})
    hass.states.async_set("climate.heat_pump", "cool", {"friendly_name": "All off"})
    hass.states.async_set("camera.front_door", "idle", {"friendly_name": "Front door"})
    hass.states.async_set("alarm_control_panel.nvr", "armed_away", {"friendly_name": "NVR"})

    script_calls = []
    zone_calls = []
    climate_off_calls = []
    hass.services.async_register("script", "turn_on", lambda call: script_calls.append(dict(call.data)))
    hass.services.async_register("script", "living_heating", lambda call: zone_calls.append(dict(call.data)))
    hass.services.async_register("climate", "turn_off", lambda call: climate_off_calls.append(dict(call.data)))

    panel = entry.runtime_data
    panel._async_apply_layout(
        {
            "version": 1,
            "theme": "minimal",
            "tiles": [
                {
                    "entity": "binary_sensor.upstairs_heating",
                    "type": "binary_sensor",
                    "tap_action": {
                        "action": "perform-action",
                        "perform_action": "script.turn_on",
                        "executable": True,
                        "data": {"entity_id": "script.upstairs_heating_on"},
                    },
                },
                {
                    "entity": "climate.living",
                    "type": "climate",
                    "tap_action": {
                        "action": "perform-action",
                        "perform_action": "script.living_heating",
                        "executable": True,
                    },
                },
                {
                    "entity": "climate.heat_pump",
                    "type": "climate",
                    "confirm": True,
                    "tap_action": {
                        "action": "perform-action",
                        "perform_action": "climate.turn_off",
                        "executable": True,
                        "data": {"entity_id": ["climate.heat_pump", "climate.living"]},
                    },
                },
                {"entity": "camera.front_door", "type": "camera"},
                {"entity": "alarm_control_panel.nvr", "type": "alarm_control_panel"},
            ],
        },
        panel.theme,
    )

    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["states"]["camera.front_door"] == {"state": "idle"}
    assert welcome["states"]["alarm_control_panel.nvr"] == {"state": "armed_away"}

    # Execute compiled tap_actions via wire action='tap_action'
    await socket.send_json({"type": "set", "id": 1, "entity": "binary_sensor.upstairs_heating", "action": "tap_action"})
    assert await socket.receive_json() == {"type": "result", "id": 1, "ok": True}
    assert script_calls == [{"entity_id": "script.upstairs_heating_on"}]

    await socket.send_json({"type": "set", "id": 2, "entity": "climate.living", "action": "tap_action"})
    assert await socket.receive_json() == {"type": "result", "id": 2, "ok": True}
    assert zone_calls == [{}]

    await socket.send_json({"type": "set", "id": 3, "entity": "climate.heat_pump", "action": "tap_action"})
    assert await socket.receive_json() == {"type": "result", "id": 3, "ok": True}
    assert climate_off_calls == [{"entity_id": ["climate.heat_pump", "climate.living"]}]

    # Extra params alongside action='tap_action' are rejected
    await socket.send_json({"type": "set", "id": 4, "entity": "climate.living", "action": "tap_action", "state": "on"})
    assert await socket.receive_json() == {"type": "result", "id": 4, "ok": False}

    # Camera and alarm_control_panel are read-only (reject both default actions and missing tap_action)
    await socket.send_json({"type": "set", "id": 5, "entity": "camera.front_door", "action": "turn_on"})
    assert await socket.receive_json() == {"type": "result", "id": 5, "ok": False}

    await socket.send_json({"type": "set", "id": 6, "entity": "alarm_control_panel.nvr", "action": "tap_action"})
    assert await socket.receive_json() == {"type": "result", "id": 6, "ok": False}

    # Server-side re-validation rejects an unsafe tap_action even if injected directly into layout
    panel._tiles_by_entity["camera.front_door"]["tap_action"] = {
        "action": "perform-action",
        "perform_action": "shell_command.bad",
        "executable": True,
    }
    assert await panel.async_set("camera.front_door", action="tap_action") is False


async def test_page_type_state_cap_supports_large_taskmate_payload(hass, entry):
    """Page type state serialization preserves payloads up to 64 KB and enforces aggregate total cap."""
    import json

    from custom_components.flyscreen.const import MAX_PAGE_TYPE_STATE_BYTES, MAX_PAGE_TYPE_STATES_TOTAL_BYTES
    from custom_components.flyscreen.panel import describe_page_type_state

    assert MAX_PAGE_TYPE_STATE_BYTES == 64 * 1024
    assert MAX_PAGE_TYPE_STATES_TOTAL_BYTES == 256 * 1024
    chores = [{"id": f"c{i}", "name": f"Chore number {i}", "points": 5, "time_category": "morning"} for i in range(120)]
    hass.states.async_set("sensor.taskmate_chores", "120", {"chores": chores})
    described = describe_page_type_state(hass.states.get("sensor.taskmate_chores"))
    assert len(described["attributes"]["chores"]) == 120

    # Aggregate total cap bounds welcome.page_type_states when many near-cap entities are present
    panel = entry.runtime_data
    entity_ids = [f"sensor.big_page_type_{i}" for i in range(8)]
    for eid in entity_ids:
        hass.states.async_set(eid, "ok", {"blob": "x" * (50 * 1024)})
    panel._page_type_entities = entity_ids
    bundled = panel._page_type_states()
    assert len(bundled) == 8
    assert bundled["sensor.big_page_type_0"]["attributes"]["blob"] == "x" * (50 * 1024)
    assert bundled["sensor.big_page_type_7"] == {"state": "ok", "attributes": {}, "truncated": True}
    assert len(json.dumps(bundled, separators=(",", ":")).encode("utf-8")) <= MAX_PAGE_TYPE_STATES_TOTAL_BYTES + 2048


def test_describe_scene_and_script_unknown_stays_ready(hass):
    """Never-run scenes and scripts report 'unknown' in HA and must stay ready (only unavailable disables)."""
    from custom_components.flyscreen.panel import describe

    hass.states.async_set("scene.movie_night", "unknown")
    hass.states.async_set("script.bedtime", "unknown")
    hass.states.async_set("scene.broken", "unavailable")
    hass.states.async_set("script.offline", "unavailable")

    assert describe(hass.states.get("scene.movie_night")) == {"state": "ready"}
    assert describe(hass.states.get("script.bedtime")) == {"state": "ready"}
    assert describe(hass.states.get("scene.broken")) == {"state": "unavailable"}
    assert describe(hass.states.get("script.offline")) == {"state": "unavailable"}
    assert describe(None) == {"state": "unavailable"}

    # Optional entity icon and sensor/cover device_class flow through describe() for Lucide icon mapping.
    hass.states.async_set("input_boolean.holiday", "on", {"icon": "mdi:airplane"})
    hass.states.async_set("sensor.temp_in", "22.5", {"unit_of_measurement": "°C", "device_class": "temperature"})
    hass.states.async_set("cover.main_garage", "closed", {"device_class": "garage"})
    assert describe(hass.states.get("input_boolean.holiday")) == {"state": "on", "icon": "mdi:airplane"}
    assert describe(hass.states.get("sensor.temp_in")) == {
        "state": "22.5",
        "unit": "°C",
        "device_class": "temperature",
    }
    assert describe(hass.states.get("cover.main_garage")) == {"state": "closed", "device_class": "garage"}
