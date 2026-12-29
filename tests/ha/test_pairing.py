"""Adding a panel from Home Assistant."""

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.flyscreen.const import CONF_KEY_HASH, CONF_LIGHT, DOMAIN
from custom_components.flyscreen.pairing import hash_key

from .conftest import KEY

PAIR_URL = "http://192.0.2.5:8126/pair"
PANEL = {"protocol": 1, "id": "panel-0001", "name": "Hall panel", "model": "Tablet", "app_version": "0.1.0"}
FORM = {"host": " 192.0.2.5 ", "code": "123 456", "light": "light.sofa"}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow the one heartbeat timer aiohttp leaves behind when the server closes a socket."""
    return True


async def submit(hass, form=FORM):
    """Open the form and submit it."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(flow["flow_id"], form)


async def test_pairing_stores_only_a_hash_of_the_key(hass, aioclient_mock):
    """The panel gets the key; Home Assistant's config files do not."""
    aioclient_mock.post(PAIR_URL, json=PANEL)
    result = await submit(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hall panel"
    sent = aioclient_mock.mock_calls[0][2]
    assert sent["code"] == "123456"
    assert len(sent["key"]) >= 43
    assert result["data"][CONF_KEY_HASH] == hash_key(sent["key"])
    assert sent["key"] not in str(result["data"])


@pytest.mark.parametrize(
    ("status", "answer", "error"),
    [
        (403, {"error": "wrong_code"}, "wrong_code"),
        (429, {"error": "too_many_attempts"}, "too_many_attempts"),
        (400, {"error": "unsupported_protocol"}, "unsupported_protocol"),
        (500, {"error": "surprise"}, "not_a_panel"),
        (200, {"hello": "printer"}, "not_a_panel"),
        (200, {**PANEL, "protocol": 2}, "not_a_panel"),
        (200, ["x"], "not_a_panel"),
        (404, ["x"], "not_a_panel"),
    ],
)
async def test_refusals_keep_the_form_open(hass, aioclient_mock, status, answer, error):
    """Each refusal is explained and can be retried."""
    aioclient_mock.post(PAIR_URL, status=status, json=answer)
    result = await submit(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    aioclient_mock.post(PAIR_URL, json=PANEL)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], FORM)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_no_panel_at_the_address(hass, aioclient_mock):
    """A wrong IP address is explained."""
    aioclient_mock.post(PAIR_URL, exc=aiohttp.ClientConnectionError)
    assert (await submit(hass))["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize("host", ["http://192.0.2.5", "192.0.2.5/x", "a b"])
async def test_host_that_is_not_an_address(hass, aioclient_mock, host):
    """Odd input is an error on the form, not a crash."""
    result = await submit(hass, {**FORM, "host": host})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]


async def test_asks_for_the_address_when_the_panel_cannot_find_home_assistant(hass, aioclient_mock):
    """The typed address replaces the detected one, with the same code."""
    aioclient_mock.post(PAIR_URL, status=502, json={"error": "cannot_reach_ha"})
    result = await submit(hass)
    assert result["step_id"] == "address"
    flow = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow, {"url": "homeassistant.local"})
    assert result["errors"] == {"base": "invalid_url"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(PAIR_URL, json=PANEL)
    result = await hass.config_entries.flow.async_configure(flow, {"url": "http://192.0.2.9:8123/"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    sent = aioclient_mock.mock_calls[0][2]
    assert sent["urls"] == ["http://192.0.2.9:8123"]
    assert sent["code"] == "123456"


async def test_pairing_again_replaces_the_key(hass, entry, aioclient_mock, hass_client_no_auth):
    """A reinstalled app keeps its entry, and the old key stops working."""
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json({"type": "hello", "protocol": 1, "key": KEY})
    assert (await socket.receive_json())["type"] == "welcome"

    aioclient_mock.post(PAIR_URL, json=PANEL)
    result = await submit(hass)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "paired_again"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.data[CONF_KEY_HASH] != hash_key(KEY)
    assert entry.data[CONF_LIGHT] == "light.sofa"
    assert (await socket.receive()).data == 1000

    again = await client.ws_connect("/api/flyscreen/ws")
    await again.send_json({"type": "hello", "protocol": 1, "key": KEY})
    assert (await again.receive_json())["error"] == "unauthorized"


async def test_first_panel_can_reach_the_page_while_pairing(hass, aioclient_mock, hass_client_no_auth):
    """The panel checks the page before it accepts, when no panel exists yet."""
    assert await async_setup_component(hass, "http", {})
    # Home Assistant does this when its server starts, so pages can be added later.
    hass.http.app._router.freeze = lambda: None
    client = await hass_client_no_auth()
    seen = []

    async def answer(method, url, data):
        seen.append((await client.get("/flyscreen/")).status)
        socket = await client.ws_connect("/api/flyscreen/ws")
        await socket.send_json({"type": "hello", "protocol": 1, "key": data["key"]})
        seen.append((await socket.receive_json())["error"])
        await socket.close()
        return AiohttpClientMockResponse(method, url, json=PANEL)

    aioclient_mock.post(PAIR_URL, side_effect=answer)
    result = await submit(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert seen == [200, "not_ready"]


async def test_key_from_a_failed_pairing_is_worthless(hass, aioclient_mock, hass_client_no_auth):
    """A refused key is forgotten."""
    assert await async_setup_component(hass, "http", {})
    aioclient_mock.post(PAIR_URL, status=403, json={"error": "wrong_code"})
    await submit(hass)
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json({"type": "hello", "protocol": 1, "key": aioclient_mock.mock_calls[0][2]["key"]})
    assert (await socket.receive_json())["error"] == "unauthorized"
