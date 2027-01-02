"""Pure overlay YAML loader, CSS validator, page type loader, rule applier, and recipe exporter."""

import copy
import json
import logging
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import voluptuous as vol
import yaml
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import (
    BUILTIN_CHARACTERS,
    CONFIRM_STYLES,
    DEFAULT_THEME,
    GROUP_LAYOUTS,
    MAX_CUSTOM_CSS_BYTES,
    MAX_CUSTOM_PAGES,
    MAX_PAGE_TYPE_CONFIG_BYTES,
    MAX_PAGE_TYPE_CSS_BYTES,
    MAX_PAGE_TYPE_ENTITIES,
    MAX_PAGE_TYPE_JS_BYTES,
    MAX_PAGE_TYPE_MANIFEST_BYTES,
    MAX_PAGE_TYPE_SERVICES,
    MAX_PAGE_TYPE_SETTINGS,
    PAGE_TYPE_SETTING_TYPES,
    PAGE_TYPES_DIR,
    SPARKLINE_TYPES,
    TILE_STYLES,
)
from .layout import LAYOUT_DIR, LAYOUT_SCHEMA, VIEW_SCHEMA

_LOGGER = logging.getLogger(__name__)

BUILT_IN_PAGE_TYPES = Path(__file__).parent / PAGE_TYPES_DIR

DEFAULT_OVERLAY_FILE = "overlay.yaml"
MAX_OVERLAY_YAML_BYTES = 64 * 1024
MAX_PAGE_TYPE_CONFIG_DEPTH = 6
OVERLAY_SPARKLINE_VALUES = (*SPARKLINE_TYPES, "none")

PAGE_TYPE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SERVICE_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}\.[a-z0-9_]{1,64}$")
_PERSONAL_SERVICE_DOMAINS = frozenset({"script", "notify"})
_UNIQUE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CSS_COMMENT_RE = re.compile(r"/\*.*?(?:\*/|$)", re.DOTALL)
_CSS_ESCAPE_RE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\r\n\f]?|\r\n|[\r\n\f]|([^\r\n\f0-9a-fA-F]))")
_STYLE_CLOSE_RE = re.compile(r"</\s*style")
_EXPRESSION_RE = re.compile(r"expression\s*\(")
_BEHAVIOR_RE = re.compile(r"behavior\s*:")
_FORBIDDEN_CSS_FUNC_RE = re.compile(r"(?:^|[^a-z0-9_-])(?:-webkit-image-set|image-set|image|cross-fade|src)\s*\(")
_URL_CALL_RE = re.compile(r"url\s*\(")
_SAFE_DATA_IMAGE_RE = re.compile(r"^data:image/(?:svg\+xml|png|webp)[;,]")
_ES6_KEYWORD_RE = re.compile(r"\b(?:const|let|class|async)\b")
_ES6_ARROW_RE = re.compile(r"=>")
_ES6_OPTIONAL_CHAIN_RE = re.compile(r"\?\.")
_ES6_NULLISH_RE = re.compile(r"\?\?")
_CSS_CHROME44_CHECKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"display\s*:\s*(?:inline-)?grid\b", re.IGNORECASE), "display: grid"),
    (re.compile(r"position\s*:\s*sticky\b", re.IGNORECASE), "position: sticky"),
    (re.compile(r"\bvar\s*\(\s*--", re.IGNORECASE), "CSS custom properties var(--...)"),
    (re.compile(r"(?:^|[;\s{])(?:row-|column-)?gap\s*:", re.IGNORECASE), "gap:"),
    (re.compile(r"(?:^|[;\s{])inset\s*:", re.IGNORECASE), "inset:"),
)


class PageTypeSourceError(ValueError):
    """Raised when reading a drop-in page type fails due to invalid name or missing files."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _strict_int(value: Any) -> int:
    """Accept only an exact int, rejecting booleans."""
    if type(value) is not int:
        raise vol.Invalid("expected an integer")
    return value


def _strict_bool(value: Any) -> bool:
    """Accept only an exact bool."""
    if type(value) is not bool:
        raise vol.Invalid("expected a boolean")
    return value


def _clean_text(max_len: int) -> Any:
    """Validate a non-empty trimmed string up to max_len characters."""

    def _validate(value: Any) -> str:
        if not isinstance(value, str):
            raise vol.Invalid("expected a string")
        trimmed = value.strip()
        if not trimmed or len(trimmed) > max_len:
            raise vol.Invalid(f"expected a non-empty string up to {max_len} characters")
        return trimmed

    return _validate


def _unique_ci_mapping(value_schema: vol.Schema, *, max_key_len: int = 120) -> Any:
    """Validate a mapping with unique case-insensitive trimmed string keys."""

    def _validate(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise vol.Invalid("expected a mapping")
        seen: set[str] = set()
        result: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            if not isinstance(raw_key, str):
                raise vol.Invalid("mapping keys must be strings")
            key = raw_key.strip()
            if not key or len(key) > max_key_len:
                raise vol.Invalid(f"mapping key must be 1..{max_key_len} characters")
            lowered = key.lower()
            if lowered in seen:
                raise vol.Invalid(f"duplicate key {key!r} (case-insensitive)")
            seen.add(lowered)
            result[key] = value_schema(raw_val)
        return result

    return _validate


DEFAULTS_RULE_SCHEMA = vol.Schema(
    {
        vol.Optional("confirm_style"): vol.In(CONFIRM_STYLES),
    },
    extra=vol.PREVENT_EXTRA,
)

VIEW_RULE_SCHEMA = vol.Schema(
    {
        vol.Optional("max_columns"): vol.All(_strict_int, vol.Range(min=1, max=4)),
    },
    extra=vol.PREVENT_EXTRA,
)

SECTION_RULE_SCHEMA = vol.Schema(
    {
        vol.Optional("layout"): vol.In(GROUP_LAYOUTS),
        vol.Optional("style"): vol.In(TILE_STYLES),
        vol.Optional("sparkline"): vol.In(OVERLAY_SPARKLINE_VALUES),
        vol.Optional("confirm"): _strict_bool,
    },
    extra=vol.PREVENT_EXTRA,
)

ENTITY_RULE_SCHEMA = vol.Schema(
    {
        vol.Optional("sparkline"): vol.In(OVERLAY_SPARKLINE_VALUES),
        vol.Optional("style"): vol.In(TILE_STYLES),
        vol.Optional("confirm"): _strict_bool,
        vol.Optional("span"): vol.All(_strict_int, vol.Range(min=1, max=2)),
        vol.Optional("name"): _clean_text(80),
        vol.Optional("icon"): _clean_text(64),
    },
    extra=vol.PREVENT_EXTRA,
)


def _valid_page_type_name(value: Any) -> str:
    """Validate a safe lowercase page type identifier (no path separators or traversal)."""
    if not isinstance(value, str) or not PAGE_TYPE_NAME_RE.fullmatch(value):
        raise vol.Invalid("page_type name must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    return value


def _valid_service_name(value: Any) -> str:
    """Validate a Home Assistant domain.service identifier."""
    if not isinstance(value, str) or not SERVICE_NAME_RE.fullmatch(value):
        raise vol.Invalid("service must be a lowercase 'domain.service' identifier")
    return value


def _validate_json_value(value: Any, *, depth: int = 0) -> None:
    """Ensure a value is strictly JSON-safe with bounded nesting depth."""
    if depth > MAX_PAGE_TYPE_CONFIG_DEPTH:
        raise vol.Invalid(f"nesting depth exceeds maximum of {MAX_PAGE_TYPE_CONFIG_DEPTH}")
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise vol.Invalid("non-finite float is not allowed")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json_value(item, depth=depth + 1)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise vol.Invalid("config mapping keys must be strings")
            _validate_json_value(v, depth=depth + 1)
        return
    raise vol.Invalid(f"unsupported value type {type(value).__name__}")


def _valid_page_type_config(value: Any) -> dict[str, Any]:
    """Validate a JSON-safe page type config dictionary within the byte cap."""
    if not isinstance(value, dict):
        raise vol.Invalid("page_type config must be a mapping")
    _validate_json_value(value, depth=0)
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as err:
        raise vol.Invalid(f"page type config must be JSON-serializable: {err}") from err
    if len(encoded) > MAX_PAGE_TYPE_CONFIG_BYTES:
        raise vol.Invalid(f"page type config exceeds maximum size of {MAX_PAGE_TYPE_CONFIG_BYTES} bytes")
    return copy.deepcopy(value)


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    """Deduplicate a list of strings while preserving first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


PAGE_TYPE_ALLOW_SCHEMA = vol.Schema(
    {
        vol.Optional("entities", default=list): vol.All(
            [cv.entity_id],
            vol.Length(max=MAX_PAGE_TYPE_ENTITIES),
        ),
        vol.Optional("services", default=list): vol.All(
            [_valid_service_name],
            vol.Length(max=MAX_PAGE_TYPE_SERVICES),
        ),
    },
    extra=vol.PREVENT_EXTRA,
)

CUSTOM_PAGE_SCHEMA = vol.Schema(
    {
        vol.Required("path"): _clean_text(64),
        vol.Required("title"): _clean_text(80),
        vol.Required("page_type"): _valid_page_type_name,
        vol.Optional("config", default=dict): _valid_page_type_config,
        vol.Optional("allow", default=lambda: {"entities": [], "services": []}): PAGE_TYPE_ALLOW_SCHEMA,
    },
    extra=vol.PREVENT_EXTRA,
)


def _art_slots(value: Any) -> list[dict[str, Any]]:
    from .packs import unique_art_slots  # packs imports this module

    return unique_art_slots(value)


def _page_type_setting(value: Any) -> dict[str, Any]:
    """Validate one form field a page type declares; only `select` takes options, and it needs them."""
    setting = _PAGE_TYPE_SETTING_SCHEMA(value)
    if (setting["type"] == "select") != bool(setting.get("options")):
        raise vol.Invalid("options are required for select settings and not allowed otherwise")
    values = [option["value"] for option in setting.get("options", [])]
    if len(set(values)) != len(values):
        raise vol.Invalid("select option values must be unique")
    return setting


def _page_type_settings(value: Any) -> list[dict[str, Any]]:
    """Validate the form fields, whose keys must differ because each writes one config key."""
    if not isinstance(value, list) or len(value) > MAX_PAGE_TYPE_SETTINGS:
        raise vol.Invalid(f"settings must be a list of at most {MAX_PAGE_TYPE_SETTINGS}")
    settings = [_page_type_setting(item) for item in value]
    for field in ("key", "label"):
        # Labels name the fields of Home Assistant's form, so they must differ too.
        if len({setting[field] for setting in settings}) != len(settings):
            raise vol.Invalid(f"setting {field}s must be unique")
    if any(setting["label"] == "title" for setting in settings):
        raise vol.Invalid("the label 'title' is taken by the page name field")
    return settings


_PAGE_TYPE_SETTING_SCHEMA = vol.Schema(
    {
        vol.Required("key"): vol.Match(r"^[a-z][a-z0-9_]{0,31}$"),
        vol.Required("type"): vol.In(PAGE_TYPE_SETTING_TYPES),
        vol.Required("label"): _clean_text(80),
        vol.Optional("options"): vol.All(
            [{vol.Required("value"): _clean_text(64), vol.Required("label"): _clean_text(80)}],
            vol.Length(max=32),
        ),
    },
    extra=vol.PREVENT_EXTRA,
)


def _entities_or_toggles(manifest: dict[str, Any]) -> dict[str, Any]:
    """Reject a manifest whose entity list would strip what its own toggle picker grants."""
    if "entities" in manifest and any(item["type"] == "toggles" for item in manifest.get("settings", [])):
        raise vol.Invalid("a page type with a toggles setting must not also limit entities")
    return manifest


PAGE_TYPE_MANIFEST_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("settings"): _page_type_settings,
            vol.Optional("version"): vol.All(_strict_int, vol.In((1,))),
            vol.Optional("name"): _clean_text(80),
            vol.Optional("description"): _clean_text(256),
            vol.Optional("art_slots"): _art_slots,
            vol.Optional("entities"): vol.All([cv.entity_id], vol.Length(max=MAX_PAGE_TYPE_ENTITIES)),
            vol.Optional("services"): vol.All([_valid_service_name], vol.Length(max=MAX_PAGE_TYPE_SERVICES)),
        },
        extra=vol.PREVENT_EXTRA,
    ),
    _entities_or_toggles,
)


def _unique_custom_pages(value: Any) -> list[dict[str, Any]]:
    """Validate custom_pages list with unique case-insensitive view paths."""
    if not isinstance(value, list):
        raise vol.Invalid("custom_pages must be a list")
    if len(value) > MAX_CUSTOM_PAGES:
        raise vol.Invalid(f"custom_pages may define at most {MAX_CUSTOM_PAGES} entries")
    seen_paths: set[str] = set()
    result: list[dict[str, Any]] = []
    for raw_entry in value:
        entry = CUSTOM_PAGE_SCHEMA(raw_entry)
        path_key = entry["path"].lower()
        if path_key in seen_paths:
            raise vol.Invalid(f"duplicate custom_pages path {entry['path']!r}")
        seen_paths.add(path_key)
        result.append(entry)
    return result


def _renamed_widget_views(_value: Any) -> None:
    """Reject the old key with the fix, not just "extra keys not allowed"."""
    raise vol.Invalid("widget_views is now custom_pages, and widget: inside it is now page_type:")


OVERLAY_SCHEMA = vol.Schema(
    {
        vol.Optional("widget_views"): _renamed_widget_views,
        vol.Required("version"): vol.All(_strict_int, vol.In((1,))),
        vol.Optional("theme"): _valid_page_type_name,
        vol.Optional("css"): _clean_text(256),
        vol.Optional("defaults"): DEFAULTS_RULE_SCHEMA,
        vol.Optional("views"): _unique_ci_mapping(VIEW_RULE_SCHEMA),
        vol.Optional("sections"): _unique_ci_mapping(SECTION_RULE_SCHEMA),
        vol.Optional("entities"): vol.Schema({cv.entity_id: ENTITY_RULE_SCHEMA}, extra=vol.PREVENT_EXTRA),
        vol.Optional("custom_pages"): _unique_custom_pages,
    },
    extra=vol.PREVENT_EXTRA,
)


def overlay_candidate_paths(config_dir: Path, unique_id: str | None) -> list[Path]:
    """Return ordered overlay YAML candidate paths inside <config_dir>/flyscreen/."""
    flyscreen_dir = Path(config_dir) / LAYOUT_DIR
    default_path = flyscreen_dir / DEFAULT_OVERLAY_FILE
    if unique_id and _UNIQUE_ID_RE.fullmatch(unique_id):
        panel_path = flyscreen_dir / f"{unique_id}.yaml"
        if panel_path != default_path:
            return [panel_path, default_path]
    return [default_path]


def _decode_css_escapes(css: str) -> str:
    """Decode CSS backslash escapes into their literal characters for inspection."""

    def _replace(match: re.Match[str]) -> str:
        hex_digits, single_char = match.group(1), match.group(2)
        if hex_digits is not None:
            codepoint = int(hex_digits, 16)
            if 0 < codepoint <= 0x10FFFF:
                return chr(codepoint)
            return "\ufffd"
        if single_char is not None:
            return single_char
        # Backslash followed by newline is a line continuation.
        return ""

    return _CSS_ESCAPE_RE.sub(_replace, css)


def _is_safe_css_url(target: str) -> bool:
    """Allow only safe local /flyscreen/... paths or inline PNG/WebP/SVG data URIs."""
    if not target:
        return False
    if _SAFE_DATA_IMAGE_RE.match(target):
        return True
    if not target.startswith("/flyscreen/") or len(target) <= len("/flyscreen/"):
        return False
    if ".." in target or "//" in target or "\\" in target:
        return False
    if "%2e" in target or "%2f" in target or "%5c" in target:
        return False
    return not any(ch.isspace() or ord(ch) < 0x20 for ch in target)


def _extract_css_urls(normalized_css: str) -> tuple[list[str], bool]:
    """Extract all url(...) targets from normalized lowercase CSS.

    Returns (targets, has_malformed_url).
    """
    targets: list[str] = []
    pos = 0
    length = len(normalized_css)

    while pos < length:
        match = _URL_CALL_RE.search(normalized_css, pos)
        if match is None:
            break
        idx = match.end()
        while idx < length and normalized_css[idx].isspace():
            idx += 1
        if idx >= length:
            return targets, True

        quote = normalized_css[idx]
        if quote in ("'", '"'):
            idx += 1
            start = idx
            end_quote = normalized_css.find(quote, start)
            if end_quote == -1:
                return targets, True
            target = normalized_css[start:end_quote].strip()
            idx = end_quote + 1
            while idx < length and normalized_css[idx].isspace():
                idx += 1
            if idx >= length or normalized_css[idx] != ")":
                return targets, True
            targets.append(target)
            pos = idx + 1
        else:
            close_paren = normalized_css.find(")", idx)
            if close_paren == -1:
                return targets, True
            raw_target = normalized_css[idx:close_paren].strip()
            if not raw_target or any(ch in raw_target for ch in ('"', "'", "(")):
                return targets, True
            if any(ch.isspace() for ch in raw_target):
                return targets, True
            targets.append(raw_target)
            pos = close_paren + 1

    return targets, False


def validate_custom_css(raw_css: str, *, allow_art: bool = False) -> tuple[str | None, list[str]]:
    """Validate untrusted custom CSS against local-only and XSS/injection rules.

    allow_art accepts url("art:<slot>"), only for pack CSS that apply_art rewrites before serving.
    """
    if not isinstance(raw_css, str):
        return None, ["Custom CSS must be a string"]

    warnings: list[str] = []
    if len(raw_css.encode("utf-8")) > MAX_CUSTOM_CSS_BYTES:
        warnings.append(f"Custom CSS exceeds maximum size of {MAX_CUSTOM_CSS_BYTES} bytes")
        return None, warnings

    if "\x00" in raw_css:
        warnings.append("Custom CSS contains forbidden NUL byte")

    raw_lower = raw_css.lower()
    if _STYLE_CLOSE_RE.search(raw_lower):
        warnings.append("Custom CSS contains forbidden '</style' sequence")

    comment_stripped = _CSS_COMMENT_RE.sub("", raw_css)
    normalized = _decode_css_escapes(comment_stripped).lower()

    if _STYLE_CLOSE_RE.search(normalized) and "Custom CSS contains forbidden '</style' sequence" not in warnings:
        warnings.append("Custom CSS contains forbidden '</style' sequence")
    if "@import" in normalized:
        warnings.append("Custom CSS contains forbidden '@import' rule")
    if "@namespace" in normalized:
        warnings.append("Custom CSS contains forbidden '@namespace' rule")
    if _EXPRESSION_RE.search(normalized):
        warnings.append("Custom CSS contains forbidden 'expression(' construct")
    if "-moz-binding" in normalized:
        warnings.append("Custom CSS contains forbidden '-moz-binding' property")
    if _BEHAVIOR_RE.search(normalized):
        warnings.append("Custom CSS contains forbidden 'behavior:' property")
    if _FORBIDDEN_CSS_FUNC_RE.search(normalized):
        warnings.append("Custom CSS contains forbidden external resource function")

    urls, malformed = _extract_css_urls(normalized)
    if malformed:
        warnings.append("Custom CSS contains malformed 'url(...)' expression")
    for target in urls:
        if allow_art and re.fullmatch(r"art:[a-z0-9_-]+", target):
            continue
        if not _is_safe_css_url(target):
            warnings.append(f"Custom CSS contains disallowed url({target!r})")

    if warnings:
        return None, warnings
    return raw_css, []


def _load_custom_css_file(css_rel: str, base_dir: Path) -> tuple[str, list[str]]:
    """Load and validate a relative .css file strictly inside base_dir."""
    if "\x00" in css_rel or "\\" in css_rel:
        return "", [f"Rejected invalid custom CSS path {css_rel!r}"]

    rel_path = Path(css_rel)
    if rel_path.is_absolute():
        return "", [f"Custom CSS path {css_rel!r} must be relative"]
    if ".." in rel_path.parts:
        return "", [f"Custom CSS path {css_rel!r} must not contain '..'"]
    if rel_path.suffix.lower() != ".css":
        return "", [f"Custom CSS path {css_rel!r} must end with '.css'"]

    try:
        resolved_base = base_dir.resolve()
        resolved_css = (base_dir / rel_path).resolve()
    except OSError as err:
        return "", [f"Could not resolve custom CSS path {css_rel!r}: {err}"]

    if resolved_css == resolved_base or not resolved_css.is_relative_to(resolved_base):
        return "", [f"Custom CSS path {css_rel!r} escapes {base_dir}"]

    if not resolved_css.is_file():
        return "", [f"Custom CSS file {css_rel!r} not found"]

    try:
        size = resolved_css.stat().st_size
    except OSError as err:
        return "", [f"Could not stat custom CSS file {css_rel!r}: {err}"]

    if size > MAX_CUSTOM_CSS_BYTES:
        return "", [f"Custom CSS file {css_rel!r} exceeds maximum size of {MAX_CUSTOM_CSS_BYTES} bytes"]

    try:
        raw_bytes = resolved_css.read_bytes()
    except OSError as err:
        return "", [f"Could not read custom CSS file {css_rel!r}: {err}"]

    if len(raw_bytes) > MAX_CUSTOM_CSS_BYTES:
        return "", [f"Custom CSS file {css_rel!r} exceeds maximum size of {MAX_CUSTOM_CSS_BYTES} bytes"]

    try:
        raw_css = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as err:
        return "", [f"Custom CSS file {css_rel!r} is not valid UTF-8: {err}"]

    validated, css_warnings = validate_custom_css(raw_css)
    if validated is None:
        return "", css_warnings
    return validated, []


def load_overlay_sync(paths: list[Path], base_dir: Path) -> dict[str, Any]:
    """Load the first existing overlay YAML file and its optional validated CSS."""
    resolved_base = base_dir.resolve()
    for path in paths:
        if not path.exists() and not path.is_symlink():
            continue
        try:
            resolved_path = path.resolve()
        except OSError as err:
            warning = f"Could not resolve Flyscreen overlay {path.name}: {err}"
            _LOGGER.warning("%s", warning)
            return {"overlay": None, "path": str(path), "custom_css": "", "warnings": [warning]}
        if resolved_path == resolved_base or not resolved_path.is_relative_to(resolved_base):
            warning = f"Flyscreen overlay {path.name} escapes {base_dir}"
            _LOGGER.warning("%s", warning)
            return {"overlay": None, "path": str(path), "custom_css": "", "warnings": [warning]}
        if not resolved_path.is_file():
            continue
        try:
            if resolved_path.stat().st_size > MAX_OVERLAY_YAML_BYTES:
                warning = f"Flyscreen overlay {path.name} exceeds maximum size of {MAX_OVERLAY_YAML_BYTES} bytes"
                _LOGGER.warning("%s", warning)
                return {"overlay": None, "path": str(path), "custom_css": "", "warnings": [warning]}
            raw_bytes = resolved_path.read_bytes()
            if len(raw_bytes) > MAX_OVERLAY_YAML_BYTES:
                warning = f"Flyscreen overlay {path.name} exceeds maximum size of {MAX_OVERLAY_YAML_BYTES} bytes"
                _LOGGER.warning("%s", warning)
                return {"overlay": None, "path": str(path), "custom_css": "", "warnings": [warning]}
            raw_text = raw_bytes.decode("utf-8")
            parsed = yaml.safe_load(raw_text)
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as err:
            warning = f"Could not parse Flyscreen overlay {path.name}: {err}"
            _LOGGER.warning("%s", warning)
            return {"overlay": None, "path": str(path), "custom_css": "", "warnings": [warning]}

        try:
            overlay = OVERLAY_SCHEMA(parsed)
        except vol.Invalid as err:
            warning = f"Invalid Flyscreen overlay {path.name}: {err}"
            _LOGGER.warning("%s", warning)
            return {"overlay": None, "path": str(path), "custom_css": "", "warnings": [warning]}

        warnings: list[str] = []
        custom_css = ""
        css_rel = overlay.get("css")
        if css_rel is not None:
            custom_css, css_warnings = _load_custom_css_file(css_rel, base_dir)
            warnings.extend(css_warnings)

        return {
            "overlay": overlay,
            "path": str(path),
            "custom_css": custom_css,
            "warnings": warnings,
        }

    return {"overlay": None, "path": None, "custom_css": "", "warnings": []}


def _read_page_type_file(
    page_types_dir: Path,
    resolved_page_types_dir: Path,
    filename: str,
    *,
    max_bytes: int,
    required: bool,
) -> tuple[str | None, list[str], bool]:
    """Read a UTF-8 page type file strictly inside resolved_page_types_dir without symlink escapes."""
    file_path = page_types_dir / filename
    if not file_path.exists() and not file_path.is_symlink():
        if required:
            return None, [f"Page type file {filename!r} not found"], False
        return None, [], False

    try:
        resolved_file = file_path.resolve()
    except OSError as err:
        return None, [f"Could not resolve page type file {filename!r}: {err}"], True

    if resolved_file == resolved_page_types_dir or not resolved_file.is_relative_to(resolved_page_types_dir):
        return None, [f"Page type file {filename!r} escapes {page_types_dir}"], True

    if not resolved_file.is_file():
        return None, [f"Page type file {filename!r} is not a regular file"], True

    try:
        size = resolved_file.stat().st_size
    except OSError as err:
        return None, [f"Could not stat page type file {filename!r}: {err}"], True

    if size > max_bytes:
        return None, [f"Page type file {filename!r} exceeds maximum size of {max_bytes} bytes"], True

    try:
        raw_bytes = resolved_file.read_bytes()
    except OSError as err:
        return None, [f"Could not read page type file {filename!r}: {err}"], True

    if len(raw_bytes) > max_bytes:
        return None, [f"Page type file {filename!r} exceeds maximum size of {max_bytes} bytes"], True

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as err:
        return None, [f"Page type file {filename!r} is not valid UTF-8: {err}"], True

    if "\x00" in text:
        return None, [f"Page type file {filename!r} contains forbidden NUL byte"], True

    return text, [], True


def _check_page_types_dir(base_dir: Path) -> tuple[Path, str | None]:
    """Return the household's resolved page types directory, and why it cannot be used if it cannot."""
    page_types_dir = base_dir / PAGE_TYPES_DIR
    try:
        resolved_base = base_dir.resolve()
        if not page_types_dir.exists() and not page_types_dir.is_symlink():
            return page_types_dir, f"Flyscreen page types directory {page_types_dir} not found"
        resolved = page_types_dir.resolve()
    except OSError as err:
        return page_types_dir, f"Could not resolve Flyscreen page types directory: {err}"
    if resolved == resolved_base or not resolved.is_relative_to(resolved_base):
        return resolved, f"Flyscreen page types directory escapes {base_dir}"
    if not resolved.is_dir():
        return resolved, f"Flyscreen page types path {page_types_dir} is not a directory"
    return resolved, None


def load_page_types_sync(custom_pages: list[dict[str, Any]] | None, base_dir: Path) -> dict[str, Any]:
    """Load, validate, and intersect allowlists for overlay custom_pages from <base_dir>/page_types/."""
    if not custom_pages:
        return {"page_types": [], "custom_pages": [], "page_type_css": "", "warnings": []}

    warnings: list[str] = []
    page_types_dir = base_dir / PAGE_TYPES_DIR
    resolved_page_types_dir, dir_problem = _check_page_types_dir(base_dir)
    loaded_page_types: list[dict[str, Any]] = []
    compiled_views: list[dict[str, Any]] = []
    css_by_page_type: dict[str, str] = {}

    for view in custom_pages:
        if not isinstance(view, dict):
            continue
        name = view.get("page_type")
        if not isinstance(name, str) or not PAGE_TYPE_NAME_RE.fullmatch(name):
            warnings.append(f"Rejected invalid page type name {name!r}")
            continue

        # A household's own .js replaces a built-in one, with its own .json and .css. A broken copy
        # drops the page rather than quietly showing the built-in.
        folder, resolved_folder = page_types_dir, resolved_page_types_dir
        if (BUILT_IN_PAGE_TYPES / f"{name}.js").is_file() and not (folder / f"{name}.js").exists():
            folder, resolved_folder = BUILT_IN_PAGE_TYPES, BUILT_IN_PAGE_TYPES.resolve()
        elif dir_problem:
            if dir_problem not in warnings:
                _LOGGER.warning("%s", dir_problem)
                warnings.append(dir_problem)
            continue

        js_text, js_warnings, _ = _read_page_type_file(
            folder,
            resolved_folder,
            f"{name}.js",
            max_bytes=MAX_PAGE_TYPE_JS_BYTES,
            required=True,
        )
        if js_text is None:
            warnings.extend(js_warnings)
            continue

        manifest_text, manifest_warnings, manifest_existed = _read_page_type_file(
            folder,
            resolved_folder,
            f"{name}.json",
            max_bytes=MAX_PAGE_TYPE_MANIFEST_BYTES,
            required=False,
        )
        manifest: dict[str, Any] | None = None
        if manifest_existed:
            if manifest_text is None:
                warnings.extend(manifest_warnings)
                continue
            try:
                parsed_manifest = json.loads(manifest_text)
                if not isinstance(parsed_manifest, dict):
                    raise vol.Invalid("manifest root must be a JSON object")
                manifest = PAGE_TYPE_MANIFEST_SCHEMA(parsed_manifest)
            except (ValueError, vol.Invalid) as err:
                warnings.append(f"Rejected page type {name!r}: invalid manifest {name}.json: {err}")
                continue

        allow = view.get("allow") if isinstance(view.get("allow"), dict) else {}
        panel_entities = _dedupe_preserve_order(list(allow.get("entities", ())))
        panel_services = _dedupe_preserve_order(list(allow.get("services", ())))

        # Server-side narrow-only intersection: a page type manifest can only narrow, never widen.
        if manifest is not None and "entities" in manifest:
            manifest_entities = set(manifest["entities"])
            effective_entities = [eid for eid in panel_entities if eid in manifest_entities]
        else:
            effective_entities = panel_entities

        if manifest is not None and "services" in manifest:
            manifest_services = set(manifest["services"])
            effective_services = [svc for svc in panel_services if svc in manifest_services]
        else:
            effective_services = panel_services

        css_text, css_file_warnings, css_existed = _read_page_type_file(
            folder,
            resolved_folder,
            f"{name}.css",
            max_bytes=MAX_PAGE_TYPE_CSS_BYTES,
            required=False,
        )
        page_type_css_part = ""
        if css_existed:
            if css_text is None:
                warnings.extend(css_file_warnings)
            else:
                validated_css, css_warnings = validate_custom_css(css_text)
                if validated_css is None:
                    warnings.extend(css_warnings)
                else:
                    page_type_css_part = validated_css

        if page_type_css_part and name not in css_by_page_type:
            css_by_page_type[name] = page_type_css_part

        config_copy = copy.deepcopy(view.get("config", {})) if isinstance(view.get("config"), dict) else {}
        compiled_view: dict[str, Any] = {
            "path": view["path"],
            "title": view["title"],
            "page_type": name,
        }
        if config_copy:
            compiled_view["config"] = copy.deepcopy(config_copy)

        compiled_views.append(compiled_view)
        loaded_page_types.append(
            {
                "path": view["path"],
                "title": view["title"],
                "page_type": name,
                "config": config_copy,
                "entities": effective_entities,
                "services": effective_services,
                "js": js_text,
                "css": page_type_css_part,
                "has_manifest": manifest is not None,
            }
        )

    combined_css = ""
    for page_type_name, css_chunk in css_by_page_type.items():
        candidate = f"{combined_css}\n{css_chunk}" if combined_css else css_chunk
        validated_combined, combined_warnings = validate_custom_css(candidate)
        if validated_combined is None:
            warnings.append(f"Omitted CSS for page type {page_type_name!r}: {'; '.join(combined_warnings)}")
        else:
            combined_css = validated_combined

    return {
        "page_types": loaded_page_types,
        "custom_pages": compiled_views,
        "page_type_css": combined_css,
        "warnings": warnings,
    }


def _load_overlay_and_page_types_sync(
    paths: list[Path], base_dir: Path, added_views: list[dict[str, Any]]
) -> dict[str, Any]:
    """Load overlay YAML, custom CSS, and any configured drop-in page types in one executor call."""
    result = load_overlay_sync(paths, base_dir)
    overlay = result["overlay"]
    custom_pages = list(overlay.get("custom_pages", [])) if isinstance(overlay, dict) else []
    # Pages made in Home Assistant's dialogs join the ones written in YAML, and share their limits.
    taken = {view["path"].lower() for view in custom_pages}
    for view in added_views:
        path, number = view["path"], 2
        while path.lower() in taken:
            path, number = f"{view['path']}-{number}", number + 1
        if len(custom_pages) >= MAX_CUSTOM_PAGES:
            result["warnings"] = [*result["warnings"], f"Too many custom pages; {view['title']!r} is not shown"]
            continue
        if path != view["path"]:
            result["warnings"] = [
                *result["warnings"],
                f"Custom page {view['title']!r} is at {path!r} because {view['path']!r} is already used",
            ]
        taken.add(path.lower())
        custom_pages.append({**view, "path": path})
    if added_views:
        # Kept on the overlay so recipe export and Troubleshooting see these pages too.
        overlay = {**(overlay or {"version": 1}), "custom_pages": custom_pages}
        result = {**result, "overlay": overlay}
    page_type_result = load_page_types_sync(custom_pages, base_dir)
    return {
        **result,
        "warnings": [*result["warnings"], *page_type_result["warnings"]],
        "page_types": page_type_result["page_types"],
        "custom_pages": page_type_result["custom_pages"],
        "page_type_css": page_type_result["page_type_css"],
    }


async def async_load_overlay(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Load this panel's optional overlay YAML, custom CSS, and drop-in page types from <config>/flyscreen/."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    paths = overlay_candidate_paths(base_dir.parent, entry.unique_id)
    from .custom_pages import subentry_custom_pages  # custom_pages imports this module

    views = subentry_custom_pages(entry)
    return await hass.async_add_executor_job(_load_overlay_and_page_types_sync, paths, base_dir, views)


def _apply_item_overrides(target: dict[str, Any], rule: dict[str, Any]) -> None:
    """Apply section/entity presentation overrides onto a tile or view item."""
    if "style" in rule:
        target["style"] = rule["style"]
    if "confirm" in rule:
        if rule["confirm"]:
            target["confirm"] = True
        else:
            target.pop("confirm", None)
    if "sparkline" in rule and target.get("type") == "sensor":
        if rule["sparkline"] == "none":
            target.pop("sparkline", None)
        else:
            target["sparkline"] = rule["sparkline"]
    if "span" in rule:
        target["span"] = rule["span"]
    if "name" in rule:
        target["name"] = rule["name"]
    if "icon" in rule:
        target["icon"] = rule["icon"]


def apply_overlay(compiled: dict[str, Any], overlay: dict[str, Any] | None) -> dict[str, Any]:
    """Apply an overlay non-mutatively to a compiled dashboard without widening allowlists."""
    result = copy.deepcopy(compiled)
    matched_rules: list[str] = []
    unmatched_rules: list[str] = []
    result["matched_rules"] = matched_rules
    result["unmatched_rules"] = unmatched_rules

    if not overlay:
        return result

    layout = result.get("layout")
    if isinstance(layout, dict):
        tiles = layout.get("tiles", [])
        views = layout.get("views", []) if isinstance(layout.get("views"), list) else result.get("views", [])
    else:
        tiles = result.get("tiles", [])
        views = result.get("views", [])

    if not isinstance(tiles, list):
        tiles = []
    if not isinstance(views, list):
        views = []

    tiles_by_entity: dict[str, dict[str, Any]] = {}
    for tile in tiles:
        if isinstance(tile, dict) and isinstance(tile.get("entity"), str):
            tiles_by_entity[tile["entity"]] = tile

    # 1. Theme override
    if "theme" in overlay:
        if isinstance(layout, dict):
            layout["theme"] = overlay["theme"]
            matched_rules.append(f"theme: {overlay['theme']}")
        else:
            unmatched_rules.append(f"theme: {overlay['theme']}")

    # 2. Panel-wide defaults
    defaults = overlay.get("defaults")
    if isinstance(defaults, dict) and "confirm_style" in defaults:
        confirm_style = defaults["confirm_style"]
        if confirm_style == "off":
            for tile in tiles:
                if isinstance(tile, dict):
                    tile.pop("confirm", None)
            for view in views:
                if not isinstance(view, dict):
                    continue
                for section in view.get("sections", ()):
                    if not isinstance(section, dict):
                        continue
                    for group in section.get("groups", ()):
                        if not isinstance(group, dict):
                            continue
                        for item in group.get("items", ()):
                            if isinstance(item, dict):
                                item.pop("confirm", None)
        if isinstance(layout, dict) or tiles or views:
            matched_rules.append(f"defaults.confirm_style: {confirm_style}")
        else:
            unmatched_rules.append(f"defaults.confirm_style: {confirm_style}")

    # 3. View overrides (matched case-insensitively on trimmed view.path)
    view_rules = overlay.get("views")
    if isinstance(view_rules, dict):
        view_lookup = {k.strip().lower(): (k, rule) for k, rule in view_rules.items()}
        matched_view_keys: set[str] = set()
        for view in views:
            if not isinstance(view, dict):
                continue
            path_key = str(view.get("path", "")).strip().lower()
            if path_key and path_key in view_lookup:
                orig_key, rule = view_lookup[path_key]
                matched_view_keys.add(orig_key)
                if "max_columns" in rule:
                    view["max_columns"] = rule["max_columns"]
        for orig_key in view_rules:
            label = f"view: {orig_key}"
            if orig_key in matched_view_keys:
                matched_rules.append(label)
            else:
                unmatched_rules.append(label)

    # 4. Section overrides (matched case-insensitively on trimmed group.heading OR section.title)
    section_rules = overlay.get("sections")
    if isinstance(section_rules, dict):
        section_lookup = {k.strip().lower(): (k, rule) for k, rule in section_rules.items()}
        matched_section_keys: set[str] = set()
        for view in views:
            if not isinstance(view, dict):
                continue
            for section in view.get("sections", ()):
                if not isinstance(section, dict):
                    continue
                sec_title_key = str(section.get("title", "")).strip().lower()
                for group in section.get("groups", ()):
                    if not isinstance(group, dict):
                        continue
                    grp_heading_key = str(group.get("heading", "")).strip().lower()
                    applicable: list[dict[str, Any]] = []
                    if sec_title_key and sec_title_key in section_lookup:
                        orig_key, rule = section_lookup[sec_title_key]
                        matched_section_keys.add(orig_key)
                        applicable.append(rule)
                    if grp_heading_key and grp_heading_key != sec_title_key and grp_heading_key in section_lookup:
                        orig_key, rule = section_lookup[grp_heading_key]
                        matched_section_keys.add(orig_key)
                        applicable.append(rule)
                    for rule in applicable:
                        if "layout" in rule:
                            group["layout"] = rule["layout"]
                        if "style" in rule:
                            group["style"] = rule["style"]
                        for item in group.get("items", ()):
                            if not isinstance(item, dict):
                                continue
                            _apply_item_overrides(item, rule)
                            eid = item.get("entity")
                            if isinstance(eid, str) and eid in tiles_by_entity:
                                _apply_item_overrides(tiles_by_entity[eid], rule)
        for orig_key in section_rules:
            label = f"section: {orig_key}"
            if orig_key in matched_section_keys:
                matched_rules.append(label)
            else:
                unmatched_rules.append(label)

    # 5. Entity overrides (highest precedence; NEVER adds uncompiled entities)
    entity_rules = overlay.get("entities")
    if isinstance(entity_rules, dict):
        view_items_by_entity: dict[str, list[dict[str, Any]]] = {}
        for view in views:
            if not isinstance(view, dict):
                continue
            for section in view.get("sections", ()):
                if not isinstance(section, dict):
                    continue
                for group in section.get("groups", ()):
                    if not isinstance(group, dict):
                        continue
                    for item in group.get("items", ()):
                        if isinstance(item, dict) and isinstance(item.get("entity"), str):
                            view_items_by_entity.setdefault(item["entity"], []).append(item)

        for entity_id, rule in entity_rules.items():
            tile = tiles_by_entity.get(entity_id)
            items = view_items_by_entity.get(entity_id, [])
            if tile is None and not items:
                unmatched_rules.append(f"entity: {entity_id}")
                continue
            matched_rules.append(f"entity: {entity_id}")
            if tile is not None:
                _apply_item_overrides(tile, rule)
            for item in items:
                _apply_item_overrides(item, rule)

    # 6. Re-validate layout with LAYOUT_SCHEMA and sync top-level tiles/views
    if isinstance(layout, dict):
        try:
            validated = LAYOUT_SCHEMA(layout)
        except vol.Invalid as err:
            warning = f"Overlay produced invalid layout and was discarded: {err}"
            _LOGGER.warning("%s", warning)
            fallback = copy.deepcopy(compiled)
            diagnostics = fallback.setdefault("diagnostics", {})
            warnings_list = diagnostics.setdefault("warnings", [])
            if isinstance(warnings_list, list):
                warnings_list.append(warning)
            fallback["matched_rules"] = []
            fallback["unmatched_rules"] = unmatched_rules
            return fallback
        result["layout"] = validated
        result["tiles"] = copy.deepcopy(validated["tiles"])
        if "views" in validated:
            result["views"] = copy.deepcopy(validated["views"])
    else:
        if tiles or views:
            try:
                if tiles:
                    validated_partial = LAYOUT_SCHEMA(
                        {"version": 1, "theme": DEFAULT_THEME, "tiles": tiles, "views": views}
                    )
                    tiles = copy.deepcopy(validated_partial["tiles"])
                    views = copy.deepcopy(validated_partial.get("views", []))
                else:
                    views = [VIEW_SCHEMA(view) for view in views]
            except vol.Invalid as err:
                warning = f"Overlay produced invalid tiles/views and was discarded: {err}"
                _LOGGER.warning("%s", warning)
                fallback = copy.deepcopy(compiled)
                diagnostics = fallback.setdefault("diagnostics", {})
                warnings_list = diagnostics.setdefault("warnings", [])
                if isinstance(warnings_list, list):
                    warnings_list.append(warning)
                fallback["matched_rules"] = []
                fallback["unmatched_rules"] = unmatched_rules
                return fallback
        result["tiles"] = tiles
        result["views"] = views

    return result


def export_recipe(
    compiled: dict[str, Any],
    overlay: dict[str, Any] | None,
    *,
    custom_css: str = "",
) -> dict[str, Any]:
    """Export a privacy-scrubbed shareable recipe with deterministic placeholders."""
    warnings: list[str] = []
    exported_css = ""
    if custom_css:
        validated_css, css_warnings = validate_custom_css(custom_css)
        if validated_css is not None:
            exported_css = validated_css
        else:
            warnings.extend(css_warnings)

    domain_counts: dict[str, int] = {}
    entity_map: dict[str, str] = {}
    entity_label_map: dict[str, str] = {}

    def _register_entity(entity_id: str) -> str:
        if entity_id in entity_map:
            return entity_map[entity_id]
        domain = entity_id.partition(".")[0] or "entity"
        count = domain_counts.get(domain, 0) + 1
        domain_counts[domain] = count
        placeholder = f"{domain}.example_{domain}_{count}"
        domain_label = domain.replace("_", " ").title()
        entity_map[entity_id] = placeholder
        entity_label_map[entity_id] = f"Example {domain_label} {count}"
        return placeholder

    view_count = 0
    view_path_map: dict[str, str] = {}

    def _register_view_path(raw_path: str) -> tuple[str, int]:
        nonlocal view_count
        key = raw_path.strip().lower()
        if key and key in view_path_map:
            placeholder = view_path_map[key]
            return placeholder, int(placeholder.removeprefix("view_"))
        view_count += 1
        placeholder = f"view_{view_count}"
        if key:
            view_path_map[key] = placeholder
        return placeholder, view_count

    section_count = 0
    section_map: dict[str, str] = {}

    def _register_section(raw_name: str) -> str:
        nonlocal section_count
        key = raw_name.strip().lower()
        if not key:
            return ""
        if key in section_map:
            return section_map[key]
        section_count += 1
        placeholder = f"Section {section_count}"
        section_map[key] = placeholder
        return placeholder

    layout = compiled.get("layout") if isinstance(compiled, dict) else None
    source_views = (
        layout.get("views")
        if isinstance(layout, dict) and isinstance(layout.get("views"), list)
        else compiled.get("views", [])
        if isinstance(compiled, dict)
        else []
    )
    source_tiles = (
        layout.get("tiles")
        if isinstance(layout, dict) and isinstance(layout.get("tiles"), list)
        else compiled.get("tiles", [])
        if isinstance(compiled, dict)
        else []
    )

    service_counts: dict[str, int] = {}
    service_map: dict[str, str] = {}

    def _scrub_service(raw_service: str) -> str:
        domain, _, _svc = raw_service.partition(".")
        if domain not in _PERSONAL_SERVICE_DOMAINS:
            return raw_service
        if raw_service in service_map:
            return service_map[raw_service]
        count = service_counts.get(domain, 0) + 1
        service_counts[domain] = count
        placeholder = f"{domain}.example_{domain}_{count}"
        service_map[raw_service] = placeholder
        return placeholder

    page_type_entities_registered = False

    def _ensure_page_type_entities_registered() -> None:
        nonlocal page_type_entities_registered
        if page_type_entities_registered:
            return
        page_type_entities_registered = True
        if isinstance(overlay, dict) and isinstance(overlay.get("custom_pages"), list):
            for wv in overlay["custom_pages"]:
                if not isinstance(wv, dict):
                    continue
                allow = wv.get("allow")
                if isinstance(allow, dict) and isinstance(allow.get("entities"), list):
                    for raw_eid in allow["entities"]:
                        if isinstance(raw_eid, str):
                            _register_entity(raw_eid)

    def _scrub_page_type_config_value(value: Any) -> Any:
        _ensure_page_type_entities_registered()
        if isinstance(value, str):
            if value in entity_map:
                return entity_map[value]
            return "<redacted>"
        if isinstance(value, list):
            return [_scrub_page_type_config_value(item) for item in value]
        if isinstance(value, dict):
            scrubbed_dict: dict[str, Any] = {}
            for k, v in value.items():
                key_str = str(k)
                new_key = entity_map[key_str] if key_str in entity_map else key_str
                # Built-in character IDs ship with Flyscreen, so they carry nothing personal.
                keep = key_str == "character" and v in BUILTIN_CHARACTERS
                scrubbed_dict[new_key] = v if keep else _scrub_page_type_config_value(v)
            return scrubbed_dict
        return copy.deepcopy(value)

    scrubbed_views: list[dict[str, Any]] = []
    if isinstance(source_views, list):
        for view in source_views:
            if not isinstance(view, dict):
                continue
            path_placeholder, view_num = _register_view_path(str(view.get("path", "")))
            if isinstance(view.get("page_type"), str):
                scrubbed_page_type_ref: dict[str, Any] = {
                    "path": path_placeholder,
                    "title": f"View {view_num}",
                    "page_type": view["page_type"],
                }
                if isinstance(view.get("config"), dict) and view["config"]:
                    scrubbed_page_type_ref["config"] = _scrub_page_type_config_value(view["config"])
                scrubbed_views.append(scrubbed_page_type_ref)
                continue
            scrubbed_sections: list[dict[str, Any]] = []
            for section in view.get("sections", ()):
                if not isinstance(section, dict):
                    continue
                sec_title = _register_section(str(section.get("title", "")))
                scrubbed_groups: list[dict[str, Any]] = []
                for group in section.get("groups", ()):
                    if not isinstance(group, dict):
                        continue
                    grp_heading = _register_section(str(group.get("heading", "")))
                    scrubbed_items: list[dict[str, Any]] = []
                    for item in group.get("items", ()):
                        if not isinstance(item, dict) or not isinstance(item.get("entity"), str):
                            continue
                        orig_eid = item["entity"]
                        new_eid = _register_entity(orig_eid)
                        scrubbed_item: dict[str, Any] = {
                            "entity": new_eid,
                            "type": item.get("type", orig_eid.partition(".")[0]),
                        }
                        if "name" in item:
                            scrubbed_item["name"] = entity_label_map[orig_eid]
                        for field in ("span", "confirm", "sparkline", "style"):
                            if field in item:
                                scrubbed_item[field] = item[field]
                        scrubbed_items.append(scrubbed_item)
                    if scrubbed_items:
                        scrubbed_group: dict[str, Any] = {
                            "heading": grp_heading,
                            "items": scrubbed_items,
                        }
                        for field in ("layout", "style"):
                            if field in group:
                                scrubbed_group[field] = group[field]
                        scrubbed_groups.append(scrubbed_group)
                if scrubbed_groups:
                    scrubbed_sections.append({"title": sec_title, "groups": scrubbed_groups})

            scrubbed_view: dict[str, Any] = {
                "path": path_placeholder,
                "title": f"View {view_num}",
                "sections": scrubbed_sections,
            }
            if "max_columns" in view:
                scrubbed_view["max_columns"] = view["max_columns"]
            scrubbed_views.append(scrubbed_view)

    scrubbed_tiles: list[dict[str, Any]] = []
    if isinstance(source_tiles, list):
        for tile in source_tiles:
            if not isinstance(tile, dict) or not isinstance(tile.get("entity"), str):
                continue
            orig_eid = tile["entity"]
            new_eid = _register_entity(orig_eid)
            scrubbed_tile: dict[str, Any] = {
                "entity": new_eid,
                "type": tile.get("type", orig_eid.partition(".")[0]),
            }
            if "name" in tile:
                scrubbed_tile["name"] = entity_label_map[orig_eid]
            for field in ("span", "confirm", "sparkline", "style"):
                if field in tile:
                    scrubbed_tile[field] = tile[field]
            scrubbed_tiles.append(scrubbed_tile)

    scrubbed_overlay: dict[str, Any] = {"version": 1}
    if isinstance(overlay, dict):
        if "version" in overlay:
            scrubbed_overlay["version"] = overlay["version"]
        if "theme" in overlay:
            scrubbed_overlay["theme"] = overlay["theme"]
        if exported_css:
            scrubbed_overlay["css"] = "custom.css"
        if isinstance(overlay.get("defaults"), dict):
            scrubbed_overlay["defaults"] = copy.deepcopy(overlay["defaults"])
        if isinstance(overlay.get("views"), dict):
            ov_views: dict[str, Any] = {}
            for raw_view_key, rule in overlay["views"].items():
                placeholder, _ = _register_view_path(str(raw_view_key))
                ov_views[placeholder] = copy.deepcopy(rule)
            if ov_views:
                scrubbed_overlay["views"] = ov_views
        if isinstance(overlay.get("sections"), dict):
            ov_sections: dict[str, Any] = {}
            for raw_sec_key, rule in overlay["sections"].items():
                placeholder = _register_section(str(raw_sec_key))
                if placeholder:
                    ov_sections[placeholder] = copy.deepcopy(rule)
            if ov_sections:
                scrubbed_overlay["sections"] = ov_sections
        if isinstance(overlay.get("entities"), dict):
            ov_entities: dict[str, Any] = {}
            for raw_eid, rule in overlay["entities"].items():
                new_eid = _register_entity(str(raw_eid))
                new_rule = copy.deepcopy(rule)
                if "name" in new_rule:
                    new_rule["name"] = entity_label_map[str(raw_eid)]
                ov_entities[new_eid] = new_rule
            if ov_entities:
                scrubbed_overlay["entities"] = ov_entities
        if isinstance(overlay.get("custom_pages"), list):
            ov_custom_pages: list[dict[str, Any]] = []
            for wv in overlay["custom_pages"]:
                if not isinstance(wv, dict) or not isinstance(wv.get("page_type"), str):
                    continue
                path_placeholder, view_num = _register_view_path(str(wv.get("path", "")))
                scrubbed_wv: dict[str, Any] = {
                    "path": path_placeholder,
                    "title": f"View {view_num}",
                    "page_type": wv["page_type"],
                }
                if isinstance(wv.get("config"), dict) and wv["config"]:
                    scrubbed_wv["config"] = _scrub_page_type_config_value(wv["config"])
                allow = wv.get("allow") if isinstance(wv.get("allow"), dict) else {}
                scrubbed_allow: dict[str, Any] = {}
                raw_entities = allow.get("entities")
                if isinstance(raw_entities, list) and raw_entities:
                    scrubbed_allow["entities"] = [_register_entity(str(eid)) for eid in raw_entities]
                raw_services = allow.get("services")
                if isinstance(raw_services, list) and raw_services:
                    scrubbed_allow["services"] = [_scrub_service(str(svc)) for svc in raw_services]
                if scrubbed_allow:
                    scrubbed_wv["allow"] = scrubbed_allow
                ov_custom_pages.append(scrubbed_wv)
            if ov_custom_pages:
                scrubbed_overlay["custom_pages"] = ov_custom_pages
    elif exported_css:
        scrubbed_overlay["css"] = "custom.css"

    # Scrub custom CSS comments and registered entity IDs, and warn if personal names remain.
    if exported_css:
        scrubbed_css = _CSS_COMMENT_RE.sub("", exported_css).strip()
        if scrubbed_css:
            for orig_eid in sorted(entity_map, key=len, reverse=True):
                scrubbed_css = re.sub(re.escape(orig_eid), entity_map[orig_eid], scrubbed_css, flags=re.IGNORECASE)
            revalidated_css, reval_warnings = validate_custom_css(scrubbed_css)
            if revalidated_css is None:
                exported_css = ""
                scrubbed_overlay.pop("css", None)
                warnings.extend(reval_warnings)
            else:
                exported_css = revalidated_css
                personal_terms: set[str] = set()
                for key in view_path_map:
                    if len(key) >= 3:
                        personal_terms.add(key)
                for key in section_map:
                    if len(key) >= 3:
                        personal_terms.add(key)
                css_lower = exported_css.lower()
                if any(term in css_lower for term in personal_terms):
                    warnings.append(
                        "Custom CSS may still reference personal view or section names; review before sharing"
                    )
        else:
            exported_css = ""
            scrubbed_overlay.pop("css", None)

    theme = layout.get("theme", DEFAULT_THEME) if isinstance(layout, dict) else DEFAULT_THEME
    reference_dashboard: dict[str, Any] = {"theme": theme, "views": scrubbed_views}
    if not scrubbed_views and scrubbed_tiles:
        reference_dashboard["tiles"] = scrubbed_tiles

    recipe: dict[str, Any] = {
        "version": 1,
        "overlay": scrubbed_overlay,
        "reference_dashboard": reference_dashboard,
    }
    yaml_text = yaml.safe_dump(recipe, sort_keys=False, allow_unicode=True)

    return {
        "recipe": recipe,
        "yaml": yaml_text,
        "custom_css": exported_css,
        "warnings": warnings,
    }


def panel_overlay_target_path(config_dir: Path, unique_id: str | None) -> Path:
    """Return the primary overlay YAML write path for a panel."""
    return overlay_candidate_paths(config_dir, unique_id)[0]


def panel_css_filename(unique_id: str | None, entry_id: str | None = None) -> str:
    """Return the default per-panel custom CSS filename inside <config>/flyscreen/."""
    if unique_id and _UNIQUE_ID_RE.fullmatch(unique_id):
        return f"{unique_id}.css"
    if entry_id and _UNIQUE_ID_RE.fullmatch(entry_id):
        return f"{entry_id}.css"
    return "custom.css"


def _resolve_safe_write_path(target: Path, resolved_base: Path) -> Path:
    """Ensure target is not a symlink and resolves strictly inside resolved_base."""
    if target.is_symlink():
        raise vol.Invalid(f"Refusing to write through symlink {target.name!r}")
    parent = target.parent.resolve()
    if parent != resolved_base and not parent.is_relative_to(resolved_base):
        raise vol.Invalid(f"Target path {target.name!r} escapes {resolved_base}")
    resolved_target = (parent / target.name).resolve() if target.exists() else parent / target.name
    if resolved_target == resolved_base or not resolved_target.is_relative_to(resolved_base):
        raise vol.Invalid(f"Target path {target.name!r} escapes {resolved_base}")
    return target


def _atomic_write_text(target: Path, text: str | bytes, resolved_base: Path) -> None:
    """Atomically write UTF-8 text or raw bytes to target strictly inside resolved_base."""
    safe_target = _resolve_safe_write_path(target, resolved_base)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    # Re-verify parent after creation in case an intermediate component was a symlink.
    resolved_parent = safe_target.parent.resolve()
    if resolved_parent != resolved_base and not resolved_parent.is_relative_to(resolved_base):
        raise vol.Invalid(f"Target directory escapes {resolved_base}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{safe_target.name}.", suffix=".tmp", dir=str(resolved_parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8") if isinstance(text, str) else text)
        os.replace(tmp_path, safe_target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _safe_unlink(target: Path, resolved_base: Path) -> bool:
    """Remove a regular non-symlink file strictly inside resolved_base."""
    if not target.exists() and not target.is_symlink():
        return False
    if target.is_symlink():
        raise vol.Invalid(f"Refusing to delete symlink {target.name!r}")
    resolved = target.resolve()
    if resolved == resolved_base or not resolved.is_relative_to(resolved_base):
        raise vol.Invalid(f"Path {target.name!r} escapes {resolved_base}")
    if not resolved.is_file():
        return False
    resolved.unlink()
    return True


def read_overlay_source_sync(paths: list[Path], base_dir: Path) -> dict[str, Any]:
    """Read the raw overlay YAML and referenced custom CSS for editing in HA."""
    resolved_base = base_dir.resolve()
    for idx, path in enumerate(paths):
        if not path.exists() and not path.is_symlink():
            continue
        try:
            resolved_path = path.resolve()
        except OSError:
            continue
        if resolved_path == resolved_base or not resolved_path.is_relative_to(resolved_base):
            continue
        if not resolved_path.is_file():
            continue
        try:
            if resolved_path.stat().st_size > MAX_OVERLAY_YAML_BYTES:
                continue
            raw_bytes = resolved_path.read_bytes()
            if len(raw_bytes) > MAX_OVERLAY_YAML_BYTES:
                continue
            overlay_yaml = raw_bytes.decode("utf-8")
        except OSError, UnicodeDecodeError:
            continue

        custom_css = ""
        css_file = ""
        try:
            parsed = yaml.safe_load(overlay_yaml)
            if isinstance(parsed, dict) and isinstance(parsed.get("css"), str):
                css_rel = parsed["css"].strip()
                css_file = css_rel
                loaded_css, _warnings = _load_custom_css_file(css_rel, base_dir)
                custom_css = loaded_css
        except yaml.YAMLError:
            pass

        return {
            "path": str(path),
            "overlay_yaml": overlay_yaml,
            "custom_css": custom_css,
            "css_file": css_file,
            "is_shared_fallback": idx > 0,
        }

    return {
        "path": None,
        "overlay_yaml": "",
        "custom_css": "",
        "css_file": "",
        "is_shared_fallback": False,
    }


def _validate_css_rel_path(css_rel: str, resolved_base: Path) -> Path:
    """Validate a relative .css path strictly inside resolved_base for writing."""
    if "\x00" in css_rel or "\\" in css_rel:
        raise vol.Invalid(f"Invalid custom CSS path {css_rel!r}")
    rel = Path(css_rel)
    if rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() != ".css":
        raise vol.Invalid(f"Custom CSS path {css_rel!r} must be a relative .css filename inside flyscreen/")
    if len(rel.parts) != 1:
        raise vol.Invalid("Custom CSS file must be directly inside /config/flyscreen/")
    target = resolved_base / rel.name
    return _resolve_safe_write_path(target, resolved_base)


def save_overlay_sync(
    target_path: Path,
    base_dir: Path,
    overlay_yaml: str,
    *,
    custom_css: str | None = None,
    default_css_file: str = "custom.css",
) -> dict[str, Any]:
    """Validate and atomically save a panel's overlay YAML and optional custom CSS."""
    if not isinstance(overlay_yaml, str):
        raise vol.Invalid("overlay_yaml must be a string")
    if "\x00" in overlay_yaml:
        raise vol.Invalid("overlay_yaml must not contain NUL bytes")
    if len(overlay_yaml.encode("utf-8")) > MAX_OVERLAY_YAML_BYTES:
        raise vol.Invalid(f"overlay_yaml exceeds maximum size of {MAX_OVERLAY_YAML_BYTES} bytes")

    if custom_css is not None and not isinstance(custom_css, str):
        raise vol.Invalid("custom_css must be a string")

    base_dir.mkdir(parents=True, exist_ok=True)
    resolved_base = base_dir.resolve()

    if not overlay_yaml.strip():
        if custom_css is not None and custom_css.strip():
            raise vol.Invalid("Provide overlay_yaml (at least 'version: 1') alongside custom_css")
        deleted = _safe_unlink(target_path, resolved_base)
        if custom_css is not None:
            default_css_path = resolved_base / default_css_file
            _safe_unlink(default_css_path, resolved_base)
        return {"deleted": deleted, "path": None, "css_file": ""}

    try:
        parsed = yaml.safe_load(overlay_yaml)
    except yaml.YAMLError as err:
        raise vol.Invalid(f"Invalid YAML syntax: {err}") from err
    overlay = OVERLAY_SCHEMA(parsed)
    if "css" in overlay:
        _validate_css_rel_path(overlay["css"], resolved_base)

    final_yaml = overlay_yaml
    written_css_file = overlay.get("css", "")

    if custom_css is not None:
        if custom_css.strip():
            validated_css, css_warnings = validate_custom_css(custom_css)
            if validated_css is None:
                raise vol.Invalid("; ".join(css_warnings))
            # Always write custom CSS to this panel's own default file so saving one panel
            # never clobbers a shared CSS file referenced by other panels.
            css_rel = default_css_file
            css_target = _validate_css_rel_path(css_rel, resolved_base)
            _resolve_safe_write_path(target_path, resolved_base)
            if "css" not in overlay:
                suffix = "" if final_yaml.endswith("\n") else "\n"
                candidate_yaml = f"{final_yaml}{suffix}css: {css_rel}\n"
                if len(candidate_yaml.encode("utf-8")) > MAX_OVERLAY_YAML_BYTES:
                    raise vol.Invalid(f"overlay_yaml exceeds maximum size of {MAX_OVERLAY_YAML_BYTES} bytes")
                try:
                    OVERLAY_SCHEMA(yaml.safe_load(candidate_yaml))
                except yaml.YAMLError, vol.Invalid:
                    updated_overlay = dict(overlay)
                    updated_overlay["css"] = css_rel
                    candidate_yaml = yaml.safe_dump(updated_overlay, sort_keys=False, allow_unicode=True)
                    OVERLAY_SCHEMA(yaml.safe_load(candidate_yaml))
                final_yaml = candidate_yaml
            elif overlay.get("css") != css_rel:
                updated_overlay = dict(overlay)
                updated_overlay["css"] = css_rel
                candidate_yaml = yaml.safe_dump(updated_overlay, sort_keys=False, allow_unicode=True)
                if len(candidate_yaml.encode("utf-8")) > MAX_OVERLAY_YAML_BYTES:
                    raise vol.Invalid(f"overlay_yaml exceeds maximum size of {MAX_OVERLAY_YAML_BYTES} bytes")
                OVERLAY_SCHEMA(yaml.safe_load(candidate_yaml))
                final_yaml = candidate_yaml
            _atomic_write_text(css_target, validated_css, resolved_base)
            written_css_file = css_rel
        else:
            # Explicit empty custom_css: clear any css reference from this panel's YAML,
            # and unlink only this panel's own default CSS file (never a shared filename).
            if "css" in overlay:
                existing_css = overlay.get("css")
                updated_overlay = dict(overlay)
                updated_overlay.pop("css", None)
                final_yaml = yaml.safe_dump(updated_overlay, sort_keys=False, allow_unicode=True)
                OVERLAY_SCHEMA(yaml.safe_load(final_yaml))
                written_css_file = ""
                if existing_css == default_css_file:
                    _safe_unlink(resolved_base / default_css_file, resolved_base)

    if not final_yaml.endswith("\n"):
        final_yaml += "\n"
    _atomic_write_text(target_path, final_yaml, resolved_base)
    return {
        "deleted": False,
        "path": str(target_path),
        "css_file": written_css_file,
        "overlay_yaml": final_yaml,
    }


def parse_recipe_import_sync(recipe_yaml: str, *, custom_css: str = "") -> dict[str, Any]:
    """Validate an exported shareable recipe (or raw overlay YAML) into editable overlay text."""
    if not isinstance(recipe_yaml, str) or not recipe_yaml.strip():
        raise vol.Invalid("recipe_yaml must be a non-empty YAML string")
    if "\x00" in recipe_yaml:
        raise vol.Invalid("recipe_yaml must not contain NUL bytes")
    if len(recipe_yaml.encode("utf-8")) > MAX_OVERLAY_YAML_BYTES:
        raise vol.Invalid(f"recipe_yaml exceeds maximum size of {MAX_OVERLAY_YAML_BYTES} bytes")
    try:
        parsed = yaml.safe_load(recipe_yaml)
    except yaml.YAMLError as err:
        raise vol.Invalid(f"Invalid YAML syntax: {err}") from err
    if not isinstance(parsed, dict):
        raise vol.Invalid("Recipe YAML must be a mapping")

    raw_overlay = parsed["overlay"] if isinstance(parsed.get("overlay"), dict) else parsed
    validated_overlay = OVERLAY_SCHEMA(raw_overlay)

    validated_css = ""
    if custom_css and custom_css.strip():
        checked, css_warnings = validate_custom_css(custom_css)
        if checked is None:
            raise vol.Invalid("; ".join(css_warnings))
        validated_css = checked
    elif "css" in validated_overlay:
        # Imported recipe YAML without companion CSS text: drop dangling css filename reference.
        validated_overlay = dict(validated_overlay)
        validated_overlay.pop("css", None)

    return {
        "overlay": validated_overlay,
        "overlay_yaml": yaml.safe_dump(validated_overlay, sort_keys=False, allow_unicode=True),
        "custom_css": validated_css,
    }


def _resolve_page_types_dir_for_write(base_dir: Path) -> Path:
    """Create and validate <base_dir>/page_types/ strictly inside base_dir."""
    base_dir.mkdir(parents=True, exist_ok=True)
    resolved_base = base_dir.resolve()
    page_types_dir = base_dir / PAGE_TYPES_DIR
    if page_types_dir.is_symlink():
        raise vol.Invalid("Flyscreen page types directory must not be a symlink")
    page_types_dir.mkdir(parents=True, exist_ok=True)
    resolved_page_types = page_types_dir.resolve()
    if resolved_page_types == resolved_base or not resolved_page_types.is_relative_to(resolved_base):
        raise vol.Invalid(f"Flyscreen page types directory escapes {base_dir}")
    return resolved_page_types


def list_installed_page_types_sync(base_dir: Path) -> list[dict[str, Any]]:
    """List installed drop-in page types under <base_dir>/page_types/."""
    page_types_dir = base_dir / PAGE_TYPES_DIR
    if not page_types_dir.exists() or page_types_dir.is_symlink():
        return []
    try:
        resolved_base = base_dir.resolve()
        resolved_page_types = page_types_dir.resolve()
    except OSError:
        return []
    if resolved_page_types == resolved_base or not resolved_page_types.is_relative_to(resolved_base):
        return []
    if not resolved_page_types.is_dir():
        return []

    found: list[dict[str, Any]] = []
    for js_path in sorted(resolved_page_types.glob("*.js")):
        if js_path.is_symlink() or not js_path.is_file():
            continue
        name = js_path.stem
        if not PAGE_TYPE_NAME_RE.fullmatch(name):
            continue
        try:
            js_size = js_path.stat().st_size
        except OSError:
            continue
        if js_size > MAX_PAGE_TYPE_JS_BYTES:
            continue

        css_path = resolved_page_types / f"{name}.css"
        has_css = False
        css_size = 0
        if css_path.exists() and not css_path.is_symlink() and css_path.is_file():
            try:
                css_size = css_path.stat().st_size
                has_css = css_size <= MAX_PAGE_TYPE_CSS_BYTES
            except OSError:
                pass

        manifest_path = resolved_page_types / f"{name}.json"
        has_manifest = False
        manifest_data: dict[str, Any] | None = None
        if manifest_path.exists() and not manifest_path.is_symlink() and manifest_path.is_file():
            manifest_text, _w, existed = _read_page_type_file(
                page_types_dir,
                resolved_page_types,
                f"{name}.json",
                max_bytes=MAX_PAGE_TYPE_MANIFEST_BYTES,
                required=False,
            )
            if existed and manifest_text is not None:
                try:
                    parsed = json.loads(manifest_text)
                    if isinstance(parsed, dict):
                        manifest_data = PAGE_TYPE_MANIFEST_SCHEMA(parsed)
                        has_manifest = True
                except ValueError, vol.Invalid:
                    pass

        found.append(
            {
                "name": name,
                "js_bytes": js_size,
                "has_css": has_css,
                "css_bytes": css_size if has_css else 0,
                "has_manifest": has_manifest,
                "manifest": manifest_data,
            }
        )
    return found


_REGEX_PREFIX_CHARS = frozenset("(=,:[!&|?{};+*-~^%<>")
_REGEX_PREFIX_KEYWORDS = frozenset({"return", "case", "throw", "in", "of", "typeof", "void", "delete", "else", "do"})


def _strip_js_comments_and_strings(js: str) -> tuple[str, bool]:
    """Strip JS comments, regex literals, and strings, returning (code_only, has_template_literal)."""
    out: list[str] = []
    has_template = False
    expect_regex = True
    i = 0
    n = len(js)
    while i < n:
        ch = js[i]
        nxt = js[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and js[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (js[i] == "*" and js[i + 1] == "/"):
                i += 1
            i = i + 2 if i + 1 < n else n
            out.append(" ")
        elif ch == "/" and expect_regex:
            # Consume JS regex literal (respecting escapes and [...] character classes).
            i += 1
            in_class = False
            while i < n and js[i] != "\n":
                c = js[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    while i < n and js[i].isalpha():
                        i += 1
                    break
                i += 1
            out.append(" ")
            expect_regex = False
        elif ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if js[i] == "\\":
                    i += 2
                    continue
                if js[i] == quote:
                    i += 1
                    break
                i += 1
            out.append(" ")
            expect_regex = False
        elif ch == "`":
            has_template = True
            i += 1
            while i < n:
                if js[i] == "\\":
                    i += 2
                    continue
                if js[i] == "`":
                    i += 1
                    break
                i += 1
            out.append(" ")
            expect_regex = False
        elif ch in ("+", "-") and nxt == ch:
            # Postfix ++ / -- leaves an operand (so a following '/' is division).
            out.append(ch)
            out.append(nxt)
            i += 2
        elif ch.isalpha() or ch in ("_", "$"):
            start = i
            i += 1
            while i < n and (js[i].isalnum() or js[i] in ("_", "$")):
                i += 1
            word = js[start:i]
            out.append(word)
            expect_regex = word in _REGEX_PREFIX_KEYWORDS
        elif ch.isdigit():
            start = i
            i += 1
            while i < n and (js[i].isalnum() or js[i] in (".", "_")):
                i += 1
            out.append(js[start:i])
            expect_regex = False
        else:
            out.append(ch)
            if ch in _REGEX_PREFIX_CHARS:
                expect_regex = True
            elif ch in (")", "]"):
                expect_regex = False
            i += 1
    return "".join(out), has_template


def check_css_chrome44_compat(css: str, *, label: str = "CSS") -> list[str]:
    """Return advisory Chrome 44 / Android 6 WebView compatibility warnings for CSS."""
    if not css:
        return []
    css_no_comments = _CSS_COMMENT_RE.sub(" ", css)
    css_hits = [feature for pattern, feature in _CSS_CHROME44_CHECKS if pattern.search(css_no_comments)]
    if css_hits:
        return [f"{label} uses features ({', '.join(css_hits)}) unsupported on Chrome 44 WebView"]
    return []


def check_page_type_chrome44_compat(js: str, css: str = "") -> list[str]:
    """Return advisory Chrome 44 / Android 6 WebView compatibility warnings for page type JS and CSS."""
    warnings: list[str] = []
    code, has_template = _strip_js_comments_and_strings(js)
    js_hits: list[str] = []
    keywords = sorted(set(_ES6_KEYWORD_RE.findall(code)))
    if keywords:
        js_hits.extend(keywords)
    if _ES6_ARROW_RE.search(code):
        js_hits.append("arrow function (=>)")
    if has_template:
        js_hits.append("template literal (`...`)")
    if _ES6_OPTIONAL_CHAIN_RE.search(code):
        js_hits.append("optional chaining (?.)")
    if _ES6_NULLISH_RE.search(code):
        js_hits.append("nullish coalescing (??)")
    if js_hits:
        warnings.append(
            f"Page type JS uses ES6+ syntax ({', '.join(js_hits)}) that may fail on Android 6 / Chrome 44; use ES5"
        )
    if "registerPageType" not in code:
        warnings.append("Page type JS does not appear to call window.Flyscreen.registerPageType(...)")

    warnings.extend(check_css_chrome44_compat(css, label="Page type CSS"))
    return warnings


def read_page_type_source_sync(base_dir: Path, name: str) -> dict[str, Any]:
    """Read one installed page type's JS, optional CSS, and optional manifest JSON text."""
    if not isinstance(name, str) or not PAGE_TYPE_NAME_RE.fullmatch(name):
        raise PageTypeSourceError("invalid_page_type_name", "Invalid page type name")
    page_types_dir = base_dir / PAGE_TYPES_DIR
    if not page_types_dir.exists() or page_types_dir.is_symlink():
        raise PageTypeSourceError("page_type_not_found", "Page type not found")
    resolved_base = base_dir.resolve()
    resolved_page_types = page_types_dir.resolve()
    if resolved_page_types == resolved_base or not resolved_page_types.is_relative_to(resolved_base):
        raise PageTypeSourceError("page_type_not_found", "Page type not found")

    js_text, _js_warnings, js_existed = _read_page_type_file(
        page_types_dir,
        resolved_page_types,
        f"{name}.js",
        max_bytes=MAX_PAGE_TYPE_JS_BYTES,
        required=True,
    )
    if not js_existed or js_text is None:
        raise PageTypeSourceError("page_type_not_found", "Page type not found")

    css_text, _css_w, _css_existed = _read_page_type_file(
        page_types_dir,
        resolved_page_types,
        f"{name}.css",
        max_bytes=MAX_PAGE_TYPE_CSS_BYTES,
        required=False,
    )
    manifest_text, _m_w, _m_existed = _read_page_type_file(
        page_types_dir,
        resolved_page_types,
        f"{name}.json",
        max_bytes=MAX_PAGE_TYPE_MANIFEST_BYTES,
        required=False,
    )
    return {
        "name": name,
        "js": js_text,
        "css": css_text or "",
        "manifest": manifest_text or "",
    }


def save_page_type_sync(
    base_dir: Path,
    name: str,
    js: str,
    *,
    css: str | None = None,
    manifest: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and atomically save an admin-installed drop-in page type under <base_dir>/page_types/."""
    if not isinstance(name, str) or not PAGE_TYPE_NAME_RE.fullmatch(name):
        raise vol.Invalid("Page type name must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    if not isinstance(js, str) or not js.strip():
        raise vol.Invalid("Page type JavaScript must be a non-empty string")
    if "\x00" in js:
        raise vol.Invalid("Page type JavaScript must not contain NUL bytes")
    js_bytes = len(js.encode("utf-8"))
    if js_bytes > MAX_PAGE_TYPE_JS_BYTES:
        raise vol.Invalid(f"Page type JavaScript exceeds maximum size of {MAX_PAGE_TYPE_JS_BYTES} bytes")

    validated_css: str | None = None
    if css is not None:
        if not isinstance(css, str):
            raise vol.Invalid("Page type CSS must be a string")
        if css.strip():
            checked_css, css_warnings = validate_custom_css(css)
            if checked_css is None:
                raise vol.Invalid("; ".join(css_warnings))
            validated_css = checked_css
        else:
            validated_css = ""

    validated_manifest_text: str | None = None
    if manifest is not None:
        if isinstance(manifest, dict):
            checked_manifest = PAGE_TYPE_MANIFEST_SCHEMA(manifest)
            encoded_manifest = json.dumps(checked_manifest, indent=2) + "\n"
            if len(encoded_manifest.encode("utf-8")) > MAX_PAGE_TYPE_MANIFEST_BYTES:
                raise vol.Invalid(f"Page type manifest exceeds maximum size of {MAX_PAGE_TYPE_MANIFEST_BYTES} bytes")
            validated_manifest_text = encoded_manifest
        elif isinstance(manifest, str):
            if "\x00" in manifest:
                raise vol.Invalid("Page type manifest must not contain NUL bytes")
            if not manifest.strip():
                validated_manifest_text = ""
            else:
                if len(manifest.encode("utf-8")) > MAX_PAGE_TYPE_MANIFEST_BYTES:
                    raise vol.Invalid(
                        f"Page type manifest exceeds maximum size of {MAX_PAGE_TYPE_MANIFEST_BYTES} bytes"
                    )
                try:
                    parsed_manifest = json.loads(manifest)
                except ValueError as err:
                    raise vol.Invalid(f"Invalid page type manifest JSON: {err}") from err
                if not isinstance(parsed_manifest, dict):
                    raise vol.Invalid("Page type manifest root must be a JSON object")
                checked_manifest = PAGE_TYPE_MANIFEST_SCHEMA(parsed_manifest)
                validated_manifest_text = json.dumps(checked_manifest, indent=2) + "\n"
        else:
            raise vol.Invalid("Page type manifest must be a JSON string or object")

    resolved_page_types = _resolve_page_types_dir_for_write(base_dir)
    js_target = _resolve_safe_write_path(resolved_page_types / f"{name}.js", resolved_page_types)
    css_target = resolved_page_types / f"{name}.css"
    manifest_target = resolved_page_types / f"{name}.json"
    if validated_css is not None:
        _resolve_safe_write_path(css_target, resolved_page_types)
    if validated_manifest_text is not None:
        _resolve_safe_write_path(manifest_target, resolved_page_types)

    # Snapshot existing files for best-effort rollback and write manifest/CSS before JS
    # so a new JS file is never paired with a stale wider manifest on partial failure.
    snapshots: dict[Path, str | None] = {}
    for path in (manifest_target, css_target, js_target):
        if path.is_file() and not path.is_symlink():
            try:
                snapshots[path] = path.read_text(encoding="utf-8")
            except OSError:
                snapshots[path] = None
        else:
            snapshots[path] = None

    try:
        if validated_manifest_text is not None:
            if validated_manifest_text:
                _atomic_write_text(manifest_target, validated_manifest_text, resolved_page_types)
            else:
                _safe_unlink(manifest_target, resolved_page_types)

        if validated_css is not None:
            if validated_css:
                _atomic_write_text(
                    css_target,
                    validated_css if validated_css.endswith("\n") else f"{validated_css}\n",
                    resolved_page_types,
                )
            else:
                _safe_unlink(css_target, resolved_page_types)

        _atomic_write_text(js_target, js if js.endswith("\n") else f"{js}\n", resolved_page_types)
    except OSError:
        for path, previous in snapshots.items():
            try:
                if previous is None:
                    _safe_unlink(path, resolved_page_types)
                else:
                    _atomic_write_text(path, previous, resolved_page_types)
            except OSError, vol.Invalid:
                pass
        raise

    effective_css = (
        validated_css
        if validated_css is not None
        else (css_target.read_text(encoding="utf-8") if css_target.is_file() and not css_target.is_symlink() else "")
    )
    compat_warnings = check_page_type_chrome44_compat(js, effective_css)

    return {
        "name": name,
        "js_bytes": js_bytes,
        "has_css": bool(css_target.is_file()),
        "has_manifest": bool(manifest_target.is_file()),
        "warnings": compat_warnings,
    }


def delete_page_type_sync(base_dir: Path, name: str) -> bool:
    """Delete one drop-in page type's files strictly inside <base_dir>/page_types/."""
    if not isinstance(name, str) or not PAGE_TYPE_NAME_RE.fullmatch(name):
        raise vol.Invalid("Page type name must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    page_types_dir = base_dir / PAGE_TYPES_DIR
    if not page_types_dir.exists() or page_types_dir.is_symlink():
        return False
    resolved_base = base_dir.resolve()
    resolved_page_types = page_types_dir.resolve()
    if resolved_page_types == resolved_base or not resolved_page_types.is_relative_to(resolved_base):
        raise vol.Invalid(f"Flyscreen page types directory escapes {base_dir}")
    deleted_any = False
    for suffix in (".js", ".css", ".json"):
        if _safe_unlink(resolved_page_types / f"{name}{suffix}", resolved_page_types):
            deleted_any = True
    return deleted_any


async def async_read_overlay_source(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Read raw overlay YAML and custom CSS for one panel."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    paths = overlay_candidate_paths(base_dir.parent, entry.unique_id)
    return await hass.async_add_executor_job(read_overlay_source_sync, paths, base_dir)


async def async_save_overlay(
    hass: HomeAssistant,
    entry: ConfigEntry,
    overlay_yaml: str,
    *,
    custom_css: str | None = None,
) -> dict[str, Any]:
    """Validate and save one panel's overlay YAML and optional custom CSS."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    target = panel_overlay_target_path(base_dir.parent, entry.unique_id)
    default_css = panel_css_filename(entry.unique_id, entry.entry_id)
    return await hass.async_add_executor_job(
        lambda: save_overlay_sync(target, base_dir, overlay_yaml, custom_css=custom_css, default_css_file=default_css)
    )


async def async_list_available_page_types(hass: HomeAssistant) -> list[dict[str, Any]]:
    """List built-in page types followed by installed ones; a later name replaces an earlier one."""
    built_in = await hass.async_add_executor_job(list_installed_page_types_sync, BUILT_IN_PAGE_TYPES.parent)
    return built_in + await async_list_installed_page_types(hass)


async def async_list_installed_page_types(hass: HomeAssistant) -> list[dict[str, Any]]:
    """List installed drop-in page types under <config>/flyscreen/page_types/."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    return await hass.async_add_executor_job(list_installed_page_types_sync, base_dir)


async def async_read_page_type_source(hass: HomeAssistant, name: str) -> dict[str, Any]:
    """Read source files for one installed drop-in page type."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    return await hass.async_add_executor_job(read_page_type_source_sync, base_dir, name)


async def async_save_page_type(
    hass: HomeAssistant,
    name: str,
    js: str,
    *,
    css: str | None = None,
    manifest: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and save one drop-in page type."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    return await hass.async_add_executor_job(
        lambda: save_page_type_sync(base_dir, name, js, css=css, manifest=manifest)
    )


async def async_delete_page_type(hass: HomeAssistant, name: str) -> bool:
    """Delete one drop-in page type's files."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    return await hass.async_add_executor_job(delete_page_type_sync, base_dir, name)
