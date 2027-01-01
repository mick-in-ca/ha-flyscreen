"""Add, change and remove a panel's widget pages by form, writing `widget_views` into its overlay YAML."""

import asyncio
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

import voluptuous as vol
import yaml
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.util import slugify
from homeassistant.util.hass_dict import HassKey

from .layout import LAYOUT_DIR
from .overlay import (
    OVERLAY_SCHEMA,
    async_list_installed_widgets,
    async_read_overlay_source,
    async_save_overlay,
    panel_overlay_target_path,
)

_TEXT = vol.All(str, str.strip, vol.Length(max=120))
# Each change reads and rewrites the whole file, so two at once would drop one of them.
_LOCKS: HassKey[dict[str, asyncio.Lock]] = HassKey("flyscreen_widget_page_locks")
_TOGGLE = vol.Schema({vol.Required("entity"): cv.entity_id, vol.Optional("label", default=""): _TEXT})


def _lock(hass: HomeAssistant, entry: ConfigEntry) -> asyncio.Lock:
    """Return the lock that serialises widget page changes for one panel.

    A whole-file save from the YAML editor or `set_overlay` does not take it: that is a deliberate overwrite.
    """
    return hass.data.setdefault(_LOCKS, {}).setdefault(entry.entry_id, asyncio.Lock())


def _value_validator(setting: dict[str, Any]) -> Any:
    """Return the validator for one manifest setting's value."""
    kind = setting["type"]
    if kind == "toggles":
        return [_TOGGLE]
    if kind == "color":
        return vol.Any("", vol.Match(r"^#[0-9a-fA-F]{6}$"))
    if kind == "select":
        return vol.In(["", *(option["value"] for option in setting["options"])])
    return _TEXT


def _toggle_entities(settings: list[dict[str, Any]], config: dict[str, Any]) -> list[str]:
    """Return the entities a config's toggle lists name."""
    return [
        item["entity"]
        for setting in settings
        if setting["type"] == "toggles" and isinstance(config.get(setting["key"]), list)
        for item in config[setting["key"]]
        if isinstance(item, dict) and isinstance(item.get("entity"), str)
    ]


async def _read_overlay(hass: HomeAssistant, entry: ConfigEntry) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the panel's parsed overlay and its source.

    Raises:
        vol.Invalid: the file is not a valid overlay, so rewriting it could lose the user's work.

    """
    source = await async_read_overlay_source(hass, entry)
    try:
        overlay = yaml.safe_load(source["overlay_yaml"]) or {"version": 1}
    except yaml.YAMLError as err:
        raise vol.Invalid(f"The overlay YAML has a syntax error; fix it first: {err}") from err
    OVERLAY_SCHEMA(overlay)
    return overlay, source


async def _write_overlay(
    hass: HomeAssistant, entry: ConfigEntry, overlay: dict[str, Any], source: dict[str, Any]
) -> None:
    """Save the overlay, first keeping a copy of a hand-commented file because rewriting drops comments.

    Raises:
        vol.Invalid: the new overlay is not valid; nothing is written.

    """
    OVERLAY_SCHEMA(overlay)
    text = yaml.safe_dump(overlay, sort_keys=False, allow_unicode=True)
    old = source["overlay_yaml"]
    if re.search(r"(^|\s)#", old, re.MULTILINE) and not source["is_shared_fallback"]:
        base_dir = Path(hass.config.path(LAYOUT_DIR))
        # Named by content, so a later save never replaces an earlier copy.
        target = panel_overlay_target_path(base_dir.parent, entry.unique_id)
        backup = target.with_suffix(f".{sha256(old.encode()).hexdigest()[:8]}.bak")
        await hass.async_add_executor_job(backup.write_text, old, "utf-8")
    await async_save_overlay(hass, entry, text)


async def async_get_widget_pages(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return the installed widgets and the panel's widget pages.

    Raises:
        vol.Invalid: the overlay file is not a valid overlay.

    """
    overlay, _source = await _read_overlay(hass, entry)
    widgets = []
    for widget in await async_list_installed_widgets(hass):
        manifest = widget["manifest"] or {}
        widgets.append(
            {
                "name": widget["name"],
                "title": manifest.get("name") or widget["name"],
                "description": manifest.get("description", ""),
                "settings": manifest.get("settings", []),
                "services": manifest.get("services", []),
                "entities": manifest.get("entities", []),
            }
        )
    return {"widgets": widgets, "pages": overlay.get("widget_views", [])}


async def async_save_widget_page(hass: HomeAssistant, entry: ConfigEntry, **page: Any) -> str:
    """Create or update a widget page, one change per panel at a time. See `_save_widget_page`."""
    async with _lock(hass, entry):
        return await _save_widget_page(hass, entry, **page)


async def _save_widget_page(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    widget: str,
    title: str,
    config: dict[str, Any],
    path: str | None = None,
) -> str:
    """Create a widget page, or update the one at `path`, and return its path.

    A new page is allowed what the widget's manifest asks for plus the entities picked in the form.
    An existing page keeps its services, so a hand-narrowed allowlist is never widened.

    Args:
        hass: Home Assistant instance.
        entry: The panel's config entry.
        widget: Installed widget name.
        title: Page title shown on the tablet.
        config: Values for the settings the widget's manifest declares; other keys are ignored.
        path: Page to update, or None to add one.

    Returns:
        The saved page's path.

    Raises:
        vol.Invalid: unknown widget or page, a value the manifest does not accept, or an invalid overlay.

    """
    overlay, source = await _read_overlay(hass, entry)
    installed = {item["name"]: item for item in await async_list_installed_widgets(hass)}
    if widget not in installed:
        raise vol.Invalid(f"Widget {widget!r} is not installed")
    manifest = installed[widget]["manifest"] or {}
    settings = manifest.get("settings", [])
    pages = list(overlay.get("widget_views", []))

    if path is None:
        taken = {page["path"].lower() for page in pages}
        stem = slugify(title)[:56] or widget[:56]
        path, number = stem, 2
        while path in taken:
            path, number = f"{stem}-{number}", number + 1
        old: dict[str, Any] = {}
        index = len(pages)
        pages.append({})
    else:
        index = next((i for i, page in enumerate(pages) if page["path"] == path), -1)
        if index < 0 or pages[index]["widget"] != widget:
            raise vol.Invalid("That page no longer exists")
        old = pages[index]

    old_config = old.get("config", {})
    new_config = dict(old_config)
    for setting in settings:
        key = setting["key"]
        if key not in config:
            continue
        value = vol.Schema(_value_validator(setting))(config[key])
        if value in ("", []):
            new_config.pop(key, None)
        else:
            new_config[key] = value

    old_allow = old.get("allow", {})
    dropped = set(_toggle_entities(settings, old_config))
    entities = [eid for eid in old_allow.get("entities", []) if eid not in dropped]
    entities += [] if old else manifest.get("entities", [])
    entities += _toggle_entities(settings, new_config)
    page = {
        "path": path,
        "title": title,
        "widget": widget,
        "config": new_config,
        "allow": {
            "entities": list(dict.fromkeys(entities)),
            "services": old_allow.get("services", []) if old else manifest.get("services", []),
        },
    }
    pages[index] = page
    await _write_overlay(hass, entry, {**overlay, "widget_views": pages}, source)
    return path


async def async_delete_widget_page(hass: HomeAssistant, entry: ConfigEntry, path: str) -> None:
    """Remove the widget page at `path`.

    Raises:
        vol.Invalid: no such page, or the overlay file is not a valid overlay.

    """
    async with _lock(hass, entry):
        overlay, source = await _read_overlay(hass, entry)
        pages = overlay.get("widget_views", [])
        kept = [page for page in pages if page["path"] != path]
        if len(kept) == len(pages):
            raise vol.Invalid("That page no longer exists")
        await _write_overlay(hass, entry, {**overlay, "widget_views": kept}, source)
