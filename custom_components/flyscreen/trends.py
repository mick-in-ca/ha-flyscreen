"""Server-side Home Assistant recorder trend fetching for sensor sparklines."""

import logging
import math
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

TREND_LOOKBACK_DAYS = 7
MAX_HOURLY_POINTS = 72
MAX_DAILY_BARS = 7


def _finite_float(value: Any) -> float | None:
    """Return float(value) when value is a finite int or float (excluding booleans)."""
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def _downsample(values: list[float], max_points: int = MAX_HOURLY_POINTS) -> list[float]:
    """Evenly downsample values to at most max_points, preserving endpoints and rounding to 2 decimals."""
    count = len(values)
    if count <= max_points:
        return [round(v, 2) for v in values]
    if max_points <= 1:
        return [round(values[-1], 2)]
    step = (count - 1) / (max_points - 1)
    return [round(values[round(i * step)], 2) for i in range(max_points)]


def _row_local_date(row: dict[str, Any]) -> date | None:
    """Extract the local calendar date for a recorder StatisticsRow."""
    start = row.get("start")
    if isinstance(start, datetime):
        dt_val = start if start.tzinfo is not None else start.replace(tzinfo=dt_util.UTC)
        return dt_util.as_local(dt_val).date()
    if type(start) in (int, float) and math.isfinite(start):
        return dt_util.as_local(dt_util.utc_from_timestamp(float(start))).date()
    return None


def aggregate_trends(
    stats: dict[str, list[dict[str, Any]]],
    sparkline_specs: dict[str, str],
) -> dict[str, dict[str, Any]]:
    """Aggregate raw recorder hourly statistics into compact sparkline payloads."""
    trends: dict[str, dict[str, Any]] = {}
    for entity_id, kind in sparkline_specs.items():
        rows = stats.get(entity_id)
        if not isinstance(rows, list) or not rows:
            continue
        if kind == "hourly_line":
            means = [
                val for row in rows if isinstance(row, dict) and (val := _finite_float(row.get("mean"))) is not None
            ]
            if means:
                trends[entity_id] = {"kind": "hourly_line", "values": _downsample(means, MAX_HOURLY_POINTS)}
        elif kind == "daily_bars":
            daily_totals: dict[date, float] = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                day = _row_local_date(row)
                change = _finite_float(row.get("change"))
                if day is None or change is None:
                    continue
                state = _finite_float(row.get("state"))
                # A `total` sensor's periodic reset is recorded as a huge negative change; the spend since is the state.
                # Spend earlier in the reset hour is lost, which is small enough to leave.
                # ponytail: a real fall of over 90% reads as a reset too; check state_class if that bites.
                if change < 0 and state is not None and 0 <= state < (state - change) / 10:
                    change = state
                daily_totals[day] = daily_totals.get(day, 0.0) + change
            if daily_totals:
                ordered_days = sorted(daily_totals)[-MAX_DAILY_BARS:]
                trends[entity_id] = {
                    "kind": "daily_bars",
                    "values": [round(daily_totals[day], 2) for day in ordered_days],
                }
    return trends


async def async_fetch_trends(
    hass: HomeAssistant,
    sparkline_specs: dict[str, str],
) -> dict[str, dict[str, Any]] | None:
    """Fetch 7-day hourly recorder statistics for allowlisted sparkline entities.

    Returns {} when no sparklines are configured or recorder is not loaded, and
    returns None when a recorder query fails at runtime so callers can retain
    their last good cache.
    """
    if not sparkline_specs or "recorder" not in hass.config.components:
        return {}
    try:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period
    except ImportError:
        return {}

    try:
        instance = get_instance(hass)
        start_time = dt_util.utcnow() - timedelta(days=TREND_LOOKBACK_DAYS)
        stats = await instance.async_add_executor_job(
            statistics_during_period,
            hass,
            start_time,
            None,
            set(sparkline_specs),
            "hour",
            None,
            {"mean", "change", "state"},
        )
    except Exception as err:
        _LOGGER.debug("Could not fetch Flyscreen recorder trends: %s", err)
        return None

    if not isinstance(stats, dict):
        return None
    return aggregate_trends(stats, sparkline_specs)
