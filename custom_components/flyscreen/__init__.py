"""Flyscreen: wall panels that are set up from Home Assistant."""

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .compiler import async_load_lovelace_dashboard, compile_lovelace_dashboard
from .const import CONF_DASHBOARD, DEFAULT_THEME, DOMAIN
from .custom_pages import subentry_custom_pages
from .http import async_serve_page
from .layout import async_load_layout
from .overlay import apply_overlay, async_load_overlay
from .panel import (
    Panel,
    apply_overlay_to_standalone_layout,
    compiled_layout_or_empty,
    dashboard_url_path,
    effective_overlay_for_entry,
    explicit_entry_theme,
    resolve_theme_id,
)
from .preview import async_remove_sidebar_panel, async_setup_preview, async_sync_sidebar_panel
from .services import async_setup_services
from .themes import async_load_theme_catalog

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.TEXT,
]

type FlyscreenConfigEntry = ConfigEntry[Panel]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the page, its connection, admin services and the authenticated HA preview."""
    await async_serve_page(hass)
    await async_setup_preview(hass)
    await async_setup_services(hass)
    return True


async def _async_apply_standalone_overlay(
    entry: FlyscreenConfigEntry,
    layout: dict[str, Any],
    theme: dict[str, Any],
    eff_overlay: dict[str, Any] | None,
    explicit_theme: str | None,
    theme_catalog: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], list[str], list[str], list[str]]:
    """Apply overlay to an unbound layout during setup, falling back cleanly on error."""
    try:
        next_layout, matched, unmatched, extra_warnings = apply_overlay_to_standalone_layout(
            layout, eff_overlay, explicit_theme=explicit_theme, valid_themes=theme_catalog
        )
        resolved_id = explicit_theme or next_layout["theme"]
        next_theme = dict(theme_catalog.get(resolved_id, theme_catalog[DEFAULT_THEME]))
    except Exception as err:
        _LOGGER.warning("Could not apply overlay to standalone layout for %s: %s", entry.title, err)
        return layout, theme, [], [], [f"Could not apply overlay: {err}"]
    return next_layout, next_theme, matched, unmatched, extra_warnings


async def async_setup_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Start one paired panel."""
    raw_dashboard = entry.options.get(CONF_DASHBOARD, "")
    dashboard_id = raw_dashboard if isinstance(raw_dashboard, str) else ""
    version = str((await async_get_integration(hass, DOMAIN)).version)
    compiled: dict[str, Any] | None = None
    raw_config: dict[str, Any] | None = None

    theme_catalog = await async_load_theme_catalog(hass)
    overlay_result = await async_load_overlay(hass, entry)
    raw_overlay = overlay_result["overlay"]
    overlay_path = overlay_result["path"]
    custom_css = overlay_result["custom_css"]
    overlay_warnings = list(overlay_result["warnings"])
    page_types = list(overlay_result.get("page_types", ()))
    custom_pages = list(overlay_result.get("custom_pages", ()))
    page_type_css = str(overlay_result.get("page_type_css", ""))
    eff_overlay = effective_overlay_for_entry(entry, raw_overlay, theme_catalog)
    explicit_theme = explicit_entry_theme(entry, theme_catalog)
    matched_rules: list[str] = []
    unmatched_rules: list[str] = []

    if dashboard_id:
        url_path = dashboard_url_path(dashboard_id)
        base_theme = explicit_theme or DEFAULT_THEME
        try:
            loaded_config = await async_load_lovelace_dashboard(hass, url_path, force=False)
            loaded_compiled = compile_lovelace_dashboard(loaded_config, state_getter=hass.states.get, theme=base_theme)
            loaded_compiled = apply_overlay(loaded_compiled, eff_overlay)
            resolved_theme = resolve_theme_id(
                entry, eff_overlay, loaded_compiled, fallback=base_theme, valid_themes=theme_catalog
            )
            theme = dict(theme_catalog[resolved_theme])
            layout = compiled_layout_or_empty(loaded_compiled, resolved_theme, valid_themes=theme_catalog)
        except Exception as err:
            _LOGGER.warning(
                "Could not load or compile bound dashboard %r for %s (%s); falling back to disk/area layout",
                dashboard_id,
                entry.title,
                err,
            )
            layout, theme = await async_load_layout(hass, entry)
            layout, theme, matched_rules, unmatched_rules, extra_warnings = await _async_apply_standalone_overlay(
                entry, layout, theme, eff_overlay, explicit_theme, theme_catalog
            )
            overlay_warnings.extend(extra_warnings)
        else:
            raw_config = loaded_config
            compiled = loaded_compiled
            matched_rules = list(loaded_compiled.get("matched_rules", ()))
            unmatched_rules = list(loaded_compiled.get("unmatched_rules", ()))
    else:
        layout, theme = await async_load_layout(hass, entry)
        layout, theme, matched_rules, unmatched_rules, extra_warnings = await _async_apply_standalone_overlay(
            entry, layout, theme, eff_overlay, explicit_theme, theme_catalog
        )
        overlay_warnings.extend(extra_warnings)

    panel = Panel(
        hass,
        entry,
        layout=layout,
        theme=theme,
        page_version=version,
        dashboard=dashboard_id,
        compiled=compiled,
        raw_dashboard_config=raw_config,
        overlay=raw_overlay,
        overlay_path=overlay_path,
        custom_css=custom_css,
        overlay_warnings=overlay_warnings,
        matched_rules=matched_rules,
        unmatched_rules=unmatched_rules,
        page_types=page_types,
        custom_pages=custom_pages,
        page_type_css=page_type_css,
        theme_catalog=theme_catalog,
    )
    await panel.async_load_packs()
    entry.runtime_data = panel
    entry.async_on_unload(panel.async_start())
    pages = subentry_custom_pages(entry)

    async def _async_entry_updated(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> None:
        """Redraw the panel when a custom page is added, changed or removed."""
        nonlocal pages
        # Settings changes update the entry too, and the panel already pushes those itself.
        if (now := subentry_custom_pages(entry)) != pages:
            pages = now
            await panel.async_reload_overlay()

    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_sync_sidebar_panel(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Stop one panel and drop its connections, so a removed panel loses access at once."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        async_remove_sidebar_panel(hass, entry)
        entry.runtime_data.async_disconnect_all()
    return unloaded
