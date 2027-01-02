"""Custom pages added on the Flyscreen page, kept in the panel's config entry options."""

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.util import slugify

from .const import CONF_CUSTOM_PAGES, MAX_CUSTOM_PAGES
from .overlay import CUSTOM_PAGE_SCHEMA, async_list_available_page_types

_TEXT = vol.All(str, str.strip, vol.Length(max=120))
_TOGGLE = vol.Schema({vol.Required("entity"): cv.entity_id, vol.Optional("label", default=""): _TEXT})


def entry_custom_pages(entry: ConfigEntry) -> list[dict[str, Any]]:
    """Return the panel's form-made pages in the shape of overlay `custom_pages`."""
    return list(entry.options.get(CONF_CUSTOM_PAGES, []))


async def async_page_types(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the page types a page can be made from, with the form each declares."""
    found = {item["name"]: item for item in await async_list_available_page_types(hass)}
    return [
        {
            "name": name,
            "title": manifest.get("name") or name,
            "description": manifest.get("description", ""),
            "settings": manifest.get("settings", []),
            "services": manifest.get("services", []),
            "entities": manifest.get("entities", []),
        }
        for name, item in found.items()
        for manifest in [item["manifest"] or {}]
    ]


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
        if setting["type"] == "toggles"
        for item in config.get(setting["key"], [])
    ]


async def async_save_page(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    page_type: str,
    title: str,
    config: dict[str, Any],
    path: str | None = None,
) -> str:
    """Create a page, or update the one at `path`.

    A new page is allowed what the page type's manifest asks for plus the entities picked in the form.
    An existing page keeps its services, so it is never widened behind the admin's back.

    Args:
        hass: Home Assistant instance.
        entry: The panel's config entry.
        page_type: Built-in or installed page type.
        title: Page title shown on the tablet.
        config: Values for the settings the manifest declares; other keys are ignored.
        path: Page to update, or None to add one.

    Returns:
        The saved page's path.

    Raises:
        vol.Invalid: unknown page type or page, too many pages, or a value the manifest does not accept.

    """
    types = {item["name"]: item for item in await async_page_types(hass)}
    if page_type not in types:
        raise vol.Invalid(f"Page type {page_type!r} is not installed")
    kind = types[page_type]
    # Nothing below awaits, so two saves cannot read the same list and drop one of them.
    pages = entry_custom_pages(entry)

    if path is None:
        if len(pages) >= MAX_CUSTOM_PAGES:
            raise vol.Invalid(f"A tablet can have at most {MAX_CUSTOM_PAGES} added pages")
        taken = {page["path"] for page in pages}
        stem = slugify(title)[:56] or "page"
        path, number = stem, 2
        while path in taken:
            path, number = f"{stem}-{number}", number + 1
        index, old = len(pages), {}
        pages.append({})
    else:
        index = next((i for i, page in enumerate(pages) if page["path"] == path), -1)
        if index < 0 or pages[index]["page_type"] != page_type:
            raise vol.Invalid("That page no longer exists")
        old = pages[index]

    old_config = old.get("config", {})
    new_config = dict(old_config)
    for setting in kind["settings"]:
        key = setting["key"]
        if key not in config:
            continue
        value = vol.Schema(_value_validator(setting))(config[key])
        if setting["type"] == "toggles":
            # A blank label would leave a blank button on the tablet.
            for item in value:
                state = hass.states.get(item["entity"])
                item["label"] = item["label"] or (state.name if state else item["entity"])
        if value in ("", []):
            new_config.pop(key, None)
        else:
            new_config[key] = value

    dropped = set(_toggle_entities(kind["settings"], old_config))
    entities = [eid for eid in old["allow"]["entities"] if eid not in dropped] if old else list(kind["entities"])
    entities += _toggle_entities(kind["settings"], new_config)
    page = {
        "path": path,
        "title": title,
        "page_type": page_type,
        "config": new_config,
        "allow": {
            "entities": list(dict.fromkeys(entities)),
            "services": list(old["allow"]["services"] if old else kind["services"]),
        },
    }
    CUSTOM_PAGE_SCHEMA(page)
    pages[index] = page
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CUSTOM_PAGES: pages})
    return path


def delete_page(hass: HomeAssistant, entry: ConfigEntry, path: str) -> None:
    """Remove the page at `path`.

    Raises:
        vol.Invalid: no such page.

    """
    pages = entry_custom_pages(entry)
    kept = [page for page in pages if page["path"] != path]
    if len(kept) == len(pages):
        raise vol.Invalid("That page no longer exists")
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CUSTOM_PAGES: kept})
