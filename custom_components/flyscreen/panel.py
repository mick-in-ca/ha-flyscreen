"""One paired panel: its layout, live connections and what it reports."""

import asyncio
import logging
import math
from collections import deque
from collections.abc import Callable
from typing import Any

from aiohttp import web
from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from .const import CONF_LIGHT, TIMING_KINDS

_LOGGER = logging.getLogger(__name__)

MAX_SAMPLES = 200
MAX_READINGS = 32
MAX_QUEUED = 100


def percentile(samples: list[float], percent: int) -> float:
    """Return the nearest-rank percentile of a non-empty list."""
    return sorted(samples)[max(0, math.ceil(len(samples) * percent / 100) - 1)]


def describe(state: State | None) -> dict[str, Any]:
    """Return what the page needs to draw a state."""
    if state is None:
        return {"state": STATE_UNAVAILABLE}
    drawn: dict[str, Any] = {"state": state.state}
    if (brightness := state.attributes.get(ATTR_BRIGHTNESS)) is not None:
        drawn["brightness"] = max(1, round(brightness / 255 * 100))
    return drawn


class Connection:
    """One open page. Messages are queued so a slow panel cannot hold up Home Assistant."""

    def __init__(self, socket: web.WebSocketResponse) -> None:
        """Wrap a socket that has already said hello."""
        self.socket = socket
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(MAX_QUEUED)

    @callback
    def send(self, message: dict[str, Any]) -> None:
        """Queue a message, or give up on a page that has stopped reading."""
        try:
            self._queue.put_nowait(message)
        except asyncio.QueueFull:
            self.close()

    @callback
    def close(self) -> None:
        """End the connection, dropping whatever is still queued."""
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)

    async def async_write(self) -> None:
        """Send queued messages until the connection is closed."""
        try:
            while (message := await self._queue.get()) is not None:
                await self.socket.send_json(message)
        except ConnectionError:
            _LOGGER.debug("Panel went away while sending")
        await self.socket.close()


class Panel:
    """What one panel may see and do, and its latest measurements."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Prepare the panel described by a config entry."""
        self.hass = hass
        self.entry = entry
        light = entry.data[CONF_LIGHT]
        self.entities = [light]
        self.info: dict[str, str] = {}
        self.readings: dict[str, dict[str, Any]] = {}
        self.timings: dict[str, deque[float]] = {kind: deque(maxlen=MAX_SAMPLES) for kind in TIMING_KINDS}
        self._connections: set[Connection] = set()
        self._listeners: set[CALLBACK_TYPE] = set()

    @property
    def connected(self) -> bool:
        """Whether a page is open."""
        return bool(self._connections)

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Follow the panel's entities. Returns a function that stops."""
        return async_track_state_change_event(self.hass, self.entities, self._async_state_changed)

    @callback
    def async_listen(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        """Call `listener` whenever a report or the connection changes. Returns a function that stops."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _async_notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        message = {
            "type": "state",
            "entity": event.data["entity_id"],
            "state": describe(event.data["new_state"]),
        }
        for connection in self._connections:
            connection.send(message)

    @callback
    def async_connect(self, connection: Connection) -> None:
        """Add a page and send it everything it needs to draw."""
        connection.send({"type": "welcome", "layout": self._layout(), "states": self._states()})
        self._connections.add(connection)
        self._async_notify()

    @callback
    def async_disconnect(self, connection: Connection) -> None:
        """Forget a page that has closed."""
        self._connections.discard(connection)
        self._async_notify()

    @callback
    def async_disconnect_all(self) -> None:
        """Close every page."""
        for connection in self._connections:
            connection.close()

    def _layout(self) -> dict[str, Any]:
        tiles = []
        for entity in self.entities:
            state = self.hass.states.get(entity)
            name = state.name if state else entity
            tiles.append({"entity": entity, "type": "light", "name": name})
        return {"version": 1, "tiles": tiles}

    def _states(self) -> dict[str, Any]:
        return {entity: describe(self.hass.states.get(entity)) for entity in self.entities}

    async def async_set(self, entity: str, state: str) -> bool:
        """Switch one of this panel's entities on or off. Returns whether it worked.

        Entities outside the panel are refused, because the panel key is weaker
        than a login.
        """
        if entity not in self.entities or state not in (STATE_ON, STATE_OFF):
            return False
        try:
            await self.hass.services.async_call(
                entity.partition(".")[0],
                f"turn_{state}",
                {ATTR_ENTITY_ID: entity},
                blocking=True,
                context=Context(),
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Panel %s could not set %s: %s", self.entry.title, entity, err)
            return False
        return True

    @callback
    def async_add_timing(self, kind: str, ms: float) -> None:
        """Keep a speed measurement."""
        self.timings[kind].append(ms)
        self._async_notify()

    @callback
    def async_set_device(self, info: dict[str, str], readings: dict[str, dict[str, Any]]) -> None:
        """Keep what the tablet says about itself, ignoring sensors beyond a sane number."""
        self.info = info
        for key, reading in readings.items():
            if key in self.readings or len(self.readings) < MAX_READINGS:
                self.readings[key] = reading
        self._async_notify()
