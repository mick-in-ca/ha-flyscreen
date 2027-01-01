"""Widget pages added through Home Assistant's dialogs."""

# ruff: noqa: ASYNC240 - small temporary files written to set up each test

import json
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER

<<<<<<< HEAD
from custom_components.flyscreen.overlay import WIDGET_MANIFEST_SCHEMA
from custom_components.flyscreen.preview import _panel_summary
=======
from custom_components.flyscreen.overlay import WIDGET_MANIFEST_SCHEMA, _load_overlay_and_widgets_sync
>>>>>>> feat/make-theme-character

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
        [{"key": "a", "type": "text", "label": "title"}],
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


def test_manifest_cannot_limit_entities_and_offer_toggles():
    """The entity limit would strip what the picker appears to grant."""
    with pytest.raises(vol.Invalid):
        WIDGET_MANIFEST_SCHEMA({"entities": [], "settings": [{"key": "a", "type": "toggles", "label": "A"}]})


async def _add(hass, entry, title):
    flow = await _start(hass, entry)
    flow = await hass.config_entries.subentries.async_configure(flow["flow_id"], {"widget": "star-chart"})
    return await hass.config_entries.subentries.async_configure(flow["flow_id"], {"title": title})


async def test_dialog_keeps_yaml_limits(hass, entry, widgets):
    """A page YAML would refuse is refused by the dialog, and so is a ninth page."""
    _install(widgets, MANIFEST)
    assert (await _add(hass, entry, "x" * 81))["errors"] == {"base": "invalid_page"}
    for number in range(8):
        assert (await _add(hass, entry, f"Page {number}"))["type"] == "create_entry"
    assert (await _start(hass, entry))["reason"] == "too_many_pages"


def test_dialog_pages_share_paths_and_limits_with_yaml(tmp_path):
    """Added pages never take a YAML path or push past the page limit, and say so."""
    base = tmp_path / "flyscreen"
    (base / "widgets").mkdir(parents=True)
    _install(base / "widgets", MANIFEST)
    page = {"widget": "star-chart", "path": "jobs", "title": "Jobs", "config": {}}
    alone = _load_overlay_and_widgets_sync([], base, [page])
    assert [view["path"] for view in alone["widget_views"]] == ["jobs"]

    yaml_file = base / "panel.yaml"
    yaml_file.write_text("version: 1\nwidget_views:\n  - {path: Jobs, title: Mine, widget: star-chart}\n")
    both = _load_overlay_and_widgets_sync([yaml_file], base, [page])
    assert [view["path"] for view in both["widget_views"]] == ["Jobs", "jobs-2"]
    assert any("jobs-2" in warning for warning in both["warnings"])

    full = _load_overlay_and_widgets_sync([], base, [{**page, "path": f"p{n}"} for n in range(9)])
    assert len(full["widget_views"]) == 8
    assert any("Too many" in warning for warning in full["warnings"])
