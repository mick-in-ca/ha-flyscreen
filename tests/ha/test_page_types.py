"""Tests for drop-in page type backend: schema, loader, allowlists, serving, calls, sidebar auth, and export."""

import asyncio
import json
from datetime import UTC, datetime
from types import MappingProxyType, SimpleNamespace

import pytest
import voluptuous as vol
import yaml
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.const import CONF_HOST
from homeassistant.core import State
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser

from custom_components.flyscreen.const import (
    CONF_DASHBOARD,
    CONF_KEY_HASH,
    CONF_LIGHT,
    CONF_SIDEBAR_ADMIN_ONLY,
    CONF_SIDEBAR_ENABLED,
    DOMAIN,
    MAX_CUSTOM_CSS_BYTES,
    MAX_PAGE_TYPE_JS_BYTES,
    MAX_PAGE_TYPE_MANIFEST_BYTES,
    MAX_PAGE_TYPE_STATE_BYTES,
)
from custom_components.flyscreen.http import MAX_INFLIGHT_PAGE_TYPE_CALLS
from custom_components.flyscreen.overlay import (
    OVERLAY_SCHEMA,
    export_recipe,
    load_page_types_sync,
)
from custom_components.flyscreen.pairing import hash_key
from custom_components.flyscreen.panel import describe_page_type_state, extract_page_type_call_entities

from .conftest import KEY, LIGHT

HELLO = {"type": "hello", "protocol": 1, "key": KEY}


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """Allow aiohttp heartbeat timer left behind when closing sockets."""
    return True


async def _create_non_admin_ws(hass, hass_ws_client, policy):
    """Create a non-admin HA user with a specific PolicyPermissions policy and open WS client."""
    user = MockUser(name="Limited Page type User").add_to_hass(hass)
    user.mock_policy(policy)
    refresh_token = await hass.auth.async_create_refresh_token(user, client_id="https://example.com")
    access_token = hass.auth.async_create_access_token(refresh_token)
    ws = await hass_ws_client(hass, access_token=access_token)
    return user, ws


async def _connect_tablet(hass_client_no_auth):
    client = await hass_client_no_auth()
    socket = await client.ws_connect("/api/flyscreen/ws")
    await socket.send_json(HELLO)
    welcome = await socket.receive_json()
    return client, socket, welcome


async def _recv_with_timeout(socket, wait_seconds=0.35):
    async with asyncio.timeout(wait_seconds):
        return await socket.receive_json()


def test_overlay_schema_says_how_to_move_off_widget_views():
    """An overlay from before the rename is told what to change."""
    with pytest.raises(vol.Invalid, match="widget_views is now custom_pages"):
        OVERLAY_SCHEMA({"version": 1, "widget_views": []})


def test_overlay_schema_custom_pages_valid_and_invalid():
    """OVERLAY_SCHEMA validates custom_pages strictly and rejects unsafe names, services, configs, and duplicates."""
    valid = OVERLAY_SCHEMA(
        {
            "version": 1,
            "custom_pages": [
                {
                    "path": "chores",
                    "title": "Chores",
                    "page_type": "chore_board-1",
                    "config": {"columns": 2, "show_points": True, "header": "Family"},
                    "allow": {
                        "entities": ["sensor.alice_chores", "input_boolean.chore_1"],
                        "services": ["input_boolean.turn_on", "input_boolean.turn_off"],
                    },
                },
                {
                    "path": "clock",
                    "title": "Clock",
                    "page_type": "simple_clock",
                },
            ],
        }
    )
    assert len(valid["custom_pages"]) == 2
    assert valid["custom_pages"][1]["config"] == {}
    assert valid["custom_pages"][1]["allow"] == {"entities": [], "services": []}

    bad_docs = [
        {"version": 1, "custom_pages": "not-a-list"},
        {"version": 1, "custom_pages": [{"path": "x", "title": "X", "page_type": "../evil"}]},
        {"version": 1, "custom_pages": [{"path": "x", "title": "X", "page_type": "/etc/passwd"}]},
        {"version": 1, "custom_pages": [{"path": "x", "title": "X", "page_type": "sub/page_type"}]},
        {"version": 1, "custom_pages": [{"path": "x", "title": "X", "page_type": "chore.js"}]},
        {"version": 1, "custom_pages": [{"path": "x", "title": "X", "page_type": "UpperCase"}]},
        {"version": 1, "custom_pages": [{"path": "x", "title": "X", "page_type": "_leading"}]},
        {
            "version": 1,
            "custom_pages": [
                {"path": "chores", "title": "A", "page_type": "a"},
                {"path": "CHORES", "title": "B", "page_type": "b"},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "allow": {"services": ["turn_on"]}},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "allow": {"services": ["Light.turn_on"]}},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "allow": {"entities": ["not_an_entity"]}},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "token": "secret"},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "config": "not-a-dict"},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "config": {"bad": float("nan")}},
            ],
        },
        {
            "version": 1,
            "custom_pages": [
                {"path": "x", "title": "X", "page_type": "a", "config": {"big": "x" * 20_000}},
            ],
        },
    ]
    for bad in bad_docs:
        with pytest.raises(vol.Invalid):
            OVERLAY_SCHEMA(bad)


def test_load_page_types_manifest_can_only_narrow_never_widen(tmp_path):
    """Page type manifest intersection strictly narrows panel allowlists and fails closed on bad manifests."""
    base = tmp_path / "flyscreen"
    page_types_dir = base / "page_types"
    page_types_dir.mkdir(parents=True)

    (page_types_dir / "chores.js").write_text("Flyscreen.registerPageType('chores', {});\n", encoding="utf-8")
    (page_types_dir / "chores.css").write_text(".chore-card { padding: 8px; }\n", encoding="utf-8")
    # Manifest attempts to widen with lock.front and lock.unlock, while omitting light.lamp and input_boolean.turn_off.
    (page_types_dir / "chores.json").write_text(
        json.dumps(
            {
                "version": 1,
                "name": "Chores",
                "entities": ["input_boolean.chore_1", "lock.front"],
                "services": ["input_boolean.turn_on", "lock.unlock"],
            }
        ),
        encoding="utf-8",
    )

    overlay = OVERLAY_SCHEMA(
        {
            "version": 1,
            "custom_pages": [
                {
                    "path": "chores",
                    "title": "Chores",
                    "page_type": "chores",
                    "allow": {
                        "entities": ["input_boolean.chore_1", "light.lamp"],
                        "services": ["input_boolean.turn_on", "input_boolean.turn_off"],
                    },
                }
            ],
        }
    )

    loaded = load_page_types_sync(overlay["custom_pages"], base)
    assert loaded["warnings"] == []
    assert len(loaded["page_types"]) == 1
    spec = loaded["page_types"][0]
    # Strict intersection: neither lock.front nor light.lamp; neither lock.unlock nor input_boolean.turn_off
    assert spec["entities"] == ["input_boolean.chore_1"]
    assert spec["services"] == ["input_boolean.turn_on"]
    assert spec["has_manifest"] is True
    assert loaded["page_type_css"] == ".chore-card { padding: 8px; }\n"

    # Manifest with empty lists narrows effective allowlist to empty
    (page_types_dir / "chores.json").write_text(json.dumps({"entities": [], "services": []}), encoding="utf-8")
    narrowed = load_page_types_sync(overlay["custom_pages"], base)
    assert narrowed["page_types"][0]["entities"] == []
    assert narrowed["page_types"][0]["services"] == []

    # Manifest omitting services keeps panel services while narrowing entities
    (page_types_dir / "chores.json").write_text(json.dumps({"entities": ["light.lamp"]}), encoding="utf-8")
    partial = load_page_types_sync(overlay["custom_pages"], base)
    assert partial["page_types"][0]["entities"] == ["light.lamp"]
    assert partial["page_types"][0]["services"] == ["input_boolean.turn_on", "input_boolean.turn_off"]

    # Corrupt / invalid manifest fails closed (page type rejected, does NOT fall back to wider panel allowlist)
    (page_types_dir / "chores.json").write_text("{not valid json", encoding="utf-8")
    corrupt = load_page_types_sync(overlay["custom_pages"], base)
    assert corrupt["page_types"] == []
    assert corrupt["custom_pages"] == []
    assert any("invalid manifest" in w for w in corrupt["warnings"])

    # Manifest with unknown extra key fails closed
    (page_types_dir / "chores.json").write_text(json.dumps({"extra_key": True}), encoding="utf-8")
    bad_schema = load_page_types_sync(overlay["custom_pages"], base)
    assert bad_schema["page_types"] == []
    assert any("invalid manifest" in w for w in bad_schema["warnings"])


def test_load_page_types_rejects_symlinks_traversal_oversized_and_unsafe_css(tmp_path):
    """Loader blocks symlink escapes, oversized files, invalid UTF-8/NUL, and unsafe page type CSS."""
    base = tmp_path / "flyscreen"
    page_types_dir = base / "page_types"
    page_types_dir.mkdir(parents=True)

    outside_js = tmp_path / "outside.js"
    outside_js.write_text("alert(1);\n", encoding="utf-8")
    outside_json = tmp_path / "outside.json"
    outside_json.write_text("{}", encoding="utf-8")
    outside_css = tmp_path / "outside.css"
    outside_css.write_text(".x { color: red; }\n", encoding="utf-8")

    # 1. Symlinked JS escaping page_types_dir -> page type rejected
    (page_types_dir / "sym_js.js").symlink_to(outside_js)
    # 2. Symlinked manifest escaping page_types_dir -> fail closed, page type rejected
    (page_types_dir / "sym_json.js").write_text("Flyscreen.registerPageType('sym_json', {});", encoding="utf-8")
    (page_types_dir / "sym_json.json").symlink_to(outside_json)
    # 3. Symlinked CSS escaping page_types_dir -> CSS rejected, page type loads without CSS
    (page_types_dir / "sym_css.js").write_text("Flyscreen.registerPageType('sym_css', {});", encoding="utf-8")
    (page_types_dir / "sym_css.css").symlink_to(outside_css)
    # 4. Unsafe CSS (@import / external url / </style>) -> CSS rejected
    (page_types_dir / "bad_css.js").write_text("Flyscreen.registerPageType('bad_css', {});", encoding="utf-8")
    (page_types_dir / "bad_css.css").write_text(
        "@import 'https://evil.example/x.css';\n.a { background: url(https://evil.example/a.png); }\n",
        encoding="utf-8",
    )
    # 5. Oversized JS -> page type rejected
    (page_types_dir / "huge_js.js").write_text("a" * (MAX_PAGE_TYPE_JS_BYTES + 1), encoding="utf-8")
    # 6. Oversized manifest -> page type rejected
    (page_types_dir / "huge_manifest.js").write_text(
        "Flyscreen.registerPageType('huge_manifest', {});", encoding="utf-8"
    )
    (page_types_dir / "huge_manifest.json").write_text(" " * (MAX_PAGE_TYPE_MANIFEST_BYTES + 1), encoding="utf-8")
    # 7. NUL byte in JS -> page type rejected
    (page_types_dir / "nul_js.js").write_bytes(b"var x = 1;\x00")
    # 8. Oversized CSS -> CSS rejected
    (page_types_dir / "huge_css.js").write_text("Flyscreen.registerPageType('huge_css', {});", encoding="utf-8")
    (page_types_dir / "huge_css.css").write_text("a" * (MAX_CUSTOM_CSS_BYTES + 1), encoding="utf-8")

    views = [
        {"path": "p1", "title": "1", "page_type": "sym_js", "allow": {"entities": [], "services": []}},
        {"path": "p2", "title": "2", "page_type": "sym_json", "allow": {"entities": [], "services": []}},
        {"path": "p3", "title": "3", "page_type": "sym_css", "allow": {"entities": [], "services": []}},
        {"path": "p4", "title": "4", "page_type": "bad_css", "allow": {"entities": [], "services": []}},
        {"path": "p5", "title": "5", "page_type": "huge_js", "allow": {"entities": [], "services": []}},
        {"path": "p6", "title": "6", "page_type": "huge_manifest", "allow": {"entities": [], "services": []}},
        {"path": "p7", "title": "7", "page_type": "nul_js", "allow": {"entities": [], "services": []}},
        {"path": "p8", "title": "8", "page_type": "huge_css", "allow": {"entities": [], "services": []}},
        {"path": "p9", "title": "9", "page_type": "../escape", "allow": {"entities": [], "services": []}},
        {"path": "p10", "title": "10", "page_type": "missing_page_type", "allow": {"entities": [], "services": []}},
    ]
    loaded = load_page_types_sync(views, base)
    loaded_names = [w["page_type"] for w in loaded["page_types"]]
    assert loaded_names == ["sym_css", "bad_css", "huge_css"]
    assert loaded["page_type_css"] == ""
    assert any("escapes" in w for w in loaded["warnings"])
    assert any("@import" in w for w in loaded["warnings"])
    assert any("exceeds maximum size" in w for w in loaded["warnings"])
    assert any("NUL byte" in w for w in loaded["warnings"])
    assert any("invalid page type name" in w for w in loaded["warnings"])
    assert any("not found" in w for w in loaded["warnings"])

    # Symlinked page types/ directory itself escaping base_dir -> all page types rejected
    alt_base = tmp_path / "alt_flyscreen"
    alt_base.mkdir()
    outside_dir = tmp_path / "outside_page_types"
    outside_dir.mkdir()
    (outside_dir / "ok.js").write_text("Flyscreen.registerPageType('ok', {});", encoding="utf-8")
    (alt_base / "page_types").symlink_to(outside_dir)
    escaped_dir = load_page_types_sync(
        [{"path": "ok", "title": "Ok", "page_type": "ok", "allow": {"entities": [], "services": []}}],
        alt_base,
    )
    assert escaped_dir["page_types"] == []
    assert any("escapes" in w for w in escaped_dir["warnings"])


def test_describe_page_type_state_json_safe_and_size_capped():
    """describe_page_type_state sanitizes HA attribute types and caps JSON size while preserving small attributes."""
    assert describe_page_type_state(None) == {"state": "unavailable", "attributes": {}}

    st = State(
        "sensor.chores",
        "3",
        {
            "updated": datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
            "tags": {"a", "b"},
            "nested": MappingProxyType({"ok": True, "bad_float": float("nan")}),
            "small_keep": "hello",
            "huge_blob": "Z" * (MAX_PAGE_TYPE_STATE_BYTES + 1024),
        },
    )
    described = describe_page_type_state(st)
    assert described["state"] == "3"
    assert described["attributes"]["small_keep"] == "hello"
    assert described["attributes"]["updated"] == "2026-05-01T12:00:00+00:00"
    assert described["attributes"]["nested"]["bad_float"] is None
    assert "huge_blob" not in described["attributes"]
    encoded = json.dumps(described, allow_nan=False).encode("utf-8")
    assert len(encoded) <= MAX_PAGE_TYPE_STATE_BYTES


def test_extract_page_type_call_entities_blocks_bypasses():
    """extract_page_type_call_entities rejects indirect targets, wildcards, commas, bad shapes, and huge payloads."""
    assert extract_page_type_call_entities(None) == ([], {})
    assert extract_page_type_call_entities({"message": "hi"}) == ([], {"message": "hi"})
    assert extract_page_type_call_entities({"entity_id": "light.sofa"}) == (
        ["light.sofa"],
        {"entity_id": "light.sofa"},
    )
    assert extract_page_type_call_entities({"entity_id": ["light.a", "switch.b"]}) == (
        ["light.a", "switch.b"],
        {"entity_id": ["light.a", "switch.b"]},
    )

    for bad in (
        "not-a-dict",
        {"entity_id": "all"},
        {"entity_id": "ALL"},
        {"entity_id": "none"},
        {"entity_id": ""},
        {"entity_id": "light.a,light.b"},
        {"entity_id": " light.a"},
        {"entity_id": []},
        {"entity_id": ["light.a", "all"]},
        {"entity_id": ["light.a", "not_valid"]},
        {"entity_id": None},
        {"entity_id": 123},
        {"area_id": "living_room"},
        {"device_id": "dev-1"},
        {"floor_id": "ground"},
        {"label_id": "lights"},
        {"target": {"entity_id": "light.sofa"}},
        {"entity_id": "light.sofa", "area_id": "living_room"},
        {"bad": float("inf")},
        {"big": "x" * 10_000},
    ):
        assert extract_page_type_call_entities(bad) == (None, None), f"should reject {bad!r}"


async def test_page_type_end_to_end_serving_states_inspect_and_ws_calls(
    hass, tmp_path, hass_client_no_auth, hass_client, hass_ws_client
):
    """Enabled page types serve JS, receive only their own states, and enforce allowlists."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    page_types_dir = flyscreen_dir / "page_types"
    page_types_dir.mkdir(parents=True)

    (page_types_dir / "chores.js").write_text(
        "Flyscreen.registerPageType('chores', { mount: function () {} });\n",
        encoding="utf-8",
    )
    (page_types_dir / "chores.css").write_text(".chore { border: 1px solid #222; }\n", encoding="utf-8")
    (page_types_dir / "chores.json").write_text(
        json.dumps(
            {
                "version": 1,
                "entities": ["sensor.chores_alice", "input_boolean.chore_done", "lock.front"],
                "services": ["input_boolean.turn_on", "notify.send", "lock.unlock"],
            }
        ),
        encoding="utf-8",
    )
    # Present on disk but NOT enabled in any loaded panel overlay -> must return 404
    (page_types_dir / "unlisted.js").write_text("console.log('secret');\n", encoding="utf-8")

    (flyscreen_dir / "panel-w1.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "custom_pages": [
                    {
                        "path": "chores",
                        "title": "Chores",
                        "page_type": "chores",
                        "config": {"header": "Kids Chores"},
                        "allow": {
                            "entities": [
                                "sensor.chores_alice",
                                "input_boolean.chore_done",
                                "sensor.panel_only_not_in_manifest",
                            ],
                            "services": [
                                "input_boolean.turn_on",
                                "notify.send",
                                "input_boolean.turn_off",
                            ],
                        },
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    hass.states.async_set(LIGHT, "off", {"friendly_name": "Sofa"})
    hass.states.async_set("sensor.chores_alice", "2", {"points": 15, "items": ["Trash", "Dishes"]})
    hass.states.async_set("input_boolean.chore_done", "off")
    hass.states.async_set("sensor.panel_only_not_in_manifest", "99")
    hass.states.async_set("lock.front", "locked")

    calls = []

    async def record_call(call):
        calls.append((call.domain, call.service, dict(call.data), call.context.user_id))

    hass.services.async_register("input_boolean", "turn_on", record_call)
    hass.services.async_register("input_boolean", "turn_off", record_call)
    hass.services.async_register("notify", "send", record_call)
    hass.services.async_register("lock", "unlock", record_call)
    hass.services.async_register("light", "turn_on", record_call)

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-w1",
        title="Wall Panel",
        data={
            CONF_HOST: "192.0.2.30",
            CONF_KEY_HASH: hash_key(KEY),
            CONF_LIGHT: LIGHT,
            "model": "Tablet",
            "app_version": "0.1.0",
        },
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # Open HA WS client before freezing routes via HTTP requests
    admin_ws = await hass_ws_client(hass)

    # 1. Inspect reports enabled page type and strictly intersected allowlists
    await admin_ws.send_json({"id": 1, "type": "flyscreen/inspect", "entry_id": cfg.entry_id})
    inspect = (await admin_ws.receive_json())["result"]
    assert inspect["has_page_type_css"] is True
    assert inspect["page_type_entities"] == ["sensor.chores_alice", "input_boolean.chore_done"]
    assert inspect["page_types"] == [
        {
            "page_type": "chores",
            "path": "chores",
            "title": "Chores",
            "entities": ["sensor.chores_alice", "input_boolean.chore_done"],
            "services": ["input_boolean.turn_on", "notify.send"],
            "has_css": True,
            "has_manifest": True,
        }
    ]
    assert "page_type: chores" in inspect["yaml"]

    # 2. Admin panels summary includes page_type_entities, page_type_states, page_type_css
    await admin_ws.send_json({"id": 2, "type": "flyscreen/panels"})
    summary = (await admin_ws.receive_json())["result"]["panels"][0]
    assert summary["page_type_entities"] == ["sensor.chores_alice", "input_boolean.chore_done"]
    assert summary["page_type_css"] == ".chore { border: 1px solid #222; }\n"
    assert summary["page_type_states"]["sensor.chores_alice"]["attributes"]["points"] == 15
    assert "sensor.panel_only_not_in_manifest" not in summary["page_type_states"]
    assert "lock.front" not in summary["page_type_states"]

    # 3. HTTP page type script endpoint serves ONLY enabled page type JS with strict headers
    client, socket, welcome = await _connect_tablet(hass_client_no_auth)

    signed = welcome["page_type_urls"]["chores"]
    assert (await client.get("/flyscreen/page_types/chores.js")).status == 401
    resp_ok = await client.get(signed)
    assert resp_ok.status == 200
    assert resp_ok.content_type == "application/javascript"
    assert resp_ok.headers["Cache-Control"] == "no-cache"
    assert resp_ok.headers["X-Content-Type-Options"] == "nosniff"
    assert "registerPageType('chores'" in await resp_ok.text()

    for blocked_url in (
        "/flyscreen/page_types/unlisted.js",
        "/flyscreen/page_types/chores.json",
        "/flyscreen/page_types/chores.css",
        "/flyscreen/page_types/MISSING.js",
    ):
        resp = await (await hass_client()).get(blocked_url)
        assert resp.status == 404, f"expected 404 for {blocked_url}"

    for traversal_url in (
        "/flyscreen/page_types/..%2Fpanel-w1.yaml",
        "/flyscreen/page_types/..%2Fchores.js",
    ):
        resp = await (await hass_client()).get(traversal_url)
        assert resp.status in (400, 404), f"expected 400/404 for {traversal_url}"

    # 4. Tablet welcome includes merged views (Home + Chores page type), page_type_states, and page_type_css
    assert [v["path"] for v in welcome["layout"]["views"]] == ["home", "chores"]
    custom_page = welcome["layout"]["views"][1]
    assert custom_page == {
        "path": "chores",
        "title": "Chores",
        "page_type": "chores",
        "config": {"header": "Kids Chores"},
    }
    assert welcome["page_type_css"] == ".chore { border: 1px solid #222; }\n"
    assert set(welcome["page_type_states"].keys()) == {"sensor.chores_alice", "input_boolean.chore_done"}
    assert welcome["page_type_states"]["sensor.chores_alice"]["state"] == "2"

    # 5. Live page_type_state update arrives ONLY for effective allowlisted page type entities
    hass.states.async_set("sensor.panel_only_not_in_manifest", "100")
    hass.states.async_set("lock.front", "unlocked")
    hass.states.async_set("sensor.chores_alice", "3", {"points": 20})
    msg = await _recv_with_timeout(socket)
    assert msg == {
        "type": "page_type_state",
        "entity": "sensor.chores_alice",
        "state": {"state": "3", "attributes": {"points": 20}},
    }

    # 6. Normal set command CANNOT touch a page-type-only entity
    await socket.send_json({"type": "set", "id": 10, "entity": "input_boolean.chore_done", "state": "on"})
    assert await _recv_with_timeout(socket) == {"type": "result", "id": 10, "ok": False}
    assert calls == []

    # 7. Tablet WS page_type_call enforces effective allowlist & entity bounds
    # Allowed service + allowed entity -> ok=True
    await socket.send_json(
        {
            "type": "page_type_call",
            "id": 11,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.chore_done"},
        }
    )
    assert await _recv_with_timeout(socket) == {"type": "result", "id": 11, "ok": True}
    assert calls == [("input_boolean", "turn_on", {"entity_id": "input_boolean.chore_done"}, None)]
    calls.clear()

    # Allowed entity-less domain service -> ok=True on tablet
    await socket.send_json(
        {
            "type": "page_type_call",
            "id": 12,
            "page_type": "chores",
            "domain": "notify",
            "service": "send",
            "data": {"message": "Chore done!"},
        }
    )
    assert await _recv_with_timeout(socket) == {"type": "result", "id": 12, "ok": True}
    assert calls == [("notify", "send", {"message": "Chore done!"}, None)]
    calls.clear()

    # Rejected cases: service narrowed out by manifest, service only in manifest, entity outside allowlist,
    # list with one bad entity, normal tile entity outside page type allowlist, indirect area_id, wildcard "all",
    # unknown page type
    rejected_calls = [
        ("chores", "input_boolean", "turn_off", {"entity_id": "input_boolean.chore_done"}),
        ("chores", "lock", "unlock", {"entity_id": "lock.front"}),
        ("chores", "input_boolean", "turn_on", {"entity_id": "input_boolean.other"}),
        ("chores", "input_boolean", "turn_on", {"entity_id": ["input_boolean.chore_done", "input_boolean.other"]}),
        ("chores", "light", "turn_on", {"entity_id": LIGHT}),
        ("chores", "input_boolean", "turn_on", {"entity_id": "all"}),
        ("chores", "input_boolean", "turn_on", {"area_id": "living_room"}),
        ("unknown_page_type", "input_boolean", "turn_on", {"entity_id": "input_boolean.chore_done"}),
    ]
    for idx, (w_name, dom, svc, data) in enumerate(rejected_calls, start=20):
        await socket.send_json(
            {"type": "page_type_call", "id": idx, "page_type": w_name, "domain": dom, "service": svc, "data": data}
        )
        assert await _recv_with_timeout(socket) == {"type": "result", "id": idx, "ok": False}
    assert calls == []

    # 8. Unloading the panel immediately stops serving /flyscreen/page_types/chores.js
    await socket.close()
    assert await hass.config_entries.async_unload(cfg.entry_id)
    await hass.async_block_till_done()
    resp_after_unload = await client.get(signed)
    assert resp_after_unload.status == 404


async def test_sidebar_and_admin_page_type_permissions(hass, tmp_path, hass_ws_client, hass_admin_user):
    """Sidebar reads filter by POLICY_READ; non-admin calls need POLICY_CONTROL and reject entity-less calls."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    page_types_dir = flyscreen_dir / "page_types"
    page_types_dir.mkdir(parents=True)
    (page_types_dir / "chores.js").write_text("Flyscreen.registerPageType('chores', {});\n", encoding="utf-8")
    (page_types_dir / "chores.css").write_text(".chore { font-weight: bold; }\n", encoding="utf-8")
    (flyscreen_dir / "panel-sb-w.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "custom_pages": [
                    {
                        "path": "chores",
                        "title": "Chores",
                        "page_type": "chores",
                        "allow": {
                            "entities": ["input_boolean.chore_public", "input_boolean.chore_private"],
                            "services": ["input_boolean.turn_on", "notify.send"],
                        },
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    hass.states.async_set(LIGHT, "off", {"friendly_name": "Sofa"})
    hass.states.async_set("input_boolean.chore_public", "off", {"points": 10})
    hass.states.async_set("input_boolean.chore_private", "on", {"points": 99})
    hass.states.async_set("input_boolean.off_page_type", "off")

    calls = []

    async def record_call(call):
        calls.append((call.domain, call.service, dict(call.data), call.context.user_id))

    hass.services.async_register("input_boolean", "turn_on", record_call)
    hass.services.async_register("notify", "send", record_call)

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-sb-w",
        title="Sidebar Page type Panel",
        data={
            CONF_HOST: "192.0.2.31",
            CONF_KEY_HASH: hash_key(KEY),
            CONF_LIGHT: LIGHT,
            "model": "Tablet",
            "app_version": "0.1.0",
        },
        options={CONF_SIDEBAR_ENABLED: False, CONF_SIDEBAR_ADMIN_ONLY: True},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    admin_ws = await hass_ws_client(hass)
    non_admin, user_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    LIGHT: {POLICY_READ: True, POLICY_CONTROL: True},
                    "input_boolean.chore_public": {POLICY_READ: True, POLICY_CONTROL: True},
                    "input_boolean.chore_private": {POLICY_READ: False, POLICY_CONTROL: False},
                    "input_boolean.off_page_type": {POLICY_READ: True, POLICY_CONTROL: True},
                }
            }
        },
    )
    _, zero_read_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {
            "entities": {
                "entity_ids": {
                    LIGHT: {POLICY_READ: True, POLICY_CONTROL: True},
                }
            }
        },
    )

    # 1. Admin flyscreen/page_type_call succeeds for admin and rejects non-admin
    await user_ws.send_json(
        {
            "id": 1,
            "type": "flyscreen/page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.chore_public"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    await admin_ws.send_json(
        {
            "id": 2,
            "type": "flyscreen/page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "notify",
            "service": "send",
            "data": {"message": "Admin test"},
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("notify", "send", {"message": "Admin test"}, hass_admin_user.id)]
    calls.clear()

    # 2. sidebar_enabled=False blocks flyscreen/sidebar_page_type_call even for admin
    await admin_ws.send_json(
        {
            "id": 3,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.chore_public"},
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    # 3. Enable sidebar with admin_only=True -> non-admin rejected
    await admin_ws.send_json(
        {"id": 4, "type": "flyscreen/set_sidebar", "entry_id": cfg.entry_id, "enabled": True, "admin_only": True}
    )
    assert (await admin_ws.receive_json())["success"] is True

    await user_ws.send_json(
        {
            "id": 5,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.chore_public"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    # 4. Enable sidebar for non-admin users (admin_only=False)
    await admin_ws.send_json({"id": 6, "type": "flyscreen/set_sidebar", "entry_id": cfg.entry_id, "admin_only": False})
    assert (await admin_ws.receive_json())["success"] is True

    # 4a. Non-admin sidebar_panel filters page_type_states and page_type_entities by POLICY_READ
    await user_ws.send_json({"id": 7, "type": "flyscreen/sidebar_panel", "entry_id": cfg.entry_id})
    sb_user = (await user_ws.receive_json())["result"]
    assert sb_user["page_type_entities"] == ["input_boolean.chore_public"]
    assert set(sb_user["page_type_states"].keys()) == {"input_boolean.chore_public"}
    assert sb_user["page_type_css"] == ".chore { font-weight: bold; }\n"
    assert any(v.get("page_type") == "chores" for v in sb_user["layout"]["views"])

    # 4b. Non-admin with zero POLICY_READ on the page type's entities does NOT receive the page type view or CSS
    await zero_read_ws.send_json({"id": 8, "type": "flyscreen/sidebar_panel", "entry_id": cfg.entry_id})
    sb_zero = (await zero_read_ws.receive_json())["result"]
    assert sb_zero["page_type_entities"] == []
    assert sb_zero["page_type_states"] == {}
    assert sb_zero["page_type_css"] == ""
    assert not any(v.get("page_type") == "chores" for v in sb_zero["layout"].get("views", []))

    # 4c. Non-admin sidebar_page_type_call on permitted + allowlisted entity succeeds with user context
    await user_ws.send_json(
        {
            "id": 9,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.chore_public"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("input_boolean", "turn_on", {"entity_id": "input_boolean.chore_public"}, non_admin.id)]
    calls.clear()

    # 4d. Non-admin sidebar_page_type_call WITHOUT POLICY_CONTROL -> unauthorized
    await user_ws.send_json(
        {
            "id": 10,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.chore_private"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    # 4e. Non-admin sidebar_page_type_call with list mixing permitted + unpermitted entity -> unauthorized
    await user_ws.send_json(
        {
            "id": 11,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": ["input_boolean.chore_public", "input_boolean.chore_private"]},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    # 4f. Non-admin sidebar_page_type_call for entity-less domain service -> FAILED CLOSED (unauthorized)
    await user_ws.send_json(
        {
            "id": 12,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "notify",
            "service": "send",
            "data": {"message": "Hi"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"

    # 4g. Admin CAN call entity-less allowlisted service via sidebar_page_type_call
    await admin_ws.send_json(
        {
            "id": 13,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "notify",
            "service": "send",
            "data": {"message": "Admin sidebar"},
        }
    )
    res = await admin_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": True}
    assert calls == [("notify", "send", {"message": "Admin sidebar"}, hass_admin_user.id)]
    calls.clear()

    # 4h. Non-admin with POLICY_CONTROL on entity OUTSIDE page type allowlist -> ok=False, service not called
    await user_ws.send_json(
        {
            "id": 14,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": "input_boolean.off_page_type"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is True
    assert res["result"] == {"ok": False}

    # 4i. Indirect targeting via area_id rejected for non-admin
    await user_ws.send_json(
        {
            "id": 15,
            "type": "flyscreen/sidebar_page_type_call",
            "entry_id": cfg.entry_id,
            "page_type": "chores",
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"area_id": "kitchen"},
        }
    )
    res = await user_ws.receive_json()
    assert res["success"] is False
    assert res["error"]["code"] == "unauthorized"
    assert calls == []


def test_export_recipe_scrubs_custom_pages_config_entities_and_personal_services():
    """export_recipe scrubs personal entity IDs, paths, titles, config values, and personal services in custom_pages."""
    overlay = OVERLAY_SCHEMA(
        {
            "version": 1,
            "custom_pages": [
                {
                    "path": "smith_chores",
                    "title": "Alice & Bob Chores",
                    "page_type": "chore_board",
                    "config": {
                        "header": "Smith Family Chores",
                        "owner": "alice.smith",
                        "columns": 2,
                        "show_badges": True,
                        "kids": [
                            {"name": "Alice", "entity": "sensor.alice_chores"},
                            {"name": "Bob", "entity": "sensor.bob_chores"},
                        ],
                        "labels": {"sensor.alice_chores": "Alice's Star Chart"},
                    },
                    "allow": {
                        "entities": ["sensor.alice_chores", "sensor.bob_chores"],
                        "services": [
                            "input_boolean.turn_on",
                            "script.alice_bedtime",
                            "notify.mobile_app_mikes_phone",
                        ],
                    },
                }
            ],
        }
    )
    compiled = {
        "layout": {
            "version": 1,
            "theme": "comic",
            "tiles": [{"entity": "light.living_lamp", "type": "light", "name": "Living Lamp"}],
            "views": [
                {
                    "path": "family_home",
                    "title": "Family Home",
                    "sections": [
                        {
                            "title": "Main",
                            "groups": [
                                {
                                    "heading": "Lights",
                                    "items": [{"entity": "light.living_lamp", "type": "light", "name": "Living Lamp"}],
                                }
                            ],
                        }
                    ],
                },
                {
                    "path": "smith_chores",
                    "title": "Alice & Bob Chores",
                    "page_type": "chore_board",
                    "config": overlay["custom_pages"][0]["config"],
                },
            ],
        },
        "tiles": [{"entity": "light.living_lamp", "type": "light", "name": "Living Lamp"}],
        "views": [],
    }
    compiled["views"] = compiled["layout"]["views"]

    exported = export_recipe(compiled, overlay)
    yaml_text = exported["yaml"]

    for leaked in (
        "smith_chores",
        "Alice",
        "Bob",
        "Smith",
        "alice_chores",
        "bob_chores",
        "alice.smith",
        "alice_bedtime",
        "mikes_phone",
        "Star Chart",
        "living_lamp",
        "family_home",
    ):
        assert leaked not in yaml_text, f"leaked {leaked!r} in exported recipe YAML"

    ov_wv = exported["recipe"]["overlay"]["custom_pages"][0]
    assert ov_wv["path"] == "view_2"
    assert ov_wv["title"] == "View 2"
    assert ov_wv["page_type"] == "chore_board"
    assert ov_wv["allow"]["entities"] == ["sensor.example_sensor_1", "sensor.example_sensor_2"]
    assert ov_wv["allow"]["services"] == [
        "input_boolean.turn_on",
        "script.example_script_1",
        "notify.example_notify_1",
    ]
    assert ov_wv["config"]["header"] == "<redacted>"
    assert ov_wv["config"]["owner"] == "<redacted>"
    assert ov_wv["config"]["columns"] == 2
    assert ov_wv["config"]["show_badges"] is True
    assert ov_wv["config"]["kids"][0] == {"name": "<redacted>", "entity": "sensor.example_sensor_1"}
    assert ov_wv["config"]["labels"] == {"sensor.example_sensor_1": "<redacted>"}

    # Reference dashboard page type view uses matching placeholders
    ref_wv = exported["recipe"]["reference_dashboard"]["views"][1]
    assert ref_wv["path"] == "view_2"
    assert ref_wv["title"] == "View 2"
    assert ref_wv["page_type"] == "chore_board"
    assert ref_wv["config"]["kids"][0]["entity"] == "sensor.example_sensor_1"


async def test_custom_page_merges_with_bound_dashboard_and_reloads_cleanly(hass, tmp_path, hass_client_no_auth):
    """Page type views merge cleanly with bound Lovelace views and drop on reload when removed from overlay."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    page_types_dir = flyscreen_dir / "page_types"
    page_types_dir.mkdir(parents=True)
    (page_types_dir / "board.js").write_text("Flyscreen.registerPageType('board', {});\n", encoding="utf-8")
    (flyscreen_dir / "panel-dash-w.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "custom_pages": [
                    {
                        "path": "home",
                        "title": "Board",
                        "page_type": "board",
                        "allow": {"entities": ["sensor.board_1"], "services": []},
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    class FakeDashboard:
        config = {"title": "Wall"}
        mode = "storage"

        async def async_load(self, force=False):
            return {
                "views": [
                    {
                        "path": "home",
                        "title": "Home",
                        "sections": [{"title": "Main", "cards": [{"type": "tile", "entity": LIGHT}]}],
                    }
                ]
            }

    hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={"wall": FakeDashboard()})
    hass.states.async_set(LIGHT, "off")
    hass.states.async_set("sensor.board_1", "ready")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-dash-w",
        title="Bound Page type Panel",
        data={
            CONF_HOST: "192.0.2.32",
            CONF_KEY_HASH: hash_key(KEY),
            CONF_LIGHT: LIGHT,
            "model": "Tablet",
            "app_version": "0.1.0",
        },
        options={CONF_DASHBOARD: "wall"},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client, socket, welcome = await _connect_tablet(hass_client_no_auth)
    # Path collision with bound dashboard view "home" disambiguates page type view path cleanly
    assert [v["path"] for v in welcome["layout"]["views"]] == ["home", "home-page_type"]
    assert welcome["layout"]["views"][1]["page_type"] == "board"

    # Remove custom_pages from overlay and reload -> script stops serving and page_type_states clears
    (flyscreen_dir / "panel-dash-w.yaml").write_text("version: 1\n", encoding="utf-8")
    assert await cfg.runtime_data.async_reload_layout() is True
    updated = await _recv_with_timeout(socket)
    assert updated["type"] == "welcome"
    assert [v["path"] for v in updated["layout"]["views"]] == ["home"]
    assert "page_type_states" not in updated
    assert (await client.get(welcome["page_type_urls"]["board"])).status == 404
    await socket.close()


async def test_page_type_call_handles_unexpected_exception_and_inflight_limit(hass, tmp_path, hass_client_no_auth):
    """Unexpected service exceptions still reply ok=False, and excess concurrent page_type_calls are capped."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    page_types_dir = flyscreen_dir / "page_types"
    page_types_dir.mkdir(parents=True)
    (page_types_dir / "runner.js").write_text("Flyscreen.registerPageType('runner', {});\n", encoding="utf-8")
    (flyscreen_dir / "panel-cap.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "custom_pages": [
                    {
                        "path": "runner",
                        "title": "Runner",
                        "page_type": "runner",
                        "allow": {
                            "entities": [],
                            "services": ["notify.boom", "notify.slow"],
                        },
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    gate = asyncio.Event()
    started = asyncio.Event()
    started_count = 0

    async def boom_service(_call):
        raise ValueError("unexpected handler crash")

    async def slow_service(_call):
        nonlocal started_count
        started_count += 1
        if started_count >= MAX_INFLIGHT_PAGE_TYPE_CALLS:
            started.set()
        await gate.wait()

    hass.services.async_register("notify", "boom", boom_service)
    hass.services.async_register("notify", "slow", slow_service)
    hass.states.async_set(LIGHT, "off")

    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-cap",
        title="Cap Panel",
        data={
            CONF_HOST: "192.0.2.33",
            CONF_KEY_HASH: hash_key(KEY),
            CONF_LIGHT: LIGHT,
            "model": "Tablet",
            "app_version": "0.1.0",
        },
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    _client, socket, _welcome = await _connect_tablet(hass_client_no_auth)

    # 1. Unexpected ValueError still replies ok=False and releases the slot
    await socket.send_json(
        {"type": "page_type_call", "id": 1, "page_type": "runner", "domain": "notify", "service": "boom", "data": {}}
    )
    assert await _recv_with_timeout(socket) == {"type": "result", "id": 1, "ok": False}

    # 2. Fill all in-flight slots, then verify the next call is rejected immediately with ok=False
    for req_id in range(10, 10 + MAX_INFLIGHT_PAGE_TYPE_CALLS):
        await socket.send_json(
            {
                "type": "page_type_call",
                "id": req_id,
                "page_type": "runner",
                "domain": "notify",
                "service": "slow",
                "data": {},
            }
        )
    await asyncio.wait_for(started.wait(), timeout=2.0)

    overflow_id = 10 + MAX_INFLIGHT_PAGE_TYPE_CALLS
    await socket.send_json(
        {
            "type": "page_type_call",
            "id": overflow_id,
            "page_type": "runner",
            "domain": "notify",
            "service": "slow",
            "data": {},
        }
    )
    assert await _recv_with_timeout(socket) == {"type": "result", "id": overflow_id, "ok": False}

    # Release blocked calls and verify all complete and slots recover
    gate.set()
    results = {}
    for _ in range(MAX_INFLIGHT_PAGE_TYPE_CALLS):
        msg = await _recv_with_timeout(socket, wait_seconds=2.0)
        results[msg["id"]] = msg["ok"]
    assert all(results[req_id] is True for req_id in range(10, 10 + MAX_INFLIGHT_PAGE_TYPE_CALLS))

    # Subsequent call succeeds after slots are released
    await socket.send_json(
        {"type": "page_type_call", "id": 99, "page_type": "runner", "domain": "notify", "service": "slow", "data": {}}
    )
    assert await _recv_with_timeout(socket) == {"type": "result", "id": 99, "ok": True}
    await socket.close()


async def test_sidebar_hides_empty_allowlist_page_type_from_non_admin(hass, tmp_path, hass_ws_client):
    """Page type views with empty entity allowlists are visible to admins but hidden from non-admin sidebar users."""
    hass.config.config_dir = str(tmp_path)
    flyscreen_dir = tmp_path / "flyscreen"
    page_types_dir = flyscreen_dir / "page_types"
    page_types_dir.mkdir(parents=True)
    (page_types_dir / "admin_note.js").write_text("Flyscreen.registerPageType('admin_note', {});\n", encoding="utf-8")
    (page_types_dir / "admin_note.css").write_text(".note { color: red; }\n", encoding="utf-8")
    (flyscreen_dir / "panel-empty-allow.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "custom_pages": [
                    {
                        "path": "notes",
                        "title": "Admin Notes",
                        "page_type": "admin_note",
                        "config": {"note": "Private household config"},
                        "allow": {"entities": [], "services": ["notify.send"]},
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    hass.states.async_set(LIGHT, "off")
    cfg = MockConfigEntry(
        domain=DOMAIN,
        unique_id="panel-empty-allow",
        title="Notes Panel",
        data={
            CONF_HOST: "192.0.2.34",
            CONF_KEY_HASH: hash_key(KEY),
            CONF_LIGHT: LIGHT,
            "model": "Tablet",
            "app_version": "0.1.0",
        },
        options={CONF_SIDEBAR_ENABLED: True, CONF_SIDEBAR_ADMIN_ONLY: False},
    )
    cfg.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    admin_ws = await hass_ws_client(hass)
    _, user_ws = await _create_non_admin_ws(
        hass,
        hass_ws_client,
        {"entities": {"entity_ids": {LIGHT: {POLICY_READ: True, POLICY_CONTROL: True}}}},
    )

    # Admin receives the empty-allowlist page type view and its CSS
    await admin_ws.send_json({"id": 1, "type": "flyscreen/sidebar_panel", "entry_id": cfg.entry_id})
    admin_res = (await admin_ws.receive_json())["result"]
    assert any(v.get("page_type") == "admin_note" for v in admin_res["layout"]["views"])
    assert admin_res["page_type_css"] == ".note { color: red; }\n"

    # Non-admin does NOT receive the empty-allowlist page type view, its config, or its CSS
    await user_ws.send_json({"id": 2, "type": "flyscreen/sidebar_panel", "entry_id": cfg.entry_id})
    user_res = (await user_ws.receive_json())["result"]
    assert not any(v.get("page_type") == "admin_note" for v in user_res["layout"].get("views", []))
    assert user_res["page_type_css"] == ""
    assert "Private household config" not in json.dumps(user_res)


def test_page_type_state_keeps_records_nested_as_deep_as_a_chore_board():
    """A list of records inside lists of records, as chore integrations publish, arrives as data, not text."""
    chore = {"chore_id": "c1", "status": "todo"}
    attributes = {"chore_board": {"board": {"children": [{"child_id": "k1", "chores": [chore]}]}}}

    described = describe_page_type_state(State("sensor.chore_board", "1", attributes))

    assert described["attributes"]["chore_board"]["board"]["children"][0]["chores"][0] == chore


def test_page_type_attributes_past_the_depth_limit_become_text():
    """The depth limit still bounds what reaches a page type."""
    nested: object = {"leaf": True}
    for _ in range(12):
        nested = {"next": nested}

    described = describe_page_type_state(State("sensor.deep", "1", nested))

    value = described["attributes"]
    while isinstance(value, dict):
        value = value["next"]
    assert isinstance(value, str)


@pytest.mark.parametrize("household", ["missing", "not_a_directory", "own_copy"])
def test_built_in_page_type_and_household_override(tmp_path, household):
    """The built-in works whatever state the household folder is in; their own .js replaces it."""
    base = tmp_path / "flyscreen"
    base.mkdir()
    if household == "not_a_directory":
        (base / "page_types").write_text("")
    elif household == "own_copy":
        (base / "page_types").mkdir()
        (base / "page_types" / "checklist.js").write_text("/* mine */", encoding="utf-8")
    services = ["input_boolean.turn_on", "light.turn_on"]
    views = [
        {"path": name, "title": name, "page_type": name, "allow": {"entities": [], "services": services}}
        for name in ("checklist", "absent")
    ]

    loaded = load_page_types_sync(views, base)

    (page,) = loaded["page_types"]
    assert loaded["warnings"]
    if household == "own_copy":
        assert page["js"] == "/* mine */"
        assert page["services"] == services
        assert not page["has_manifest"]
    else:
        assert "registerPageType('checklist'" in page["js"]
        # The built-in manifest narrows what the panel allows.
        assert page["services"] == ["input_boolean.turn_on"]
