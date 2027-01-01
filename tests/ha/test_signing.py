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
