"""Adds a panel from the code and address on its screen."""

import secrets
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_CODE, CONF_HOST, CONF_URL
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_KEY_HASH, CONF_LIGHT, DATA_PAIRING, DOMAIN
from .http import async_serve_page
from .pairing import PairingError, async_pair, hash_key

PAIR_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): TextSelector(),
        vol.Required(CONF_CODE): TextSelector(),
        vol.Required(CONF_LIGHT): EntitySelector(EntitySelectorConfig(domain="light")),
    }
)
ADDRESS_SCHEMA = vol.Schema({vol.Required(CONF_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL))})


class FlyscreenConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pairs one panel per entry."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with nothing entered."""
        self._entered: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the panel's address, its code and the light to show."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._entered = {
                **user_input,
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_CODE: "".join(user_input[CONF_CODE].split()),
            }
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
        except BaseException:
            pairing.discard(hash_key(key))
            raise
        data = {
            CONF_HOST: self._entered[CONF_HOST],
            CONF_KEY_HASH: hash_key(key),
            CONF_LIGHT: self._entered[CONF_LIGHT],
            "model": panel["model"],
            "app_version": panel["app_version"],
        }
        await self.async_set_unique_id(panel["id"], raise_on_progress=False)
        self._abort_if_unique_id_configured(updates=data, error="paired_again")
        return self.async_create_entry(title=panel["name"], data=data)
