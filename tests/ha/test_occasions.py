"""Tests for pluggable occasions: schedules, overrides, live switching and services."""

from datetime import date

import pytest
import voluptuous as vol
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er

from custom_components.flyscreen.const import DOMAIN
from custom_components.flyscreen.overlay import check_page_type_chrome44_compat
from custom_components.flyscreen.packs import (
    OCCASION,
    active_occasion,
    delete_pack,
    easter_sunday,
    load_catalog,
    save_pack,
)


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Home Assistant integration tests leave harmless internal timers."""
    return True


def _off(_entity):
    return None


def test_builtin_occasions_are_valid_and_scoped(tmp_path):
    """The three shipped occasions load, pass the Chrome 44 check and style their own class."""
    catalog = load_catalog(tmp_path, OCCASION)
    assert sorted(catalog) == ["easter", "halloween", "xmas"]
    for pack_id, pack in catalog.items():
        assert f"body.season-{pack_id} .fs-heading" in pack["css"]
        assert check_page_type_chrome44_compat("window.Flyscreen.registerPageType('x', {});", pack["css"]) == []


def test_schedule_rules_and_priority(tmp_path):
    """Date ranges may cross New Year, Easter rules move with Easter, entities and priority decide."""
    assert [easter_sunday(year) for year in (2025, 2026, 2027)] == [
        date(2025, 4, 20),
        date(2026, 4, 5),
        date(2027, 3, 28),
    ]
    for pack_id, priority, rule in (
        ("newyear", 20, {"type": "date", "start": "12-30", "end": "01-02"}),
        ("eggs", 30, {"type": "easter", "start": -2, "end": 1}),
        ("party", 90, {"type": "entity", "entity_id": "input_boolean.party"}),
    ):
        save_pack(tmp_path, OCCASION, pack_id, name=pack_id, data={"priority": priority, "schedule": [rule]})
    catalog = load_catalog(tmp_path, OCCASION)
    assert active_occasion(catalog, date(2027, 1, 1), _off) == "newyear"
    assert active_occasion(catalog, date(2026, 12, 31), _off) == "newyear"
    assert active_occasion(catalog, date(2026, 12, 29), _off) == "xmas"
    assert active_occasion(catalog, date(2027, 3, 26), _off) == "eggs"
    assert active_occasion(catalog, date(2027, 3, 30), _off) == "off"
    assert active_occasion(catalog, date(2027, 1, 1), lambda _entity: "on") == "party"


def test_override_and_restore_builtin_and_bad_input(tmp_path):
    """A built-in can be overridden and comes back on delete; bad rules and reserved IDs are refused."""
    save_pack(tmp_path, OCCASION, "xmas", name="Our Christmas", data={"schedule": []})
    assert load_catalog(tmp_path, OCCASION)["xmas"]["name"] == "Our Christmas"
    assert delete_pack(tmp_path, OCCASION, "xmas") is True
    assert load_catalog(tmp_path, OCCASION)["xmas"]["name"] == "Christmas"
    for pack_id in ("auto", "off"):
        with pytest.raises(vol.Invalid, match="reserved"):
            save_pack(tmp_path, OCCASION, pack_id, name="x")
    for rule in (
        {"type": "date", "start": "13-01"},
        {"type": "date", "start": "02-30"},
        {"type": "easter", "start": 400},
        {"type": "easter", "start": 5, "end": -2},
        {"type": "entity", "entity_id": "not-an-entity"},
        {"type": "cron"},
        {"type": ["date"]},
        "daily",
    ):
        with pytest.raises(vol.Invalid):
            save_pack(tmp_path, OCCASION, "bad", name="Bad", data={"schedule": [rule]})


async def test_entity_rule_switches_connected_panel_and_season_select(hass, entry, tmp_path, hass_admin_user):
    """Saving an occasion lists it in the season select, and its entity switches the panel live."""
    hass.config.config_dir = str(tmp_path)
    admin = Context(user_id=hass_admin_user.id)
    panel = entry.runtime_data
    hass.states.async_set("input_boolean.party", "off")
    party = {
        "id": "party",
        "name": "Party",
        "css": "body.season-party .fs-card { border-color: red; }",
        "data": {"priority": 90, "schedule": [{"type": "entity", "entity_id": "input_boolean.party"}]},
    }
    await hass.services.async_call(DOMAIN, "save_occasion", party, blocking=True, context=admin)
    select_id = er.async_get(hass).async_get_entity_id("select", DOMAIN, "panel-0001_season")
    assert "Party" in hass.states.get(select_id).attributes["options"]
    panel.async_update_settings(season="auto")

    hass.states.async_set("input_boolean.party", "on")
    await hass.async_block_till_done()
    welcome = panel.welcome_payload()
    assert welcome["settings"]["effective_season"] == "party"
    assert "border-color: red" in welcome["season_css"]
    assert panel._last_season == "party"

    hass.states.async_set("input_boolean.party", "off")
    await hass.async_block_till_done()
    assert panel._last_season == panel.settings["effective_season"] != "party"

    panel.async_update_settings(season="party")
    await hass.services.async_call(DOMAIN, "delete_occasion", {"id": "party"}, blocking=True, context=admin)
    assert panel.settings["season"] == "auto"
