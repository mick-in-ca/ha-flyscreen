"""Names and limits shared across the Flyscreen integration."""

from typing import Final

from homeassistant.util.hass_dict import HassKey

DOMAIN: Final = "flyscreen"
PROTOCOL: Final = 1
PANEL_PORT: Final = 8126

CONF_KEY_HASH: Final = "key_hash"
CONF_LIGHT: Final = "light"

CONF_THEME: Final = "theme"
CONF_BRIGHTNESS: Final = "brightness"
CONF_IDLE_TIMEOUT: Final = "idle_timeout"
CONF_WAKE_SENSOR: Final = "wake_sensor"
CONF_SHORTCUT_PACKAGE: Final = "shortcut_package"
CONF_RETURN_AFTER: Final = "return_after"

DEFAULT_BRIGHTNESS: Final = 80
DEFAULT_IDLE_TIMEOUT: Final = 120
DEFAULT_RETURN_AFTER: Final = 60
DEFAULT_VIEWPORT_WIDTH: Final = 1280
DEFAULT_VIEWPORT_HEIGHT: Final = 800

# Hashes of keys handed out by a pairing that Home Assistant has not finished saving.
DATA_PAIRING: HassKey[set[str]] = HassKey("flyscreen_pairing")

TIMING_KINDS: Final = ("load", "tap_feedback", "tap_result", "reconnect")
TILE_TYPES: Final = ("light", "switch", "scene", "climate", "sensor", "cover")
THEMES: Final = ("comic", "minimal")
DEFAULT_THEME: Final = "minimal"
MAX_TILES: Final = 64
