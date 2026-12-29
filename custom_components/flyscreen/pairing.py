"""Hands a panel its key, using the code shown on its screen."""

import json
from hashlib import sha256
from http import HTTPStatus
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url
from yarl import URL

from .const import PANEL_PORT, PROTOCOL

# The panel tries several addresses before it answers.
TIMEOUT = aiohttp.ClientTimeout(total=30, connect=5)
MAX_ANSWER_BYTES = 4096
REFUSALS = {
    "wrong_code",
    "too_many_attempts",
    "cannot_reach_ha",
    "unsupported_protocol",
}

_TEXT = vol.All(str, vol.Length(min=1, max=100))
_ANSWER = vol.Schema(
    {
        vol.Required("protocol"): PROTOCOL,
        vol.Required("id"): vol.All(str, vol.Match(r"^[A-Za-z0-9-]{8,64}$")),
        vol.Required("name"): _TEXT,
        vol.Required("model"): _TEXT,
        vol.Required("app_version"): _TEXT,
    },
    extra=vol.REMOVE_EXTRA,
)


class PairingError(Exception):
    """Pairing did not succeed; `reason` is a translation key for the form."""

    def __init__(self, reason: str) -> None:
        """Keep the reason for the form."""
        super().__init__(reason)
        self.reason = reason


def hash_key(key: str) -> str:
    """Return the form in which a panel key is stored, so the config file never holds the key."""
    return sha256(key.encode()).hexdigest()


def _own_urls(hass: HomeAssistant) -> list[str]:
    """Return the local address Home Assistant believes it has, if any.

    In a container on a bridge network this can be an address the panel cannot
    reach, which is why the panel also tries the address the request came from.
    """
    try:
        return [get_url(hass, allow_external=False, allow_cloud=False)]
    except NoURLAvailableError:
        return []


async def async_pair(hass: HomeAssistant, host: str, code: str, key: str, url: str | None = None) -> dict[str, Any]:
    """Send a panel its key and return how it describes itself.

    `url` replaces the detected Home Assistant address. Raises PairingError when
    the panel cannot be reached, refuses, or gives an unusable answer.
    """
    try:
        target = URL.build(scheme="http", host=host, port=PANEL_PORT, path="/pair")
    except ValueError as err:
        raise PairingError("cannot_connect") from err
    body = {
        "protocol": PROTOCOL,
        "code": code,
        "key": key,
        "urls": [url] if url else _own_urls(hass),
        "port": hass.http.server_port,
    }
    try:
        async with async_get_clientsession(hass).post(
            target, json=body, timeout=TIMEOUT, allow_redirects=False
        ) as response:
            status = response.status
            raw = await response.content.read(MAX_ANSWER_BYTES)
    except (TimeoutError, aiohttp.ClientError, ValueError) as err:
        raise PairingError("cannot_connect") from err
    try:
        answer = json.loads(raw)
        if status == HTTPStatus.OK:
            return _ANSWER(answer)
        reason = answer["error"]
    except (ValueError, KeyError, TypeError, vol.Invalid) as err:
        raise PairingError("not_a_panel") from err
    raise PairingError(reason if reason in REFUSALS else "not_a_panel")
