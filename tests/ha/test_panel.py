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
from custom_components.flyscreen.panel import percentile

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
    """The page gets what it needs to draw, then every change."""
    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["layout"]["tiles"] == [{"entity": LIGHT, "type": "light", "name": "Sofa"}]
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
        '{"type":"device","info":{},"readings":{"a":{"name":"x","value":NaN}}}',
        '{"type":"device","info":{},"readings":{"a":{"name":"x","value":true}}}',
        '{"type":"device","info":{},"readings":{"Bad Key":{"name":"x","value":1}}}',
        f'{{"type":"set","id":true,"entity":"{LIGHT}","state":"on"}}',
    ):
        await socket.send_str(bad)
    hass.states.async_set(LIGHT, "on")
    assert (await socket.receive_json())["type"] == "state"
    assert not entry.runtime_data.timings["load"]
    assert not entry.runtime_data.readings


async def test_reports_become_sensors(hass, entry, open_socket):
    """Speed, versions and tablet sensors show up in Home Assistant."""
    registry = er.async_get(hass)

    def value(platform, key):
        entity = registry.async_get_entity_id(platform, DOMAIN, f"panel-0001_{key}")
        return hass.states.get(entity)

    assert value("binary_sensor", "connected").state == "off"
    socket = await open_socket()
    await socket.receive_json()
    for ms in (40, 60, 500):
        await socket.send_json({"type": "timing", "kind": "tap_feedback", "ms": ms})
    await socket.send_json(
        {
            "type": "device",
            "info": {"app_version": "0.1.0", "webview": "44.0.2403.119", "os_version": "6.0.1"},
            "readings": {"proximity": {"name": "Proximity", "value": 5, "unit": "cm"}},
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
    assert value("sensor", "webview").state == "44.0.2403.119"
    assert value("sensor", "reading_proximity").state == "5"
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
