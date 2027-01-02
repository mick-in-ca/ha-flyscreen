"""Admin-only Home Assistant services for managing Flyscreen panels, overlays, and page types.

Exposes Flyscreen setup operations as standard HA actions (with SupportsResponse)
so Home Assistant Developer Tools, scripts, and MCP tools (such as ha-mcp) can
bind dashboards, edit overlays/CSS, manage drop-in page types, and inspect results
without SSH or manual file uploads.
"""

from functools import partial
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.util.hass_dict import HassKey

from .art import delete_art, list_art, save_art
from .const import DOMAIN, THEME_BASES
from .overlay import (
    PageTypeSourceError,
    async_delete_page_type,
    async_list_installed_page_types,
    async_read_overlay_source,
    async_read_page_type_source,
    async_save_overlay,
    async_save_page_type,
)
from .packs import KINDS, PackKind, PackSourceError, delete_pack, list_packs, read_pack, save_pack
from .signing import sign_slots
from .themes import (
    ThemeSourceError,
    async_delete_theme,
    async_list_themes,
    async_read_theme_source,
    async_save_theme,
)

DATA_SERVICES: HassKey[bool] = HassKey("flyscreen_services_setup")

SERVICE_LIST_PANELS = "list_panels"
SERVICE_BIND_DASHBOARD = "bind_dashboard"
SERVICE_GET_OVERLAY = "get_overlay"
SERVICE_SET_OVERLAY = "set_overlay"
SERVICE_LIST_PAGE_TYPES = "list_page_types"
SERVICE_GET_PAGE_TYPE = "get_page_type"
SERVICE_SAVE_PAGE_TYPE = "save_page_type"
SERVICE_DELETE_PAGE_TYPE = "delete_page_type"
SERVICE_LIST_THEMES = "list_themes"
SERVICE_GET_THEME = "get_theme"
SERVICE_SAVE_THEME = "save_theme"
SERVICE_DELETE_THEME = "delete_theme"
SERVICE_INSPECT = "inspect"
SERVICE_EXPORT_RECIPE = "export_recipe"

_PANEL_TARGET_FIELDS = {
    vol.Optional("entry_id"): str,
    vol.Optional("panel"): str,
}

SCHEMA_EMPTY = vol.Schema({})
SCHEMA_PANEL_ONLY = vol.Schema(_PANEL_TARGET_FIELDS)
SCHEMA_BIND_DASHBOARD = vol.Schema(
    {
        **_PANEL_TARGET_FIELDS,
        vol.Required("dashboard"): str,
    }
)
SCHEMA_SET_OVERLAY = vol.Schema(
    {
        **_PANEL_TARGET_FIELDS,
        vol.Required("overlay_yaml"): str,
        vol.Optional("custom_css"): str,
    }
)
SCHEMA_PAGE_TYPE_NAME = vol.Schema({vol.Required("name"): str})
SCHEMA_SAVE_PAGE_TYPE = vol.Schema(
    {
        vol.Required("name"): str,
        vol.Required("js"): str,
        vol.Optional("css"): str,
        vol.Optional("manifest"): vol.Any(str, dict),
    }
)
SCHEMA_THEME_ID = vol.Schema({vol.Required("id"): str})
SCHEMA_SAVE_PACK = vol.Schema(
    {
        vol.Required("id"): str,
        vol.Required("name"): str,
        vol.Optional("description"): str,
        vol.Optional("css", default=""): str,
        vol.Optional("data"): vol.Any(str, dict),
    }
)
SCHEMA_SAVE_THEME = vol.Schema(
    {
        vol.Required("id"): str,
        vol.Required("name"): str,
        vol.Optional("base", default="minimal"): vol.In(THEME_BASES),
        vol.Optional("css", default=""): str,
        vol.Optional("description"): str,
        vol.Optional("art_slots"): vol.Any(str, list),
    }
)


async def _async_require_admin(hass: HomeAssistant, call: ServiceCall) -> None:
    """Require an authenticated Home Assistant administrator user on every service call."""
    user_id = call.context.user_id
    if not user_id:
        raise Unauthorized(context=call.context)
    user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_admin:
        raise Unauthorized(context=call.context, user_id=user_id)


def _loaded_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    return [entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.state is ConfigEntryState.LOADED]


def _resolve_panel_entry(hass: HomeAssistant, data: dict[str, Any]) -> ConfigEntry:
    """Resolve one loaded Flyscreen config entry by entry_id, panel selector, or single-panel default."""
    loaded = _loaded_entries(hass)
    entry_id = data.get("entry_id")
    if isinstance(entry_id, str) and entry_id.strip():
        needle = entry_id.strip()
        for entry in loaded:
            if entry.entry_id == needle:
                return entry
        raise ServiceValidationError(f"Flyscreen panel {needle!r} not found or not loaded")

    selector = data.get("panel")
    if isinstance(selector, str) and selector.strip():
        needle = selector.strip()
        needle_lower = needle.lower()
        for entry in loaded:
            if entry.entry_id == needle or (entry.unique_id and entry.unique_id == needle):
                return entry
        title_matches = [entry for entry in loaded if entry.title.strip().lower() == needle_lower]
        if len(title_matches) == 1:
            return title_matches[0]
        if len(title_matches) > 1:
            raise ServiceValidationError(f"Multiple Flyscreen panels match title {needle!r}; specify entry_id instead")
        raise ServiceValidationError(f"Flyscreen panel {needle!r} not found or not loaded")

    if len(loaded) == 1:
        return loaded[0]
    if not loaded:
        raise ServiceValidationError("No Flyscreen panels are loaded")
    raise ServiceValidationError("Multiple Flyscreen panels exist; specify entry_id or panel")


async def async_reload_all_panel_overlays(hass: HomeAssistant) -> tuple[list[str], list[str]]:
    """Reload overlays and drop-in page types on every loaded panel, returning (reloaded, failed)."""
    reloaded: list[str] = []
    failed: list[str] = []
    for entry in _loaded_entries(hass):
        if await entry.runtime_data.async_reload_overlay():
            reloaded.append(entry.entry_id)
        else:
            failed.append(entry.entry_id)
    return reloaded, failed


async def async_reload_all_panel_themes(hass: HomeAssistant) -> tuple[list[str], list[str]]:
    """Reload custom themes on every loaded panel and push updates live."""
    reloaded: list[str] = []
    failed: list[str] = []
    for entry in _loaded_entries(hass):
        if await entry.runtime_data.async_reload_themes():
            reloaded.append(entry.entry_id)
        else:
            failed.append(entry.entry_id)
    return reloaded, failed


async def async_reload_all_panel_packs(hass: HomeAssistant) -> tuple[list[str], list[str]]:
    """Reload installed packs on every loaded panel and push updates live."""
    reloaded: list[str] = []
    failed: list[str] = []
    for entry in _loaded_entries(hass):
        (reloaded if await entry.runtime_data.async_reload_packs() else failed).append(entry.entry_id)
    return reloaded, failed


def _register_pack_services(hass: HomeAssistant, kind: PackKind) -> None:
    """Register admin-only list, get, save and delete services for one kind of pack."""

    async def _run(func: Any, *args: Any) -> Any:
        try:
            return await hass.async_add_executor_job(func, Path(hass.config.path(DOMAIN)), kind, *args)
        except (vol.Invalid, PackSourceError) as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not access {kind.plural}: {err}") from err

    async def handle_list(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        return {kind.plural: await _run(list_packs)}

    async def handle_get(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        return await _run(read_pack, call.data["id"])

    async def handle_save(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        fields = {key: value for key, value in call.data.items() if key != "id"}
        saved = await _run(partial(save_pack, **fields), call.data["id"])
        reloaded, failed = await async_reload_all_panel_packs(hass)
        return {**saved, "reloaded_panels": reloaded, "failed_panels": failed}

    async def handle_delete(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        deleted = await _run(delete_pack, call.data["id"])
        reloaded, failed = await async_reload_all_panel_packs(hass) if deleted else ([], [])
        return {"id": call.data["id"], "deleted": deleted, "reloaded_panels": reloaded, "failed_panels": failed}

    for service, handler, schema, response in (
        (f"list_{kind.plural}", handle_list, vol.Schema({}), SupportsResponse.ONLY),
        (f"get_{kind.name}", handle_get, SCHEMA_THEME_ID, SupportsResponse.ONLY),
        (f"save_{kind.name}", handle_save, SCHEMA_SAVE_PACK, SupportsResponse.OPTIONAL),
        (f"delete_{kind.name}", handle_delete, SCHEMA_THEME_ID, SupportsResponse.OPTIONAL),
    ):
        hass.services.async_register(DOMAIN, service, handler, schema=schema, supports_response=response)


def _register_art_services(hass: HomeAssistant) -> None:
    """Register admin-only services to list, save and delete uploaded artwork."""

    async def _run(func: Any, *args: Any) -> Any:
        try:
            return await hass.async_add_executor_job(func, Path(hass.config.path(DOMAIN)), *args)
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not access art: {err}") from err

    async def handle_list(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        return {"slots": sign_slots(hass, await _run(list_art))}

    async def handle_save(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        saved = await _run(save_art, call.data["pack"], call.data["slot"], call.data["data"])
        reloaded, failed = await async_reload_all_panel_packs(hass)
        return {**saved, "reloaded_panels": reloaded, "failed_panels": failed}

    async def handle_delete(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        deleted = await _run(delete_art, call.data["pack"], call.data["slot"])
        reloaded, failed = await async_reload_all_panel_packs(hass)
        return {"deleted": deleted, "reloaded_panels": reloaded, "failed_panels": failed}

    slot = {vol.Required("pack"): str, vol.Required("slot"): str}
    for name, handler, schema, response in (
        ("list_art", handle_list, {}, SupportsResponse.ONLY),
        ("save_art", handle_save, {**slot, vol.Required("data"): str}, SupportsResponse.OPTIONAL),
        ("delete_art", handle_delete, slot, SupportsResponse.OPTIONAL),
    ):
        hass.services.async_register(DOMAIN, name, handler, schema=vol.Schema(schema), supports_response=response)


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register admin-only Flyscreen HA services once."""
    if DATA_SERVICES in hass.data:
        return

    async def handle_list_panels(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        panels: list[dict[str, Any]] = []
        for entry in _loaded_entries(hass):
            panel = entry.runtime_data
            inspect = panel.inspect_data()
            panels.append(
                {
                    "entry_id": entry.entry_id,
                    "unique_id": entry.unique_id or "",
                    "title": entry.title,
                    "connected": panel.connected,
                    "dashboard": panel.dashboard,
                    "viewport": dict(panel.viewport),
                    "sidebar": dict(panel.sidebar_config),
                    "overlay_path": inspect["overlay_path"],
                    "page_types": [w["page_type"] for w in inspect["page_types"]],
                }
            )
        return {"panels": panels}

    async def handle_bind_dashboard(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        entry = _resolve_panel_entry(hass, call.data)
        panel = entry.runtime_data
        try:
            bound = await panel.async_bind_dashboard(call.data["dashboard"])
        except ValueError as err:
            raise ServiceValidationError(f"Could not bind dashboard: {err}") from err
        except OSError as err:
            raise HomeAssistantError(f"Could not bind dashboard: {err}") from err
        if not bound:
            raise HomeAssistantError("Dashboard binding was superseded")
        inspect = panel.inspect_data()
        return {
            "entry_id": entry.entry_id,
            "dashboard": panel.dashboard,
            "allowed_entities": inspect["allowed_entities"],
            "diagnostics": inspect["diagnostics"],
        }

    async def handle_get_overlay(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        entry = _resolve_panel_entry(hass, call.data)
        source = await async_read_overlay_source(hass, entry)
        return {"entry_id": entry.entry_id, **source}

    async def handle_set_overlay(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        entry = _resolve_panel_entry(hass, call.data)
        custom_css = call.data.get("custom_css")
        try:
            saved = await async_save_overlay(
                hass,
                entry,
                call.data["overlay_yaml"],
                custom_css=custom_css,
            )
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not write overlay file: {err}") from err
        panel = entry.runtime_data
        reloaded = await panel.async_reload_overlay()
        inspect = panel.inspect_data()
        return {
            "entry_id": entry.entry_id,
            "reloaded": reloaded,
            "deleted": saved["deleted"],
            "path": saved["path"],
            "css_file": saved["css_file"],
            "matched_rules": inspect["matched_rules"],
            "unmatched_rules": inspect["unmatched_rules"],
            "warnings": inspect["diagnostics"].get("warnings", []),
            "page_types": inspect["page_types"],
        }

    async def handle_list_page_types(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        page_types = await async_list_installed_page_types(hass)
        return {"page_types": page_types}

    async def handle_get_page_type(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        try:
            return await async_read_page_type_source(hass, call.data["name"])
        except PageTypeSourceError as err:
            raise ServiceValidationError(str(err)) from err

    async def handle_save_page_type(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        try:
            saved = await async_save_page_type(
                hass,
                call.data["name"],
                call.data["js"],
                css=call.data.get("css"),
                manifest=call.data.get("manifest"),
            )
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not save page_type: {err}") from err
        reloaded, failed = await async_reload_all_panel_overlays(hass)
        return {**saved, "reloaded_panels": reloaded, "failed_panels": failed}

    async def handle_delete_page_type(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        try:
            deleted = await async_delete_page_type(hass, call.data["name"])
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not delete page_type: {err}") from err
        reloaded, failed = await async_reload_all_panel_overlays(hass) if deleted else ([], [])
        return {
            "name": call.data["name"],
            "deleted": deleted,
            "reloaded_panels": reloaded,
            "failed_panels": failed,
        }

    async def handle_list_themes(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        themes = await async_list_themes(hass)
        return {"themes": themes}

    async def handle_get_theme(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        try:
            return await async_read_theme_source(hass, call.data["id"])
        except ThemeSourceError as err:
            raise ServiceValidationError(str(err)) from err

    async def handle_save_theme(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        try:
            saved = await async_save_theme(
                hass,
                call.data["id"],
                name=call.data["name"],
                css=call.data.get("css", ""),
                base=call.data.get("base", "minimal"),
                description=call.data.get("description"),
                art_slots=call.data.get("art_slots"),
            )
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not save theme: {err}") from err
        reloaded, failed = await async_reload_all_panel_themes(hass)
        return {**saved, "reloaded_panels": reloaded, "failed_panels": failed}

    async def handle_delete_theme(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        try:
            deleted = await async_delete_theme(hass, call.data["id"])
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err
        except OSError as err:
            raise HomeAssistantError(f"Could not delete theme: {err}") from err
        reloaded, failed = await async_reload_all_panel_themes(hass) if deleted else ([], [])
        return {
            "id": call.data["id"],
            "deleted": deleted,
            "reloaded_panels": reloaded,
            "failed_panels": failed,
        }

    async def handle_inspect(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        entry = _resolve_panel_entry(hass, call.data)
        return {"entry_id": entry.entry_id, **entry.runtime_data.inspect_data()}

    async def handle_export_recipe(call: ServiceCall) -> ServiceResponse:
        await _async_require_admin(hass, call)
        entry = _resolve_panel_entry(hass, call.data)
        return {"entry_id": entry.entry_id, **entry.runtime_data.export_recipe_data()}

    hass.services.async_register(
        DOMAIN, SERVICE_LIST_PANELS, handle_list_panels, schema=SCHEMA_EMPTY, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_BIND_DASHBOARD,
        handle_bind_dashboard,
        schema=SCHEMA_BIND_DASHBOARD,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_OVERLAY,
        handle_get_overlay,
        schema=SCHEMA_PANEL_ONLY,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_OVERLAY,
        handle_set_overlay,
        schema=SCHEMA_SET_OVERLAY,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_PAGE_TYPES,
        handle_list_page_types,
        schema=SCHEMA_EMPTY,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_PAGE_TYPE,
        handle_get_page_type,
        schema=SCHEMA_PAGE_TYPE_NAME,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SAVE_PAGE_TYPE,
        handle_save_page_type,
        schema=SCHEMA_SAVE_PAGE_TYPE,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_PAGE_TYPE,
        handle_delete_page_type,
        schema=SCHEMA_PAGE_TYPE_NAME,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_THEMES,
        handle_list_themes,
        schema=SCHEMA_EMPTY,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_THEME,
        handle_get_theme,
        schema=SCHEMA_THEME_ID,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SAVE_THEME,
        handle_save_theme,
        schema=SCHEMA_SAVE_THEME,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_THEME,
        handle_delete_theme,
        schema=SCHEMA_THEME_ID,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_INSPECT, handle_inspect, schema=SCHEMA_PANEL_ONLY, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_EXPORT_RECIPE,
        handle_export_recipe,
        schema=SCHEMA_PANEL_ONLY,
        supports_response=SupportsResponse.ONLY,
    )

    for kind in KINDS.values():
        _register_pack_services(hass, kind)
    _register_art_services(hass)

    hass.data[DATA_SERVICES] = True
