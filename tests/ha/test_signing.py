"""Tests for signed file addresses."""

from pathlib import Path
from unittest.mock import patch

from homeassistant.setup import async_setup_component

from custom_components.flyscreen import http
from custom_components.flyscreen.http import async_serve_page
from custom_components.flyscreen.signing import SIGNATURE_LIFETIME, async_signed


async def test_address_is_reused_then_renewed_past_half_life(hass):
    """Tablets keep their cached copy for a while, and never receive a nearly expired address."""
    assert await async_setup_component(hass, "http", {})
    half = SIGNATURE_LIFETIME.total_seconds() / 2
    with patch("custom_components.flyscreen.signing.time.time", return_value=1_000_000.0) as clock:
        first = async_signed(hass, "/flyscreen/page_types/a.js")
        clock.return_value += half - 1
        assert async_signed(hass, "/flyscreen/page_types/a.js") == first
        clock.return_value += 2
        with patch("custom_components.flyscreen.signing.async_sign_path", return_value="renewed"):
            assert async_signed(hass, "/flyscreen/page_types/a.js") == "renewed"


async def test_daily_tick_redraws_pages_only_after_a_renewal(hass, entry):
    """A welcome redraws the page, so it is pushed only when an address changed."""
    assert await async_setup_component(hass, "http", {})
    panel = entry.runtime_data
    panel._page_type_scripts = {"a": ""}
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


async def test_only_shipped_files_and_the_keyed_socket_are_open(hass):
    """Household content must sit behind a login or a signature, including on routes added later."""
    assert await async_setup_component(hass, "http", {})
    with (
        patch.object(hass.http, "register_view") as register_view,
        patch.object(hass.http, "async_register_static_paths") as register_static,
    ):
        await async_serve_page(hass)
    views = [call.args[0] for call in register_view.call_args_list]
    assert {type(view).__name__ for view in views if not view.requires_auth} == {"PageView", "PanelSocketView"}
    shipped = Path(http.__file__).parent / "frontend"
    assert [config.path for call in register_static.call_args_list for config in call.args[0]] == [str(shipped)]
