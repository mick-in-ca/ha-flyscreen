"""Adds a panel from the code and address on its screen."""

import ipaddress
import re
import secrets
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, ConfigSubentryFlow, OptionsFlow
from homeassistant.const import CONF_CODE, CONF_HOST, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import CONF_KEY_HASH, CONF_LIGHT, DATA_PAIRING, DOMAIN, SUBENTRY_WIDGET_PAGE
from .http import async_serve_page
from .makers import MakerFlow
from .pairing import PairingError, async_pair, hash_key
from .widget_pages import WidgetPageFlow

_PANEL_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")

PAIR_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): TextSelector(),
        vol.Required(CONF_CODE): TextSelector(),
        vol.Optional(CONF_LIGHT): EntitySelector(EntitySelectorConfig(domain="light")),
    }
)
ZEROCONF_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CODE): TextSelector(),
        vol.Optional(CONF_LIGHT): EntitySelector(EntitySelectorConfig(domain="light")),
    }
)
ADDRESS_SCHEMA = vol.Schema({vol.Required(CONF_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL))})


class FlyscreenConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pairs one panel per entry."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with nothing entered."""
        self._entered: dict[str, Any] = {}
        self._discovered_host: str | None = None
        self._discovered_name: str = "Flyscreen panel"
        self._discovered_id: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Open the theme and character maker from the panel's Configure button."""
        return MakerFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        """Offer "Add widget page" on each panel."""
        return {SUBENTRY_WIDGET_PAGE: WidgetPageFlow}

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """Handle a panel discovered over Zeroconf on the local network."""
        try:
            ip = ipaddress.ip_address(str(discovery_info.ip_address))
        except ValueError:
            return self.async_abort(reason="invalid_discovery_info")
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            return self.async_abort(reason="invalid_discovery_info")
        host = str(ip)
        props = discovery_info.properties or {}
        raw_id = str(props.get("id", "")).strip()
        if raw_id and _PANEL_ID_RE.match(raw_id):
            await self.async_set_unique_id(raw_id)
            # Do not rewrite CONF_HOST from unauthenticated mDNS announcements.
            self._abort_if_unique_id_configured()
            self._discovered_id = raw_id
        else:
            self._discovered_id = None
        raw_name = str(props.get("name", "")).strip() or discovery_info.name.removesuffix("._flyscreen._tcp.local.")
        name = (raw_name.strip() or host)[:80]
        self._discovered_host = host
        self._discovered_name = name
        self.context["title_placeholders"] = {"name": name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask only for the code (and optional light) when a panel was discovered."""
        if self._discovered_host is None:
            return self.async_abort(reason="invalid_discovery_info")
        errors: dict[str, str] = {}
        if user_input is not None:
            self._entered = {
                CONF_HOST: self._discovered_host,
                CONF_CODE: "".join(user_input[CONF_CODE].split()),
            }
            if user_input.get(CONF_LIGHT):
                self._entered[CONF_LIGHT] = user_input[CONF_LIGHT]
            try:
                return await self._pair()
            except PairingError as err:
                if err.reason == "cannot_reach_ha":
                    return await self.async_step_address()
                errors["base"] = err.reason
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=self.add_suggested_values_to_schema(ZEROCONF_SCHEMA, user_input),
            description_placeholders={"name": self._discovered_name, "host": self._discovered_host},
            errors=errors,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the panel's address, its code and an optional light to show."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._entered = {
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_CODE: "".join(user_input[CONF_CODE].split()),
            }
            if user_input.get(CONF_LIGHT):
                self._entered[CONF_LIGHT] = user_input[CONF_LIGHT]
            try:
                return await self._pair()
            except PairingError as err:
                if err.reason == "cannot_reach_ha":
                    return await self.async_step_address()
                errors["base"] = err.reason
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(PAIR_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_address(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask how the panel can reach Home Assistant, when it could not work that out."""
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_URL].strip().rstrip("/")
            if not url.startswith(("http://", "https://")):
                errors["base"] = "invalid_url"
            else:
                try:
                    return await self._pair(url)
                except PairingError as err:
                    errors["base"] = err.reason
        return self.async_show_form(
            step_id="address",
            data_schema=self.add_suggested_values_to_schema(ADDRESS_SCHEMA, user_input),
            errors=errors,
        )

    async def _pair(self, url: str | None = None) -> ConfigFlowResult:
        """Pair with a fresh key, then add the panel or renew the one already added.

        Raises PairingError when the panel refuses or cannot be reached.
        """
        key = secrets.token_urlsafe(32)
        await async_serve_page(self.hass)
        pairing = self.hass.data[DATA_PAIRING]
        pairing.add(hash_key(key))
        try:
            panel = await async_pair(self.hass, self._entered[CONF_HOST], self._entered[CONF_CODE], key, url)
            if self._discovered_id is not None and panel["id"] != self._discovered_id:
                raise PairingError("not_a_panel")
        except BaseException:
            pairing.discard(hash_key(key))
            raise
        data: dict[str, Any] = {
            CONF_HOST: self._entered[CONF_HOST],
            CONF_KEY_HASH: hash_key(key),
            "model": panel["model"],
            "app_version": panel["app_version"],
        }
        if self._entered.get(CONF_LIGHT):
            data[CONF_LIGHT] = self._entered[CONF_LIGHT]
        await self.async_set_unique_id(panel["id"], raise_on_progress=False)
        self._abort_if_unique_id_configured(updates=data, error="paired_again")
        return self.async_create_entry(title=panel["name"], data=data)
