"""Custom pages added through Home Assistant's dialogs."""

# ruff: noqa: ASYNC240 - small temporary files written to set up each test

import json
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER

from custom_components.flyscreen.overlay import PAGE_TYPE_MANIFEST_SCHEMA, _load_overlay_and_page_types_sync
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
def page_types(hass, tmp_path, monkeypatch):
    """Point Home Assistant at an empty page types directory."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    folder = Path(hass.config.path("flyscreen", "page_types"))
    folder.mkdir(parents=True)
    return folder


def _install(folder: Path, manifest: dict) -> None:
    (folder / "star-chart.js").write_text("window.Flyscreen.registerPageType('star-chart', {});")
    (folder / "star-chart.json").write_text(json.dumps(manifest))


async def _start(hass, entry, source=SOURCE_USER, **context):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, "custom_page"), context={"source": source, **context}
    )


async def test_dialog_adds_changes_and_removes_a_page(hass, entry, page_types):
    """The dialog stores the page, grants what was picked and the panel follows."""
    _install(page_types, MANIFEST)
    hass.states.async_set("input_boolean.teeth", "off", {"friendly_name": "Teeth"})
    configure = hass.config_entries.subentries.async_configure

    flow = await _start(hass, entry)
    flow = await configure(flow["flow_id"], {"page_type": "star-chart"})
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
        "page_type": "star-chart",
        "path": "my_jobs",
        "config": {"name": "Sam", "tint": "#ff0010", "items": [{"entity": "input_boolean.teeth", "label": "Teeth"}]},
        "allow": {"entities": ["input_boolean.teeth"], "services": ["input_boolean.turn_on"]},
    }
    panel = entry.runtime_data
    assert [view["path"] for view in panel.welcome_payload()["layout"]["views"] if view.get("page_type")] == ["my_jobs"]

    _install(page_types, {**MANIFEST, "services": ["input_boolean.turn_on", "input_boolean.turn_off"]})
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
    assert not [view for view in panel.welcome_payload()["layout"].get("views", []) if view.get("page_type")]


async def test_built_in_checklist_needs_no_files(hass, entry, tmp_path, monkeypatch):
    """A fresh install can add a checklist without anything under /config/flyscreen."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    hass.states.async_set("input_boolean.teeth", "off", {"friendly_name": "Teeth"})
    configure = hass.config_entries.subentries.async_configure

    flow = await _start(hass, entry)
    flow = await configure(flow["flow_id"], {"page_type": "checklist"})
    flow = await configure(flow["flow_id"], {"title": "Jobs", "Items": ["input_boolean.teeth"]})
    assert flow["type"] == "create_entry"
    await hass.async_block_till_done()

    panel = entry.runtime_data
    assert [view["path"] for view in panel.welcome_payload()["layout"]["views"] if view.get("page_type")] == ["jobs"]
    assert "input_boolean.teeth" in panel.page_type_entities
    assert panel.page_type_script_info("checklist")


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
        PAGE_TYPE_MANIFEST_SCHEMA({"settings": settings})


def test_manifest_cannot_limit_entities_and_offer_toggles():
    """The entity limit would strip what the picker appears to grant."""
    with pytest.raises(vol.Invalid):
        PAGE_TYPE_MANIFEST_SCHEMA({"entities": [], "settings": [{"key": "a", "type": "toggles", "label": "A"}]})


async def _add(hass, entry, title):
    flow = await _start(hass, entry)
    flow = await hass.config_entries.subentries.async_configure(flow["flow_id"], {"page_type": "star-chart"})
    return await hass.config_entries.subentries.async_configure(flow["flow_id"], {"title": title})


async def test_dialog_keeps_yaml_limits(hass, entry, page_types):
    """A page YAML would refuse is refused by the dialog, and so is a ninth page."""
    _install(page_types, MANIFEST)
    assert (await _add(hass, entry, "x" * 81))["errors"] == {"base": "invalid_page"}
    for number in range(8):
        assert (await _add(hass, entry, f"Page {number}"))["type"] == "create_entry"
    assert (await _start(hass, entry))["reason"] == "too_many_pages"


def test_dialog_pages_share_paths_and_limits_with_yaml(tmp_path):
    """Added pages never take a YAML path or push past the page limit, and say so."""
    base = tmp_path / "flyscreen"
    (base / "page_types").mkdir(parents=True)
    _install(base / "page_types", MANIFEST)
    page = {"page_type": "star-chart", "path": "jobs", "title": "Jobs", "config": {}}
    alone = _load_overlay_and_page_types_sync([], base, [page])
    assert [view["path"] for view in alone["custom_pages"]] == ["jobs"]

    yaml_file = base / "panel.yaml"
    yaml_file.write_text("version: 1\ncustom_pages:\n  - {path: Jobs, title: Mine, page_type: star-chart}\n")
    both = _load_overlay_and_page_types_sync([yaml_file], base, [page])
    assert [view["path"] for view in both["custom_pages"]] == ["Jobs", "jobs-2"]
    assert any("jobs-2" in warning for warning in both["warnings"])

    full = _load_overlay_and_page_types_sync([], base, [{**page, "path": f"p{n}"} for n in range(9)])
    assert len(full["custom_pages"]) == 8
    assert any("Too many" in warning for warning in full["warnings"])
