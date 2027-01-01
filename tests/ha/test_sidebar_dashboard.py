"""Tests for per-panel HA sidebar dashboard registration and dual-allowlist auth."""

from types import SimpleNamespace

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import frontend
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.const import CONF_HOST
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser

from custom_components.flyscreen.const import (
    CONF_KEY_HASH,
    CONF_LIGHT,
    CONF_SIDEBAR_ADMIN_ONLY,
    CONF_SIDEBAR_ENABLED,
    CONF_SIDEBAR_ICON,
    CONF_SIDEBAR_TITLE,
    DOMAIN,
)
from custom_components.flyscreen.pairing import hash_key
from custom_components.flyscreen.panel import sidebar_url_path

from .conftest import KEY


def _enable_fake_frontend(hass):
    """Enable HA's frontend panel registry in tests without loading frontend assets."""
    hass.config.components.add("frontend")
    hass.data.setdefault(frontend.DATA_PANELS, {})


async def _create_non_admin_ws(hass, hass_ws_client, policy):
    """Create a non-admin HA user with a specific PolicyPermissions policy and open WS client."""
    user = MockUser(name="Limited User").add_to_hass(hass)
    user.mock_policy(policy)
    refresh_token = await hass.auth.async_create_refresh_token(user, client_id="https://example.com")
    access_token = hass.auth.async_create_access_token(refresh_token)
    ws = await hass_ws_client(hass, access_token=access_token)
    return user, ws


def test_sidebar_url_path_is_deterministic_and_safe():
    """Sidebar url_path never collides with 'flyscreen' and handles unusual IDs."""
    p1 = sidebar_url_path("01JXYZABC_1234567890-extra-long")
    assert p1 == sidebar_url_path("01JXYZABC_1234567890-extra-long")
    assert p1.startswith("flyscreen-")
    assert p1 != "flyscreen"
    assert len(p1) <= len("flyscreen-") + 24

    p_symbols = sidebar_url_path("!!!@@@###")
    assert p_symbols.startswith("flyscreen-")
    assert len(p_symbols) > len("flyscreen-")


async def test_set_sidebar_registers_updates_and_unregisters_panel(hass, entry, hass_ws_client):
    """Toggling flyscreen/set_sidebar registers/updates/removes HA sidebar entry, and unload cleans it up."""
    _enable_fake_frontend(hass)
    ws = await hass_ws_client(hass)
    url_path = entry.runtime_data.sidebar_config["url_path"]
    assert url_path != "flyscreen"
    assert url_path not in hass.data[frontend.DATA_PANELS]

    # Enable with custom title/icon (admin_only defaults to True)
    await ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": True,
            "title": "Hall Tablet",
            "icon": "mdi:wall-sconce",
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["sidebar"] == {
        "enabled": True,
        "title": "Hall Tablet",
        "icon": "mdi:wall-sconce",
        "admin_only": True,
        "url_path": url_path,
    }
    registered = hass.data[frontend.DATA_PANELS][url_path]
    assert registered.frontend_url_path == url_path
    assert registered.sidebar_title == "Hall Tablet"
    assert registered.sidebar_icon == "mdi:wall-sconce"
    assert registered.require_admin is True
    assert registered.config["entry_id"] == entry.entry_id
    assert registered.config["_panel_custom"]["name"] == "flyscreen-sidebar-panel"
    assert "/sidebar-panel.js?v=" in registered.config["_panel_custom"]["module_url"]

    # Update to empty title/icon (fallbacks) and admin_only=False
    await ws.send_json(
        {
            "id": 2,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "title": "",
            "icon": "",
            "admin_only": False,
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["sidebar"]["admin_only"] is False
    assert res["result"]["sidebar"]["icon"] == "mdi:tablet-dashboard"
    registered = hass.data[frontend.DATA_PANELS][url_path]
    assert registered.sidebar_title == entry.title
    assert registered.sidebar_icon == "mdi:tablet-dashboard"
    assert registered.require_admin is False

    # Disable removes panel cleanly
    await ws.send_json(
        {
            "id": 3,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": False,
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["sidebar"]["enabled"] is False
    assert url_path not in hass.data[frontend.DATA_PANELS]

    # Re-enable, then unloading the config entry unregisters the sidebar panel
    await ws.send_json(
        {
            "id": 4,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": True,
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert url_path in hass.data[frontend.DATA_PANELS]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert url_path not in hass.data[frontend.DATA_PANELS]


async def test_setup_entry_syncs_enabled_sidebar_on_startup(hass, entry):
    """A panel already enabled in options registers its sidebar entry when loaded."""
    _enable_fake_frontend(hass)
    extra = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-0002",
        title="Kitchen Panel",
        data={
            CONF_HOST: "192.0.2.6",
            CONF_KEY_HASH: hash_key(KEY + "-2"),
            CONF_LIGHT: "light.sofa",
        },
        options={
            CONF_SIDEBAR_ENABLED: True,
            CONF_SIDEBAR_TITLE: "Kitchen",
            CONF_SIDEBAR_ICON: "mdi:stove",
            CONF_SIDEBAR_ADMIN_ONLY: False,
        },
    )
    extra.add_to_hass(hass)
    assert await hass.config_entries.async_setup(extra.entry_id)
    await hass.async_block_till_done()

    url_path = sidebar_url_path(extra.entry_id)
    registered = hass.data[frontend.DATA_PANELS][url_path]
    assert registered.sidebar_title == "Kitchen"
    assert registered.sidebar_icon == "mdi:stove"
    assert registered.require_admin is False
    assert registered.config["entry_id"] == extra.entry_id

    assert await hass.config_entries.async_unload(extra.entry_id)
    await hass.async_block_till_done()
    assert url_path not in hass.data[frontend.DATA_PANELS]


async def test_set_sidebar_rejects_non_admin_and_invalid_inputs(
    hass, entry, hass_ws_client, hass_read_only_access_token
):
    """flyscreen/set_sidebar requires admin and validates icon format, title length and entry_id."""
    ro_ws = await hass_ws_client(hass, access_token=hass_read_only_access_token)
    await ro_ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": True,
        }
    )
    res = await ro_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    admin_ws = await hass_ws_client(hass)
    for req_id, bad_icon in enumerate(
        ("tablet-dashboard", "mdi:Tablet", "mdi:bad_icon", "mdi:", "http://evil/icon"), start=1
    ):
        await admin_ws.send_json(
            {
                "id": req_id,
                "type": "flyscreen/set_sidebar",
                "entry_id": entry.entry_id,
                "icon": bad_icon,
            }
        )
        res = await admin_ws.receive_json()
        assert res["success"] is False
        assert res["error"]["code"] == "invalid_format"

    await admin_ws.send_json(
        {
            "id": 10,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "title": "x" * 41,
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_format"

    await admin_ws.send_json(
        {
            "id": 11,
            "type": "flyscreen/set_sidebar",
            "entry_id": "missing-entry",
            "enabled": True,
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "not_found"


async def test_sidebar_auth_and_dual_allowlist_enforcement(hass, entry, hass_ws_client, hass_admin_user):
    """Sidebar WS commands enforce sidebar_enabled, admin_only, HA PolicyPermissions and panel allowlist."""
    _enable_fake_frontend(hass)

    # Set up entities:
    # A (light.sofa): in panel allowlist; non-admin has READ + CONTROL
    # B (light.kitchen): in panel allowlist; non-admin has READ only (NO CONTROL)
    # C (light.garage): NOT in panel allowlist; non-admin has READ + CONTROL
    # D (switch.secret): in panel allowlist; non-admin has NO READ and NO CONTROL
    # Condition entity (binary_sensor.secret_door): non-admin has NO READ
    hass.states.async_set("light.sofa", "off", {"friendly_name": "Sofa"})
    hass.states.async_set("light.kitchen", "off", {"friendly_name": "Kitchen"})
    hass.states.async_set("light.garage", "off", {"friendly_name": "Garage"})
    hass.states.async_set("switch.secret", "on", {"friendly_name": "Secret"})
    hass.states.async_set("binary_sensor.secret_door", "on")

    class FakeDashboard:
        def __init__(self, data):
            self.config = {"title": "Home"}
            self.mode = "storage"
            self._data = data

        async def async_load(self, force=False):
            return self._data

    dashboard_data = {
        "views": [
            {
                "path": "living",
                "title": "Living",
                "sections": [
                    {
                        "title": "Lights",
                        "cards": [
                            {"type": "tile", "entity": "light.sofa"},
                            {"type": "tile", "entity": "light.kitchen"},
                            {
                                "type": "tile",
                                "entity": "switch.secret",
                                "visibility": [
                                    {"condition": "state", "entity": "binary_sensor.secret_door", "state": "on"}
                                ],
                            },
                        ],
                    }
                ],
            },
            {
                "path": "private",
                "title": "Private",
                "sections": [
                    {
                        "title": "Hidden",
                        "cards": [{"type": "tile", "entity": "switch.secret"}],
                    }
                ],
            },
        ]
    }
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"home": FakeDashboard(dashboard_data)})

    calls = []

    async def record_call(call):
        calls.append((call.domain, call.service, dict(call.data), call.context.user_id))

    hass.services.async_register("light", "turn_on", record_call)
    hass.services.async_register("switch", "turn_off", record_call)

    admin_ws = await hass_ws_client(hass)
    await admin_ws.send_json(
        {"id": 1, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "home"}
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True

    non_admin, user_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    "light.sofa": {POLICY_READ: True, POLICY_CONTROL: True},
                    "light.kitchen": {POLICY_READ: True, POLICY_CONTROL: False},
                    "light.garage": {POLICY_READ: True, POLICY_CONTROL: True},
                }
            }
        },
    )

    # 1. When sidebar_enabled=False: both admin and non-admin are rejected
    for client in (admin_ws, user_ws):
        await client.send_json({"id": 10, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
        res = await client.receive_json()
        assert res["success"] is False
        assert res["error"]["code"] == "unauthorized"

        await client.send_json(
            {
                "id": 11,
                "type": "flyscreen/sidebar_command",
                "entry_id": entry.entry_id,
                "entity": "light.sofa",
                "state": "on",
            }
        )
        res = await client.receive_json()
        assert res["success"] is False
        assert res["error"]["code"] == "unauthorized"
    assert calls == []

    # 2. Enable sidebar with default admin_only=True: non-admin rejected, admin succeeds
    await admin_ws.send_json({"id": 20, "type": "flyscreen/set_sidebar", "entry_id": entry.entry_id, "enabled": True})
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"]["sidebar"]["admin_only"] is True

    await user_ws.send_json({"id": 21, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    await user_ws.send_json(
        {
            "id": 22,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "light.sofa",
            "state": "on",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    await admin_ws.send_json({"id": 23, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert set(res["result"]["states"].keys()) == {"light.sofa", "light.kitchen", "switch.secret"}
    assert len(res["result"]["layout"]["views"]) == 2

    await admin_ws.send_json(
        {
            "id": 24,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "light.sofa",
            "state": "on",
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("light", "turn_on", {"entity_id": "light.sofa"}, hass_admin_user.id)]
    calls.clear()

    # 3. Allow non-admin users (sidebar_admin_only=False)
    await admin_ws.send_json(
        {"id": 30, "type": "flyscreen/set_sidebar", "entry_id": entry.entry_id, "admin_only": False}
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"]["sidebar"]["admin_only"] is False

    # 3a. Non-admin sidebar_panel omits entity D (switch.secret) from states, tiles, and views,
    #     and omits unreadable condition_entities
    await user_ws.send_json({"id": 31, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
    res = await user_ws.receive_json()
    assert res["success"] is True
    payload = res["result"]
    assert set(payload["states"].keys()) == {"light.sofa", "light.kitchen"}
    assert [t["entity"] for t in payload["layout"]["tiles"]] == ["light.sofa", "light.kitchen"]
    assert len(payload["layout"]["views"]) == 1
    assert payload["layout"]["views"][0]["path"] == "living"
    view_entities = [
        item["entity"]
        for section in payload["layout"]["views"][0]["sections"]
        for group in section["groups"]
        for item in group["items"]
    ]
    assert view_entities == ["light.sofa", "light.kitchen"]
    assert payload["condition_entities"] == []

    # 3b. Entity A (in allowlist + POLICY_CONTROL): succeeds with non_admin user_id in context
    await user_ws.send_json(
        {
            "id": 32,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "light.sofa",
            "state": "on",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("light", "turn_on", {"entity_id": "light.sofa"}, non_admin.id)]
    calls.clear()

    # 3c. Entity B (in allowlist, NO POLICY_CONTROL): rejected as unauthorized (no privilege escalation)
    await user_ws.send_json(
        {
            "id": 33,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "light.kitchen",
            "state": "on",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"
    assert calls == []

    # 3d. Entity C (NOT in allowlist, HAS POLICY_CONTROL): returns ok=False (cannot bypass panel allowlist)
    await user_ws.send_json(
        {
            "id": 34,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "light.garage",
            "state": "on",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": False}
    assert calls == []

    # 3e. Entity D (in allowlist, NO READ/CONTROL): rejected as unauthorized
    await user_ws.send_json(
        {
            "id": 35,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "switch.secret",
            "state": "off",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"
    assert calls == []

    # 3f. Missing state/action and unknown entry_id
    await user_ws.send_json(
        {
            "id": 36,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "light.sofa",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_command"

    await user_ws.send_json({"id": 37, "type": "flyscreen/sidebar_panel", "entry_id": "missing"})
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "not_found"

    await user_ws.send_json(
        {
            "id": 38,
            "type": "flyscreen/sidebar_command",
            "entry_id": "missing",
            "entity": "light.sofa",
            "state": "on",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "not_found"


async def test_sidebar_and_admin_commands_accept_value_and_enforce_permissions(
    hass, entry, hass_ws_client, hass_admin_user
):
    """flyscreen/sidebar_command and flyscreen/command accept value and enforce permissions + allowlist."""
    _enable_fake_frontend(hass)

    hass.states.async_set("input_number.volume", "30", {"min": 0, "max": 100, "step": 5})
    hass.states.async_set("input_number.locked_num", "10", {"min": 0, "max": 50})
    hass.states.async_set("input_number.off_panel", "25", {"min": 0, "max": 100})
    hass.states.async_set("timer.tea", "idle", {"duration": "0:05:00"})

    class FakeDashboard:
        def __init__(self, data):
            self.config = {"title": "Controls"}
            self.mode = "storage"
            self._data = data

        async def async_load(self, force=False):
            return self._data

    dashboard_data = {
        "views": [
            {
                "path": "controls",
                "title": "Controls",
                "sections": [
                    {
                        "title": "Helpers",
                        "cards": [
                            {"type": "tile", "entity": "input_number.volume"},
                            {"type": "tile", "entity": "input_number.locked_num"},
                            {"type": "tile", "entity": "timer.tea"},
                        ],
                    }
                ],
            }
        ]
    }
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"controls": FakeDashboard(dashboard_data)})

    calls = []

    async def record_call(call):
        calls.append((call.domain, call.service, dict(call.data), call.context.user_id))

    hass.services.async_register("input_number", "set_value", record_call)
    hass.services.async_register("timer", "start", record_call)
    hass.services.async_register("timer", "cancel", record_call)

    admin_ws = await hass_ws_client(hass)
    await admin_ws.send_json(
        {"id": 1, "type": "flyscreen/bind_dashboard", "entry_id": entry.entry_id, "dashboard": "controls"}
    )
    assert (await admin_ws.receive_json())["success"] is True

    # Admin flyscreen/command forwards value and enforces bounds
    await admin_ws.send_json(
        {
            "id": 2,
            "type": "flyscreen/command",
            "entry_id": entry.entry_id,
            "entity": "input_number.volume",
            "action": "set_value",
            "value": 65,
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [
        ("input_number", "set_value", {"entity_id": "input_number.volume", "value": 65.0}, hass_admin_user.id)
    ]
    calls.clear()

    # Enable sidebar for non-admin users
    await admin_ws.send_json(
        {
            "id": 3,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": True,
            "admin_only": False,
        }
    )
    assert (await admin_ws.receive_json())["success"] is True

    non_admin, user_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    "input_number.volume": {POLICY_READ: True, POLICY_CONTROL: True},
                    "input_number.locked_num": {POLICY_READ: True, POLICY_CONTROL: False},
                    "input_number.off_panel": {POLICY_READ: True, POLICY_CONTROL: True},
                    "timer.tea": {POLICY_READ: True, POLICY_CONTROL: True},
                }
            }
        },
    )

    # Non-admin with POLICY_CONTROL + panel allowlist can set_value and start/cancel timer
    await user_ws.send_json(
        {
            "id": 10,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "input_number.volume",
            "action": "set_value",
            "value": 45.5,
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("input_number", "set_value", {"entity_id": "input_number.volume", "value": 45.5}, non_admin.id)]
    calls.clear()

    await user_ws.send_json(
        {
            "id": 11,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "timer.tea",
            "action": "start",
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("timer", "start", {"entity_id": "timer.tea"}, non_admin.id)]
    calls.clear()

    # Out-of-range value rejected by panel allowlist
    await user_ws.send_json(
        {
            "id": 12,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "input_number.volume",
            "action": "set_value",
            "value": 200,
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": False}
    assert calls == []

    # Boolean value rejected by WS schema
    await user_ws.send_json(
        {
            "id": 13,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "input_number.volume",
            "action": "set_value",
            "value": True,
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_format"
    assert calls == []

    # Entity in allowlist without POLICY_CONTROL rejected as unauthorized
    await user_ws.send_json(
        {
            "id": 14,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "input_number.locked_num",
            "action": "set_value",
            "value": 20,
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"
    assert calls == []

    # Entity NOT in allowlist with POLICY_CONTROL returns ok=False
    await user_ws.send_json(
        {
            "id": 15,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "input_number.off_panel",
            "action": "set_value",
            "value": 20,
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": False}
    assert calls == []

    # Admin still succeeds with admin context on sidebar_command
    await admin_ws.send_json(
        {
            "id": 16,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "timer.tea",
            "action": "cancel",
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("timer", "cancel", {"entity_id": "timer.tea"}, hass_admin_user.id)]


async def test_sidebar_panel_filters_trends_by_policy_read(hass, entry, hass_ws_client):
    """Non-admin flyscreen/sidebar_panel filters trends strictly by POLICY_READ; admin gets all."""
    _enable_fake_frontend(hass)

    hass.states.async_set("sensor.public_power", "240", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.secret_energy", "12.5", {"unit_of_measurement": "kWh"})

    panel = entry.runtime_data
    panel._async_apply_layout(
        {
            "version": 1,
            "theme": "minimal",
            "tiles": [
                {"entity": "sensor.public_power", "type": "sensor", "sparkline": "hourly_line"},
                {"entity": "sensor.secret_energy", "type": "sensor", "sparkline": "daily_bars"},
            ],
        },
        panel.theme,
    )
    panel._trends = {
        "sensor.public_power": {"kind": "hourly_line", "values": [100.0, 240.0]},
        "sensor.secret_energy": {"kind": "daily_bars", "values": [5.0, 12.5]},
    }

    admin_ws = await hass_ws_client(hass)
    await admin_ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": True,
            "admin_only": False,
        }
    )
    assert (await admin_ws.receive_json())["success"] is True

    # Admin flyscreen/panels and flyscreen/sidebar_panel see both trend series.
    await admin_ws.send_json({"id": 2, "type": "flyscreen/panels"})
    panels_res = await admin_ws.receive_json()
    assert panels_res["success"] is True
    assert panels_res["result"]["panels"][0]["trends"] == panel._trends

    await admin_ws.send_json({"id": 3, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
    admin_sidebar_res = await admin_ws.receive_json()
    assert admin_sidebar_res["success"] is True
    assert admin_sidebar_res["result"]["trends"] == panel._trends

    # Non-admin with POLICY_READ only on sensor.public_power receives only that trend series.
    _, user_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    "sensor.public_power": {POLICY_READ: True},
                }
            }
        },
    )
    await user_ws.send_json({"id": 4, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
    user_res = await user_ws.receive_json()
    assert user_res["success"] is True
    assert user_res["result"]["trends"] == {
        "sensor.public_power": {"kind": "hourly_line", "values": [100.0, 240.0]},
    }

    # Live panel trend refresh updates tablet connections only (not sidebar WS),
    # and subsequent sidebar refreshes remain filtered by POLICY_READ.
    assert not panel.connected
    panel._trends = {
        "sensor.public_power": {"kind": "hourly_line", "values": [150.0, 300.0]},
        "sensor.secret_energy": {"kind": "daily_bars", "values": [6.0, 15.0]},
    }
    panel._broadcast({"type": "trends", "trends": dict(panel._trends)})

    await user_ws.send_json({"id": 5, "type": "flyscreen/sidebar_panel", "entry_id": entry.entry_id})
    user_res_2 = await user_ws.receive_json()
    assert user_res_2["success"] is True
    assert user_res_2["result"]["trends"] == {
        "sensor.public_power": {"kind": "hourly_line", "values": [150.0, 300.0]},
    }


async def test_sidebar_command_tap_action_enforces_target_permissions(hass, entry, hass_ws_client):
    """Non-admin sidebar tap_action requires POLICY_READ on tile and POLICY_CONTROL on all target entities."""
    _enable_fake_frontend(hass)

    hass.states.async_set("binary_sensor.upstairs_heating", "off", {"friendly_name": "Upstairs"})
    hass.states.async_set("climate.heat_pump", "cool", {"friendly_name": "All off"})

    calls: list[tuple[str, str, dict, str | None]] = []
    hass.services.async_register(
        "script", "turn_on", lambda call: calls.append(("script", "turn_on", dict(call.data), call.context.user_id))
    )
    hass.services.async_register(
        "climate",
        "turn_off",
        lambda call: calls.append(("climate", "turn_off", dict(call.data), call.context.user_id)),
    )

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
                    "entity": "climate.heat_pump",
                    "type": "climate",
                    "tap_action": {
                        "action": "perform-action",
                        "perform_action": "climate.turn_off",
                        "executable": True,
                        "data": {"entity_id": ["climate.heat_pump", "climate.master"]},
                    },
                },
            ],
        },
        panel.theme,
    )

    admin_ws = await hass_ws_client(hass)
    await admin_ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/set_sidebar",
            "entry_id": entry.entry_id,
            "enabled": True,
            "admin_only": False,
        }
    )
    assert (await admin_ws.receive_json())["success"] is True

    # Non-admin with read on binary_sensor + control on script succeeds, and records user_id
    allowed_user, allowed_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    "binary_sensor.upstairs_heating": {POLICY_READ: True},
                    "script.upstairs_heating_on": {POLICY_CONTROL: True},
                    "climate.heat_pump": {POLICY_READ: True, POLICY_CONTROL: True},
                }
            }
        },
    )
    await allowed_ws.send_json(
        {
            "id": 2,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "binary_sensor.upstairs_heating",
            "action": "tap_action",
        }
    )
    res_ok = await allowed_ws.receive_json()
    assert res_ok["success"] is True
    assert res_ok["result"] == {"ok": True}
    assert calls == [("script", "turn_on", {"entity_id": "script.upstairs_heating_on"}, allowed_user.id)]

    # Multi-target tap_action is rejected if ANY target entity (climate.master) lacks POLICY_CONTROL
    await allowed_ws.send_json(
        {
            "id": 3,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "climate.heat_pump",
            "action": "tap_action",
        }
    )
    res_partial = await allowed_ws.receive_json()
    assert res_partial["success"] is False
    assert res_partial["error"]["code"] == "unauthorized"

    # Non-admin with read on binary_sensor but NO control on script.upstairs_heating_on is rejected
    _, readonly_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    "binary_sensor.upstairs_heating": {POLICY_READ: True},
                }
            }
        },
    )
    await readonly_ws.send_json(
        {
            "id": 4,
            "type": "flyscreen/sidebar_command",
            "entry_id": entry.entry_id,
            "entity": "binary_sensor.upstairs_heating",
            "action": "tap_action",
        }
    )
    res_denied = await readonly_ws.receive_json()
    assert res_denied["success"] is False
    assert res_denied["error"]["code"] == "unauthorized"
    assert len(calls) == 1
