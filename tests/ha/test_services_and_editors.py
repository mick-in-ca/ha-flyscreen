"""Tests for in-HA overlay/widget storage, admin-only HA services, and WS editor commands."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol
import yaml
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.const import CONF_HOST
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.flyscreen.const import CONF_KEY_HASH, CONF_LIGHT, DOMAIN
from custom_components.flyscreen.overlay import (
    MAX_OVERLAY_YAML_BYTES,
    MAX_WIDGET_JS_BYTES,
    WidgetSourceError,
    check_widget_chrome44_compat,
    delete_widget_sync,
    list_installed_widgets_sync,
    panel_css_filename,
    panel_overlay_target_path,
    parse_recipe_import_sync,
    read_overlay_source_sync,
    read_widget_source_sync,
    save_overlay_sync,
    save_widget_sync,
)
from custom_components.flyscreen.packs import KINDS
from custom_components.flyscreen.pairing import hash_key
from custom_components.flyscreen.services import (
    SERVICE_BIND_DASHBOARD,
    SERVICE_DELETE_THEME,
    SERVICE_DELETE_WIDGET,
    SERVICE_EXPORT_RECIPE,
    SERVICE_GET_OVERLAY,
    SERVICE_GET_THEME,
    SERVICE_GET_WIDGET,
    SERVICE_INSPECT,
    SERVICE_LIST_PANELS,
    SERVICE_LIST_THEMES,
    SERVICE_LIST_WIDGETS,
    SERVICE_SAVE_THEME,
    SERVICE_SAVE_WIDGET,
    SERVICE_SET_OVERLAY,
)

from .conftest import KEY

HELLO = {"type": "hello", "protocol": 1, "key": KEY}
SAMPLE_WIDGET_JS = """(function () {
  window.Flyscreen.registerWidget('demo_card', {
    mount: function (el) { el.textContent = 'hi'; },
    update: function () {},
    unmount: function () {}
  });
})();
"""


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow the one heartbeat timer aiohttp leaves behind when the server closes a socket."""
    return True


async def _connect(hass_client_no_auth):
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json(HELLO)
    welcome = await socket.receive_json()
    return socket, welcome


class _FakeDashboard:
    def __init__(self, title: str, data: dict):
        self.config = {"title": title}
        self.mode = "storage"
        self._data = data

    async def async_load(self, force: bool = False):
        return self._data


# ---------------------------------------------------------------------------
# Overlay & widget storage unit tests
# ---------------------------------------------------------------------------


def test_save_and_read_overlay_preserves_comments_and_manages_css(tmp_path):
    """save_overlay_sync auto-links panel CSS, preserves comments, and clears safely."""
    base_dir = tmp_path / "flyscreen"
    target = panel_overlay_target_path(tmp_path, "panel-0001")
    default_css = panel_css_filename("panel-0001")
    assert default_css == "panel-0001.css"

    yaml_in = "# Keep my comment\nversion: 1\ntheme: comic\n"
    saved = save_overlay_sync(
        target,
        base_dir,
        yaml_in,
        custom_css=".tile { border-radius: 10px; }",
        default_css_file=default_css,
    )
    assert saved["deleted"] is False
    assert saved["css_file"] == default_css
    assert "# Keep my comment" in saved["overlay_yaml"]
    assert f"css: {default_css}" in saved["overlay_yaml"]
    assert (base_dir / default_css).read_text(encoding="utf-8") == ".tile { border-radius: 10px; }"

    source = read_overlay_source_sync([target, base_dir / "overlay.yaml"], base_dir)
    assert source["path"] == str(target)
    assert source["is_shared_fallback"] is False
    assert source["css_file"] == default_css
    assert ".tile { border-radius: 10px; }" in source["custom_css"]

    # Explicit empty custom_css clears the panel's own CSS file and removes css: from YAML.
    cleared_css = save_overlay_sync(
        target,
        base_dir,
        source["overlay_yaml"],
        custom_css="",
        default_css_file=default_css,
    )
    assert cleared_css["css_file"] == ""
    assert not (base_dir / default_css).exists()
    assert "css" not in yaml.safe_load(target.read_text(encoding="utf-8"))

    # Clearing custom_css when YAML pointed at a shared CSS file unlinks the YAML key only.
    shared_css = base_dir / "shared.css"
    shared_css.write_text(".tile { color: #fff; }\n", encoding="utf-8")
    # Writing custom_css when YAML points at a shared CSS file writes only to this panel's own CSS file.
    isolated = save_overlay_sync(
        target,
        base_dir,
        "version: 1\ncss: shared.css\n",
        custom_css=".tile { color: #0f0; }",
        default_css_file=default_css,
    )
    assert isolated["css_file"] == default_css
    assert shared_css.read_text(encoding="utf-8") == ".tile { color: #fff; }\n"
    assert (base_dir / default_css).read_text(encoding="utf-8") == ".tile { color: #0f0; }"
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["css"] == default_css
    assert panel_css_filename(None, "entry_abc") == "entry_abc.css"

    save_overlay_sync(
        target,
        base_dir,
        "version: 1\ncss: shared.css\n",
        custom_css="",
        default_css_file=default_css,
    )
    assert shared_css.exists()
    assert "css" not in yaml.safe_load(target.read_text(encoding="utf-8"))

    # Empty overlay_yaml + empty custom_css deletes the per-panel overlay file.
    removed = save_overlay_sync(target, base_dir, "", custom_css="", default_css_file=default_css)
    assert removed["deleted"] is True
    assert not target.exists()


def test_save_overlay_rejects_invalid_inputs_and_symlinks(tmp_path):
    """Invalid YAML/schema/CSS, NUL bytes, path traversal, and symlinks fail with no partial write."""
    base_dir = tmp_path / "flyscreen"
    base_dir.mkdir()
    target = base_dir / "panel-0001.overlay.yaml"

    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "version: [unclosed")
    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "version: 99\n")
    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "version: 1\x00\n")
    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "version: 1\n" + ("#" * MAX_OVERLAY_YAML_BYTES))
    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "", custom_css=".tile { color: red; }")
    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "version: 1\n", custom_css="@import url('https://evil.example/a.css');")
    with pytest.raises(vol.Invalid):
        save_overlay_sync(target, base_dir, "version: 1\ncss: ../escape.css\n", custom_css=".tile { color: red; }")
    assert not target.exists()
    assert not (base_dir / "custom.css").exists()

    # Symlink target must be rejected BEFORE writing CSS.
    outside = tmp_path / "outside.yaml"
    outside.write_text("original\n", encoding="utf-8")
    target.symlink_to(outside)
    with pytest.raises(vol.Invalid):
        save_overlay_sync(
            target,
            base_dir,
            "version: 1\n",
            custom_css=".tile { color: #fff; }",
            default_css_file="panel-0001.css",
        )
    assert outside.read_text(encoding="utf-8") == "original\n"
    assert not (base_dir / "panel-0001.css").exists()


def test_read_overlay_source_shared_fallback_and_recipe_import(tmp_path):
    """read_overlay_source_sync detects shared fallback; parse_recipe_import_sync extracts overlay cleanly."""
    base_dir = tmp_path / "flyscreen"
    base_dir.mkdir()
    shared = base_dir / "overlay.yaml"
    shared.write_text("version: 1\ntheme: minimal\n", encoding="utf-8")
    per_panel = base_dir / "panel-0001.overlay.yaml"

    source = read_overlay_source_sync([per_panel, shared], base_dir)
    assert source["path"] == str(shared)
    assert source["is_shared_fallback"] is True

    recipe_yaml = yaml.safe_dump(
        {
            "version": 1,
            "overlay": {"version": 1, "theme": "comic", "css": "custom.css"},
            "reference_dashboard": {"theme": "comic", "views": []},
        },
        sort_keys=False,
    )
    # Without CSS text, dangling css: reference is stripped.
    imported = parse_recipe_import_sync(recipe_yaml)
    assert "css" not in imported["overlay"]
    assert imported["custom_css"] == ""
    assert "theme: comic" in imported["overlay_yaml"]

    # With safe CSS text, css is preserved and returned.
    imported_with_css = parse_recipe_import_sync(recipe_yaml, custom_css=".tile { color: #222; }")
    assert imported_with_css["overlay"]["css"] == "custom.css"
    assert ".tile { color: #222; }" in imported_with_css["custom_css"]

    # Unsafe CSS or NUL bytes are rejected.
    with pytest.raises(vol.Invalid):
        parse_recipe_import_sync(recipe_yaml, custom_css=".a { background: url(https://evil.example/x.png); }")
    with pytest.raises(vol.Invalid):
        parse_recipe_import_sync("version: 1\x00\n")


def test_widget_storage_crud_and_security(tmp_path):
    """save/list/read/delete widget helpers validate inputs and block symlinks atomically."""
    base_dir = tmp_path / "flyscreen"
    assert list_installed_widgets_sync(base_dir) == []

    saved = save_widget_sync(
        base_dir,
        "demo_card",
        SAMPLE_WIDGET_JS,
        css=".demo { color: #fff; }",
        manifest={"entities": ["light.sofa"], "services": ["light.toggle"]},
    )
    assert saved["name"] == "demo_card"
    assert saved["has_css"] is True
    assert saved["has_manifest"] is True

    listed = list_installed_widgets_sync(base_dir)
    assert len(listed) == 1
    assert listed[0]["name"] == "demo_card"
    assert listed[0]["has_css"] is True
    assert listed[0]["manifest"] == {"entities": ["light.sofa"], "services": ["light.toggle"]}

    src = read_widget_source_sync(base_dir, "demo_card")
    assert "registerWidget" in src["js"]
    assert ".demo" in src["css"]
    assert json.loads(src["manifest"]) == {"entities": ["light.sofa"], "services": ["light.toggle"]}

    # Empty css / manifest removes companion files cleanly.
    updated = save_widget_sync(base_dir, "demo_card", SAMPLE_WIDGET_JS, css="", manifest="")
    assert updated["has_css"] is False
    assert updated["has_manifest"] is False
    assert not (base_dir / "widgets" / "demo_card.css").exists()
    assert not (base_dir / "widgets" / "demo_card.json").exists()

    # Symlink on companion CSS fails atomically before touching .js.
    outside_css = tmp_path / "outside.css"
    outside_css.write_text("keep\n", encoding="utf-8")
    (base_dir / "widgets" / "sym_widget.css").symlink_to(outside_css)
    with pytest.raises(vol.Invalid):
        save_widget_sync(base_dir, "sym_widget", SAMPLE_WIDGET_JS, css=".x { color: #111; }")
    assert not (base_dir / "widgets" / "sym_widget.js").exists()
    assert outside_css.read_text(encoding="utf-8") == "keep\n"

    # Invalid slugs, oversized JS, unsafe CSS, invalid manifest JSON all raise vol.Invalid.
    for bad_name in ("../escape", "BadCaps", "has space", ""):
        with pytest.raises(vol.Invalid):
            save_widget_sync(base_dir, bad_name, SAMPLE_WIDGET_JS)
    with pytest.raises(vol.Invalid):
        save_widget_sync(base_dir, "big_widget", "x" * (MAX_WIDGET_JS_BYTES + 1))
    with pytest.raises(vol.Invalid):
        save_widget_sync(base_dir, "bad_css", SAMPLE_WIDGET_JS, css="@import 'x.css';")
    with pytest.raises(vol.Invalid):
        save_widget_sync(base_dir, "bad_manifest", SAMPLE_WIDGET_JS, manifest="{not json")

    # Delete removes all widget files; deleting again returns False.
    assert delete_widget_sync(base_dir, "demo_card") is True
    assert delete_widget_sync(base_dir, "demo_card") is False
    assert list_installed_widgets_sync(base_dir) == []

    # Missing or invalid widget raises dedicated WidgetSourceError with code.
    with pytest.raises(WidgetSourceError) as exc_missing:
        read_widget_source_sync(base_dir, "demo_card")
    assert exc_missing.value.code == "widget_not_found"
    with pytest.raises(WidgetSourceError) as exc_invalid:
        read_widget_source_sync(base_dir, "../bad")
    assert exc_invalid.value.code == "invalid_widget_name"


def test_widget_chrome44_compat_and_rollback_on_io_error(tmp_path, monkeypatch):
    """Chrome 44 compat checker ignores strings/comments, flags ES6+/grid, and IO errors roll back."""
    base_dir = tmp_path / "flyscreen"

    # Clean ES5 widget with strings/comments/regex literals containing quotes & ES6 tokens yields zero warnings.
    clean_js = (
        "// const notCode = () => `hi`;\n"
        "var label = 'let x = a?.b ?? 1';\n"
        "function esc(s) { return String(s).replace(/\"/g, '&quot;'); }\n"
        "var half = 10 / 2;\n"
        "window.Flyscreen.registerWidget('clean', { mount: function () {} });\n"
    )
    clean_css = "/* display: grid; gap: 8px; */\n.box { display: block; }\n"
    assert check_widget_chrome44_compat(clean_js, clean_css) == []

    # Division after operands, strings, or ++ must not swallow trailing ES6 syntax as a regex literal.
    for snippet, expected_tok in (
        ("var half = a / 2; const y = x / 3;\nwindow.Flyscreen.registerWidget('d', {});\n", "const"),
        ("var n = \"a\" / 2; var f = () => 1;\nwindow.Flyscreen.registerWidget('d', {});\n", "=>"),
        ("var z = x++ / 2; let q = 1;\nwindow.Flyscreen.registerWidget('d', {});\n", "let"),
    ):
        div_warnings = check_widget_chrome44_compat(snippet, "")
        assert len(div_warnings) == 1
        assert expected_tok in div_warnings[0]

    # ES6+ JS and unsupported Chrome 44 CSS produce clear advisory warnings.
    es6_js = "const f = (x) => `hi ${x?.name ?? 'world'}`;\nwindow.Flyscreen.registerWidget('w', {});\n"
    modern_css = ".box { display: grid; gap: 8px; color: var(--fg); }\n"
    warnings = check_widget_chrome44_compat(es6_js, modern_css)
    assert len(warnings) == 2
    assert "const" in warnings[0] and "=>" in warnings[0] and "template literal" in warnings[0]
    assert "display: grid" in warnings[1] and "gap:" in warnings[1] and "var(--...)" in warnings[1]

    # Save valid initial widget, then fail the .js write and verify manifest/css roll back.
    save_widget_sync(
        base_dir,
        "rollback_w",
        SAMPLE_WIDGET_JS,
        css=".v1 { color: #111; }",
        manifest={"entities": ["light.sofa"]},
    )

    from custom_components.flyscreen import overlay as overlay_mod

    real_write = overlay_mod._atomic_write_text

    def fail_on_js(target, text, resolved_base):
        if target.name == "rollback_w.js":
            raise OSError("disk full")
        real_write(target, text, resolved_base)

    monkeypatch.setattr(overlay_mod, "_atomic_write_text", fail_on_js)
    with pytest.raises(OSError, match="disk full"):
        save_widget_sync(
            base_dir,
            "rollback_w",
            "window.Flyscreen.registerWidget('rollback_w', {});",
            css=".v2 { color: #222; }",
            manifest={"entities": ["switch.other"]},
        )

    # Restore real write and verify v1 manifest + CSS were rolled back intact.
    monkeypatch.setattr(overlay_mod, "_atomic_write_text", real_write)
    src = read_widget_source_sync(base_dir, "rollback_w")
    assert ".v1" in src["css"]
    assert json.loads(src["manifest"]) == {"entities": ["light.sofa"]}


# ---------------------------------------------------------------------------
# Home Assistant admin-only service tests (ha-mcp integration surface)
# ---------------------------------------------------------------------------


def test_services_yaml_matches_registered_services():
    """services.yaml is valid YAML and documents every registered flyscreen.* service."""
    services_yaml = Path(__file__).parents[2] / "custom_components" / "flyscreen" / "services.yaml"
    parsed = yaml.safe_load(services_yaml.read_text(encoding="utf-8"))
    expected = {
        SERVICE_LIST_PANELS,
        SERVICE_BIND_DASHBOARD,
        SERVICE_GET_OVERLAY,
        SERVICE_SET_OVERLAY,
        SERVICE_LIST_WIDGETS,
        SERVICE_GET_WIDGET,
        SERVICE_SAVE_WIDGET,
        SERVICE_DELETE_WIDGET,
        SERVICE_LIST_THEMES,
        SERVICE_GET_THEME,
        SERVICE_SAVE_THEME,
        SERVICE_DELETE_THEME,
        SERVICE_INSPECT,
        SERVICE_EXPORT_RECIPE,
        "list_art",
        "save_art",
        "delete_art",
        *(f"{verb}_{kind.name}" for kind in KINDS.values() for verb in ("get", "save", "delete")),
        *(f"list_{kind.plural}" for kind in KINDS.values()),
    }
    assert set(parsed) == expected


async def test_all_services_require_authenticated_admin(hass, entry, tmp_path, hass_read_only_user):
    """Every flyscreen.* service rejects both anonymous (user_id=None) and non-admin contexts."""
    hass.config.config_dir = str(tmp_path)
    calls = [
        (SERVICE_LIST_PANELS, {}, True),
        (SERVICE_BIND_DASHBOARD, {"dashboard": ""}, False),
        (SERVICE_GET_OVERLAY, {}, True),
        (SERVICE_SET_OVERLAY, {"overlay_yaml": "version: 1\n"}, False),
        (SERVICE_LIST_WIDGETS, {}, True),
        (SERVICE_GET_WIDGET, {"name": "demo_card"}, True),
        (SERVICE_SAVE_WIDGET, {"name": "demo_card", "js": SAMPLE_WIDGET_JS}, False),
        (SERVICE_DELETE_WIDGET, {"name": "demo_card"}, False),
        (SERVICE_LIST_THEMES, {}, True),
        (SERVICE_GET_THEME, {"id": "comic"}, True),
        (SERVICE_SAVE_THEME, {"id": "ocean", "name": "Ocean", "css": "body.theme-ocean { color: #fff; }"}, False),
        (SERVICE_DELETE_THEME, {"id": "ocean"}, False),
        (SERVICE_INSPECT, {}, True),
        (SERVICE_EXPORT_RECIPE, {}, True),
    ]
    for service, data, return_response in calls:
        # Anonymous / automation context (user_id=None) must fail.
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                service,
                data,
                blocking=True,
                context=Context(),
                return_response=return_response,
            )
        # Authenticated non-admin user must fail.
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                service,
                data,
                blocking=True,
                context=Context(user_id=hass_read_only_user.id),
                return_response=return_response,
            )


async def test_services_end_to_end_ha_mcp_workflow(hass, entry, tmp_path, hass_admin_user, hass_client_no_auth):
    """An admin (or ha-mcp) can bind, save widget, set overlay, inspect, export, and delete live."""
    hass.config.config_dir = str(tmp_path)
    admin_ctx = Context(user_id=hass_admin_user.id)

    wall_data = {
        "views": [
            {
                "path": "home",
                "title": "Home",
                "sections": [
                    {
                        "title": "Living",
                        "cards": [{"type": "tile", "entity": "light.sofa", "name": "Sofa"}],
                    }
                ],
            }
        ]
    }
    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": _FakeDashboard("Wall", wall_data)})
    hass.states.async_set("sensor.chore_count", "3")

    socket, _welcome = await _connect(hass_client_no_auth)

    # 1. list_panels
    listed = await hass.services.async_call(
        DOMAIN, SERVICE_LIST_PANELS, {}, blocking=True, context=admin_ctx, return_response=True
    )
    assert len(listed["panels"]) == 1
    assert listed["panels"][0]["entry_id"] == entry.entry_id

    # 2. bind_dashboard (single-panel default resolution)
    bound = await hass.services.async_call(
        DOMAIN,
        SERVICE_BIND_DASHBOARD,
        {"dashboard": "wall"},
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    assert bound["dashboard"] == "wall"
    assert bound["allowed_entities"] == ["light.sofa"]
    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"

    # 3. save_widget
    saved_w = await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_WIDGET,
        {
            "name": "demo_card",
            "js": SAMPLE_WIDGET_JS,
            "css": ".demo { padding: 8px; }",
            "manifest": {"entities": ["sensor.chore_count"], "services": ["light.toggle"]},
        },
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    assert saved_w["name"] == "demo_card"
    assert saved_w["has_css"] is True
    assert saved_w["has_manifest"] is True
    assert entry.entry_id in saved_w["reloaded_panels"]
    # Reload from save_widget pushed welcome
    assert (await socket.receive_json())["type"] == "welcome"

    # 4. list_widgets & get_widget
    widgets = await hass.services.async_call(
        DOMAIN, SERVICE_LIST_WIDGETS, {}, blocking=True, context=admin_ctx, return_response=True
    )
    assert [w["name"] for w in widgets["widgets"]] == ["demo_card"]

    w_src = await hass.services.async_call(
        DOMAIN, SERVICE_GET_WIDGET, {"name": "demo_card"}, blocking=True, context=admin_ctx, return_response=True
    )
    assert "registerWidget" in w_src["js"]

    # 5. set_overlay enabling the widget view + entity override + custom CSS
    overlay_yaml = (
        "version: 1\n"
        "theme: comic\n"
        "entities:\n"
        "  light.sofa:\n"
        "    confirm: true\n"
        "widget_views:\n"
        "  - path: demo\n"
        "    title: Demo\n"
        "    widget: demo_card\n"
        "    allow:\n"
        "      entities:\n"
        "        - sensor.chore_count\n"
        "      services:\n"
        "        - light.toggle\n"
    )
    set_res = await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_OVERLAY,
        {"overlay_yaml": overlay_yaml, "custom_css": ".tile { border-radius: 12px; }"},
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    assert set_res["reloaded"] is True
    assert set_res["deleted"] is False
    assert set_res["css_file"] == "panel-0001.css"
    assert "entity: light.sofa" in set_res["matched_rules"]
    assert len(set_res["widgets"]) == 1
    assert set_res["widgets"][0]["widget"] == "demo_card"

    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"
    assert pushed["layout"]["theme"] == "comic"
    assert ".tile { border-radius: 12px; }" in pushed["custom_css"]
    assert ".demo { padding: 8px; }" in pushed["widget_css"]
    assert pushed["widget_states"]["sensor.chore_count"]["state"] == "3"

    # 6. get_overlay, inspect, export_recipe
    got_ov = await hass.services.async_call(
        DOMAIN, SERVICE_GET_OVERLAY, {}, blocking=True, context=admin_ctx, return_response=True
    )
    assert got_ov["css_file"] == "panel-0001.css"
    assert "demo_card" in got_ov["overlay_yaml"]

    inspected = await hass.services.async_call(
        DOMAIN, SERVICE_INSPECT, {}, blocking=True, context=admin_ctx, return_response=True
    )
    assert inspected["widget_entities"] == ["sensor.chore_count"]

    exported = await hass.services.async_call(
        DOMAIN, SERVICE_EXPORT_RECIPE, {}, blocking=True, context=admin_ctx, return_response=True
    )
    assert "version: 1" in exported["yaml"]
    assert "light.sofa" not in exported["yaml"]

    # 7. delete_widget reloads panels and removes widget CSS/states live
    del_res = await hass.services.async_call(
        DOMAIN,
        SERVICE_DELETE_WIDGET,
        {"name": "demo_card"},
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    assert del_res["deleted"] is True
    assert entry.entry_id in del_res["reloaded_panels"]
    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"
    assert pushed.get("widget_css", "") == ""


async def test_set_overlay_pushes_live_on_unbound_panel(hass, entry, tmp_path, hass_admin_user, hass_client_no_auth):
    """Unbound fallback panels reload and push live when set_overlay is called without layout.json."""
    hass.config.config_dir = str(tmp_path)
    admin_ctx = Context(user_id=hass_admin_user.id)
    socket, welcome = await _connect(hass_client_no_auth)
    assert welcome.get("custom_css", "") == ""

    await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_OVERLAY,
        {"overlay_yaml": "version: 1\ntheme: comic\n", "custom_css": ".tile { opacity: 0.95; }"},
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"
    assert pushed["layout"]["theme"] == "comic"
    assert ".tile { opacity: 0.95; }" in pushed["custom_css"]


async def test_service_panel_resolution_multi_panel(hass, entry, tmp_path, hass_admin_user):
    """With multiple panels, services require entry_id or unique panel selector."""
    hass.config.config_dir = str(tmp_path)
    admin_ctx = Context(user_id=hass_admin_user.id)

    second = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-0002",
        title="Kitchen panel",
        data={
            CONF_HOST: "192.0.2.6",
            CONF_KEY_HASH: hash_key("second-panel-key"),
            CONF_LIGHT: "light.sofa",
            "model": "Tablet",
            "app_version": "0.1.0",
        },
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    # Omitting selector with 2 loaded panels raises ServiceValidationError
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, SERVICE_INSPECT, {}, blocking=True, context=admin_ctx, return_response=True
        )

    # Selecting by case-insensitive title works
    res = await hass.services.async_call(
        DOMAIN, SERVICE_INSPECT, {"panel": "kitchen panel"}, blocking=True, context=admin_ctx, return_response=True
    )
    assert res["entry_id"] == second.entry_id

    # Selecting by unique_id works
    res2 = await hass.services.async_call(
        DOMAIN, SERVICE_INSPECT, {"panel": "panel-0001"}, blocking=True, context=admin_ctx, return_response=True
    )
    assert res2["entry_id"] == entry.entry_id

    # Selecting unknown entry_id fails
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, SERVICE_INSPECT, {"entry_id": "missing"}, blocking=True, context=admin_ctx, return_response=True
        )


# ---------------------------------------------------------------------------
# Admin WebSocket editor command tests
# ---------------------------------------------------------------------------


async def test_editor_ws_commands_overlay_recipe_and_widgets(
    hass, entry, tmp_path, hass_ws_client, hass_client_no_auth, hass_read_only_access_token
):
    """Admin WS commands read/save overlay, import recipes, manage widgets, and block non-admins."""
    hass.config.config_dir = str(tmp_path)
    ws = await hass_ws_client(hass)
    socket, _ = await _connect(hass_client_no_auth)

    # 1. get_overlay when none exists
    await ws.send_json({"id": 1, "type": "flyscreen/get_overlay", "entry_id": entry.entry_id})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["path"] is None
    assert res["result"]["overlay_yaml"] == ""

    # 2. import_recipe (valid + invalid)
    recipe_yaml = "version: 1\noverlay:\n  version: 1\n  theme: comic\n  css: custom.css\n"
    await ws.send_json({"id": 2, "type": "flyscreen/import_recipe", "recipe_yaml": recipe_yaml})
    res = await ws.receive_json()
    assert res["success"] is True
    assert "theme: comic" in res["result"]["overlay_yaml"]
    assert "css:" not in res["result"]["overlay_yaml"]

    await ws.send_json(
        {
            "id": 3,
            "type": "flyscreen/import_recipe",
            "recipe_yaml": recipe_yaml,
            "custom_css": "@import url('https://evil.example/a.css');",
        }
    )
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_recipe"

    # 3. save_overlay (invalid rejected, valid saves + pushes live)
    await ws.send_json(
        {
            "id": 4,
            "type": "flyscreen/save_overlay",
            "entry_id": entry.entry_id,
            "overlay_yaml": "version: 99\n",
        }
    )
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_overlay"

    await ws.send_json(
        {
            "id": 5,
            "type": "flyscreen/save_overlay",
            "entry_id": entry.entry_id,
            "overlay_yaml": "version: 1\ntheme: comic\n",
            "custom_css": ".tile { border-radius: 8px; }",
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["reloaded"] is True
    assert res["result"]["saved"]["css_file"] == "panel-0001.css"
    assert res["result"]["panel"]["layout"]["theme"] == "comic"
    pushed = await socket.receive_json()
    assert pushed["type"] == "welcome"
    assert ".tile { border-radius: 8px; }" in pushed["custom_css"]

    # 4. save_widget, list_widgets, get_widget, delete_widget
    await ws.send_json(
        {
            "id": 6,
            "type": "flyscreen/save_widget",
            "entry_id": entry.entry_id,
            "name": "demo_card",
            "js": SAMPLE_WIDGET_JS,
            "css": ".demo { font-size: 16px; }",
            "manifest": '{"entities": ["light.sofa"]}',
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["saved"]["name"] == "demo_card"
    assert [w["name"] for w in res["result"]["widgets"]] == ["demo_card"]
    assert res["result"]["panel"]["entry_id"] == entry.entry_id
    assert (await socket.receive_json())["type"] == "welcome"

    await ws.send_json({"id": 7, "type": "flyscreen/list_widgets"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert len(res["result"]["widgets"]) == 1

    await ws.send_json({"id": 8, "type": "flyscreen/get_widget", "name": "demo_card"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert "registerWidget" in res["result"]["js"]

    await ws.send_json({"id": 9, "type": "flyscreen/get_widget", "name": "../bad"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "invalid_widget_name"

    await ws.send_json({"id": 10, "type": "flyscreen/get_widget", "name": "missing_widget"})
    res = await ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "widget_not_found"

    await ws.send_json({"id": 11, "type": "flyscreen/delete_widget", "entry_id": entry.entry_id, "name": "demo_card"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["deleted"] is True
    assert res["result"]["widgets"] == []
    assert (await socket.receive_json())["type"] == "welcome"

    # 5. Non-admin is blocked on all 7 new WS commands
    ro_ws = await hass_ws_client(hass, access_token=hass_read_only_access_token)
    for req_id, payload in enumerate(
        (
            {"type": "flyscreen/get_overlay", "entry_id": entry.entry_id},
            {"type": "flyscreen/save_overlay", "entry_id": entry.entry_id, "overlay_yaml": "version: 1\n"},
            {"type": "flyscreen/import_recipe", "recipe_yaml": "version: 1\n"},
            {"type": "flyscreen/list_widgets"},
            {"type": "flyscreen/get_widget", "name": "demo_card"},
            {"type": "flyscreen/save_widget", "name": "demo_card", "js": SAMPLE_WIDGET_JS},
            {"type": "flyscreen/delete_widget", "name": "demo_card"},
        ),
        start=1,
    ):
        await ro_ws.send_json({"id": req_id, **payload})
        res = await ro_ws.receive_json()
        assert res["success"] is False
        assert res["error"]["code"] == "unauthorized"


async def test_reload_failure_surfaced_in_services_and_ws(
    hass, entry, tmp_path, hass_admin_user, hass_ws_client, monkeypatch
):
    """When async_reload_overlay returns False, services and WS report reloaded=False / failed_panels."""
    hass.config.config_dir = str(tmp_path)
    admin_ctx = Context(user_id=hass_admin_user.id)

    async def fail_reload():
        return False

    monkeypatch.setattr(entry.runtime_data, "async_reload_overlay", fail_reload)

    set_res = await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_OVERLAY,
        {"overlay_yaml": "version: 1\ntheme: minimal\n"},
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    assert set_res["reloaded"] is False

    save_w = await hass.services.async_call(
        DOMAIN,
        SERVICE_SAVE_WIDGET,
        {"name": "es6_demo", "js": "const x = () => 1;\nwindow.Flyscreen.registerWidget('es6_demo', {});\n"},
        blocking=True,
        context=admin_ctx,
        return_response=True,
    )
    assert save_w["reloaded_panels"] == []
    assert save_w["failed_panels"] == [entry.entry_id]
    assert save_w["warnings"]

    ws = await hass_ws_client(hass)
    await ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/save_overlay",
            "entry_id": entry.entry_id,
            "overlay_yaml": "version: 1\ntheme: comic\n",
        }
    )
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["reloaded"] is False

    await ws.send_json({"id": 2, "type": "flyscreen/delete_widget", "entry_id": entry.entry_id, "name": "es6_demo"})
    res = await ws.receive_json()
    assert res["success"] is True
    assert res["result"]["reloaded_panels"] == []
    assert res["result"]["failed_panels"] == [entry.entry_id]
