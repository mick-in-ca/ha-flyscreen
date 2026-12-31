"""Built-in and user-installed pluggable themes under /config/flyscreen/themes/."""

import copy
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .const import (
    BUILTIN_THEMES,
    DEFAULT_THEME,
    MAX_THEME_CSS_BYTES,
    MAX_THEME_META_BYTES,
    THEME_BASES,
    THEMES_SUBDIR,
)
from .overlay import (
    _safe_unlink,
    check_css_chrome44_compat,
    validate_custom_css,
)
from .packs import (
    clean_text,
    next_version,
    read_pack_file,
    resolve_dir_for_read,
    resolve_dir_for_write,
    strict_int,
    unique_art_slots,
    write_pack,
)

_LOGGER = logging.getLogger(__name__)

FLYSCREEN_DIR = "flyscreen"
FRONTEND_DIR = Path(__file__).parent / "frontend"
BUILTIN_THEMES_DIR = FRONTEND_DIR / "themes"
THEME_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CSS_RULE_RE = re.compile(r"([^{}]+)\{[^{}]*\}", re.DOTALL)


class ThemeSourceError(ValueError):
    """Raised when reading a theme fails due to invalid ID or missing/corrupt files."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def is_valid_theme_id(value: Any) -> bool:
    """Return True if value is a safe lowercase theme slug."""
    return isinstance(value, str) and bool(THEME_NAME_RE.fullmatch(value))


def valid_theme_id(value: Any) -> str:
    """Validate a safe lowercase theme slug (no path separators or traversal)."""
    if not is_valid_theme_id(value):
        raise vol.Invalid("Theme ID must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    return str(value)


CUSTOM_THEME_META_SCHEMA = vol.Schema(
    {
        vol.Required("id"): valid_theme_id,
        vol.Required("name"): clean_text(40),
        vol.Optional("version", default=1): vol.All(strict_int, vol.Range(min=1, max=10_000)),
        vol.Optional("base", default="minimal"): vol.In(THEME_BASES),
        vol.Optional("description"): clean_text(256),
        vol.Optional("art_slots", default=list): unique_art_slots,
    },
    extra=vol.PREVENT_EXTRA,
)


@lru_cache(maxsize=4)
def _load_builtin_meta(theme_id: str) -> dict[str, Any]:
    """Load one built-in theme's JSON metadata from frontend/themes/."""
    path = BUILTIN_THEMES_DIR / f"{theme_id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        "id": str(raw["id"]),
        "name": str(raw["name"]),
        "version": int(raw["version"]),
        "base": "none",
        "builtin": True,
        "description": str(raw.get("description", "")),
        "art_slots": [],
    }


@lru_cache(maxsize=4)
def extract_builtin_theme_css(theme_id: str) -> str:
    """Extract read-only CSS blocks belonging to a built-in theme from panel.css."""
    if theme_id not in BUILTIN_THEMES:
        return ""
    panel_css = (FRONTEND_DIR / "panel.css").read_text(encoding="utf-8")
    token = f"body.theme-{theme_id}"
    blocks: list[str] = []
    for match in _CSS_RULE_RE.finditer(panel_css):
        selector = match.group(1)
        # The regex cannot see nesting: a theme rule inside @media would lose its wrapper (a test forbids one).
        if "@" in selector:
            continue
        if token in selector:
            blocks.append(match.group(0).strip())
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def builtin_themes_catalog() -> dict[str, dict[str, Any]]:
    """Return runtime catalog entries for built-in themes (CSS is served in panel.css)."""
    catalog: dict[str, dict[str, Any]] = {}
    for theme_id in BUILTIN_THEMES:
        meta = copy.deepcopy(_load_builtin_meta(theme_id))
        meta["css"] = ""
        catalog[theme_id] = meta
    return catalog


def _load_one_custom_theme_sync(themes_dir: Path, resolved_themes: Path, theme_id: str) -> dict[str, Any] | None:
    """Load and validate one custom theme (<id>.json + optional <id>.css), or return None."""
    if not is_valid_theme_id(theme_id) or theme_id in BUILTIN_THEMES:
        return None
    meta_text, meta_existed = read_pack_file(
        themes_dir,
        resolved_themes,
        f"{theme_id}.json",
        max_bytes=MAX_THEME_META_BYTES,
        required=True,
    )
    if not meta_existed or meta_text is None:
        return None
    try:
        parsed = json.loads(meta_text)
        if not isinstance(parsed, dict):
            return None
        meta = CUSTOM_THEME_META_SCHEMA(parsed)
    except (ValueError, vol.Invalid) as err:
        _LOGGER.warning("Ignoring invalid Flyscreen theme %s.json: %s", theme_id, err)
        return None
    if meta["id"] != theme_id:
        _LOGGER.warning("Ignoring Flyscreen theme %s.json: mismatched id %r", theme_id, meta["id"])
        return None

    css_text, css_existed = read_pack_file(
        themes_dir,
        resolved_themes,
        f"{theme_id}.css",
        max_bytes=MAX_THEME_CSS_BYTES,
        required=False,
    )
    validated_css = ""
    if css_existed:
        if css_text is None:
            _LOGGER.warning("Ignoring Flyscreen theme %s: unreadable or oversized %s.css", theme_id, theme_id)
            return None
        checked_css, css_warnings = validate_custom_css(css_text, allow_art=True)
        if checked_css is None:
            _LOGGER.warning("Ignoring Flyscreen theme %s: invalid CSS (%s)", theme_id, "; ".join(css_warnings))
            return None
        validated_css = checked_css

    return {
        "id": meta["id"],
        "name": meta["name"],
        "version": meta["version"],
        "base": meta["base"],
        "builtin": False,
        "description": meta.get("description", ""),
        "art_slots": copy.deepcopy(meta.get("art_slots", [])),
        "css": validated_css,
    }


def load_theme_catalog_sync(base_dir: Path) -> dict[str, dict[str, Any]]:
    """Load built-in and valid user-installed themes into a runtime catalog keyed by ID."""
    catalog = builtin_themes_catalog()
    dirs = resolve_dir_for_read(base_dir, THEMES_SUBDIR)
    if dirs is None:
        return catalog
    themes_dir, resolved_themes = dirs
    for meta_path in sorted(resolved_themes.glob("*.json")):
        if meta_path.is_symlink() or not meta_path.is_file():
            continue
        theme_id = meta_path.stem
        if theme_id in BUILTIN_THEMES or not is_valid_theme_id(theme_id):
            continue
        loaded = _load_one_custom_theme_sync(themes_dir, resolved_themes, theme_id)
        if loaded is not None:
            catalog[theme_id] = loaded
    return catalog


def list_themes_sync(base_dir: Path) -> list[dict[str, Any]]:
    """Return summary metadata for all built-in and installed custom themes."""
    catalog = load_theme_catalog_sync(base_dir)
    result: list[dict[str, Any]] = []
    for theme_id, theme in catalog.items():
        css_bytes = (
            len(extract_builtin_theme_css(theme_id).encode("utf-8"))
            if theme["builtin"]
            else len(theme["css"].encode("utf-8"))
        )
        result.append(
            {
                "id": theme["id"],
                "name": theme["name"],
                "version": theme["version"],
                "base": theme["base"],
                "builtin": theme["builtin"],
                "description": theme.get("description", ""),
                "css_bytes": css_bytes,
                "art_slots": copy.deepcopy(theme.get("art_slots", [])),
            }
        )
    return result


def load_theme_sync(base_dir: Path, theme_id: str) -> dict[str, Any]:
    """Load one theme for runtime use, falling back cleanly to DEFAULT_THEME if missing."""
    catalog = load_theme_catalog_sync(base_dir)
    if theme_id in catalog:
        return catalog[theme_id]
    if theme_id != DEFAULT_THEME:
        _LOGGER.warning("Flyscreen theme %r not found; falling back to %r", theme_id, DEFAULT_THEME)
    return catalog[DEFAULT_THEME]


def read_theme_source_sync(base_dir: Path, theme_id: str) -> dict[str, Any]:
    """Read one built-in or custom theme's editable source (metadata + CSS)."""
    if not is_valid_theme_id(theme_id):
        raise ThemeSourceError("invalid_theme_id", "Theme ID must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    if theme_id in BUILTIN_THEMES:
        meta = copy.deepcopy(_load_builtin_meta(theme_id))
        return {
            **meta,
            "css": extract_builtin_theme_css(theme_id),
        }
    dirs = resolve_dir_for_read(base_dir, THEMES_SUBDIR)
    if dirs is None:
        raise ThemeSourceError("theme_not_found", f"Theme {theme_id!r} not found")
    themes_dir, resolved_themes = dirs
    loaded = _load_one_custom_theme_sync(themes_dir, resolved_themes, theme_id)
    if loaded is None:
        raise ThemeSourceError("theme_not_found", f"Theme {theme_id!r} not found")
    return loaded


def _parse_art_slots(raw_art_slots: list[dict[str, Any]] | str | None) -> list[dict[str, Any]]:
    """Validate optional art_slots passed as either a Python list or JSON string."""
    if raw_art_slots is None:
        return []
    if isinstance(raw_art_slots, list):
        return unique_art_slots(raw_art_slots)
    if isinstance(raw_art_slots, str):
        if "\x00" in raw_art_slots:
            raise vol.Invalid("art_slots must not contain NUL bytes")
        if not raw_art_slots.strip():
            return []
        if len(raw_art_slots.encode("utf-8")) > MAX_THEME_META_BYTES:
            raise vol.Invalid(f"art_slots exceeds maximum size of {MAX_THEME_META_BYTES} bytes")
        try:
            parsed = json.loads(raw_art_slots)
        except ValueError as err:
            raise vol.Invalid(f"Invalid art_slots JSON: {err}") from err
        return unique_art_slots(parsed)
    raise vol.Invalid("art_slots must be a list or JSON string")


def save_theme_sync(
    base_dir: Path,
    theme_id: str,
    *,
    name: str,
    css: str = "",
    base: str = "minimal",
    description: str | None = None,
    art_slots: list[dict[str, Any]] | str | None = None,
) -> dict[str, Any]:
    """Validate and atomically save a custom theme (<id>.json + optional <id>.css)."""
    valid_theme_id(theme_id)
    if theme_id in BUILTIN_THEMES:
        raise vol.Invalid("Built-in themes ('comic', 'minimal') cannot be overwritten; choose a custom theme ID")
    if not isinstance(css, str):
        raise vol.Invalid("Theme CSS must be a string")
    if "\x00" in css:
        raise vol.Invalid("Theme CSS must not contain NUL bytes")
    if len(css.encode("utf-8")) > MAX_THEME_CSS_BYTES:
        raise vol.Invalid(f"Theme CSS exceeds maximum size of {MAX_THEME_CSS_BYTES} bytes")

    validated_css = ""
    if css.strip():
        checked_css, css_warnings = validate_custom_css(css, allow_art=True)
        if checked_css is None:
            raise vol.Invalid("; ".join(css_warnings))
        validated_css = checked_css

    parsed_slots = _parse_art_slots(art_slots)

    meta_input: dict[str, Any] = {
        "id": theme_id,
        "name": name,
        "version": 1,
        "base": base,
    }
    if description is not None and isinstance(description, str) and description.strip():
        meta_input["description"] = description
    elif description is not None and not isinstance(description, str):
        raise vol.Invalid("description must be a string")
    if parsed_slots:
        meta_input["art_slots"] = parsed_slots

    meta = CUSTOM_THEME_META_SCHEMA(meta_input)

    resolved_themes = resolve_dir_for_write(base_dir, THEMES_SUBDIR)
    meta["version"] = next_version(resolved_themes / f"{theme_id}.json")

    meta_to_write: dict[str, Any] = {
        "id": meta["id"],
        "name": meta["name"],
        "version": meta["version"],
        "base": meta["base"],
    }
    if meta.get("description"):
        meta_to_write["description"] = meta["description"]
    if meta.get("art_slots"):
        meta_to_write["art_slots"] = meta["art_slots"]

    meta_text = json.dumps(meta_to_write, indent=2) + "\n"
    if len(meta_text.encode("utf-8")) > MAX_THEME_META_BYTES:
        raise vol.Invalid(f"Theme metadata exceeds maximum size of {MAX_THEME_META_BYTES} bytes")

    write_pack(resolved_themes, theme_id, meta_text, validated_css)

    warnings = check_css_chrome44_compat(validated_css, label="Theme CSS")
    return {
        "id": meta["id"],
        "name": meta["name"],
        "version": meta["version"],
        "base": meta["base"],
        "builtin": False,
        "description": meta.get("description", ""),
        "css_bytes": len(validated_css.encode("utf-8")),
        "art_slots": copy.deepcopy(meta.get("art_slots", [])),
        "warnings": warnings,
    }


def delete_theme_sync(base_dir: Path, theme_id: str) -> bool:
    """Delete one custom theme's files strictly inside <base_dir>/themes/."""
    valid_theme_id(theme_id)
    if theme_id in BUILTIN_THEMES:
        raise vol.Invalid("Built-in themes ('comic', 'minimal') cannot be deleted")
    themes_dir = base_dir / THEMES_SUBDIR
    if not themes_dir.exists() or themes_dir.is_symlink():
        return False
    resolved_base = base_dir.resolve()
    resolved_themes = themes_dir.resolve()
    if resolved_themes == resolved_base or not resolved_themes.is_relative_to(resolved_base):
        raise vol.Invalid(f"Flyscreen themes directory escapes {base_dir}")
    deleted_any = False
    for suffix in (".json", ".css"):
        if _safe_unlink(resolved_themes / f"{theme_id}{suffix}", resolved_themes):
            deleted_any = True
    return deleted_any


async def async_list_themes(hass: HomeAssistant) -> list[dict[str, Any]]:
    """List built-in and installed custom themes."""
    base_dir = Path(hass.config.path(FLYSCREEN_DIR))
    return await hass.async_add_executor_job(list_themes_sync, base_dir)


async def async_load_theme_catalog(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """Load the full runtime theme catalog (built-in + custom themes)."""
    base_dir = Path(hass.config.path(FLYSCREEN_DIR))
    return await hass.async_add_executor_job(load_theme_catalog_sync, base_dir)


async def async_load_theme_from_config(hass: HomeAssistant, theme_id: str) -> dict[str, Any]:
    """Load one theme (built-in or custom) with fallback to DEFAULT_THEME."""
    base_dir = Path(hass.config.path(FLYSCREEN_DIR))
    return await hass.async_add_executor_job(load_theme_sync, base_dir, theme_id)


async def async_read_theme_source(hass: HomeAssistant, theme_id: str) -> dict[str, Any]:
    """Read editable metadata + CSS for one built-in or custom theme."""
    base_dir = Path(hass.config.path(FLYSCREEN_DIR))
    return await hass.async_add_executor_job(read_theme_source_sync, base_dir, theme_id)


async def async_save_theme(
    hass: HomeAssistant,
    theme_id: str,
    *,
    name: str,
    css: str = "",
    base: str = "minimal",
    description: str | None = None,
    art_slots: list[dict[str, Any]] | str | None = None,
) -> dict[str, Any]:
    """Validate and save one custom theme under /config/flyscreen/themes/."""
    base_dir = Path(hass.config.path(FLYSCREEN_DIR))
    return await hass.async_add_executor_job(
        lambda: save_theme_sync(
            base_dir,
            theme_id,
            name=name,
            css=css,
            base=base,
            description=description,
            art_slots=art_slots,
        )
    )


async def async_delete_theme(hass: HomeAssistant, theme_id: str) -> bool:
    """Delete one custom theme under /config/flyscreen/themes/."""
    base_dir = Path(hass.config.path(FLYSCREEN_DIR))
    return await hass.async_add_executor_job(delete_theme_sync, base_dir, theme_id)
