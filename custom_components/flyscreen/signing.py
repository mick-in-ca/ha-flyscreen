"""Signed addresses for the files a tablet fetches without a Home Assistant login."""

import time
from datetime import timedelta
from typing import Any

from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

SIGNATURE_LIFETIME = timedelta(days=7)
_CACHE: HassKey[dict[str, tuple[str, float]]] = HassKey(f"{DOMAIN}_signed_paths")


@callback
def async_signed(hass: HomeAssistant, path: str) -> str:
    """Return path with a signature that lets an anonymous GET of exactly this path through.

    The same address is handed out until half its lifetime has passed, so tablets keep their
    cached copy. Signatures die when Home Assistant restarts; reconnecting pages get new ones.
    """
    cache = hass.data.setdefault(_CACHE, {})
    url, expires = cache.get(path, ("", 0.0))
    if expires - time.time() < SIGNATURE_LIFETIME.total_seconds() / 2:
        url = async_sign_path(hass, path, SIGNATURE_LIFETIME, use_content_user=True)
        cache[path] = (url, time.time() + SIGNATURE_LIFETIME.total_seconds())
    return url


@callback
def sign_slots(hass: HomeAssistant, slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return art slots with each filled slot's address signed, ready to show or fetch."""
    return [{**slot, "url": async_signed(hass, slot["url"])} if slot.get("url") else slot for slot in slots]
