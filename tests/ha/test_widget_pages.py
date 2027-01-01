"""Widget pages added through Home Assistant's dialogs."""

# ruff: noqa: ASYNC240 - small temporary files written to set up each test

import json
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER

from custom_components.flyscreen.overlay import WIDGET_MANIFEST_SCHEMA
from custom_components.flyscreen.preview import _panel_summary

MANIFEST = {
    "name": "Star chart",
    "services": ["input_boolean.turn_on"],
    "settings": [
        {"key": "name", "type": "text", "label": "Whose chart?"},
        {"key": "tint", "type": "color", "label": "Colour"},
        {"key": "items", "type": "toggles", "label": "Jobs"},
    ],
}


@pytest.fixture
def widgets(hass, tmp_path, monkeypatch):
    """Point Home Assistant at an empty widgets directory."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    folder = Path(hass.config.path("flyscreen", "widgets"))
    folder.mkdir(parents=True)
    return folder


def _install(folder: Path, manifest: dict) -> None:
    (folder / "star-chart.js").write_text("window.Flyscreen.registerWidget('star-chart', {});")
    (folder / "star-chart.json").write_text(json.dumps(manifest))


async def _start(hass, entry, source=SOURCE_USER, **context):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, "widget_page"), context={"source": source, **context}
    )


async def test_dialog_adds_changes_and_removes_a_page(hass, entry, widgets):
    """The dialog stores the page, grants what was picked and the panel follows."""
    _install(widgets, MANIFEST)
    hass.states.async_set("input_boolean.teeth", "off", {"friendly_name": "Teeth"})
    configure = hass.config_entries.subentries.async_configure

    flow = await _start(hass, entry)
    flow = await configure(flow["flow_id"], {"widget": "star-chart"})
    assert flow["step_id"] == "settings"
    assert flow["description_placeholders"]["access"] == "input_boolean.turn_on"
    flow = await configure(
        flow["flow_id"],
        {"title": "My jobs", "Whose chart?": "Sam", "Colour": [255, 0, 16], "Jobs": ["input_boolean.teeth"]},
    )
    assert flow["type"] == "create_entry"
    await hass.async_block_till_done()

    (subentry,) = entry.subentries.values()
    assert subentry.title == "My jobs"
    assert dict(subentry.data) == {
        "widget": "star-chart",
        "path": "my_jobs",
        "config": {"name": "Sam", "tint": "#ff0010", "items": [{"entity": "input_boolean.teeth", "label": "Teeth"}]},
        "allow": {"entities": ["input_boolean.teeth"], "services": ["input_boolean.turn_on"]},
    }
    panel = entry.runtime_data
    assert [view["path"] for view in panel.welcome_payload()["layout"]["views"] if view.get("widget")] == ["my_jobs"]

    _install(widgets, {**MANIFEST, "services": ["input_boolean.turn_on", "input_boolean.turn_off"]})
    flow = await _start(hass, entry, SOURCE_RECONFIGURE, subentry_id=subentry.subentry_id)
    flow = await configure(flow["flow_id"], {"title": "Jobs", "Jobs": []})
    assert flow["reason"] == "reconfigure_successful"
    (changed,) = entry.subentries.values()
    assert changed.data["config"] == {}
    assert changed.data["allow"] == {"entities": [], "services": ["input_boolean.turn_on"]}

    summary = _panel_summary(entry.entry_id, entry.title, panel)
    assert summary["dialog_paths"] == ["my_jobs"]
    assert summary["device_id"]

    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert not [view for view in panel.welcome_payload()["layout"].get("views", []) if view.get("widget")]


async def test_dialog_needs_an_installed_widget(hass, entry, widgets):
    """With nothing installed the dialog says so instead of showing an empty list."""
    assert (await _start(hass, entry))["reason"] == "no_widgets"


@pytest.mark.parametrize(
    "settings",
    [
        [{"key": "a", "type": "select", "label": "A"}],
        [{"key": "a", "type": "text", "label": "A", "options": [{"value": "1", "label": "One"}]}],
        [{"key": "a", "type": "text", "label": "A"}, {"key": "a", "type": "color", "label": "B"}],
        [{"key": "a", "type": "text", "label": "A"}, {"key": "b", "type": "color", "label": "A"}],
        [{"key": "a", "type": "select", "label": "A", "options": [{"value": "1", "label": "x"}] * 2}],
    ],
)
def test_manifest_rejects_ambiguous_settings(settings):
    """A form must map each field and option to exactly one stored value."""
    with pytest.raises(vol.Invalid):
        WIDGET_MANIFEST_SCHEMA({"settings": settings})
