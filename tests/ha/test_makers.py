"""Themes and characters made in the panel's Configure dialog."""

# ruff: noqa: ASYNC240 - small temporary files written and read to check each step

from pathlib import Path

from custom_components.flyscreen.themes import check_css_chrome44_compat


async def _open(hass, entry, step):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": step})


async def test_making_a_theme_and_a_character_uses_them(hass, entry, tmp_path, monkeypatch):
    """Each dialog writes an ordinary pack, never over an existing one, and puts it on the panel."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    configure = hass.config_entries.options.async_configure
    themes = Path(hass.config.path("flyscreen", "themes"))
    themes.mkdir(parents=True)
    (themes / "deep-sea.css").write_text("/* half-made by hand */")

    flow = await _open(hass, entry, "theme")
    flow = await configure(flow["flow_id"], {"name": "Deep sea", "accent": [255, 255, 255]})
    assert flow["type"] == "create_entry"
    assert entry.options["theme"] == "deep-sea-2"
    assert (themes / "deep-sea.css").read_text() == "/* half-made by hand */"
    css = (themes / "deep-sea-2.css").read_text()
    assert "body.theme-deep-sea-2[class] .tile.is-on" in css
    assert "color: #111111" in css
    assert entry.runtime_data.welcome_payload()["theme"]["id"] == "deep-sea-2"
    assert not check_css_chrome44_compat(css)

    for expected in ("cadet", "cadet-2"):
        flow = await _open(hass, entry, "character")
        flow = await configure(flow["flow_id"], {"name": "Cadet", "ranks": "Cadet, , Captain"})
        assert flow["type"] == "create_entry"
        assert entry.options["character"] == expected
    pack = next(item for item in entry.runtime_data.available_characters() if item["id"] == "cadet-2")
    assert pack["name"] == "Cadet"
    assert '"Captain"' in Path(hass.config.path("flyscreen", "characters", "cadet.json")).read_text()


<<<<<<< HEAD
async def test_menu_entry_is_set_from_the_configure_dialog(hass, entry):
    """The menu dialog stores the choices and refuses an icon Home Assistant cannot draw."""
    configure = hass.config_entries.options.async_configure
    flow = await _open(hass, entry, "menu")
    flow = await configure(flow["flow_id"], {"enabled": True, "admin_only": False, "icon": "nonsense"})
    assert flow["errors"] == {"base": "menu_invalid"}
    flow = await configure(flow["flow_id"], {"enabled": True, "admin_only": False, "title": " Hall "})
    assert flow["type"] == "create_entry"
    sidebar = entry.runtime_data.sidebar_config
    assert (sidebar["enabled"], sidebar["admin_only"], sidebar["title"]) == (True, False, "Hall")
=======
async def test_dark_accent_blank_name_and_failed_save(hass, entry, tmp_path, monkeypatch):
    """White text goes on a dark accent, and each refusal says why without writing a pack."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    configure = hass.config_entries.options.async_configure
    flow = await _open(hass, entry, "theme")
    flow = await configure(flow["flow_id"], {"name": "   "})
    assert flow["errors"] == {"name": "empty_name"}
    flow = await configure(flow["flow_id"], {"name": "Dusk", "accent": [0, 0, 80]})
    assert "color: #ffffff" in Path(hass.config.path("flyscreen", "themes", "dusk.css")).read_text()

    flow = await _open(hass, entry, "character")
    assert (await configure(flow["flow_id"], {"name": " "}))["errors"] == {"name": "empty_name"}
    flow = await configure(flow["flow_id"], {"name": "Too wordy", "title": "x" * 5000})
    assert flow["errors"] == {"base": "save_failed"}
    assert not Path(hass.config.path("flyscreen", "characters", "too-wordy.json")).exists()


async def test_configure_needs_a_loaded_panel(hass, entry):
    """An unloaded panel has nothing to apply a theme to."""
    await hass.config_entries.async_unload(entry.entry_id)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["reason"] == "not_loaded"
>>>>>>> feat/make-theme-character
