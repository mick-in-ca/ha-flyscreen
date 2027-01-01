"""Names and limits shared across the Flyscreen integration."""

from typing import Final

from homeassistant.util.hass_dict import HassKey

DOMAIN: Final = "flyscreen"
PROTOCOL: Final = 1
PANEL_PORT: Final = 8126

CONF_KEY_HASH: Final = "key_hash"
CONF_LIGHT: Final = "light"
CONF_DASHBOARD: Final = "dashboard"
DASHBOARD_DEFAULT: Final = "__default__"

CONF_THEME: Final = "theme"
CONF_COLOR_MODE: Final = "color_mode"
CONF_SEASON: Final = "season"
CONF_CHARACTER: Final = "character"
NO_CHARACTER: Final = "none"
CONF_EFFECTS: Final = "effects"
CONF_BRIGHTNESS: Final = "brightness"
CONF_IDLE_TIMEOUT: Final = "idle_timeout"
CONF_WAKE_SENSOR: Final = "wake_sensor"
CONF_SHORTCUT_PACKAGE: Final = "shortcut_package"
CONF_RETURN_AFTER: Final = "return_after"
# Shared by the setting entities and the settings page so the two cannot disagree.
SETTING_RANGES: Final = {CONF_BRIGHTNESS: (5, 100), CONF_IDLE_TIMEOUT: (0, 3600), CONF_RETURN_AFTER: (0, 600)}
MAX_SETTING_TEXT: Final = 120
CONF_SIDEBAR_ENABLED: Final = "sidebar_enabled"
CONF_SIDEBAR_TITLE: Final = "sidebar_title"
CONF_SIDEBAR_ICON: Final = "sidebar_icon"
CONF_SIDEBAR_ADMIN_ONLY: Final = "sidebar_admin_only"

DEFAULT_BRIGHTNESS: Final = 80
DEFAULT_IDLE_TIMEOUT: Final = 120
DEFAULT_RETURN_AFTER: Final = 60
DEFAULT_VIEWPORT_WIDTH: Final = 1280
DEFAULT_VIEWPORT_HEIGHT: Final = 800
DEFAULT_SIDEBAR_ENABLED: Final = False
DEFAULT_SIDEBAR_TITLE: Final = ""
DEFAULT_SIDEBAR_ICON: Final = "mdi:tablet-dashboard"
DEFAULT_SIDEBAR_ADMIN_ONLY: Final = True

# Hashes of keys handed out by a pairing that Home Assistant has not finished saving.
DATA_PAIRING: HassKey[set[str]] = HassKey("flyscreen_pairing")

TIMING_KINDS: Final = ("load", "tap_feedback", "tap_result", "reconnect")
TILE_TYPES: Final = (
    "light",
    "switch",
    "scene",
    "climate",
    "sensor",
    "cover",
    "input_boolean",
    "input_number",
    "timer",
    "binary_sensor",
    "script",
    "camera",
    "alarm_control_panel",
)
SPARKLINE_TYPES: Final = ("hourly_line", "daily_bars")
GROUP_LAYOUTS: Final = ("tiles", "chips")
TILE_STYLES: Final = ("default", "alert")
CONFIRM_STYLES: Final = ("double_tap", "off")
MAX_CUSTOM_CSS_BYTES: Final = 32 * 1024
WIDGETS_DIR: Final = "widgets"
MAX_WIDGET_JS_BYTES: Final = 128 * 1024
MAX_WIDGET_CSS_BYTES: Final = MAX_CUSTOM_CSS_BYTES
MAX_WIDGET_MANIFEST_BYTES: Final = 16 * 1024
MAX_WIDGET_VIEWS: Final = 8
MAX_WIDGET_ENTITIES: Final = 64
MAX_WIDGET_SERVICES: Final = 32
MAX_WIDGET_SETTINGS: Final = 16
WIDGET_SETTING_TYPES: Final = ("text", "character", "color", "select", "toggles")
MAX_WIDGET_CONFIG_BYTES: Final = 16 * 1024
MAX_WIDGET_STATE_BYTES: Final = 64 * 1024
MAX_WIDGET_STATES_TOTAL_BYTES: Final = 256 * 1024
MAX_WIDGET_CALL_DATA_BYTES: Final = 8 * 1024
THEMES: Final = ("comic", "minimal")
BUILTIN_THEMES: Final = THEMES
BUILTIN_CHARACTERS: Final = ("dollhouse", "ninja")
THEME_BASES: Final = ("none", "minimal", "comic")
THEMES_SUBDIR: Final = "themes"
MAX_THEME_CSS_BYTES: Final = MAX_CUSTOM_CSS_BYTES
MAX_THEME_META_BYTES: Final = 16 * 1024
MAX_ART_SLOTS: Final = 32
# Two megabytes keeps a base64 upload inside one WebSocket message and is plenty for a tablet.
MAX_ART_BYTES: Final = 2 * 1024 * 1024
DEFAULT_THEME: Final = "minimal"
COLOR_MODES: Final = ("auto", "light", "dark")
DEFAULT_COLOR_MODE: Final = "auto"
# Season settings that are not occasion IDs. Everything else comes from the occasion catalog.
SEASON_MODES: Final = ("auto", "off")
BUILTIN_OCCASIONS: Final = ("easter", "halloween", "xmas")
DEFAULT_SEASON: Final = "auto"
EFFECT_MODES: Final = ("on", "off")
DEFAULT_EFFECTS: Final = "on"
MAX_TILES: Final = 64
