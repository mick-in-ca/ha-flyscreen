"""Custom pages added through Home Assistant's own dialogs, kept as config subentries of a panel."""

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigSubentryFlow, SubentryFlowResult
from homeassistant.helpers.selector import (
    ColorRGBSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.util import slugify

from .const import MAX_CUSTOM_PAGES, SUBENTRY_CUSTOM_PAGE
from .overlay import CUSTOM_PAGE_SCHEMA, async_list_installed_page_types
from .packs import CHARACTER, async_load_catalog

_ANY_TOGGLE_DOMAINS = ["input_boolean", "switch", "light"]


def subentry_custom_pages(entry: ConfigEntry) -> list[dict[str, Any]]:
    """Return the panel's dialog-made pages in the shape of overlay `custom_pages`."""
    return [
        {**subentry.data, "title": subentry.title}
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_CUSTOM_PAGE
    ]


def _toggle_domains(services: list[str]) -> list[str]:
    """Return the entity domains a toggles field offers, from the services the page type calls."""
    domains = list(dict.fromkeys(service.split(".")[0] for service in services))
    return _ANY_TOGGLE_DOMAINS if not domains or "homeassistant" in domains else domains


def _dropdown(options: list[SelectOptionDict]) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN))


def _toggle_entities(settings: list[dict[str, Any]], config: dict[str, Any]) -> list[str]:
    """Return the entities a config's toggle lists name."""
    return [
        item["entity"]
        for setting in settings
        if setting["type"] == "toggles"
        for item in config.get(setting["key"], [])
    ]


class CustomPageFlow(ConfigSubentryFlow):
    """Adds or changes one custom page, drawing the form the page type's manifest declares.

    The field labels come from the page type, so they are used as the schema keys: Home Assistant
    shows a key it has no translation for as it is.
    """

    _page_type: dict[str, Any]

    async def _installed(self) -> dict[str, dict[str, Any]]:
        return {page_type["name"]: page_type for page_type in await async_list_installed_page_types(self.hass)}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Ask which installed page type the new page shows."""
        installed = await self._installed()
        if not installed:
            return self.async_abort(reason="no_page_types")
        if len(subentry_custom_pages(self._get_entry())) >= MAX_CUSTOM_PAGES:
            return self.async_abort(reason="too_many_pages")
        if user_input is not None:
            self._page_type = installed[user_input["page_type"]]
            return await self.async_step_settings()
        options = [
            SelectOptionDict(value=name, label=(page_type["manifest"] or {}).get("name") or name)
            for name, page_type in installed.items()
        ]
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("page_type"): _dropdown(options)})
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change an existing page; its page type stays the same."""
        installed = await self._installed()
        name = self._get_reconfigure_subentry().data["page_type"]
        if name not in installed:
            return self.async_abort(reason="page_type_missing")
        self._page_type = installed[name]
        return await self.async_step_settings()

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Name the page and fill in what the page type asks for.

        A new page is allowed what the page type's manifest declares plus the entities picked here.
        A changed page keeps its services, so it is never widened behind the admin's back.
        """
        manifest = self._page_type["manifest"] or {}
        settings = manifest.get("settings", [])
        old = self._get_reconfigure_subentry() if self.source == "reconfigure" else None
        old_config = dict(old.data["config"]) if old else {}
        services = old.data["allow"]["services"] if old else manifest.get("services", [])

        errors: dict[str, str] = {}
        if user_input is not None:
            config = {
                setting["key"]: value
                for setting in settings
                if (value := self._stored(setting, user_input.get(setting["label"]))) not in (None, "", [])
            }
            title = user_input["title"].strip() or manifest.get("name") or self._page_type["name"]
            if old:
                dropped = set(_toggle_entities(settings, old_config))
                entities = [eid for eid in old.data["allow"]["entities"] if eid not in dropped]
            else:
                entities = list(manifest.get("entities", []))
            entities += _toggle_entities(settings, config)
            data = {
                "page_type": self._page_type["name"],
                "path": old.data["path"] if old else self._free_path(title),
                "config": config,
                "allow": {"entities": list(dict.fromkeys(entities)), "services": list(services)},
            }
            try:
                # The limits YAML pages are held to apply to these too.
                CUSTOM_PAGE_SCHEMA({**data, "title": title})
            except vol.Invalid:
                errors["base"] = "invalid_page"
            else:
                if old:
                    return self.async_update_and_abort(self._get_entry(), old, title=title, data=data)
                return self.async_create_entry(title=title, data=data)

        characters = await async_load_catalog(self.hass, CHARACTER)
        schema: dict[Any, Any] = {vol.Required("title"): TextSelector()}
        suggested = {"title": old.title if old else manifest.get("name") or self._page_type["name"]}
        for setting in settings:
            label, kind = setting["label"], setting["type"]
            current = old_config.get(setting["key"])
            if kind == "toggles":
                field = EntitySelector(EntitySelectorConfig(domain=_toggle_domains(services), multiple=True))
                current = [item["entity"] for item in current or []]
            elif kind == "character":
                field = _dropdown([SelectOptionDict(value=key, label=pack["name"]) for key, pack in characters.items()])
            elif kind == "select":
                field = _dropdown([SelectOptionDict(**option) for option in setting["options"]])
            elif kind == "color":
                field = ColorRGBSelector()
                current = [int(current[i : i + 2], 16) for i in (1, 3, 5)] if current else None
            else:
                field = TextSelector()
            schema[vol.Optional(label)] = field
            if current:
                suggested[label] = current
        # After a rejected save, keep what was typed.
        suggested.update(user_input or {})
        access = [*services, *manifest.get("entities", [])]
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(schema), suggested),
            errors=errors,
            description_placeholders={"access": ", ".join(access) or "nothing on its own"},
        )

    def _stored(self, setting: dict[str, Any], value: Any) -> Any:
        """Convert a selector's value to what the page type's config holds."""
        if value is None:
            return None
        if setting["type"] == "toggles":
            states = self.hass.states
            return [{"entity": eid, "label": state.name if (state := states.get(eid)) else eid} for eid in value]
        if setting["type"] == "color":
            return "#{:02x}{:02x}{:02x}".format(*value)
        return value.strip()

    def _free_path(self, title: str) -> str:
        """Return a page path no other dialog-made page uses."""
        taken = {view["path"] for view in subentry_custom_pages(self._get_entry())}
        stem = slugify(title)[:56] or "page"
        path, number = stem, 2
        while path in taken:
            path, number = f"{stem}-{number}", number + 1
        return path
