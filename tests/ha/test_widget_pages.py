"""Widget pages added, edited and removed by form."""

# ruff: noqa: ASYNC240 - small temporary files read and written to set up and check each step

import json
from pathlib import Path

import pytest
import voluptuous as vol
import yaml

from custom_components.flyscreen.overlay import WIDGET_MANIFEST_SCHEMA

MANIFEST = {
    "name": "Star chart",
    "services": ["input_boolean.turn_on"],
    "settings": [
        {"key": "name", "type": "text", "label": "Name"},
        {"key": "items", "type": "toggles", "label": "Jobs"},
    ],
}


@pytest.fixture(autouse=True)
def widget(hass, tmp_path, monkeypatch):
    """Install a widget into a temporary config directory."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    widgets = Path(hass.config.path("flyscreen", "widgets"))
    widgets.mkdir(parents=True)
    (widgets / "star-chart.js").write_text("window.Flyscreen.registerWidget('star-chart', {});")
    (widgets / "star-chart.json").write_text(json.dumps(MANIFEST))


async def test_save_edit_and_delete_widget_page(hass, entry, hass_ws_client):
    """Forms write widget_views, grant only what was picked, and keep a copy of commented YAML."""
    admin = await hass_ws_client(hass)
    overlay = Path(hass.config.path("flyscreen", f"{entry.unique_id}.yaml"))
    overlay.write_text("# mine\nversion: 1\ndefaults:\n  confirm_style: 'off'\n")

    async def send(command, **data):
        await admin.send_json_auto_id({"type": command, "entry_id": entry.entry_id, **data})
        return await admin.receive_json()

    listed = (await send("flyscreen/widget_pages"))["result"]
    assert [w["title"] for w in listed["widgets"]] == ["Star chart"]
    assert listed["pages"] == []

    items = [{"entity": "input_boolean.teeth", "label": "Teeth"}]
    saved = await send(
        "flyscreen/save_widget_page", widget="star-chart", title="My jobs", config={"name": "Sam", "items": items}
    )
    assert saved["result"]["path"] == "my_jobs"
    page = yaml.safe_load(overlay.read_text())["widget_views"][0]
    assert page["allow"] == {"entities": ["input_boolean.teeth"], "services": ["input_boolean.turn_on"]}
    assert yaml.safe_load(overlay.read_text())["defaults"] == {"confirm_style": "off"}
    assert [b.read_text()[:6] for b in overlay.parent.glob("*.bak")] == ["# mine"]

    # A later hand edit gets its own backup instead of replacing the first.
    overlay.write_text("# again\n" + overlay.read_text())
    items = [{"entity": "input_boolean.bed", "label": "Bed"}]
    await send(
        "flyscreen/save_widget_page", widget="star-chart", title="My jobs", path="my_jobs", config={"items": items}
    )
    page = yaml.safe_load(overlay.read_text())["widget_views"][0]
    assert page["allow"]["entities"] == ["input_boolean.bed"]
    assert page["config"]["name"] == "Sam"
    assert sorted(b.read_text().split("\n")[0] for b in overlay.parent.glob("*.bak")) == ["# again", "# mine"]

    assert not (await send("flyscreen/save_widget_page", widget="nope", title="X", config={}))["success"]
    bad = {"items": [{"entity": "not an entity"}]}
    assert not (await send("flyscreen/save_widget_page", widget="star-chart", title="X", config=bad))["success"]

    assert (await send("flyscreen/delete_widget_page", path="my_jobs"))["success"]
    assert yaml.safe_load(overlay.read_text())["widget_views"] == []

    overlay.write_text("version: 1\nnot_a_key: true\n")
    assert (await send("flyscreen/delete_widget_page", path="my_jobs"))["error"]["code"] == "invalid_widget_page"
    assert "not_a_key" in overlay.read_text()


async def test_widget_page_limits_and_access(hass, entry, hass_ws_client, hass_read_only_access_token):
    """Concurrent saves all land, edits never widen services, and only admins may save."""
    admin = await hass_ws_client(hass)
    viewer = await hass_ws_client(hass, hass_read_only_access_token)
    save = {"type": "flyscreen/save_widget_page", "entry_id": entry.entry_id, "widget": "star-chart"}

    for _ in range(2):
        await admin.send_json_auto_id({**save, "title": "Jobs", "config": {}})
    paths = {(await admin.receive_json())["result"]["path"] for _ in range(2)}
    assert paths == {"jobs", "jobs-2"}

    wider = {**MANIFEST, "services": ["input_boolean.turn_on", "input_boolean.turn_off"]}
    Path(hass.config.path("flyscreen", "widgets", "star-chart.json")).write_text(json.dumps(wider))
    await admin.send_json_auto_id({**save, "title": "Jobs", "path": "jobs", "config": {}})
    assert (await admin.receive_json())["success"]
    overlay = Path(hass.config.path("flyscreen", f"{entry.unique_id}.yaml"))
    pages = {page["path"]: page for page in yaml.safe_load(overlay.read_text())["widget_views"]}
    assert pages["jobs"]["allow"]["services"] == ["input_boolean.turn_on"]

    await viewer.send_json_auto_id({**save, "title": "Nope", "config": {}})
    assert (await viewer.receive_json())["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "settings",
    [
        [{"key": "a", "type": "select", "label": "A"}],
        [{"key": "a", "type": "text", "label": "A", "options": [{"value": "1", "label": "One"}]}],
        [{"key": "a", "type": "text", "label": "A"}, {"key": "a", "type": "color", "label": "B"}],
        [{"key": "a", "type": "select", "label": "A", "options": [{"value": "1", "label": "x"}] * 2}],
    ],
)
def test_manifest_rejects_ambiguous_settings(settings):
    """A form must map each field and option to exactly one stored value."""
    with pytest.raises(vol.Invalid):
        WIDGET_MANIFEST_SCHEMA({"settings": settings})
