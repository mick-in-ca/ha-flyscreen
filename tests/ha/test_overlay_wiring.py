"""Integration tests for overlay wiring, custom CSS delivery, trend refresh, inspect, and recipe export."""

import asyncio
from types import SimpleNamespace

import pytest
import yaml
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.const import CONF_HOST
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.flyscreen.const import (
    CONF_DASHBOARD,
    CONF_KEY_HASH,
    CONF_LIGHT,
    CONF_SIDEBAR_ENABLED,
    CONF_THEME,
    DOMAIN,
)
from custom_components.flyscreen.pairing import hash_key

from .conftest import KEY, LIGHT

HELLO = {"type": "hello", "protocol": 1, "key": KEY}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow aiohttp heartbeat timer left behind when closing sockets."""
    return True


class FakeDashboard:
    """In-memory Lovelace dashboard stub."""

    def __init__(self, title, data):
        self.config = {"title": title}
        self.mode = "storage"
        self.data = data

    async def async_load(self, force=False):
        """Return configured Lovelace dashboard dict."""
        return self.data


def _sample_dashboard():
    return {
        "views": [
            {
                "path": "family_home",
                "title": "Family Room",
                "max_columns": 3,
                "sections": [
                    {
                        "title": "Living Room",
                        "cards": [
                            {"type": "heading", "heading": "Blinds"},
                            {"type": "tile", "entity": "cover.living_blinds", "name": "Living Blinds"},
                            {"type": "tile", "entity": "light.sofa_lamp", "name": "Sofa Lamp"},
                            {
                                "type": "tile",
                                "entity": "switch.secret_siren",
                                "name": "Secret Siren",
                                "visibility": [
                                    {"condition": "state", "entity": "binary_sensor.alarm", "state": "on"},
                                ],
                            },
                        ],
                    },
                    {
                        "title": "Energy",
                        "cards": [
                            {
                                "type": "sensor",
                                "entity": "sensor.grid_power",
                                "name": "Grid Power",
                                "graph": "line",
                            },
                            {
                                "type": "tile",
                                "entity": "sensor.monthly_cost",
                                "name": "Monthly Cost",
                            },
                        ],
                    },
                ],
            }
        ]
    }


async def _connect(hass_client_no_auth):
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json(HELLO)
    welcome = await socket.receive_json()
    return socket, welcome


async def _recv_with_timeout(socket, wait_seconds=0.35):
    async with asyncio.timeout(wait_seconds):
        return await socket.receive_json()


async def test_startup_overlay_theme_css_inspect_and_reload(
    hass, tmp_path, hass_client_no_auth, hass_ws_client, monkeypatch
):
    """Startup loads panel overlay & CSS, respects CONF_THEME, updates on reload, and reports inspect rules."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    flyscreen_dir.mkdir()
    (flyscreen_dir / "custom.css").write_text(".tile.is-alert { border-color: #d93025; }\n", encoding="utf-8")
    (flyscreen_dir / "panel-ov-1.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "theme": "comic",
                "css": "custom.css",
                "views": {"family_home": {"max_columns": 2}, "missing_view": {"max_columns": 1}},
                "sections": {"Blinds": {"layout": "chips", "style": "alert"}},
                "entities": {
                    "sensor.monthly_cost": {"sparkline": "daily_bars", "name": "Bill"},
                    "switch.nonexistent": {"style": "alert"},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    dash = FakeDashboard("Family", _sample_dashboard())
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("cover.living_blinds", "open")
    hass.states.async_set("light.sofa_lamp", "off")
    hass.states.async_set("binary_sensor.alarm", "off")
    hass.states.async_set("sensor.grid_power", "400", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.monthly_cost", "12.5", {"unit_of_measurement": "USD"})

    trend_calls: list[dict[str, str]] = []

    async def fake_fetch_trends(_hass, specs):
        trend_calls.append(dict(specs))
        return {eid: {"kind": kind, "values": [1.0, 2.0]} for eid, kind in specs.items()}

    monkeypatch.setattr("custom_components.flyscreen.panel.async_fetch_trends", fake_fetch_trends)

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-ov-1",
        title="Hall Panel",
        data={CONF_HOST: "192.0.2.21", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT, "model": "Wall Tablet"},
        options={CONF_DASHBOARD: "wall", CONF_SIDEBAR_ENABLED: True},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    # Overlay theme applied because CONF_THEME is not set in entry.options
    assert panel.settings[CONF_THEME] == "comic"
    assert panel.layout["theme"] == "comic"

    # Overlay-added sparkline flowed into _sparkline_specs and fetched trends
    assert panel._sparkline_specs() == {
        "sensor.grid_power": "hourly_line",
        "sensor.monthly_cost": "daily_bars",
    }
    assert trend_calls[-1] == {
        "sensor.grid_power": "hourly_line",
        "sensor.monthly_cost": "daily_bars",
    }

    # Admin panels summary and sidebar_panel forward custom_css (open WS client before freezing router)
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "flyscreen/panels"})
    panels_res = await ws.receive_json()
    assert panels_res["result"]["panels"][0]["custom_css"] == ".tile.is-alert { border-color: #d93025; }\n"

    await ws.send_json({"id": 2, "type": "flyscreen/sidebar_panel", "entry_id": cfg.entry_id})
    sb_res = await ws.receive_json()
    assert sb_res["success"] is True
    assert sb_res["result"]["custom_css"] == ".tile.is-alert { border-color: #d93025; }\n"

    # Tablet welcome includes custom_css and overlay overrides
    socket, welcome = await _connect(hass_client_no_auth)
    assert welcome["custom_css"] == ".tile.is-alert { border-color: #d93025; }\n"
    assert welcome["settings"]["theme"] == "comic"
    group = welcome["layout"]["views"][0]["sections"][0]["groups"][0]
    assert group["layout"] == "chips"
    assert group["style"] == "alert"
    assert welcome["layout"]["views"][0]["max_columns"] == 2

    # Inspect includes overlay_path, matched_rules, unmatched_rules, and has_custom_css
    await ws.send_json({"id": 3, "type": "flyscreen/inspect", "entry_id": cfg.entry_id})
    inspect = (await ws.receive_json())["result"]
    assert inspect["overlay_path"] == str(flyscreen_dir / "panel-ov-1.yaml")
    assert inspect["has_custom_css"] is True
    assert "section: Blinds" in inspect["matched_rules"]
    assert "entity: sensor.monthly_cost" in inspect["matched_rules"]
    assert "view: missing_view" in inspect["unmatched_rules"]
    assert "entity: switch.nonexistent" in inspect["unmatched_rules"]

    # Edit overlay on disk: remove sparkline via "none" and swap to unsafe CSS -> reload refreshes trends & drops CSS
    (flyscreen_dir / "custom.css").write_text("@import 'https://evil.example/x.css';\n", encoding="utf-8")
    (flyscreen_dir / "panel-ov-1.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "css": "custom.css",
                "entities": {
                    "sensor.grid_power": {"sparkline": "none"},
                    "sensor.monthly_cost": {"sparkline": "hourly_line"},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert await panel.async_reload_layout() is True
    await hass.async_block_till_done()

    # Unsafe CSS rejected: welcome omits custom_css and inspect reports warning + has_custom_css=False
    welcome_payload = panel.welcome_payload()
    assert "custom_css" not in welcome_payload
    inspect_after = panel.inspect_data()
    assert inspect_after["has_custom_css"] is False
    assert any("@import" in w for w in inspect_after["diagnostics"]["warnings"])

    # Sparkline specs updated and trends re-fetched without sensor.grid_power
    assert panel._sparkline_specs() == {"sensor.monthly_cost": "hourly_line"}
    assert trend_calls[-1] == {"sensor.monthly_cost": "hourly_line"}
    assert "sensor.grid_power" not in panel._trends
    await socket.close()


async def test_overlay_theme_does_not_override_explicit_conf_theme(hass, tmp_path):
    """When CONF_THEME is explicitly set in entry.options, overlay.theme is ignored."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    flyscreen_dir.mkdir()
    (flyscreen_dir / "overlay.yaml").write_text("version: 1\ntheme: comic\n", encoding="utf-8")

    dash = FakeDashboard("Wall", _sample_dashboard())
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("cover.living_blinds", "open")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-theme-lock",
        title="Locked Theme Panel",
        data={CONF_HOST: "192.0.2.22", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT, "model": "Wall Tablet"},
        options={CONF_DASHBOARD: "wall", CONF_THEME: "minimal"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert panel.settings[CONF_THEME] == "minimal"
    assert panel.layout["theme"] == "minimal"
    assert panel.theme["id"] == "minimal"


async def test_visibility_flip_reuses_cached_overlay_without_disk_io(hass, tmp_path, hass_client_no_auth, monkeypatch):
    """Visibility flips reuse self._overlay in memory and apply overlay rules to newly visible tiles."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    flyscreen_dir.mkdir()
    (flyscreen_dir / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "entities": {
                    "switch.secret_siren": {"style": "alert", "confirm": True},
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    dash = FakeDashboard("Wall", _sample_dashboard())
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("cover.living_blinds", "open")
    hass.states.async_set("light.sofa_lamp", "off")
    hass.states.async_set("binary_sensor.alarm", "off")
    hass.states.async_set("switch.secret_siren", "off")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-vis-ov",
        title="Vis Overlay Panel",
        data={CONF_HOST: "192.0.2.23", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT, "model": "Wall Tablet"},
        options={CONF_DASHBOARD: "wall"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert "entity: switch.secret_siren" in panel.inspect_data()["unmatched_rules"]

    # Ensure no disk overlay load occurs during visibility flip
    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("load_overlay_sync must not be called on visibility flip")

    monkeypatch.setattr("custom_components.flyscreen.overlay.load_overlay_sync", fail_if_called)

    socket, _ = await _connect(hass_client_no_auth)
    hass.states.async_set("binary_sensor.alarm", "on")
    await hass.async_block_till_done()

    pushed = await _recv_with_timeout(socket)
    assert pushed["type"] == "welcome"
    siren_tiles = [t for t in pushed["layout"]["tiles"] if t["entity"] == "switch.secret_siren"]
    assert len(siren_tiles) == 1
    assert siren_tiles[0]["style"] == "alert"
    assert siren_tiles[0]["confirm"] is True
    assert "entity: switch.secret_siren" in panel.inspect_data()["matched_rules"]
    await socket.close()


async def test_lovelace_updated_reloads_overlay_and_css(hass, entry, tmp_path, hass_client_no_auth):
    """lovelace_updated reloads both dashboard and overlay/CSS from disk."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    flyscreen_dir.mkdir()
    dash = FakeDashboard("Wall", _sample_dashboard())
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("cover.living_blinds", "open")
    hass.states.async_set("light.sofa_lamp", "off")
    hass.states.async_set("binary_sensor.alarm", "off")

    panel = entry.runtime_data
    socket, _ = await _connect(hass_client_no_auth)
    assert await panel.async_bind_dashboard("wall") is True
    first = await _recv_with_timeout(socket)
    assert "custom_css" not in first

    # Add overlay + CSS on disk, then trigger lovelace_updated
    (flyscreen_dir / "custom.css").write_text(".chip { border-width: 2px; }\n", encoding="utf-8")
    (flyscreen_dir / "overlay.yaml").write_text(
        "version: 1\ncss: custom.css\nsections:\n  Blinds:\n    layout: chips\n",
        encoding="utf-8",
    )
    hass.bus.async_fire("lovelace_updated", {"url_path": "wall"})
    await hass.async_block_till_done()

    updated = await _recv_with_timeout(socket)
    assert updated["type"] == "welcome"
    assert updated["custom_css"] == ".chip { border-width: 2px; }\n"
    assert updated["layout"]["views"][0]["sections"][0]["groups"][0]["layout"] == "chips"
    await socket.close()


async def test_export_recipe_ws_admin_only_and_zero_leaked_names(
    hass, entry, tmp_path, hass_ws_client, hass_read_only_access_token
):
    """flyscreen/export_recipe requires admin and scrubs all personal entity/view/section names."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    flyscreen_dir.mkdir()
    (flyscreen_dir / "house_secret.css").write_text(
        '/* Secret comment */\n[data-entity="light.sofa_lamp"] { color: red; }\n',
        encoding="utf-8",
    )
    (flyscreen_dir / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "theme": "comic",
                "css": "house_secret.css",
                "views": {"family_home": {"max_columns": 2}},
                "sections": {"Blinds": {"layout": "chips"}},
                "entities": {"light.sofa_lamp": {"name": "Mike Living Lamp", "style": "alert"}},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    dash = FakeDashboard("Family", _sample_dashboard())
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("cover.living_blinds", "open")
    hass.states.async_set("light.sofa_lamp", "off")
    hass.states.async_set("binary_sensor.alarm", "off")
    hass.states.async_set("sensor.grid_power", "400")
    hass.states.async_set("sensor.monthly_cost", "12.5")

    panel = entry.runtime_data
    assert await panel.async_bind_dashboard("wall") is True

    # Non-admin user is rejected
    ro_ws = await hass_ws_client(hass, access_token=hass_read_only_access_token)
    await ro_ws.send_json({"id": 1, "type": "flyscreen/export_recipe", "entry_id": entry.entry_id})
    ro_res = await ro_ws.receive_json()
    assert ro_res["success"] is False
    assert ro_res["error"]["code"] == "unauthorized"

    # Admin receives scrubbed recipe with zero leaked names
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "flyscreen/export_recipe", "entry_id": entry.entry_id})
    res = await ws.receive_json()
    assert res["success"] is True
    exported = res["result"]
    yaml_text = exported["yaml"]
    css_text = exported["custom_css"]

    for leaked in (
        "living_blinds",
        "sofa_lamp",
        "grid_power",
        "monthly_cost",
        "family_home",
        "Family Room",
        "Living Room",
        "Blinds",
        "Energy",
        "Mike",
        "house_secret",
        "Secret comment",
    ):
        assert leaked not in yaml_text
        assert leaked not in css_text

    assert "light.example_light_1" in yaml_text
    assert '[data-entity="light.example_light_1"]' in css_text

    # Unknown entry returns not_found
    await ws.send_json({"id": 2, "type": "flyscreen/export_recipe", "entry_id": "missing"})
    missing = await ws.receive_json()
    assert missing["success"] is False
    assert missing["error"]["code"] == "not_found"


async def test_unbound_reload_handles_overlay_errors_and_bind_race(hass, entry, tmp_path, monkeypatch):
    """Unbound async_reload_layout guards overlay exceptions and discards stale reloads after a concurrent bind."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    flyscreen_dir.mkdir()
    (flyscreen_dir / "layout.json").write_text(
        '{"version": 2, "theme": "minimal", "tiles": [{"entity": "light.sofa", "type": "light"}]}',
        encoding="utf-8",
    )

    panel = entry.runtime_data
    prev_version = panel.layout["version"]

    async def boom(_hass, _entry):
        raise RuntimeError("overlay boom")

    monkeypatch.setattr("custom_components.flyscreen.panel.async_load_overlay", boom)
    assert await panel.async_reload_layout() is False
    assert panel.layout["version"] == prev_version

    # Concurrent bind during unbound reload must not be overwritten by the stale reload
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_overlay(_hass, _entry):
        started.set()
        await release.wait()
        return {"overlay": None, "path": None, "custom_css": "", "warnings": []}

    monkeypatch.setattr("custom_components.flyscreen.panel.async_load_overlay", slow_overlay)
    dash = FakeDashboard("Wall", _sample_dashboard())
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("cover.living_blinds", "open")

    reload_task = asyncio.create_task(panel.async_reload_layout())
    await asyncio.wait_for(started.wait(), timeout=1.0)

    # Bind succeeds with a fast overlay loader
    async def fast_overlay(_hass, _entry):
        return {"overlay": None, "path": None, "custom_css": "", "warnings": []}

    monkeypatch.setattr("custom_components.flyscreen.panel.async_load_overlay", fast_overlay)
    assert await panel.async_bind_dashboard("wall") is True
    assert panel.dashboard == "wall"

    release.set()
    assert await reload_task is False
    assert panel.dashboard == "wall"
    assert "cover.living_blinds" in panel.entities
