"""Tests for live Lovelace dashboard binding, auto-recompile and visibility conditions."""

import asyncio
from types import SimpleNamespace

import pytest
import yaml
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.const import CONF_HOST
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.flyscreen.const import (
    CONF_DASHBOARD,
    CONF_KEY_HASH,
    CONF_LIGHT,
    DASHBOARD_DEFAULT,
    DOMAIN,
)
from custom_components.flyscreen.pairing import hash_key

from .conftest import KEY, LIGHT

HELLO = {"type": "hello", "protocol": 1, "key": KEY}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow the one heartbeat timer aiohttp leaves behind when the server closes a socket."""
    return True


class FakeDashboard:
    """Minimal in-memory Lovelace dashboard recording load calls."""

    def __init__(self, title, mode, data, *, fail=False):
        self.config = {"title": title}
        self.mode = mode
        self.data = data
        self.fail = fail
        self.load_calls = []

    async def async_load(self, force=False):
        """Return configured dashboard dict or raise when fail=True."""
        self.load_calls.append(force)
        if self.fail:
            raise RuntimeError("boom")
        return self.data


def _sections_config(title, sections):
    return {"views": [{"path": "home", "title": title, "max_columns": 2, "sections": sections}]}


@pytest.fixture
async def open_socket(hass_client_no_auth):
    """Connect to the panel WebSocket without an HA login and send hello."""

    async def connect(hello=HELLO):
        client = await hass_client_no_auth()
        socket = await client.ws_connect("/api/flyscreen/ws")
        await socket.send_json(hello)
        return socket

    return connect


async def _recv_with_timeout(socket, wait_seconds=0.25):
    async with asyncio.timeout(wait_seconds):
        return await socket.receive_json()


async def test_bind_named_default_and_unbind(hass, entry, open_socket):
    """Panel binds to named dashboard, default Overview (url_path=None), and unbinds back to disk/area."""
    overview = FakeDashboard(
        "Overview",
        "storage",
        _sections_config(
            "Overview",
            [{"title": "Main", "cards": [{"type": "tile", "entity": "switch.porch", "name": "Porch"}]}],
        ),
    )
    wall = FakeDashboard(
        "Wall",
        "yaml",
        _sections_config(
            "Wall",
            [{"title": "Living", "cards": [{"type": "tile", "entity": "light.ceiling", "name": "Ceiling"}]}],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={None: overview, "wall": wall})
    hass.states.async_set("light.ceiling", "off")
    hass.states.async_set("switch.porch", "on")

    panel = entry.runtime_data
    socket = await open_socket()
    initial = await socket.receive_json()
    assert initial["layout"]["tiles"] == [{"entity": LIGHT, "type": "light", "name": "Sofa"}]
    assert "views" not in initial["layout"]

    # Bind to named dashboard
    assert await panel.async_bind_dashboard("wall") is True
    assert entry.options[CONF_DASHBOARD] == "wall"
    assert panel.dashboard == "wall"
    assert wall.load_calls == [True]
    welcome = await _recv_with_timeout(socket)
    assert welcome["type"] == "welcome"
    assert welcome["layout"]["tiles"] == [{"entity": "light.ceiling", "type": "light", "name": "Ceiling"}]
    assert welcome["layout"]["views"][0]["title"] == "Wall"
    assert welcome["states"] == {"light.ceiling": {"state": "off"}}

    # Failed bind raises without clobbering current dashboard or layout
    with pytest.raises(ValueError, match="dashboard_not_found"):
        await panel.async_bind_dashboard("missing")
    assert panel.dashboard == "wall"
    assert entry.options[CONF_DASHBOARD] == "wall"
    assert panel.entities == ["light.ceiling"]

    # Bind to default Overview (url_path=None)
    assert await panel.async_bind_dashboard(DASHBOARD_DEFAULT) is True
    assert entry.options[CONF_DASHBOARD] == DASHBOARD_DEFAULT
    assert panel.dashboard == DASHBOARD_DEFAULT
    assert overview.load_calls == [True]
    welcome = await _recv_with_timeout(socket)
    assert welcome["type"] == "welcome"
    assert welcome["layout"]["tiles"] == [{"entity": "switch.porch", "type": "switch", "name": "Porch"}]
    assert welcome["layout"]["views"][0]["title"] == "Overview"

    # Unbind restores disk/light fallback and drops views
    assert await panel.async_bind_dashboard("") is True
    assert entry.options[CONF_DASHBOARD] == ""
    assert panel.dashboard == ""
    welcome = await _recv_with_timeout(socket)
    assert welcome["type"] == "welcome"
    assert welcome["layout"]["tiles"] == [{"entity": LIGHT, "type": "light", "name": "Sofa"}]
    assert "views" not in welcome["layout"]


async def test_startup_loads_bound_dashboard_from_options(hass, open_socket):
    """Startup compiles CONF_DASHBOARD from entry.options using force=False."""
    wall = FakeDashboard(
        "Wall",
        "storage",
        _sections_config(
            "Wall",
            [{"title": "Kitchen", "cards": [{"type": "tile", "entity": "light.kitchen", "name": "Kitchen"}]}],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": wall})
    hass.states.async_set("light.kitchen", "on")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-bound-1",
        title="Wall panel",
        data={CONF_HOST: "192.0.2.8", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: "wall"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert wall.load_calls == [False]
    panel = cfg.runtime_data
    assert panel.dashboard == "wall"
    assert panel.entities == ["light.kitchen"]

    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["layout"]["tiles"] == [{"entity": "light.kitchen", "type": "light", "name": "Kitchen"}]
    assert welcome["layout"]["views"][0]["sections"][0]["groups"][0]["heading"] == "Kitchen"
    assert welcome["states"] == {"light.kitchen": {"state": "on"}}


async def test_startup_missing_dashboard_falls_back_cleanly(hass, open_socket):
    """If the bound dashboard is missing on startup, the panel logs a warning and falls back."""
    hass.states.async_set(LIGHT, "off", {"friendly_name": "Sofa"})
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={})

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-missing-1",
        title="Missing dashboard panel",
        data={CONF_HOST: "192.0.2.9", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: "deleted"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert panel.dashboard == "deleted"
    assert panel.entities == [LIGHT]
    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["layout"]["tiles"] == [{"entity": LIGHT, "type": "light", "name": "Sofa"}]


async def test_lovelace_updated_recompiles_live_and_ignores_unrelated(hass, entry, open_socket):
    """lovelace_updated reloads matching dashboard with force=True and ignores other dashboards."""
    wall = FakeDashboard(
        "Wall",
        "storage",
        _sections_config("Wall", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.a"}]}]),
    )
    overview = FakeDashboard(
        "Overview",
        "storage",
        _sections_config("Overview", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.ov1"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={None: overview, "wall": wall})
    hass.states.async_set("light.a", "off")
    hass.states.async_set("light.b", "on")
    hass.states.async_set("light.ov1", "off")
    hass.states.async_set("light.ov2", "on")

    panel = entry.runtime_data
    socket = await open_socket()
    await socket.receive_json()

    await panel.async_bind_dashboard("wall")
    welcome = await _recv_with_timeout(socket)
    assert [t["entity"] for t in welcome["layout"]["tiles"]] == ["light.a"]
    assert wall.load_calls == [True]

    # Unrelated dashboard updates (including default None and missing url_path) are ignored
    hass.bus.async_fire("lovelace_updated", {"url_path": "other"})
    hass.bus.async_fire("lovelace_updated", {"url_path": None})
    hass.bus.async_fire("lovelace_updated", {})
    await hass.async_block_till_done()
    assert wall.load_calls == [True]
    with pytest.raises(TimeoutError):
        await _recv_with_timeout(socket, wait_seconds=0.05)

    # Matching dashboard update triggers force=True reload and pushes updated welcome
    wall.data = _sections_config(
        "Wall",
        [{"title": "Main", "cards": [{"type": "tile", "entity": "light.a"}, {"type": "tile", "entity": "light.b"}]}],
    )
    hass.bus.async_fire("lovelace_updated", {"url_path": "wall"})
    await hass.async_block_till_done()
    assert wall.load_calls == [True, True]
    updated = await _recv_with_timeout(socket)
    assert updated["type"] == "welcome"
    assert [t["entity"] for t in updated["layout"]["tiles"]] == ["light.a", "light.b"]

    # Failed reload keeps existing layout
    wall.fail = True
    hass.bus.async_fire("lovelace_updated", {"url_path": "wall"})
    await hass.async_block_till_done()
    assert [t["entity"] for t in panel.layout["tiles"]] == ["light.a", "light.b"]
    assert await panel.async_reload_layout() is False
    assert [t["entity"] for t in panel.layout["tiles"]] == ["light.a", "light.b"]

    # Overview dashboard matches url_path=None
    wall.fail = False
    await panel.async_bind_dashboard(DASHBOARD_DEFAULT)
    welcome = await _recv_with_timeout(socket)
    assert [t["entity"] for t in welcome["layout"]["tiles"]] == ["light.ov1"]

    overview.data = _sections_config(
        "Overview", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.ov2"}]}]
    )
    hass.bus.async_fire("lovelace_updated", {"url_path": None})
    await hass.async_block_till_done()
    assert overview.load_calls == [True, True]
    updated = await _recv_with_timeout(socket)
    assert [t["entity"] for t in updated["layout"]["tiles"]] == ["light.ov2"]


async def test_visibility_condition_flip_and_allowlist(hass, open_socket):
    """Hidden alert tiles never leak state or allow commands until their condition flips true."""
    dash = FakeDashboard(
        "Alerts",
        "storage",
        _sections_config(
            "Alerts",
            [
                {
                    "title": "Main",
                    "cards": [
                        {"type": "tile", "entity": "light.main", "name": "Main"},
                        {
                            "type": "tile",
                            "entity": "switch.siren",
                            "name": "Siren",
                            "visibility": [
                                {"condition": "state", "entity": "binary_sensor.alarm", "state": "on"},
                            ],
                        },
                        {
                            "type": "tile",
                            "entity": "light.warning",
                            "name": "Warning",
                            "visibility": [
                                {"condition": "numeric_state", "entity": "sensor.temp", "above": 30},
                            ],
                        },
                    ],
                }
            ],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"alerts": dash})
    hass.states.async_set("light.main", "off")
    hass.states.async_set("switch.siren", "off")
    hass.states.async_set("light.warning", "off")
    hass.states.async_set("binary_sensor.alarm", "off")
    hass.states.async_set("sensor.temp", "20")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-vis-1",
        title="Alert panel",
        data={CONF_HOST: "192.0.2.10", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: "alerts"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    siren_on = async_mock_service(hass, "switch", "turn_on")
    siren_off = async_mock_service(hass, "switch", "turn_off")
    socket = await open_socket()
    welcome = await socket.receive_json()
    assert [t["entity"] for t in welcome["layout"]["tiles"]] == ["light.main"]
    assert "switch.siren" not in welcome["states"]
    assert "binary_sensor.alarm" not in welcome["states"]

    # Hidden tile cannot be controlled and condition entity emits no state traffic
    assert await panel.async_set("switch.siren", state="on") is False
    assert await panel.async_set("binary_sensor.alarm", state="on") is False
    assert siren_on == []

    # Condition changes but stays false -> no welcome or state emitted
    hass.states.async_set("sensor.temp", "25")
    await hass.async_block_till_done()
    with pytest.raises(TimeoutError):
        await _recv_with_timeout(socket, wait_seconds=0.05)

    # Flip alarm on -> tile appears in pushed welcome and becomes controllable
    hass.states.async_set("binary_sensor.alarm", "on")
    await hass.async_block_till_done()
    flipped = await _recv_with_timeout(socket)
    assert flipped["type"] == "welcome"
    assert [t["entity"] for t in flipped["layout"]["tiles"]] == ["light.main", "switch.siren"]
    assert flipped["layout"]["views"][0]["sections"][0]["groups"][0]["items"][1]["entity"] == "switch.siren"
    assert "switch.siren" in flipped["states"]
    assert "binary_sensor.alarm" not in flipped["states"]

    assert await panel.async_set("switch.siren", state="on") is True
    assert len(siren_on) == 1
    assert await panel.async_set("binary_sensor.alarm", state="off") is False

    # Flip alarm off -> tile is removed and rejected again
    hass.states.async_set("binary_sensor.alarm", "off")
    await hass.async_block_till_done()
    hidden_again = await _recv_with_timeout(socket)
    assert hidden_again["type"] == "welcome"
    assert [t["entity"] for t in hidden_again["layout"]["tiles"]] == ["light.main"]
    assert await panel.async_set("switch.siren", state="off") is False
    assert siren_off == []


async def test_startup_all_cards_hidden_activates_on_condition_flip(hass, open_socket):
    """If every card starts hidden, panel boots bound with empty tiles and activates when condition turns on."""
    dash = FakeDashboard(
        "OnlyAlert",
        "storage",
        _sections_config(
            "OnlyAlert",
            [
                {
                    "title": "Alerts",
                    "cards": [
                        {
                            "type": "tile",
                            "entity": "light.beacon",
                            "visibility": [{"condition": "state", "entity": "light.beacon", "state": "on"}],
                        }
                    ],
                }
            ],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"only": dash})
    hass.states.async_set("light.beacon", "off")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-empty-1",
        title="Empty alert panel",
        data={CONF_HOST: "192.0.2.11", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: "only"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert panel.dashboard == "only"
    assert panel.entities == []
    assert panel._condition_entities == ["light.beacon"]
    assert await panel.async_set("light.beacon", state="on") is False

    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["layout"]["tiles"] == []
    assert welcome["layout"]["views"] == []
    assert welcome["states"] == {}

    # Turning on activates the tile via in-memory visibility re-evaluation
    hass.states.async_set("light.beacon", "on")
    await hass.async_block_till_done()
    shown = await _recv_with_timeout(socket)
    assert shown["type"] == "welcome"
    assert [t["entity"] for t in shown["layout"]["tiles"]] == ["light.beacon"]
    assert dash.load_calls == [False]  # no re-read from disk

    # Turning off hides it again and stops emitting state messages
    hass.states.async_set("light.beacon", "off")
    await hass.async_block_till_done()
    hidden = await _recv_with_timeout(socket)
    assert hidden["type"] == "welcome"
    assert hidden["layout"]["tiles"] == []
    assert await panel.async_set("light.beacon", state="on") is False

    # Attribute change while hidden must not emit a state message
    hass.states.async_set("light.beacon", "off", {"brightness": 100})
    await hass.async_block_till_done()
    with pytest.raises(TimeoutError):
        await _recv_with_timeout(socket, wait_seconds=0.05)


async def test_inspect_data_returns_yaml_and_diagnostics(hass, entry):
    """inspect_data() exposes compiled YAML, allowlist, condition entities and diagnostics."""
    dash = FakeDashboard(
        "Inspect",
        "storage",
        _sections_config(
            "Inspect",
            [
                {
                    "title": "Room",
                    "cards": [
                        {"type": "tile", "entity": "light.sofa"},
                        {"type": "markdown", "content": "Hello"},
                        {"type": "tile", "entity": "media_player.tv"},
                        {
                            "type": "tile",
                            "entity": "switch.secret",
                            "visibility": [{"condition": "user", "users": ["admin"]}],
                        },
                        {
                            "type": "tile",
                            "entity": "switch.fan",
                            "visibility": [{"condition": "state", "entity": "sensor.temp", "state": "hot"}],
                        },
                    ],
                }
            ],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"inspect": dash})
    hass.states.async_set("light.sofa", "on")
    hass.states.async_set("sensor.temp", "cool")

    panel = entry.runtime_data
    unbound_inspect = panel.inspect_data()
    assert unbound_inspect["dashboard"] == ""
    assert unbound_inspect["allowed_entities"] == [LIGHT]
    assert unbound_inspect["condition_entities"] == []
    assert yaml.safe_load(unbound_inspect["yaml"])["allowed_entities"] == [LIGHT]

    await panel.async_bind_dashboard("inspect")
    data = panel.inspect_data()
    assert data["dashboard"] == "inspect"
    assert data["allowed_entities"] == ["light.sofa"]
    assert data["condition_entities"] == ["sensor.temp"]
    assert data["diagnostics"]["imported_count"] == 1
    assert data["diagnostics"]["skipped_cards"] == ["markdown"]
    assert data["diagnostics"]["skipped_entities"] == ["media_player.tv"]
    assert any("user" in w for w in data["diagnostics"]["warnings"])

    parsed = yaml.safe_load(data["yaml"])
    assert parsed["views"][0]["title"] == "Inspect"
    assert parsed["allowed_entities"] == ["light.sofa"]
    assert parsed["condition_entities"] == ["sensor.temp"]

    # Mutating returned diagnostics does not affect internal state
    data["diagnostics"]["skipped_cards"].append("tampered")
    assert panel.inspect_data()["diagnostics"]["skipped_cards"] == ["markdown"]


async def test_listener_cleanup_on_unbind_and_unload(hass, entry):
    """Unbinding and unloading remove lovelace_updated and condition listeners cleanly."""
    dash = FakeDashboard(
        "Wall",
        "storage",
        _sections_config(
            "Wall",
            [
                {
                    "title": "Main",
                    "cards": [
                        {
                            "type": "tile",
                            "entity": "light.main",
                            "visibility": [{"condition": "state", "entity": "binary_sensor.flag", "state": "on"}],
                        }
                    ],
                }
            ],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": dash})
    hass.states.async_set("light.main", "off")
    hass.states.async_set("binary_sensor.flag", "off")

    panel = entry.runtime_data
    await panel.async_bind_dashboard("wall")
    assert panel._unsub_lovelace is not None
    assert panel._unsub_condition_states is not None

    # Unbind removes both listeners
    await panel.async_bind_dashboard("")
    assert panel._unsub_lovelace is None
    assert panel._unsub_condition_states is None
    hass.bus.async_fire("lovelace_updated", {"url_path": "wall"})
    await hass.async_block_till_done()
    assert dash.load_calls == [True]

    # Rebind then unload cleans up all listeners
    await panel.async_bind_dashboard("wall")
    assert panel._unsub_lovelace is not None
    assert panel._unsub_condition_states is not None
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert panel._unsub_states is None
    assert panel._unsub_lovelace is None
    assert panel._unsub_condition_states is None
    assert panel._unsub_wake is None
    assert panel._unsub_sun is None
    assert panel._unsub_season is None

    # Subsequent events do not trigger reloads
    count_before = len(dash.load_calls)
    hass.bus.async_fire("lovelace_updated", {"url_path": "wall"})
    hass.states.async_set("binary_sensor.flag", "on")
    await hass.async_block_till_done()
    assert len(dash.load_calls) == count_before


async def test_inflight_lovelace_reload_ignored_after_unbind(hass, entry):
    """A slow lovelace_updated load finishing after unbind must not clobber the unbound state."""
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowDashboard(FakeDashboard):
        async def async_load(self, force=False):
            self.load_calls.append(force)
            if len(self.load_calls) > 1:
                started.set()
                await release.wait()
            return self.data

    wall = SlowDashboard(
        "Wall",
        "storage",
        _sections_config("Wall", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.slow"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": wall})
    hass.states.async_set("light.slow", "off")

    panel = entry.runtime_data
    await panel.async_bind_dashboard("wall")
    hass.bus.async_fire("lovelace_updated", {"url_path": "wall"})
    await asyncio.wait_for(started.wait(), timeout=1.0)

    await panel.async_bind_dashboard("")
    release.set()
    await hass.async_block_till_done()

    assert panel.dashboard == ""
    assert panel.entities == [LIGHT]
    assert panel._unsub_lovelace is None
    assert panel._unsub_condition_states is None


async def test_concurrent_bind_race_discards_stale_result(hass, entry):
    """A slow bind finishing after a newer bind must return False and leave newer state intact."""
    started = asyncio.Event()
    release = asyncio.Event()

    class BlockingDashboard(FakeDashboard):
        async def async_load(self, force=False):
            self.load_calls.append(force)
            started.set()
            await release.wait()
            return self.data

    slow = BlockingDashboard(
        "Slow",
        "storage",
        _sections_config("Slow", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.slow"}]}]),
    )
    fast = FakeDashboard(
        "Fast",
        "storage",
        _sections_config("Fast", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.fast"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"slow": slow, "fast": fast})
    hass.states.async_set("light.slow", "off")
    hass.states.async_set("light.fast", "on")

    panel = entry.runtime_data
    slow_task = asyncio.create_task(panel.async_bind_dashboard("slow"))
    await asyncio.wait_for(started.wait(), timeout=1.0)

    # Newer bind completes while slow bind is still awaiting load
    assert await panel.async_bind_dashboard("fast") is True
    assert panel.dashboard == "fast"
    assert entry.options[CONF_DASHBOARD] == "fast"
    assert panel.entities == ["light.fast"]

    # Now let the stale bind finish; it must bail out without overwriting fast
    release.set()
    assert await slow_task is False
    assert panel.dashboard == "fast"
    assert entry.options[CONF_DASHBOARD] == "fast"
    assert panel.entities == ["light.fast"]


async def test_startup_compile_failure_falls_back_cleanly(hass, monkeypatch, open_socket):
    """If compile_lovelace_dashboard raises during startup, setup falls back to disk/light layout."""
    hass.states.async_set(LIGHT, "off", {"friendly_name": "Sofa"})
    dash = FakeDashboard(
        "Broken",
        "storage",
        _sections_config("Broken", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.broken"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"broken": dash})

    def boom(*_args, **_kwargs):
        raise RuntimeError("compiler bug")

    monkeypatch.setattr("custom_components.flyscreen.compile_lovelace_dashboard", boom)

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-compile-fail-1",
        title="Compile fail panel",
        data={CONF_HOST: "192.0.2.12", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: "broken"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert panel.dashboard == "broken"
    assert panel._raw_dashboard_config is None
    assert panel.entities == [LIGHT]
    socket = await open_socket()
    welcome = await socket.receive_json()
    assert welcome["layout"]["tiles"] == [{"entity": LIGHT, "type": "light", "name": "Sofa"}]


@pytest.mark.parametrize("bad_value", [123, ["wall"], {"url_path": "wall"}, True])
async def test_startup_non_string_dashboard_option_treated_as_unbound(hass, bad_value):
    """Malformed non-string CONF_DASHBOARD options are treated as unbound instead of crashing."""
    hass.states.async_set(LIGHT, "off", {"friendly_name": "Sofa"})
    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-bad-opt-1",
        title="Bad opt panel",
        data={CONF_HOST: "192.0.2.13", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: bad_value},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert panel.dashboard == ""
    assert panel._unsub_lovelace is None
    assert panel.entities == [LIGHT]


async def test_self_conditioned_tile_emits_state_when_visible_and_hides_cleanly(hass, open_socket):
    """A visible tile that is also its own condition sends state updates while visible and hides on flip."""
    dash = FakeDashboard(
        "SelfCond",
        "storage",
        _sections_config(
            "SelfCond",
            [
                {
                    "title": "Alerts",
                    "cards": [
                        {
                            "type": "tile",
                            "entity": "light.beacon",
                            "visibility": [{"condition": "state", "entity": "light.beacon", "state": "on"}],
                        }
                    ],
                }
            ],
        ),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"self": dash})
    hass.states.async_set("light.beacon", "on", {"brightness": 128})

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-self-1",
        title="Self condition panel",
        data={CONF_HOST: "192.0.2.14", CONF_KEY_HASH: hash_key(KEY), CONF_LIGHT: LIGHT},
        options={CONF_DASHBOARD: "self"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    panel = cfg.runtime_data
    assert panel.entities == ["light.beacon"]
    assert panel._condition_entities == ["light.beacon"]

    socket = await open_socket()
    welcome = await socket.receive_json()
    assert [t["entity"] for t in welcome["layout"]["tiles"]] == ["light.beacon"]

    # Brightness change while still on sends a state update and does NOT trigger a full welcome
    hass.states.async_set("light.beacon", "on", {"brightness": 255})
    await hass.async_block_till_done()
    msg = await _recv_with_timeout(socket)
    assert msg == {
        "type": "state",
        "entity": "light.beacon",
        "state": {"state": "on", "brightness": 100, "dimmable": True},
    }
    with pytest.raises(TimeoutError):
        await _recv_with_timeout(socket, wait_seconds=0.05)

    # Flipping off hides the tile via welcome and revokes control
    hass.states.async_set("light.beacon", "off")
    await hass.async_block_till_done()
    seen_types = []
    while True:
        try:
            event_msg = await _recv_with_timeout(socket, wait_seconds=0.05)
        except TimeoutError:
            break
        seen_types.append(event_msg["type"])
        if event_msg["type"] == "welcome":
            assert event_msg["layout"]["tiles"] == []
    assert "welcome" in seen_types
    assert await panel.async_set("light.beacon", state="on") is False


async def test_compile_errors_are_guarded_in_bind_reload_and_condition(hass, entry, monkeypatch):
    """Compile failures keep the previous layout and raise ValueError on bind."""
    good = FakeDashboard(
        "Good",
        "storage",
        _sections_config(
            "Good",
            [
                {
                    "title": "Main",
                    "cards": [
                        {
                            "type": "tile",
                            "entity": "light.main",
                            "visibility": [{"condition": "state", "entity": "binary_sensor.flag", "state": "on"}],
                        }
                    ],
                }
            ],
        ),
    )
    bad = FakeDashboard(
        "Bad",
        "storage",
        _sections_config("Bad", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.bad"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"good": good, "bad": bad})
    hass.states.async_set("light.main", "off")
    hass.states.async_set("binary_sensor.flag", "on")

    panel = entry.runtime_data
    assert await panel.async_bind_dashboard("good") is True
    assert panel.entities == ["light.main"]

    def boom(*_args, **_kwargs):
        raise RuntimeError("compiler bug")

    monkeypatch.setattr("custom_components.flyscreen.panel.compile_lovelace_dashboard", boom)

    # Bind converts compile failure to ValueError without clobbering existing state
    with pytest.raises(ValueError, match="dashboard_compile_failed"):
        await panel.async_bind_dashboard("bad")
    assert panel.dashboard == "good"
    assert panel.entities == ["light.main"]

    # Reload returns False and keeps existing layout
    assert await panel.async_reload_layout() is False
    assert panel.entities == ["light.main"]

    # Condition state change logs and keeps existing layout without crashing
    hass.states.async_set("binary_sensor.flag", "off")
    await hass.async_block_till_done()
    assert panel.entities == ["light.main"]


async def test_lovelace_updated_matches_migrated_default_dashboard(hass, entry, open_socket):
    """Bound __default__ reloads on 'lovelace' events only when the migrated 'lovelace' dashboard exists."""
    legacy_none = FakeDashboard(
        "Overview",
        "storage",
        _sections_config("Overview", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.legacy"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={None: legacy_none})
    hass.states.async_set("light.legacy", "off")
    hass.states.async_set("light.migrated_1", "off")
    hass.states.async_set("light.migrated_2", "on")

    panel = entry.runtime_data
    socket = await open_socket()
    await socket.receive_json()

    # Without 'lovelace' in dashboards, 'lovelace' update events are ignored for __default__
    await panel.async_bind_dashboard(DASHBOARD_DEFAULT)
    await _recv_with_timeout(socket)
    assert panel.dashboard_event_url_path is None
    assert legacy_none.load_calls == [True]

    hass.bus.async_fire("lovelace_updated", {"url_path": "lovelace"})
    await hass.async_block_till_done()
    assert legacy_none.load_calls == [True]

    # When HA has migrated default Overview to url_path='lovelace', __default__ resolves and reloads on 'lovelace'
    migrated = FakeDashboard(
        "Overview",
        "storage",
        _sections_config("Overview", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.migrated_1"}]}]),
    )
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={None: legacy_none, "lovelace": migrated})
    assert panel.dashboard_event_url_path == "lovelace"

    # Legacy url_path=None event does not trigger reload when 'lovelace' is the active default
    hass.bus.async_fire("lovelace_updated", {"url_path": None})
    await hass.async_block_till_done()
    assert migrated.load_calls == []

    # Matching url_path='lovelace' reloads migrated dashboard and pushes updated welcome
    hass.bus.async_fire("lovelace_updated", {"url_path": "lovelace"})
    await hass.async_block_till_done()
    assert migrated.load_calls == [True]
    updated = await _recv_with_timeout(socket)
    assert [t["entity"] for t in updated["layout"]["tiles"]] == ["light.migrated_1"]

    migrated.data = _sections_config(
        "Overview", [{"title": "Main", "cards": [{"type": "tile", "entity": "light.migrated_2"}]}]
    )
    hass.bus.async_fire("lovelace_updated", {"url_path": "lovelace"})
    await hass.async_block_till_done()
    assert migrated.load_calls == [True, True]
    updated = await _recv_with_timeout(socket)
    assert [t["entity"] for t in updated["layout"]["tiles"]] == ["light.migrated_2"]
