"""Tests for Zeroconf discovery, area auto-layout and Lovelace dashboard import."""

import ipaddress
from types import SimpleNamespace

import pytest
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.const import CONF_HOST
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.flyscreen.const import CONF_LIGHT, DOMAIN
from custom_components.flyscreen.importer import async_import_dashboard, extract_tiles_from_lovelace
from custom_components.flyscreen.layout import async_load_layout, build_area_layout

PAIR_URL = "http://192.0.2.20:8126/pair"
PANEL = {"protocol": 1, "id": "panel-0002", "name": "Kitchen panel", "model": "Tablet", "app_version": "0.3.0"}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow the one heartbeat timer aiohttp leaves behind when the server closes a socket."""
    return True


def _discovery(ip="192.0.2.20", props=None):
    return ZeroconfServiceInfo(
        ip_address=ipaddress.ip_address(ip),
        ip_addresses=[ipaddress.ip_address(ip)],
        port=8126,
        hostname="flyscreen.local.",
        type="_flyscreen._tcp.local.",
        name="Kitchen._flyscreen._tcp.local.",
        properties=props if props is not None else {"id": "panel-0002", "name": "Kitchen panel"},
    )


async def test_zeroconf_discovery_pairs_without_light(hass, aioclient_mock):
    """A discovered panel only asks for the code and omits light when left blank."""
    aioclient_mock.post(PAIR_URL, json=PANEL)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["description_placeholders"] == {"name": "Kitchen panel", "host": "192.0.2.20"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "654 321"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen panel"
    assert CONF_LIGHT not in result["data"]
    assert result["data"][CONF_HOST] == "192.0.2.20"
    assert aioclient_mock.mock_calls[0][2]["code"] == "654321"


async def test_zeroconf_ignores_existing_panel_without_rewriting_host(hass, entry):
    """Unauthenticated mDNS packets must not overwrite a paired panel's stored host."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_discovery("192.0.2.99", {"id": "panel-0001", "name": "Hall panel"}),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.0.2.5"


@pytest.mark.parametrize(
    "bad_ip",
    ["not-an-ip", "127.0.0.1", "169.254.1.2", "0.0.0.0", "::", "224.0.0.1"],  # noqa: S104
)
async def test_zeroconf_invalid_address_aborts(hass, bad_ip):
    """A discovery packet without a valid unicast IP aborts safely."""
    bad = SimpleNamespace(ip_address=bad_ip, properties={}, name="Bad._flyscreen._tcp.local.")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_ZEROCONF}, data=bad)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery_info"


async def test_zeroconf_rejects_mismatched_panel_id(hass, aioclient_mock):
    """If the paired panel reports a different ID than advertised, pairing is refused."""
    aioclient_mock.post(PAIR_URL, json={**PANEL, "id": "panel-9999"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery())
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "123456"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_a_panel"}


async def test_zeroconf_falls_back_to_address_step(hass, aioclient_mock):
    """When a discovered panel cannot reach HA, the flow asks for HA's URL."""
    aioclient_mock.post(PAIR_URL, status=502, json={"error": "cannot_reach_ha"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery())
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "123456"})
    assert result["step_id"] == "address"

    aioclient_mock.clear_requests()
    aioclient_mock.post(PAIR_URL, json=PANEL)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"url": "http://192.0.2.9:8123"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_manual_user_flow_allows_omitting_light(hass, aioclient_mock):
    """Manual pairing keeps working when no initial light is selected."""
    aioclient_mock.post(PAIR_URL, json=PANEL)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"host": "192.0.2.20", "code": "123456"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_LIGHT not in result["data"]


async def test_build_area_layout_orders_and_filters(hass):
    """Area layout groups by area and domain, spans climate, and skips noise/unavailable."""
    area_reg = ar.async_get(hass)
    device_reg = dr.async_get(hass)
    entity_reg = er.async_get(hass)

    kitchen = area_reg.async_create("Kitchen")
    living = area_reg.async_create("Living room")
    cfg = MockConfigEntry(domain="test")
    cfg.add_to_hass(hass)
    dev = device_reg.async_get_or_create(
        config_entry_id=cfg.entry_id, identifiers={("test", "k1")}, name="Kitchen unit"
    )
    device_reg.async_update_device(dev.id, area_id=kitchen.id)

    def add(entity_id, state, attrs=None, *, area_id=None, device_id=None, disabled_by=None, hidden_by=None):
        entity_reg.async_get_or_create(
            entity_id.partition(".")[0],
            "test",
            entity_id.partition(".")[2],
            suggested_object_id=entity_id.partition(".")[2],
            disabled_by=disabled_by,
            hidden_by=hidden_by,
            device_id=device_id,
        )
        if area_id is not None:
            entity_reg.async_update_entity(entity_id, area_id=area_id)
        hass.states.async_set(entity_id, state, attrs or {})

    add("light.kitchen_main", "on", {"friendly_name": "Main"}, device_id=dev.id)
    add("climate.kitchen_ac", "cool", {"friendly_name": "AC"}, device_id=dev.id)
    add("sensor.kitchen_temp", "22.5", {"unit_of_measurement": "°C"}, area_id=kitchen.id)
    add("sensor.kitchen_noise", "ok", {}, area_id=kitchen.id)
    add("light.living_lamp", "off", {"friendly_name": "Lamp"}, area_id=living.id)
    add("light.disabled", "off", disabled_by=er.RegistryEntryDisabler.USER, area_id=kitchen.id)
    add("light.hidden", "off", hidden_by=er.RegistryEntryHider.USER, area_id=kitchen.id)
    add("light.offline", "unavailable", {"friendly_name": "Offline lamp"}, area_id=kitchen.id)
    add("media_player.tv", "playing", area_id=living.id)
    add("switch.unassigned", "off", {"friendly_name": "Hall plug"})

    layout = build_area_layout(hass, theme="comic")
    assert layout is not None
    assert layout["theme"] == "comic"
    assert layout["tiles"] == [
        {"entity": "climate.kitchen_ac", "type": "climate", "span": 2},
        {"entity": "light.kitchen_main", "type": "light"},
        {"entity": "light.offline", "type": "light"},
        {"entity": "sensor.kitchen_temp", "type": "sensor"},
        {"entity": "light.living_lamp", "type": "light"},
        {"entity": "switch.unassigned", "type": "switch"},
    ]


async def test_load_layout_persists_generated_area_layout_and_handles_empty(hass, tmp_path):
    """Generated area layouts are saved to disk; empty HA instances return tiles: []."""
    hass.config.config_dir = str(tmp_path)
    no_light_entry = MockConfigEntry(domain=DOMAIN, unique_id="panel-0003", data={CONF_HOST: "192.0.2.30"})

    empty_layout, _ = await async_load_layout(hass, no_light_entry)
    assert empty_layout["tiles"] == []

    area_reg = ar.async_get(hass)
    entity_reg = er.async_get(hass)
    area = area_reg.async_create("Lounge")
    ent = entity_reg.async_get_or_create("light", "test", "lounge_lamp", suggested_object_id="lounge_lamp")
    entity_reg.async_update_entity(ent.entity_id, area_id=area.id)
    hass.states.async_set(ent.entity_id, "on")

    layout, theme = await async_load_layout(hass, no_light_entry)
    assert layout["tiles"] == [{"entity": "light.lounge_lamp", "type": "light"}]
    assert theme["id"] == "minimal"
    assert (tmp_path / "flyscreen" / "panel-0003.json").is_file()


def test_extract_tiles_from_lovelace_sections_and_nested_cards():
    """Sections, nested stacks, entities cards and deduplication are handled cleanly."""
    config = {
        "views": [
            {
                "title": "Home",
                "sections": [
                    {
                        "cards": [
                            {"type": "tile", "entity": "light.kitchen", "name": "Kitchen"},
                            {"type": "thermostat", "entity": "climate.living"},
                            {
                                "type": "horizontal-stack",
                                "cards": [
                                    {"type": "button", "entity": "switch.fan"},
                                    {"type": "button", "entity": "light.kitchen"},  # duplicate
                                    {"type": "picture", "image": "/local/x.png"},
                                ],
                            },
                        ]
                    }
                ],
                "cards": [
                    {
                        "type": "entities",
                        "entities": [
                            "sensor.outside_temp",
                            {"entity": "cover.blinds", "name": "Blinds"},
                            "media_player.speaker",
                        ],
                    },
                    {
                        "type": "conditional",
                        "card": {"type": "button", "entity": "scene.movie"},
                    },
                ],
            }
        ]
    }
    result = extract_tiles_from_lovelace(config, theme="comic")
    assert result["imported_count"] == 6
    assert result["truncated_count"] == 0
    assert result["skipped_entities"] == ["media_player.speaker"]
    assert result["skipped_cards"] == ["picture"]
    assert result["layout"] == {
        "version": 1,
        "theme": "comic",
        "tiles": [
            {"entity": "light.kitchen", "type": "light", "name": "Kitchen"},
            {"entity": "climate.living", "type": "climate", "span": 2},
            {"entity": "switch.fan", "type": "switch"},
            {"entity": "sensor.outside_temp", "type": "sensor"},
            {"entity": "cover.blinds", "type": "cover", "name": "Blinds"},
            {"entity": "scene.movie", "type": "scene"},
        ],
    }


def test_extract_tiles_from_lovelace_empty_and_truncation():
    """Empty dashboards return layout None; oversized dashboards truncate cleanly."""
    empty = extract_tiles_from_lovelace({"views": [{"cards": [{"type": "markdown", "content": "hi"}]}]})
    assert empty["layout"] is None
    assert empty["imported_count"] == 0
    assert empty["skipped_cards"] == ["markdown"]

    many = {"views": [{"cards": [{"type": "button", "entity": f"light.l{i}"} for i in range(5)]}]}
    capped = extract_tiles_from_lovelace(many, max_tiles=3)
    assert capped["imported_count"] == 3
    assert capped["truncated_count"] == 2


def test_extract_tiles_caps_nesting_depth():
    """Deeply nested stacks stop at MAX_CARD_DEPTH instead of raising RecursionError."""
    card = {"type": "button", "entity": "light.deep"}
    for _ in range(30):
        card = {"type": "vertical-stack", "cards": [card]}
    result = extract_tiles_from_lovelace({"views": [{"cards": [card]}]})
    assert result["layout"] is None
    assert result["imported_count"] == 0


async def test_dashboards_ws_and_async_import(hass, entry, hass_ws_client):
    """Admin WS command lists Lovelace dashboards and async_import_dashboard handles missing ones."""

    class FakeDashboard:
        def __init__(self, title, mode, data):
            self.config = {"title": title}
            self.mode = mode
            self._data = data

        async def async_load(self, force=False):
            return self._data

    hass.data[LOVELACE_DATA] = SimpleNamespace(
        dashboards={
            None: FakeDashboard(
                "Overview", "storage", {"views": [{"cards": [{"type": "tile", "entity": "light.sofa"}]}]}
            ),
            "wall": FakeDashboard("Wall", "yaml", {"views": [{"cards": [{"type": "tile", "entity": "switch.lamp"}]}]}),
        }
    )

    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "flyscreen/dashboards"})
    msg = await ws.receive_json()
    assert msg["success"] is True
    assert msg["result"]["dashboards"] == [
        {"url_path": None, "title": "Overview", "mode": "storage"},
        {"url_path": "wall", "title": "Wall", "mode": "yaml"},
    ]

    imported = await async_import_dashboard(hass, "wall", theme="comic")
    assert imported["layout"]["tiles"] == [{"entity": "switch.lamp", "type": "switch"}]
    assert imported["layout"]["theme"] == "comic"

    with pytest.raises(ValueError, match="dashboard_not_found"):
        await async_import_dashboard(hass, "missing")


async def test_async_list_dashboards_marks_auto_gen_and_deduplicates_migrated_default(hass):
    """Auto-generated Overview reports mode='auto-gen', and migrated 'lovelace' suppresses empty None."""
    from custom_components.flyscreen.importer import async_list_dashboards

    class AutoGenDashboard:
        config = None
        mode = "storage"

        async def async_get_info(self):
            return {"mode": "auto-gen"}

    class SavedDashboard:
        def __init__(self, title):
            self.config = {"title": title}
            self.mode = "storage"

        async def async_get_info(self):
            return {"mode": "storage", "views": 1}

    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={None: AutoGenDashboard()})
    assert await async_list_dashboards(hass) == [{"url_path": None, "title": "Overview", "mode": "auto-gen"}]

    hass.data[LOVELACE_DATA] = SimpleNamespace(
        dashboards={None: AutoGenDashboard(), "lovelace": SavedDashboard("Overview")}
    )
    assert await async_list_dashboards(hass) == [{"url_path": "lovelace", "title": "Overview", "mode": "storage"}]

    class BrokenInfoDashboard:
        config = {"title": "Flaky"}
        mode = "storage"

        async def async_get_info(self):
            raise RuntimeError("info failed")

    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"flaky": BrokenInfoDashboard()})
    assert await async_list_dashboards(hass) == [{"url_path": "flaky", "title": "Flaky", "mode": "storage"}]
