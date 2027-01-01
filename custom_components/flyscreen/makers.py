"""The panel's Configure dialog: the Home Assistant menu entry, and making a theme or character.

Themes and characters are ordinary packs under /config/flyscreen/, which the full editors can refine.
"""

import asyncio
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult, OptionsFlow
from homeassistant.helpers.selector import (
    BooleanSelector,
    ColorRGBSelector,
    IconSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)
from homeassistant.util import slugify

from .const import (
    CONF_CHARACTER,
    CONF_SIDEBAR_ADMIN_ONLY,
    CONF_SIDEBAR_ENABLED,
    CONF_SIDEBAR_ICON,
    CONF_SIDEBAR_TITLE,
    CONF_THEME,
    DEFAULT_SIDEBAR_ICON,
)
from .layout import LAYOUT_DIR
from .packs import CHARACTER, save_pack
from .panel import SIDEBAR_ICON_RE
from .preview import async_sync_sidebar_panel
from .services import async_reload_all_panel_packs, async_reload_all_panel_themes
from .themes import async_save_theme

_THEME_SCHEMA = vol.Schema(
    {
        vol.Required("name"): TextSelector(),
        vol.Required("base", default="minimal"): SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value="minimal", label="Minimal"),
                    SelectOptionDict(value="comic", label="Comic"),
                ]
            )
        ),
        vol.Required("background", default=[16, 21, 34]): ColorRGBSelector(),
        vol.Required("card", default=[29, 36, 54]): ColorRGBSelector(),
        vol.Required("text", default=[244, 241, 234]): ColorRGBSelector(),
        vol.Required("accent", default=[255, 184, 28]): ColorRGBSelector(),
    }
)
_CHARACTER_SCHEMA = vol.Schema(
    {
        vol.Required("name"): TextSelector(),
        vol.Required("accent", default=[47, 127, 209]): ColorRGBSelector(),
        vol.Required("title", default="{name}'s corner"): TextSelector(),
        vol.Required("empty", default="All done!"): TextSelector(),
        vol.Required("ranks", default="Beginner, Helper, Expert"): TextSelector(),
        vol.Required("cheers", default="Well done!, Great job!"): TextSelector(),
    }
)


<<<<<<< HEAD
_MENU_SCHEMA = vol.Schema(
    {
        vol.Required("enabled", default=False): BooleanSelector(),
        vol.Required("admin_only", default=True): BooleanSelector(),
        vol.Optional("title"): TextSelector(),
        vol.Optional("icon"): IconSelector(),
    }
)
=======
# Held from picking a free ID until its files exist, so two dialogs cannot pick the same one.
_SAVE_LOCK = asyncio.Lock()
>>>>>>> feat/make-theme-character


def _hex(rgb: list[int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _readable_on(rgb: list[int]) -> str:
    """Return black or white, whichever reads better on a colour."""
    red, green, blue = rgb
    return "#111111" if red * 299 + green * 587 + blue * 114 > 128000 else "#ffffff"


def _free_id(name: str, folder: Path, taken: list[str]) -> str:
    """Return a pack ID for a name that no pack, or file that failed to load, already uses."""
    stem = slugify(name, separator="-")[:56] or "custom"
    pack_id, number = stem, 2
    while pack_id in taken or any((folder / f"{pack_id}{suffix}").exists() for suffix in (".json", ".css")):
        pack_id, number = f"{stem}-{number}", number + 1
    return pack_id


def _theme_css(theme_id: str, values: dict[str, Any]) -> str:
    # [class] outranks the base theme's light-mode rules without needing !important.
    at = f"body.theme-{theme_id}[class]"
    background, card, text, accent = (_hex(values[key]) for key in ("background", "card", "text", "accent"))
    on = _readable_on(values["accent"])
    rules = (
        ([""], f"background: {background}; color: {text};"),
        (
            [".tile", ".chip", ".fs-card", ".view-nav-btn", ".pop-btn", ".pop-close", ".drawer-btn"],
            f"background: {card}; color: {text};",
        ),
        ([".tile .state"], f"color: {text};"),
        ([".section", ".view-nav", ".pop", ".drawer"], f"background: {background}; color: {text};"),
        ([".tile-icon"], "background: transparent; color: inherit;"),
        (
            [".tile.is-on", ".chip.is-on", ".view-nav-btn.is-active"],
            f"background: {accent}; border-color: {accent}; color: {on};",
        ),
        ([".tile.is-on .state"], f"color: {on};"),
    )
    return "\n".join(
        f"{', '.join(f'{at} {selector}'.rstrip() for selector in selectors)} {{ {body} }}" for selectors, body in rules
    )


def _words(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


class MakerFlow(OptionsFlow):
    """Makes a theme or character for this panel, or changes its entry in the Home Assistant menu."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask what to change."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        return self.async_show_menu(step_id="init", menu_options=["theme", "character", "menu"])

    async def async_step_theme(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Make a theme from a name, a starting point and four colours."""
        errors: dict[str, str] = {}
        if user_input is not None and not user_input["name"].strip():
            errors["name"] = "empty_name"
        elif user_input is not None:
            panel = self.config_entry.runtime_data
            folder = Path(self.hass.config.path(LAYOUT_DIR, "themes"))
            name = user_input["name"].strip()
            try:
                async with _SAVE_LOCK:
                    theme_id = await self.hass.async_add_executor_job(_free_id, name, folder, panel.available_theme_ids)
                    await async_save_theme(
                        self.hass, theme_id, name=name, base=user_input["base"], css=_theme_css(theme_id, user_input)
                    )
            except vol.Invalid, OSError:
                errors["base"] = "save_failed"
            else:
                await async_reload_all_panel_themes(self.hass)
                return self._use(CONF_THEME, theme_id)
        return self.async_show_form(
            step_id="theme",
            data_schema=self.add_suggested_values_to_schema(_THEME_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_character(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Make a character from a name, a colour and its words."""
        errors: dict[str, str] = {}
        if user_input is not None and not user_input["name"].strip():
            errors["name"] = "empty_name"
        elif user_input is not None:
            panel = self.config_entry.runtime_data
            base_dir = Path(self.hass.config.path(LAYOUT_DIR))
            name = user_input["name"].strip()
            accent = _hex(user_input["accent"])
            data = {
                "accent": accent,
                "words": {"title": user_input["title"], "empty": user_input["empty"]},
                "ranks": _words(user_input["ranks"]),
                "celebrations": _words(user_input["cheers"]),
            }
            try:
                async with _SAVE_LOCK:
                    pack_id = await self.hass.async_add_executor_job(
                        _free_id, name, base_dir / CHARACTER.plural, panel.character_options
                    )
                    at = f"body .character-{pack_id}"
                    css = (
                        f"{at} .fs-title, {at} .section-heading {{ color: {accent}; }}\n"
                        f"{at} .tile.is-on {{ border-color: {accent}; }}\n"
                        f"{at} .fs-bar-fill {{ background: {accent}; }}"
                    )
                    await self.hass.async_add_executor_job(
                        lambda: save_pack(base_dir, CHARACTER, pack_id, name=name, css=css, data=data)
                    )
            except vol.Invalid, OSError:
                errors["base"] = "save_failed"
            else:
                await async_reload_all_panel_packs(self.hass)
                return self._use(CONF_CHARACTER, pack_id)
        return self.async_show_form(
            step_id="character",
            description_placeholders={"placeholder": "{name}"},
            data_schema=self.add_suggested_values_to_schema(_CHARACTER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_menu(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show or hide the panel in Home Assistant's left menu."""
        errors: dict[str, str] = {}
        if user_input is not None:
            icon = user_input.get("icon") or DEFAULT_SIDEBAR_ICON
            title = (user_input.get("title") or "").strip()
            if not SIDEBAR_ICON_RE.fullmatch(icon) or len(title) > 40:
                errors["base"] = "menu_invalid"
            else:
                options = {
                    **self.config_entry.options,
                    CONF_SIDEBAR_ENABLED: user_input["enabled"],
                    CONF_SIDEBAR_ADMIN_ONLY: user_input["admin_only"],
                    CONF_SIDEBAR_TITLE: title,
                    CONF_SIDEBAR_ICON: icon,
                }
                self.hass.config_entries.async_update_entry(self.config_entry, options=options)
                await async_sync_sidebar_panel(self.hass, self.config_entry)
                return self.async_create_entry(data=options)
        sidebar = self.config_entry.runtime_data.sidebar_config
        return self.async_show_form(
            step_id="menu",
            data_schema=self.add_suggested_values_to_schema(_MENU_SCHEMA, user_input or sidebar),
            errors=errors,
        )

    def _use(self, setting: str, value: str) -> ConfigFlowResult:
        """Apply what was made to this panel and close the dialog."""
        self.config_entry.runtime_data.async_update_settings(**{setting: value})
        return self.async_create_entry(data=dict(self.config_entry.options))
