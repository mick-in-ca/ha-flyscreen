"""Tests for server-side recorder trend fetching, aggregation, and Panel lifecycle."""

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.flyscreen import panel as panel_mod
from custom_components.flyscreen.panel import Panel
from custom_components.flyscreen.trends import MAX_HOURLY_POINTS, aggregate_trends, async_fetch_trends


def test_aggregate_trends_hourly_line_downsamples_and_filters_non_finite():
    """hourly_line filters non-finite/bool values, rounds to 2 decimals, and downsamples to 72 points."""
    base = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    rows = [{"start": (base + timedelta(hours=i)).timestamp(), "mean": i * 1.111} for i in range(168)]
    rows.insert(5, {"start": (base + timedelta(hours=5)).timestamp(), "mean": None})
    rows.insert(10, {"start": (base + timedelta(hours=10)).timestamp(), "mean": float("nan")})
    rows.insert(12, {"start": (base + timedelta(hours=12)).timestamp(), "mean": True})

    result = aggregate_trends({"sensor.power": rows}, {"sensor.power": "hourly_line"})
    assert "sensor.power" in result
    assert result["sensor.power"]["kind"] == "hourly_line"
    values = result["sensor.power"]["values"]
    assert len(values) == MAX_HOURLY_POINTS
    assert values[0] == 0.0
    assert values[-1] == round(167 * 1.111, 2)


def test_aggregate_trends_daily_bars_groups_by_local_day_and_keeps_last_7():
    """daily_bars sums hourly change grouped by local calendar day and keeps the last 7 days."""
    sydney = ZoneInfo("Australia/Sydney")  # UTC+11 in December
    orig_tz = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(sydney)
    try:
        rows = []
        # Create 9 local days (Dec 20..28 in Sydney); 22:00 UTC on Dec 19 is 09:00 Dec 20 in Sydney.
        for day_offset in range(9):
            local_morning = datetime(2026, 12, 20 + day_offset, 9, 0, tzinfo=sydney)
            local_evening = datetime(2026, 12, 20 + day_offset, 23, 0, tzinfo=sydney)
            rows.append({"start": local_morning.astimezone(UTC).timestamp(), "change": 1.254})
            rows.append({"start": local_evening.astimezone(UTC).timestamp(), "change": float(day_offset) + 0.004})
        rows.append({"start": datetime(2026, 12, 28, 12, 0, tzinfo=sydney).astimezone(UTC).timestamp(), "change": None})
        rows.append({"start": "invalid", "change": 99.0})

        result = aggregate_trends({"sensor.energy": rows}, {"sensor.energy": "daily_bars"})
        assert result == {
            "sensor.energy": {
                "kind": "daily_bars",
                # Last 7 local days are day_offset 2..8 => 1.258 + offset rounded to 2 decimals.
                "values": [3.26, 4.26, 5.26, 6.26, 7.26, 8.26, 9.26],
            }
        }
    finally:
        dt_util.set_default_time_zone(orig_tz)


async def test_async_fetch_trends_graceful_without_recorder(hass):
    """async_fetch_trends returns {} gracefully when recorder is absent or specs are empty."""
    assert await async_fetch_trends(hass, {}) == {}
    if "recorder" in hass.config.components:
        hass.config.components.remove("recorder")
    assert await async_fetch_trends(hass, {"sensor.power": "hourly_line"}) == {}


async def test_async_fetch_trends_queries_recorder_and_handles_errors(hass, monkeypatch):
    """async_fetch_trends queries recorder hourly mean/change/state stats and degrades gracefully on error."""
    import homeassistant.components.recorder as recorder_mod
    import homeassistant.components.recorder.statistics as stats_mod

    hass.config.components.add("recorder")
    calls = []

    class FakeRecorder:
        async def async_add_executor_job(self, func, *args):
            calls.append((func, args))
            return func(*args)

    def fake_stats(hass_arg, start_time, end_time, statistic_ids, period, units, types):
        assert hass_arg is hass
        assert end_time is None
        assert statistic_ids == {"sensor.power", "sensor.energy"}
        assert period == "hour"
        assert units is None
        assert types == {"mean", "change", "state"}
        assert timedelta(days=6, hours=23) <= dt_util.utcnow() - start_time <= timedelta(days=7, minutes=5)
        now_ts = dt_util.utcnow().timestamp()
        return {
            "sensor.power": [{"start": now_ts - 3600, "mean": 120.5}, {"start": now_ts, "mean": 250.25}],
            "sensor.energy": [{"start": now_ts - 3600, "change": 1.2}, {"start": now_ts, "change": 0.8}],
        }

    monkeypatch.setattr(recorder_mod, "get_instance", lambda _hass: FakeRecorder())
    monkeypatch.setattr(stats_mod, "statistics_during_period", fake_stats)

    trends = await async_fetch_trends(hass, {"sensor.power": "hourly_line", "sensor.energy": "daily_bars"})
    assert len(calls) == 1
    assert trends == {
        "sensor.power": {"kind": "hourly_line", "values": [120.5, 250.25]},
        "sensor.energy": {"kind": "daily_bars", "values": [2.0]},
    }

    # Recorder runtime failure returns None so callers keep cached sparklines.
    def broken_instance(_hass):
        raise RuntimeError("recorder unavailable")

    monkeypatch.setattr(recorder_mod, "get_instance", broken_instance)
    assert await async_fetch_trends(hass, {"sensor.power": "hourly_line"}) is None


async def test_panel_trends_lifecycle_welcome_broadcast_and_cleanup(hass, entry, monkeypatch):
    """Panel fetches trends on start, includes them in welcome, broadcasts updates, and cleans up on stop."""
    fetch_calls = []
    responses = [
        {"sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0, 30.0]}},
        {"sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0, 30.0]}},  # unchanged -> no broadcast
        {"sensor.power": {"kind": "hourly_line", "values": [15.0, 25.0, 35.0]}},
    ]

    async def fake_fetch(_hass, specs):
        fetch_calls.append(dict(specs))
        return responses.pop(0) if responses else {}

    monkeypatch.setattr(panel_mod, "async_fetch_trends", fake_fetch)

    class FakeConnection:
        def __init__(self):
            self.sent = []

        def send(self, msg):
            self.sent.append(msg)

        def close(self):
            pass

    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [
            {"entity": "sensor.power", "type": "sensor", "sparkline": "hourly_line"},
            {"entity": "light.sofa", "type": "light"},
        ],
    }
    panel = Panel(hass, entry, layout=layout, theme={"id": "minimal", "name": "Minimal", "version": 1})

    # Before trends are fetched, welcome omits "trends".
    assert "trends" not in panel.welcome_payload()

    conn = FakeConnection()
    panel.async_connect(conn)
    assert "trends" not in conn.sent[0]

    stop = panel.async_start()
    try:
        assert panel._unsub_trends is not None
        await hass.async_block_till_done()

        assert fetch_calls == [{"sensor.power": "hourly_line"}]
        # Connected client received live trends broadcast.
        assert conn.sent[-1] == {
            "type": "trends",
            "trends": {"sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0, 30.0]}},
        }
        # New welcome payloads now include cached trends.
        assert panel.welcome_payload()["trends"] == {
            "sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0, 30.0]}
        }

        # Hourly tick with unchanged values does not broadcast redundantly.
        sent_before = len(conn.sent)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1, seconds=1))
        await hass.async_block_till_done()
        assert len(fetch_calls) == 2
        assert len(conn.sent) == sent_before

        # Next hourly tick with updated values broadcasts new trends.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=2, seconds=2))
        await hass.async_block_till_done()
        assert len(fetch_calls) == 3
        assert conn.sent[-1] == {
            "type": "trends",
            "trends": {"sensor.power": {"kind": "hourly_line", "values": [15.0, 25.0, 35.0]}},
        }

        # Removing sparkline tiles prunes cached trends and clears the interval timer.
        panel._async_apply_layout(
            {"version": 2, "theme": "minimal", "tiles": [{"entity": "light.sofa", "type": "light"}]},
            panel.theme,
        )
        assert "trends" not in panel.welcome_payload()
        assert panel._unsub_trends is None

        # Re-adding a sparkline entity reschedules the timer and triggers a fetch.
        responses.append({"sensor.energy": {"kind": "daily_bars", "values": [2.5, 3.5]}})
        panel._async_apply_layout(
            {
                "version": 3,
                "theme": "minimal",
                "tiles": [{"entity": "sensor.energy", "type": "sensor", "sparkline": "daily_bars"}],
            },
            panel.theme,
        )
        await hass.async_block_till_done()
        assert panel._unsub_trends is not None
        assert fetch_calls[-1] == {"sensor.energy": "daily_bars"}
        assert conn.sent[-1] == {
            "type": "trends",
            "trends": {"sensor.energy": {"kind": "daily_bars", "values": [2.5, 3.5]}},
        }
    finally:
        stop()

    assert panel._unsub_trends is None
    assert panel._trends_task is None


async def test_panel_stop_cancels_in_flight_trends_fetch(hass, entry, monkeypatch):
    """Stopping a panel cancels any in-flight trends fetch cleanly without broadcasting."""
    gate = asyncio.Event()

    async def slow_fetch(_hass, _specs):
        await gate.wait()
        return {"sensor.power": {"kind": "hourly_line", "values": [1.0, 2.0]}}

    monkeypatch.setattr(panel_mod, "async_fetch_trends", slow_fetch)

    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [{"entity": "sensor.power", "type": "sensor", "sparkline": "hourly_line"}],
    }
    panel = Panel(hass, entry, layout=layout, theme={"id": "minimal", "name": "Minimal", "version": 1})
    stop = panel.async_start()
    assert panel._trends_task is not None
    stop()
    gate.set()
    await hass.async_block_till_done()
    assert panel._unsub_trends is None
    assert panel._trends_task is None
    assert "trends" not in panel.welcome_payload()


async def test_panel_trends_failure_keeps_cache_and_warns_once(hass, entry, monkeypatch, caplog):
    """A failed recorder refresh preserves cached sparklines, skips broadcast, and logs warning once."""
    responses: list[dict | None] = [
        {"sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0]}},
        None,
        None,
        {"sensor.power": {"kind": "hourly_line", "values": [20.0, 30.0]}},
        None,
    ]

    async def fake_fetch(_hass, _specs):
        return responses.pop(0)

    monkeypatch.setattr(panel_mod, "async_fetch_trends", fake_fetch)

    class FakeConnection:
        def __init__(self):
            self.sent = []

        def send(self, msg):
            self.sent.append(msg)

        def close(self):
            pass

    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [{"entity": "sensor.power", "type": "sensor", "sparkline": "hourly_line"}],
    }
    panel = Panel(hass, entry, layout=layout, theme={"id": "minimal", "name": "Minimal", "version": 1})
    conn = FakeConnection()
    panel.async_connect(conn)

    stop = panel.async_start()
    try:
        with caplog.at_level("WARNING"):
            await hass.async_block_till_done()
            assert panel.welcome_payload()["trends"] == {
                "sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0]}
            }
            sent_after_initial = len(conn.sent)

            # Two consecutive failures keep cache intact, emit no broadcast, and warn only once.
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1, seconds=1))
            await hass.async_block_till_done()
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=2, seconds=2))
            await hass.async_block_till_done()
            assert len(conn.sent) == sent_after_initial
            assert panel.welcome_payload()["trends"] == {
                "sensor.power": {"kind": "hourly_line", "values": [10.0, 20.0]}
            }
            warnings = [r for r in caplog.records if "Could not refresh Flyscreen trends" in r.message]
            assert len(warnings) == 1

            # Recovery updates cache and resets warning state so a later outage warns once again.
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=3, seconds=3))
            await hass.async_block_till_done()
            assert conn.sent[-1] == {
                "type": "trends",
                "trends": {"sensor.power": {"kind": "hourly_line", "values": [20.0, 30.0]}},
            }
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=4, seconds=4))
            await hass.async_block_till_done()
            warnings = [r for r in caplog.records if "Could not refresh Flyscreen trends" in r.message]
            assert len(warnings) == 2
            assert panel.welcome_payload()["trends"] == {
                "sensor.power": {"kind": "hourly_line", "values": [20.0, 30.0]}
            }
    finally:
        stop()


def test_inspect_surfaces_sparkline_diagnostics(hass, entry):
    """inspect_data warns when sparklines lack recorder, state_class, or hourly stats, and clears once populated."""
    layout = {
        "version": 1,
        "theme": "minimal",
        "tiles": [{"entity": "sensor.room_temp", "type": "sensor", "sparkline": "hourly_line"}],
    }
    hass.states.async_set("sensor.room_temp", "21.5", {"unit_of_measurement": "°C"})
    panel = Panel(hass, entry, layout=layout, theme={"id": "minimal", "name": "Minimal", "version": 1})

    # 1. No recorder + no state_class -> warns about both.
    if "recorder" in hass.config.components:
        hass.config.components.remove("recorder")
    warnings = panel.inspect_data()["diagnostics"]["warnings"]
    assert any("recorder" in w for w in warnings)
    assert any("state_class" in w and "sensor.room_temp" in w for w in warnings)

    # 2. Recorder loaded + state_class set, but no hourly stats yet -> warns about missing statistics.
    hass.config.components.add("recorder")
    hass.states.async_set(
        "sensor.room_temp",
        "21.5",
        {"unit_of_measurement": "°C", "state_class": "measurement"},
    )
    warnings = panel.inspect_data()["diagnostics"]["warnings"]
    assert not any("recorder' is not loaded" in w for w in warnings)
    assert not any("state_class" in w for w in warnings)
    assert any("no hourly recorder statistics yet" in w for w in warnings)

    # 3. Missing entity reports entity-not-found instead of misleading state_class warning.
    hass.states.async_remove("sensor.room_temp")
    warnings = panel.inspect_data()["diagnostics"]["warnings"]
    assert any("entity not found" in w and "sensor.room_temp" in w for w in warnings)
    assert not any("state_class" in w for w in warnings)

    # 4. Once trends are populated -> zero sparkline warnings.
    panel._trends = {"sensor.room_temp": {"kind": "hourly_line", "values": [21.0, 21.5]}}
    assert panel.inspect_data()["diagnostics"]["warnings"] == []


def test_aggregate_trends_daily_bars_counts_a_counter_reset_as_new_spend():
    """A monthly reset adds the spend since the reset, while an ordinary fall stays negative."""
    noon = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    rows = [
        {"start": noon.timestamp(), "change": -378.0, "state": 0.5},
        {"start": (noon + timedelta(days=1)).timestamp(), "change": -10.0, "state": 5.0},
        {"start": (noon + timedelta(days=2)).timestamp(), "change": -9.0, "state": 1.0},
        {"start": (noon + timedelta(days=3)).timestamp(), "change": -8.0},
    ]

    result = aggregate_trends({"sensor.cost": rows}, {"sensor.cost": "daily_bars"})

    assert result["sensor.cost"]["values"] == [0.5, -10.0, -9.0, -8.0]
