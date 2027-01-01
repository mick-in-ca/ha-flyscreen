"""Tests for signed file addresses."""

from unittest.mock import patch

from homeassistant.setup import async_setup_component

from custom_components.flyscreen.signing import SIGNATURE_LIFETIME, async_signed


async def test_address_is_reused_then_renewed_past_half_life(hass):
    """Tablets keep their cached copy for a while, and never receive a nearly expired address."""
    assert await async_setup_component(hass, "http", {})
    half = SIGNATURE_LIFETIME.total_seconds() / 2
    with patch("custom_components.flyscreen.signing.time.time", return_value=1_000_000.0) as clock:
        first = async_signed(hass, "/flyscreen/widgets/a.js")
        clock.return_value += half - 1
        assert async_signed(hass, "/flyscreen/widgets/a.js") == first
        clock.return_value += 2
        with patch("custom_components.flyscreen.signing.async_sign_path", return_value="renewed"):
            assert async_signed(hass, "/flyscreen/widgets/a.js") == "renewed"


async def test_daily_tick_redraws_pages_only_after_a_renewal(hass, entry):
    """A welcome redraws the page, so it is pushed only when an address changed."""
    assert await async_setup_component(hass, "http", {})
    panel = entry.runtime_data
    panel._widget_scripts = {"a": ""}
    half = SIGNATURE_LIFETIME.total_seconds() / 2
    with (
        patch("custom_components.flyscreen.signing.time.time", return_value=1_000_000.0) as clock,
        patch("custom_components.flyscreen.signing.async_sign_path", side_effect=["one", "two"]),
        patch.object(panel, "_broadcast") as broadcast,
    ):
        panel._last_addresses = panel._signed_addresses()
        panel._async_resign_tick(None)
        assert not broadcast.called
        clock.return_value += half + 1
        panel._async_resign_tick(None)
        assert broadcast.call_count == 1
