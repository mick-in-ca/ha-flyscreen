"""What a paired panel can and cannot do."""

import json
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.flyscreen.const import DOMAIN
from custom_components.flyscreen.http import _SET
from custom_components.flyscreen.panel import Panel, percentile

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
    assert await socket.receive_json() == {"type": "state", "entity": LIGHT, "state": {"state": "on", "brightness": 60}}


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
        '{"type":"timing","kind":"load","ms":50,"theme":"unknown"}',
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
