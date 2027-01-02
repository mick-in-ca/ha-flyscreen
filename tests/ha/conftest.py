"""Shared setup for the integration tests."""

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.flyscreen.const import CONF_KEY_HASH, CONF_LIGHT, DOMAIN
from custom_components.flyscreen.pairing import hash_key
from custom_components.flyscreen.select import PanelSettingSelect

KEY = "test-panel-key"
LIGHT = "light.sofa"


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from this repository."""


@pytest.fixture
def _look_entities_enabled(monkeypatch):
    """Turn the off-by-default look selects on, so their behaviour can be tested."""
    monkeypatch.setattr(PanelSettingSelect, "entity_registry_enabled_default", True)


@pytest.fixture
async def entry(hass, _look_entities_enabled):
    """Return a paired, loaded panel showing one light."""
    hass.states.async_set(LIGHT, "off", {"friendly_name": "Sofa"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-0001",
        title="Hall panel",
        data={
            CONF_HOST: "192.0.2.5",
            CONF_KEY_HASH: hash_key(KEY),
            CONF_LIGHT: LIGHT,
            "model": "Tablet",
            "app_version": "0.1.0",
        },
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    return entry
