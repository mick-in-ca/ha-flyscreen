"""Pure overlay YAML loader, CSS validator, widget loader, rule applier, and recipe exporter."""

import copy
import json
import logging
import math
import re
from pathlib import Path
from typing import Any

import voluptuous as vol
import yaml
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import (
    CONFIRM_STYLES,
    DEFAULT_THEME,
    GROUP_LAYOUTS,
    MAX_CUSTOM_CSS_BYTES,
    MAX_WIDGET_CONFIG_BYTES,
    MAX_WIDGET_CSS_BYTES,
    MAX_WIDGET_ENTITIES,
    MAX_WIDGET_JS_BYTES,
    MAX_WIDGET_MANIFEST_BYTES,
    MAX_WIDGET_SERVICES,
    MAX_WIDGET_VIEWS,
    SPARKLINE_TYPES,
    THEMES,
    TILE_STYLES,
    WIDGETS_DIR,
)
from .layout import LAYOUT_DIR, LAYOUT_SCHEMA, VIEW_SCHEMA

_LOGGER = logging.getLogger(__name__)

DEFAULT_OVERLAY_FILE = "overlay.yaml"
MAX_OVERLAY_YAML_BYTES = 64 * 1024
MAX_WIDGET_CONFIG_DEPTH = 6
OVERLAY_SPARKLINE_VALUES = (*SPARKLINE_TYPES, "none")

WIDGET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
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
    },
    extra=vol.PREVENT_EXTRA,
)


def _valid_widget_name(value: Any) -> str:
    """Validate a safe lowercase widget identifier (no path separators or traversal)."""
    if not isinstance(value, str) or not WIDGET_NAME_RE.fullmatch(value):
        raise vol.Invalid("widget name must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    return value


def _valid_service_name(value: Any) -> str:
    """Validate a Home Assistant domain.service identifier."""
    if not isinstance(value, str) or not SERVICE_NAME_RE.fullmatch(value):
        raise vol.Invalid("service must be a lowercase 'domain.service' identifier")
    return value


def _validate_json_value(value: Any, *, depth: int = 0) -> None:
    """Ensure a value is strictly JSON-safe with bounded nesting depth."""
    if depth > MAX_WIDGET_CONFIG_DEPTH:
        raise vol.Invalid(f"nesting depth exceeds maximum of {MAX_WIDGET_CONFIG_DEPTH}")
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


def _valid_widget_config(value: Any) -> dict[str, Any]:
    """Validate a JSON-safe widget config dictionary within the byte cap."""
    if not isinstance(value, dict):
        raise vol.Invalid("widget config must be a mapping")
    _validate_json_value(value, depth=0)
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as err:
        raise vol.Invalid(f"widget config must be JSON-serializable: {err}") from err
    if len(encoded) > MAX_WIDGET_CONFIG_BYTES:
        raise vol.Invalid(f"widget config exceeds maximum size of {MAX_WIDGET_CONFIG_BYTES} bytes")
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


WIDGET_ALLOW_SCHEMA = vol.Schema(
    {
        vol.Optional("entities", default=list): vol.All(
            [cv.entity_id],
            vol.Length(max=MAX_WIDGET_ENTITIES),
        ),
        vol.Optional("services", default=list): vol.All(
            [_valid_service_name],
            vol.Length(max=MAX_WIDGET_SERVICES),
        ),
    },
    extra=vol.PREVENT_EXTRA,
)

WIDGET_VIEW_SCHEMA = vol.Schema(
    {
        vol.Required("path"): _clean_text(64),
        vol.Required("title"): _clean_text(80),
        vol.Required("widget"): _valid_widget_name,
        vol.Optional("config", default=dict): _valid_widget_config,
        vol.Optional("allow", default=lambda: {"entities": [], "services": []}): WIDGET_ALLOW_SCHEMA,
    },
    extra=vol.PREVENT_EXTRA,
)

WIDGET_MANIFEST_SCHEMA = vol.Schema(
    {
        vol.Optional("version"): vol.All(_strict_int, vol.In((1,))),
        vol.Optional("name"): _clean_text(80),
        vol.Optional("description"): _clean_text(256),
        vol.Optional("entities"): vol.All([cv.entity_id], vol.Length(max=MAX_WIDGET_ENTITIES)),
        vol.Optional("services"): vol.All([_valid_service_name], vol.Length(max=MAX_WIDGET_SERVICES)),
    },
    extra=vol.PREVENT_EXTRA,
)


def _unique_widget_views(value: Any) -> list[dict[str, Any]]:
    """Validate widget_views list with unique case-insensitive view paths."""
    if not isinstance(value, list):
        raise vol.Invalid("widget_views must be a list")
    if len(value) > MAX_WIDGET_VIEWS:
        raise vol.Invalid(f"widget_views may define at most {MAX_WIDGET_VIEWS} entries")
    seen_paths: set[str] = set()
    result: list[dict[str, Any]] = []
    for raw_entry in value:
        entry = WIDGET_VIEW_SCHEMA(raw_entry)
        path_key = entry["path"].lower()
        if path_key in seen_paths:
            raise vol.Invalid(f"duplicate widget_views path {entry['path']!r}")
        seen_paths.add(path_key)
        result.append(entry)
    return result


OVERLAY_SCHEMA = vol.Schema(
    {
        vol.Required("version"): vol.All(_strict_int, vol.In((1,))),
        vol.Optional("theme"): vol.In(THEMES),
        vol.Optional("css"): _clean_text(256),
        vol.Optional("defaults"): DEFAULTS_RULE_SCHEMA,
        vol.Optional("views"): _unique_ci_mapping(VIEW_RULE_SCHEMA),
        vol.Optional("sections"): _unique_ci_mapping(SECTION_RULE_SCHEMA),
        vol.Optional("entities"): vol.Schema({cv.entity_id: ENTITY_RULE_SCHEMA}, extra=vol.PREVENT_EXTRA),
        vol.Optional("widget_views"): _unique_widget_views,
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


def validate_custom_css(raw_css: str) -> tuple[str | None, list[str]]:
    """Validate untrusted custom CSS against local-only and XSS/injection rules."""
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


def _read_widget_file(
    widgets_dir: Path,
    resolved_widgets_dir: Path,
    filename: str,
    *,
    max_bytes: int,
    required: bool,
) -> tuple[str | None, list[str], bool]:
    """Read a UTF-8 widget file strictly inside resolved_widgets_dir without symlink escapes."""
    file_path = widgets_dir / filename
    if not file_path.exists() and not file_path.is_symlink():
        if required:
            return None, [f"Widget file {filename!r} not found"], False
        return None, [], False

    try:
        resolved_file = file_path.resolve()
    except OSError as err:
        return None, [f"Could not resolve widget file {filename!r}: {err}"], True

    if resolved_file == resolved_widgets_dir or not resolved_file.is_relative_to(resolved_widgets_dir):
        return None, [f"Widget file {filename!r} escapes {widgets_dir}"], True

    if not resolved_file.is_file():
        return None, [f"Widget file {filename!r} is not a regular file"], True

    try:
        size = resolved_file.stat().st_size
    except OSError as err:
        return None, [f"Could not stat widget file {filename!r}: {err}"], True

    if size > max_bytes:
        return None, [f"Widget file {filename!r} exceeds maximum size of {max_bytes} bytes"], True

    try:
        raw_bytes = resolved_file.read_bytes()
    except OSError as err:
        return None, [f"Could not read widget file {filename!r}: {err}"], True

    if len(raw_bytes) > max_bytes:
        return None, [f"Widget file {filename!r} exceeds maximum size of {max_bytes} bytes"], True

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as err:
        return None, [f"Widget file {filename!r} is not valid UTF-8: {err}"], True

    if "\x00" in text:
        return None, [f"Widget file {filename!r} contains forbidden NUL byte"], True

    return text, [], True


def load_widgets_sync(widget_views: list[dict[str, Any]] | None, base_dir: Path) -> dict[str, Any]:
    """Load, validate, and intersect allowlists for overlay widget_views from <base_dir>/widgets/."""
    if not widget_views:
        return {"widgets": [], "widget_views": [], "widget_css": "", "warnings": []}

    warnings: list[str] = []
    widgets_dir = base_dir / WIDGETS_DIR
    try:
        resolved_base = base_dir.resolve()
        if not widgets_dir.exists() and not widgets_dir.is_symlink():
            warning = f"Flyscreen widgets directory {widgets_dir} not found"
            _LOGGER.warning("%s", warning)
            return {"widgets": [], "widget_views": [], "widget_css": "", "warnings": [warning]}
        resolved_widgets_dir = widgets_dir.resolve()
    except OSError as err:
        warning = f"Could not resolve Flyscreen widgets directory: {err}"
        _LOGGER.warning("%s", warning)
        return {"widgets": [], "widget_views": [], "widget_css": "", "warnings": [warning]}

    if resolved_widgets_dir == resolved_base or not resolved_widgets_dir.is_relative_to(resolved_base):
        warning = f"Flyscreen widgets directory escapes {base_dir}"
        _LOGGER.warning("%s", warning)
        return {"widgets": [], "widget_views": [], "widget_css": "", "warnings": [warning]}

    if not resolved_widgets_dir.is_dir():
        warning = f"Flyscreen widgets path {widgets_dir} is not a directory"
        _LOGGER.warning("%s", warning)
        return {"widgets": [], "widget_views": [], "widget_css": "", "warnings": [warning]}

    loaded_widgets: list[dict[str, Any]] = []
    compiled_views: list[dict[str, Any]] = []
    css_by_widget: dict[str, str] = {}

    for view in widget_views:
        if not isinstance(view, dict):
            continue
        name = view.get("widget")
        if not isinstance(name, str) or not WIDGET_NAME_RE.fullmatch(name):
            warnings.append(f"Rejected invalid widget name {name!r}")
            continue

        js_text, js_warnings, _ = _read_widget_file(
            widgets_dir,
            resolved_widgets_dir,
            f"{name}.js",
            max_bytes=MAX_WIDGET_JS_BYTES,
            required=True,
        )
        if js_text is None:
            warnings.extend(js_warnings)
            continue

        manifest_text, manifest_warnings, manifest_existed = _read_widget_file(
            widgets_dir,
            resolved_widgets_dir,
            f"{name}.json",
            max_bytes=MAX_WIDGET_MANIFEST_BYTES,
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
                manifest = WIDGET_MANIFEST_SCHEMA(parsed_manifest)
            except (ValueError, vol.Invalid) as err:
                warnings.append(f"Rejected widget {name!r}: invalid manifest {name}.json: {err}")
                continue

        allow = view.get("allow") if isinstance(view.get("allow"), dict) else {}
        panel_entities = _dedupe_preserve_order(list(allow.get("entities", ())))
        panel_services = _dedupe_preserve_order(list(allow.get("services", ())))

        # Server-side narrow-only intersection: a widget manifest can only narrow, never widen.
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

        css_text, css_file_warnings, css_existed = _read_widget_file(
            widgets_dir,
            resolved_widgets_dir,
            f"{name}.css",
            max_bytes=MAX_WIDGET_CSS_BYTES,
            required=False,
        )
        widget_css_part = ""
        if css_existed:
            if css_text is None:
                warnings.extend(css_file_warnings)
            else:
                validated_css, css_warnings = validate_custom_css(css_text)
                if validated_css is None:
                    warnings.extend(css_warnings)
                else:
                    widget_css_part = validated_css

        if widget_css_part and name not in css_by_widget:
            css_by_widget[name] = widget_css_part

        config_copy = copy.deepcopy(view.get("config", {})) if isinstance(view.get("config"), dict) else {}
        compiled_view: dict[str, Any] = {
            "path": view["path"],
            "title": view["title"],
            "widget": name,
        }
        if config_copy:
            compiled_view["config"] = copy.deepcopy(config_copy)

        compiled_views.append(compiled_view)
        loaded_widgets.append(
            {
                "path": view["path"],
                "title": view["title"],
                "widget": name,
                "config": config_copy,
                "entities": effective_entities,
                "services": effective_services,
                "js": js_text,
                "css": widget_css_part,
                "has_manifest": manifest is not None,
            }
        )

    combined_css = ""
    for widget_name, css_chunk in css_by_widget.items():
        candidate = f"{combined_css}\n{css_chunk}" if combined_css else css_chunk
        validated_combined, combined_warnings = validate_custom_css(candidate)
        if validated_combined is None:
            warnings.append(f"Omitted CSS for widget {widget_name!r}: {'; '.join(combined_warnings)}")
        else:
            combined_css = validated_combined

    return {
        "widgets": loaded_widgets,
        "widget_views": compiled_views,
        "widget_css": combined_css,
        "warnings": warnings,
    }


def _load_overlay_and_widgets_sync(paths: list[Path], base_dir: Path) -> dict[str, Any]:
    """Load overlay YAML, custom CSS, and any configured drop-in widgets in one executor call."""
    result = load_overlay_sync(paths, base_dir)
    overlay = result["overlay"]
    widget_views = overlay.get("widget_views") if isinstance(overlay, dict) else None
    widget_result = load_widgets_sync(widget_views, base_dir)
    return {
        **result,
        "warnings": [*result["warnings"], *widget_result["warnings"]],
        "widgets": widget_result["widgets"],
        "widget_views": widget_result["widget_views"],
        "widget_css": widget_result["widget_css"],
    }


async def async_load_overlay(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Load this panel's optional overlay YAML, custom CSS, and drop-in widgets from <config>/flyscreen/."""
    base_dir = Path(hass.config.path(LAYOUT_DIR))
    paths = overlay_candidate_paths(base_dir.parent, entry.unique_id)
    return await hass.async_add_executor_job(_load_overlay_and_widgets_sync, paths, base_dir)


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

    widget_entities_registered = False

    def _ensure_widget_entities_registered() -> None:
        nonlocal widget_entities_registered
        if widget_entities_registered:
            return
        widget_entities_registered = True
        if isinstance(overlay, dict) and isinstance(overlay.get("widget_views"), list):
            for wv in overlay["widget_views"]:
                if not isinstance(wv, dict):
                    continue
                allow = wv.get("allow")
                if isinstance(allow, dict) and isinstance(allow.get("entities"), list):
                    for raw_eid in allow["entities"]:
                        if isinstance(raw_eid, str):
                            _register_entity(raw_eid)

    def _scrub_widget_config_value(value: Any) -> Any:
        _ensure_widget_entities_registered()
        if isinstance(value, str):
            if value in entity_map:
                return entity_map[value]
            return "<redacted>"
        if isinstance(value, list):
            return [_scrub_widget_config_value(item) for item in value]
        if isinstance(value, dict):
            scrubbed_dict: dict[str, Any] = {}
            for k, v in value.items():
                key_str = str(k)
                new_key = entity_map[key_str] if key_str in entity_map else key_str
                scrubbed_dict[new_key] = _scrub_widget_config_value(v)
            return scrubbed_dict
        return copy.deepcopy(value)

    scrubbed_views: list[dict[str, Any]] = []
    if isinstance(source_views, list):
        for view in source_views:
            if not isinstance(view, dict):
                continue
            path_placeholder, view_num = _register_view_path(str(view.get("path", "")))
            if isinstance(view.get("widget"), str):
                scrubbed_widget_ref: dict[str, Any] = {
                    "path": path_placeholder,
                    "title": f"View {view_num}",
                    "widget": view["widget"],
                }
                if isinstance(view.get("config"), dict) and view["config"]:
                    scrubbed_widget_ref["config"] = _scrub_widget_config_value(view["config"])
                scrubbed_views.append(scrubbed_widget_ref)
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
        if isinstance(overlay.get("widget_views"), list):
            ov_widget_views: list[dict[str, Any]] = []
            for wv in overlay["widget_views"]:
                if not isinstance(wv, dict) or not isinstance(wv.get("widget"), str):
                    continue
                path_placeholder, view_num = _register_view_path(str(wv.get("path", "")))
                scrubbed_wv: dict[str, Any] = {
                    "path": path_placeholder,
                    "title": f"View {view_num}",
                    "widget": wv["widget"],
                }
                if isinstance(wv.get("config"), dict) and wv["config"]:
                    scrubbed_wv["config"] = _scrub_widget_config_value(wv["config"])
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
                ov_widget_views.append(scrubbed_wv)
            if ov_widget_views:
                scrubbed_overlay["widget_views"] = ov_widget_views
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
