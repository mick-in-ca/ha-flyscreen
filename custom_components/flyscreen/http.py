"""The page, and the connection it uses instead of a Home Assistant login."""

import asyncio
import logging
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from aiohttp import WSMsgType, web
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView
from homeassistant.loader import async_get_integration
from homeassistant.util.hass_dict import HassKey

from .art import read_art
from .const import CONF_KEY_HASH, DATA_PAIRING, DOMAIN, PROTOCOL, TIMING_KINDS
from .overlay import WIDGET_NAME_RE
from .pairing import hash_key
from .panel import Connection, Panel
from .themes import THEME_NAME_RE, valid_theme_id

if TYPE_CHECKING:
    from . import FlyscreenConfigEntry

_LOGGER = logging.getLogger(__name__)

HELLO_TIMEOUT = 10
HEARTBEAT = 30
MAX_MESSAGE_BYTES = 16 * 1024
MAX_INFLIGHT_WIDGET_CALLS = 8
_SERVE_LOCK: HassKey[asyncio.Lock] = HassKey("flyscreen_serve_lock")
ALLOWED_ACTIONS = (
    "turn_on",
    "turn_off",
    "open_cover",
    "close_cover",
    "stop_cover",
    "set_temperature",
    "set_hvac_mode",
    "set_value",
    "start",
    "cancel",
    "tap_action",
)


def strict_int(value: Any) -> int:
    """Return an integer unchanged. Raises vol.Invalid for anything else, including true and false."""
    if type(value) is not int:
        raise vol.Invalid("expected an integer")
    return value


def strict_number(value: Any) -> float:
    """Return a number unchanged. Raises vol.Invalid for anything else, including true and false."""
    if type(value) not in (int, float):
        raise vol.Invalid("expected a number")
    return value


def _validate_set(message: dict[str, Any]) -> dict[str, Any]:
    if "state" not in message and "action" not in message:
        raise vol.Invalid("expected state or action")
    return message


def _validate_metrics(message: dict[str, Any]) -> dict[str, Any]:
    if "slow_frames" not in message and "memory_mb" not in message and "viewport" not in message:
        raise vol.Invalid("expected at least one metric")
    return message


_TEXT = vol.All(str, vol.Length(max=100))
_NUMBER = vol.All(strict_number, vol.Range(min=-1e9, max=1e9))
_HELLO = vol.Schema(
    {
        vol.Required("type"): "hello",
        vol.Required("protocol"): strict_int,
        vol.Required("key"): vol.All(str, vol.Length(max=200)),
    },
    extra=vol.REMOVE_EXTRA,
)
_SET = vol.All(
    vol.Schema(
        {
            vol.Required("type"): "set",
            vol.Required("id"): strict_int,
            vol.Required("entity"): str,
            vol.Optional("state"): vol.In((STATE_ON, STATE_OFF)),
            vol.Optional("action"): vol.In(ALLOWED_ACTIONS),
            vol.Optional("brightness_pct"): vol.All(strict_int, vol.Range(min=1, max=100)),
            vol.Optional("temperature"): vol.All(strict_number, vol.Range(min=-50, max=150)),
            vol.Optional("hvac_mode"): _TEXT,
            vol.Optional("value"): _NUMBER,
        }
    ),
    _validate_set,
)
_TIMING = vol.Schema(
    {
        vol.Required("type"): "timing",
        vol.Required("kind"): vol.In(TIMING_KINDS),
        vol.Required("ms"): vol.All(strict_number, vol.Range(min=0, max=600_000)),
        vol.Optional("theme"): valid_theme_id,
        vol.Optional("layout_version"): vol.All(strict_int, vol.Range(min=1, max=10_000)),
    }
)
_METRICS = vol.All(
    vol.Schema(
        {
            vol.Required("type"): "metrics",
            vol.Optional("slow_frames"): vol.All(strict_int, vol.Range(min=0, max=100_000)),
            vol.Optional("memory_mb"): vol.All(strict_number, vol.Range(min=0, max=16_384)),
            vol.Optional("viewport"): vol.Schema(
                {
                    vol.Required("width"): vol.All(strict_int, vol.Range(min=100, max=10_000)),
                    vol.Required("height"): vol.All(strict_int, vol.Range(min=100, max=10_000)),
                }
            ),
        }
    ),
    _validate_metrics,
)
_DEVICE = vol.Schema(
    {
        vol.Required("type"): "device",
        vol.Required("info"): vol.Schema({vol.In(("app_version", "webview", "os_version")): _TEXT}),
        vol.Required("readings"): {
            vol.All(str, vol.Match(r"^[a-z0-9_]{1,50}$")): {
                vol.Required("name"): vol.All(_TEXT, vol.Length(min=1)),
                vol.Required("value"): _NUMBER,
                vol.Optional("unit"): vol.All(str, vol.Length(max=10)),
            }
        },
    }
)
_WIDGET_CALL = vol.Schema(
    {
        vol.Required("type"): "widget_call",
        vol.Required("id"): strict_int,
        vol.Required("widget"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Required("domain"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Required("service"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("data", default=dict): dict,
    }
)


class PageView(HomeAssistantView):
    """The page itself. It holds nothing private, so it needs no login."""

    url = "/flyscreen/"
    name = "flyscreen:page"
    requires_auth = False

    def __init__(self, page: str) -> None:
        """Serve this HTML."""
        self._page = page

    async def get(self, request: web.Request) -> web.Response:
        """Return the page, always checked for a newer version."""
        return web.Response(
            text=self._page,
            content_type="text/html",
            headers={"Cache-Control": "no-cache"},
        )


class WidgetScriptView(HomeAssistantView):
    """Serve validated JS strictly for widgets actively enabled on a loaded panel."""

    url = "/flyscreen/widgets/{name}.js"
    name = "flyscreen:widget_script"
    requires_auth = False

    async def get(self, request: web.Request, name: str) -> web.Response:
        """Return enabled widget JS (newest loaded revision across panels), or 404."""
        if not WIDGET_NAME_RE.fullmatch(name):
            return web.Response(status=404, text="Not found")
        hass = request.app[KEY_HASS]
        best_rev = -1
        best_script: str | None = None
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            panel = getattr(entry, "runtime_data", None)
            if panel is None:
                continue
            info = panel.widget_script_info(name)
            if info is not None and info[0] > best_rev:
                best_rev, best_script = info
        if best_script is not None:
            return web.Response(
                text=best_script,
                content_type="application/javascript",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        return web.Response(status=404, text="Not found")


class ArtView(HomeAssistantView):
    """Serve uploaded artwork.

    Unauthenticated on purpose: the kiosk page has no Home Assistant login. Anyone who can reach
    Home Assistant and guess a pack and slot can see that image, so art must not be private.
    """

    url = "/flyscreen/art/{pack}/{filename}"
    name = "flyscreen:art"
    requires_auth = False

    async def get(self, request: web.Request, pack: str, filename: str) -> web.Response:
        """Return one stored PNG, JPEG or WebP image, or 404."""
        hass = request.app[KEY_HASS]
        image = await hass.async_add_executor_job(read_art, Path(hass.config.path(DOMAIN)), pack, filename)
        if image is None:
            return web.Response(status=404, text="Not found")
        # Only a URL carrying the content hash is safe to cache; a pasted bare one must revalidate.
        cache = "public, max-age=31536000" if "v" in request.query else "no-cache"
        return web.Response(
            body=image[0],
            content_type=image[1],
            headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"},
        )


class ThemeCssView(HomeAssistantView):
    """Serve validated CSS strictly for user-installed custom themes in a loaded panel catalog.

    Unauthenticated on purpose: the kiosk page has no Home Assistant login. Anyone who can reach
    Home Assistant and guess a slug can read that theme, so theme CSS must not hold secrets.
    """

    url = "/flyscreen/themes/{name}.css"
    name = "flyscreen:theme_css"
    requires_auth = False

    async def get(self, request: web.Request, name: str) -> web.Response:
        """Return validated custom theme CSS for local drawer switching, or 404."""
        if not THEME_NAME_RE.fullmatch(name):
            return web.Response(status=404, text="Not found")
        hass = request.app[KEY_HASS]
        best_rev = -1
        best_css: str | None = None
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            panel = getattr(entry, "runtime_data", None)
            if panel is None:
                continue
            info = panel.custom_theme_css_info(name)
            if info is not None and info[0] > best_rev:
                best_rev, best_css = info
        if best_css is not None:
            return web.Response(
                text=best_css,
                content_type="text/css",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        return web.Response(status=404, text="Not found")


async def async_serve_page(hass: HomeAssistant) -> None:
    """Start serving the page and its connection, once.

    Pairing calls this too, because Home Assistant only sets the integration up
    after the first panel is added, and a panel opens the page before it accepts.
    """
    async with hass.data.setdefault(_SERVE_LOCK, asyncio.Lock()):
        if DATA_PAIRING in hass.data:
            return
        version = str((await async_get_integration(hass, DOMAIN)).version)
        frontend = Path(__file__).parent / "frontend"
        page = await hass.async_add_executor_job((frontend / "index.html").read_text)
        asset_hash = await hass.async_add_executor_job(
            lambda: sha256(
                (frontend / "panel.css").read_bytes()
                + (frontend / "icons.js").read_bytes()
                + (frontend / "panel.js").read_bytes()
            ).hexdigest()[:8]
        )
        await hass.http.async_register_static_paths(
            [StaticPathConfig(f"/flyscreen/static/{version}", str(frontend), True)]
        )
        rendered = page.replace("{{version}}", version).replace("{{asset_hash}}", asset_hash)
        hass.http.register_view(PageView(rendered))
        hass.http.register_view(WidgetScriptView())
        hass.http.register_view(ThemeCssView())
        hass.http.register_view(ArtView())
        hass.http.register_view(PanelSocketView())
        hass.data[DATA_PAIRING] = set()


def _find_entry(hass: HomeAssistant, key: str) -> FlyscreenConfigEntry | None:
    """Return the panel this key belongs to, loaded or not."""
    hashed = hash_key(key)
    for entry in hass.config_entries.async_entries(DOMAIN):
        if compare_digest(entry.data[CONF_KEY_HASH], hashed):
            return entry
    return None


class PanelSocketView(HomeAssistantView):
    """Live states and commands for one panel, unlocked by its key."""

    url = "/api/flyscreen/ws"
    name = "api:flyscreen:ws"
    requires_auth = False

    async def get(self, request: web.Request) -> web.WebSocketResponse:
        """Run one connection until either side closes it."""
        hass = request.app[KEY_HASS]
        socket = web.WebSocketResponse(heartbeat=HEARTBEAT, max_msg_size=MAX_MESSAGE_BYTES)
        await socket.prepare(request)
        try:
            hello = _HELLO(await socket.receive_json(timeout=HELLO_TIMEOUT))
        except TimeoutError, vol.Invalid, ValueError, TypeError:
            await socket.close()
            return socket

        entry = _find_entry(hass, hello["key"])
        pairing = hass.data[DATA_PAIRING]
        error = None
        if entry is None:
            # A panel can connect before Home Assistant has saved its pairing.
            error = "not_ready" if hash_key(hello["key"]) in pairing else "unauthorized"
        elif hello["protocol"] != PROTOCOL:
            error = "unsupported_protocol"
        elif entry.state is not ConfigEntryState.LOADED:
            error = "not_ready"
        if error or entry is None:
            await socket.send_json({"type": "error", "error": error})
            await socket.close()
            return socket

        pairing.discard(hash_key(hello["key"]))
        await _async_serve(hass, entry.runtime_data, socket)
        return socket


async def _async_serve(hass: HomeAssistant, panel: Panel, socket: web.WebSocketResponse) -> None:
    """Exchange messages with a page whose key has been accepted."""
    connection = Connection(socket)
    panel.async_connect(connection)
    writer = hass.async_create_background_task(connection.async_write(), "flyscreen panel writer")
    try:
        async for message in socket:
            if message.type is not WSMsgType.TEXT:
                break
            try:
                _handle(hass, panel, connection, message.json())
            except (vol.Invalid, ValueError) as err:
                _LOGGER.debug("Ignored a message from %s: %s", panel.entry.title, err)
    finally:
        panel.async_disconnect(connection)
        writer.cancel()


def _handle(hass: HomeAssistant, panel: Panel, connection: Connection, message: Any) -> None:
    """Act on one message. Raises vol.Invalid when it is not one the page may send."""
    kind = message.get("type") if isinstance(message, dict) else None
    if kind == "set":
        command = _SET(message)

        async def run() -> None:
            ok = await panel.async_set(
                command["entity"],
                command.get("state"),
                action=command.get("action"),
                brightness_pct=command.get("brightness_pct"),
                temperature=command.get("temperature"),
                hvac_mode=command.get("hvac_mode"),
                value=command.get("value"),
            )
            connection.send({"type": "result", "id": command["id"], "ok": ok})

        hass.async_create_task(run(), "flyscreen command")
    elif kind == "timing":
        timing = _TIMING(message)
        panel.async_add_timing(
            timing["kind"],
            timing["ms"],
            theme=timing.get("theme"),
            layout_version=timing.get("layout_version"),
        )
    elif kind == "metrics":
        metrics = _METRICS(message)
        panel.async_add_metrics(
            slow_frames=metrics.get("slow_frames"),
            memory_mb=metrics.get("memory_mb"),
            viewport=metrics.get("viewport"),
        )
    elif kind == "device":
        device = _DEVICE(message)
        panel.async_set_device(device["info"], device["readings"])
    elif kind == "widget_call":
        call = _WIDGET_CALL(message)
        if not connection.acquire_widget_call_slot(MAX_INFLIGHT_WIDGET_CALLS):
            connection.send({"type": "result", "id": call["id"], "ok": False})
            return

        async def run_widget() -> None:
            ok = False
            try:
                ok = await panel.async_widget_call(
                    call["widget"],
                    call["domain"],
                    call["service"],
                    call["data"],
                )
            except Exception:
                _LOGGER.exception(
                    "Unexpected error running widget call %s.%s for %s",
                    call["domain"],
                    call["service"],
                    panel.entry.title,
                )
            finally:
                connection.release_widget_call_slot()
                connection.send({"type": "result", "id": call["id"], "ok": ok})

        hass.async_create_task(run_widget(), "flyscreen widget command")
    else:
        raise vol.Invalid("unknown message type")
