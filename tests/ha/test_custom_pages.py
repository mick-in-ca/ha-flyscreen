"""Custom pages added through Home Assistant's dialogs."""

# ruff: noqa: ASYNC240 - small temporary files written to set up each test

import json
from pathlib import Path

import pytest
import voluptuous as vol

from custom_components.flyscreen.overlay import PAGE_TYPE_MANIFEST_SCHEMA, _load_overlay_and_page_types_sync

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


async def _command(ws, message_id, command, **fields):
    await ws.send_json({"id": message_id, "type": f"flyscreen/{command}", **fields})
    return await ws.receive_json()


def _pages(panel):
    return [view["path"] for view in panel.welcome_payload()["layout"].get("views", []) if view.get("page_type")]


async def test_page_is_added_changed_and_removed(hass, entry, page_types, hass_ws_client):
    """A saved page is stored, grants what was picked and reaches the panel."""
    _install(page_types, MANIFEST)
    ws = await hass_ws_client(hass)
    page = {"entry_id": entry.entry_id, "page_type": "star-chart"}
    jobs = [{"entity": "input_boolean.teeth", "label": "Teeth"}]

    saved = await _command(
        ws, 1, "save_page", **page, title="My jobs", config={"name": " Sam ", "tint": "#ff0010", "items": jobs}
    )
    assert saved["result"]["path"] == "my_jobs"
    (stored,) = saved["result"]["panel"]["added_pages"]
    assert stored == {
        "path": "my_jobs",
        "title": "My jobs",
        "page_type": "star-chart",
        "config": {"name": "Sam", "tint": "#ff0010", "items": jobs},
        "allow": {"entities": ["input_boolean.teeth"], "services": ["input_boolean.turn_on"]},
    }
    panel = entry.runtime_data
    assert _pages(panel) == ["my_jobs"]

    _install(page_types, {**MANIFEST, "services": ["input_boolean.turn_on", "input_boolean.turn_off"]})
    saved = await _command(ws, 2, "save_page", **page, path="my_jobs", title="Jobs", config={"items": [], "name": ""})
    (changed,) = saved["result"]["panel"]["added_pages"]
    assert changed["config"] == {"tint": "#ff0010"}
    assert changed["allow"] == {"entities": [], "services": ["input_boolean.turn_on"]}

    refused = await _command(ws, 3, "save_page", **page, path="my_jobs", title="Jobs", config={"tint": "red"})
    assert refused["error"]["code"] == "invalid_page"

    assert (await _command(ws, 4, "delete_page", entry_id=entry.entry_id, path="my_jobs"))["success"]
    assert _pages(panel) == []
    assert (await _command(ws, 5, "delete_page", entry_id=entry.entry_id, path="my_jobs"))["error"]


async def test_built_in_checklist_needs_no_files(hass, entry, tmp_path, monkeypatch, hass_ws_client):
    """A fresh install can add a checklist without anything under /config/flyscreen."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    ws = await hass_ws_client(hass)

    listed = await _command(ws, 1, "page_types")
    assert [item["title"] for item in listed["result"]["page_types"]] == ["Checklist"]
    saved = await _command(
        ws,
        2,
        "save_page",
        entry_id=entry.entry_id,
        page_type="checklist",
        title="Jobs",
        config={"items": [{"entity": "input_boolean.teeth"}]},
    )
    assert saved["result"]["panel"]["added_pages"][0]["config"]["items"][0]["label"] == "input_boolean.teeth"

    panel = entry.runtime_data
    assert _pages(panel) == ["jobs"]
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


async def test_saving_keeps_yaml_limits(hass, entry, page_types, hass_ws_client):
    """A page YAML would refuse is refused here too, and so is a ninth page."""
    _install(page_types, MANIFEST)
    ws = await hass_ws_client(hass)
    page = {"entry_id": entry.entry_id, "page_type": "star-chart", "config": {}}

    assert (await _command(ws, 1, "save_page", **page, title="x" * 81))["error"]
    for number in range(8):
        assert (await _command(ws, 2 + number, "save_page", **page, title=f"Page {number}"))["success"]
    assert "at most 8" in (await _command(ws, 10, "save_page", **page, title="Ninth"))["error"]["message"]


def test_added_pages_share_paths_and_limits_with_yaml(tmp_path):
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
