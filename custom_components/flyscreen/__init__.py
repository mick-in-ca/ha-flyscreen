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
from .const import CONF_DASHBOARD, DEFAULT_THEME, DOMAIN, THEMES
from .http import async_serve_page
from .layout import async_load_layout, async_load_theme
from .overlay import apply_overlay, async_load_overlay
from .panel import (
    Panel,
    apply_overlay_to_standalone_layout,
    compiled_layout_or_empty,
    dashboard_url_path,
    effective_overlay_for_entry,
    explicit_entry_theme,
)
from .preview import async_remove_sidebar_panel, async_setup_preview, async_sync_sidebar_panel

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
    """Serve the page, its connection and the authenticated HA preview."""
    await async_serve_page(hass)
    await async_setup_preview(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FlyscreenConfigEntry) -> bool:
    """Start one paired panel."""
    raw_dashboard = entry.options.get(CONF_DASHBOARD, "")
    dashboard_id = raw_dashboard if isinstance(raw_dashboard, str) else ""
    version = str((await async_get_integration(hass, DOMAIN)).version)
    compiled: dict[str, Any] | None = None
    raw_config: dict[str, Any] | None = None

    overlay_result = await async_load_overlay(hass, entry)
    raw_overlay = overlay_result["overlay"]
    overlay_path = overlay_result["path"]
    custom_css = overlay_result["custom_css"]
    overlay_warnings = list(overlay_result["warnings"])
    eff_overlay = effective_overlay_for_entry(entry, raw_overlay)
    explicit_theme = explicit_entry_theme(entry)
    matched_rules: list[str] = []
    unmatched_rules: list[str] = []

    if dashboard_id:
        url_path = dashboard_url_path(dashboard_id)
        base_theme = explicit_theme or DEFAULT_THEME
        try:
            loaded_config = await async_load_lovelace_dashboard(hass, url_path, force=False)
            loaded_compiled = compile_lovelace_dashboard(loaded_config, state_getter=hass.states.get, theme=base_theme)
            loaded_compiled = apply_overlay(loaded_compiled, eff_overlay)
            overlay_theme = eff_overlay.get("theme") if isinstance(eff_overlay, dict) else None
            resolved_theme = explicit_theme or (
                loaded_compiled["layout"]["theme"]
                if isinstance(loaded_compiled.get("layout"), dict)
                else (overlay_theme if overlay_theme in THEMES else base_theme)
            )
            theme = await async_load_theme(hass, resolved_theme)
            layout = compiled_layout_or_empty(loaded_compiled, resolved_theme)
        except Exception as err:
            _LOGGER.warning(
                "Could not load or compile bound dashboard %r for %s (%s); falling back to disk/area layout",
                dashboard_id,
                entry.title,
                err,
            )
            layout, theme = await async_load_layout(hass, entry)
            layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
                layout, eff_overlay, explicit_theme=explicit_theme
            )
            overlay_warnings.extend(extra_warnings)
            theme = await async_load_theme(hass, explicit_theme or layout["theme"])
        else:
            raw_config = loaded_config
            compiled = loaded_compiled
            matched_rules = list(loaded_compiled.get("matched_rules", ()))
            unmatched_rules = list(loaded_compiled.get("unmatched_rules", ()))
    else:
        layout, theme = await async_load_layout(hass, entry)
        layout, matched_rules, unmatched_rules, extra_warnings = apply_overlay_to_standalone_layout(
            layout, eff_overlay, explicit_theme=explicit_theme
        )
        overlay_warnings.extend(extra_warnings)
        theme = await async_load_theme(hass, explicit_theme or layout["theme"])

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
    )
    entry.runtime_data = panel
    entry.async_on_unload(panel.async_start())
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
