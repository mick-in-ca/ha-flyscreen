"""User-editable packs (characters) stored as <id>.json + <id>.css under /config/flyscreen/.

Built-in packs ship in frontend/<subdir>/ in the same two-file format, so a user can copy one as a
starting point. The file helpers here are shared with themes.py.
"""

import copy
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .const import (
    BUILTIN_CHARACTERS,
    BUILTIN_OCCASIONS,
    DOMAIN,
    MAX_ART_SLOTS,
    MAX_THEME_CSS_BYTES,
    MAX_THEME_META_BYTES,
    NO_CHARACTER,
    SEASON_MODES,
)
from .overlay import (
    _atomic_write_text,
    _resolve_safe_write_path,
    _safe_unlink,
    check_css_chrome44_compat,
    validate_custom_css,
)

_LOGGER = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).parent / "frontend"
PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
ART_SLOT_SIZE_RE = re.compile(r"^[1-9][0-9]{1,3}x[1-9][0-9]{1,3}$")


class PackSourceError(ValueError):
    """Raised when a pack cannot be read: bad ID, or no valid files for it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def is_valid_pack_id(value: Any) -> bool:
    """Return True if value is a safe lowercase slug."""
    return isinstance(value, str) and bool(PACK_ID_RE.fullmatch(value))


def valid_pack_id(value: Any) -> str:
    """Return a safe lowercase slug. Raises vol.Invalid for anything else."""
    if not is_valid_pack_id(value):
        raise vol.Invalid("ID must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    return str(value)


def strict_int(value: Any) -> int:
    """Return an integer unchanged. Raises vol.Invalid for anything else, including booleans."""
    if type(value) is not int:
        raise vol.Invalid("expected an integer")
    return value


def strict_bool(value: Any) -> bool:
    """Return a boolean unchanged. Raises vol.Invalid for anything else."""
    if type(value) is not bool:
        raise vol.Invalid("expected a boolean")
    return value


def clean_text(max_len: int) -> Callable[[Any], str]:
    """Return a validator for a trimmed, non-empty, NUL-free string up to max_len characters."""

    def _validate(value: Any) -> str:
        if not isinstance(value, str):
            raise vol.Invalid("expected a string")
        if "\x00" in value:
            raise vol.Invalid("string must not contain NUL bytes")
        trimmed = value.strip()
        if not trimmed or len(trimmed) > max_len:
            raise vol.Invalid(f"expected a non-empty string up to {max_len} characters")
        return trimmed

    return _validate


def _valid_art_slot_id(value: Any) -> str:
    if not is_valid_pack_id(value):
        raise vol.Invalid("art slot id must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    return str(value)


ART_SLOT_SCHEMA = vol.Schema(
    {
        vol.Required("id"): _valid_art_slot_id,
        vol.Required("label"): clean_text(80),
        vol.Required("prompt"): clean_text(1000),
        vol.Optional("style_prefix"): clean_text(400),
        vol.Optional("size"): vol.All(str, vol.Match(ART_SLOT_SIZE_RE)),
        vol.Optional("transparent", default=False): strict_bool,
    },
    extra=vol.PREVENT_EXTRA,
)


def unique_art_slots(value: Any) -> list[dict[str, Any]]:
    """Validate an art_slots list with unique IDs. Raises vol.Invalid."""
    if not isinstance(value, list):
        raise vol.Invalid("art_slots must be a list")
    if len(value) > MAX_ART_SLOTS:
        raise vol.Invalid(f"art_slots may define at most {MAX_ART_SLOTS} entries")
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for raw_slot in value:
        slot = ART_SLOT_SCHEMA(raw_slot)
        if slot["id"] in seen:
            raise vol.Invalid(f"duplicate art_slot id {slot['id']!r}")
        seen.add(slot["id"])
        result.append(slot)
    return result


def read_pack_file(
    pack_dir: Path,
    resolved_dir: Path,
    filename: str,
    *,
    max_bytes: int,
    required: bool,
) -> tuple[str | None, bool]:
    """Read one UTF-8 file strictly inside resolved_dir, refusing symlinks and oversized files.

    Returns (text, existed). text is None when the file exists but must not be used.
    """
    file_path = pack_dir / filename
    if not file_path.exists() and not file_path.is_symlink():
        return (None, False)
    if file_path.is_symlink():
        return (None, True)
    try:
        resolved_file = file_path.resolve()
        if resolved_file == resolved_dir or not resolved_file.is_relative_to(resolved_dir):
            return (None, True)
        if not resolved_file.is_file() or resolved_file.stat().st_size > max_bytes:
            return (None, True)
        raw_bytes = resolved_file.read_bytes()
        text = raw_bytes.decode("utf-8")
    except OSError, UnicodeDecodeError:
        return (None, True)
    if len(raw_bytes) > max_bytes or "\x00" in text or (required and not text.strip()):
        return (None, True)
    return (text, True)


def resolve_dir_for_read(base_dir: Path, subdir: str) -> tuple[Path, Path] | None:
    """Return (dir, resolved_dir) if <base_dir>/<subdir>/ exists and stays inside base_dir."""
    pack_dir = base_dir / subdir
    if not pack_dir.exists() or pack_dir.is_symlink():
        return None
    try:
        resolved_base = base_dir.resolve()
        resolved = pack_dir.resolve()
    except OSError:
        return None
    if resolved == resolved_base or not resolved.is_relative_to(resolved_base) or not resolved.is_dir():
        return None
    return pack_dir, resolved


def resolve_dir_for_write(base_dir: Path, subdir: str) -> Path:
    """Create <base_dir>/<subdir>/ and return it resolved. Raises vol.Invalid if it escapes."""
    base_dir.mkdir(parents=True, exist_ok=True)
    resolved_base = base_dir.resolve()
    pack_dir = base_dir / subdir
    if pack_dir.is_symlink():
        raise vol.Invalid(f"Flyscreen {subdir} directory must not be a symlink")
    pack_dir.mkdir(parents=True, exist_ok=True)
    resolved = pack_dir.resolve()
    if resolved == resolved_base or not resolved.is_relative_to(resolved_base):
        raise vol.Invalid(f"Flyscreen {subdir} directory escapes {base_dir}")
    return resolved


def next_version(meta_path: Path) -> int:
    """Return one more than the version stored in meta_path, or 1 when there is none."""
    if meta_path.is_file() and not meta_path.is_symlink():
        try:
            previous = json.loads(meta_path.read_text(encoding="utf-8")).get("version")
        except OSError, ValueError, AttributeError:
            return 1
        if type(previous) is int and 1 <= previous < 10_000:
            return previous + 1
    return 1


def write_pack(resolved_dir: Path, pack_id: str, meta_text: str, css: str) -> None:
    """Write <id>.css (or remove it when css is empty), then <id>.json, restoring both on failure."""
    meta_target = _resolve_safe_write_path(resolved_dir / f"{pack_id}.json", resolved_dir)
    css_target = _resolve_safe_write_path(resolved_dir / f"{pack_id}.css", resolved_dir)
    snapshots: dict[Path, str | None] = {}
    for path in (css_target, meta_target):
        snapshots[path] = None
        if path.is_file() and not path.is_symlink():
            try:
                snapshots[path] = path.read_text(encoding="utf-8")
            except OSError:
                pass
    try:
        if css:
            _atomic_write_text(css_target, css if css.endswith("\n") else f"{css}\n", resolved_dir)
        else:
            _safe_unlink(css_target, resolved_dir)
        _atomic_write_text(meta_target, meta_text, resolved_dir)
    except OSError:
        for path, previous in snapshots.items():
            try:
                if previous is None:
                    _safe_unlink(path, resolved_dir)
                else:
                    _atomic_write_text(path, previous, resolved_dir)
            except OSError, vol.Invalid:
                pass
        raise


def checked_css(css: Any, label: str) -> str:
    """Return CSS that is safe to serve, or an empty string. Raises vol.Invalid for unsafe CSS."""
    if not isinstance(css, str):
        raise vol.Invalid(f"{label} CSS must be a string")
    if "\x00" in css:
        raise vol.Invalid(f"{label} CSS must not contain NUL bytes")
    if len(css.encode("utf-8")) > MAX_THEME_CSS_BYTES:
        raise vol.Invalid(f"{label} CSS exceeds maximum size of {MAX_THEME_CSS_BYTES} bytes")
    if not css.strip():
        return ""
    validated, warnings = validate_custom_css(css, allow_art=True)
    if validated is None:
        raise vol.Invalid("; ".join(warnings))
    return validated


def _bounded_list(max_items: int, max_len: int) -> Any:
    return vol.All(list, vol.Length(max=max_items), [clean_text(max_len)])


def _words(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > 64:
        raise vol.Invalid("words must be an object with at most 64 entries")
    text = clean_text(200)
    return {valid_pack_id(key): text(item) for key, item in value.items()}


_CSS_TOKEN_RE = re.compile(r"""/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{};]|[^{};"'/]+|.""", re.DOTALL)


def unscoped_selectors(css: str, scope: str) -> list[str]:
    """Return every selector in css that could match outside the element with class scope.

    A selector stays inside when it starts with .<scope>, optionally after body and its classes,
    and uses no sibling combinator. @keyframes steps are ignored; other at-rules are looked into.
    """
    inside = re.compile(rf"^(?:body(?:\.[\w-]+)*\s+)?\.{re.escape(scope)}(?![\w-])[^~+]*$")
    bad: list[str] = []
    blocks: list[bool] = []  # one entry per open block: True inside @keyframes
    prelude = ""
    for piece in _CSS_TOKEN_RE.findall(css):
        if piece.startswith("/*"):
            continue
        if piece == "{":
            selector = prelude.strip()
            keyframes = selector.startswith("@") and "keyframes" in selector.split(None, 1)[0]
            if not selector.startswith("@") and not (blocks and blocks[-1]):
                bad.extend(part.strip() for part in selector.split(",") if not inside.match(part.strip()))
            blocks.append(keyframes or bool(blocks and blocks[-1]))
            prelude = ""
        elif piece in ("}", ";"):
            if piece == "}" and blocks:
                blocks.pop()
            prelude = ""
        else:
            prelude += piece
    return bad


_MONTH_DAY_RE = re.compile(r"^\d\d-\d\d$")


def _month_day(value: Any) -> str:
    """Validate a real MM-DD date. Raises vol.Invalid."""
    if not isinstance(value, str) or not _MONTH_DAY_RE.fullmatch(value):
        raise vol.Invalid("expected MM-DD")
    try:
        date(2000, int(value[:2]), int(value[3:]))  # A leap year, so 02-29 is accepted.
    except ValueError as err:
        raise vol.Invalid(f"no such date {value}") from err
    return value


_EASTER_OFFSET = vol.All(strict_int, vol.Range(min=-90, max=90))


def _ordered_offsets(rule: dict[str, Any]) -> dict[str, Any]:
    """Refuse an Easter range that could never match; unlike dates, offsets do not wrap."""
    if rule.get("end", rule["start"]) < rule["start"]:
        raise vol.Invalid("easter end must not be before start")
    return rule


_RULES = {
    "date": vol.Schema({vol.Required("type"): "date", vol.Required("start"): _month_day, "end": _month_day}),
    "easter": vol.All(
        vol.Schema({vol.Required("type"): "easter", vol.Required("start"): _EASTER_OFFSET, "end": _EASTER_OFFSET}),
        _ordered_offsets,
    ),
    "entity": vol.Schema(
        {
            vol.Required("type"): "entity",
            vol.Required("entity_id"): vol.All(str, vol.Match(r"^[a-z0-9_]+\.[a-z0-9_]+$")),
            "state": clean_text(64),
        }
    ),
}


def _schedule(value: Any) -> list[dict[str, Any]]:
    """Validate a list of date, easter and entity rules. Raises vol.Invalid."""
    if not isinstance(value, list) or len(value) > 16:
        raise vol.Invalid("schedule must be a list of at most 16 rules")
    result = []
    for rule in value:
        kind = rule.get("type") if isinstance(rule, dict) else None
        schema = _RULES.get(kind) if isinstance(kind, str) else None
        if schema is None:
            raise vol.Invalid("each schedule rule needs type date, easter or entity")
        result.append(schema(rule))
    return result


def easter_sunday(year: int) -> date:
    """Return the date of Western Easter Sunday (the anonymous Gregorian computus)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * offset) // 433
    month = (h + offset - 7 * m + 90) // 25
    day = (h + offset - 7 * m + 33 * month + 19) % 32
    return date(year, month, day)


def _rule_matches(rule: dict[str, Any], today: date, state_of: Callable[[str], str | None]) -> bool:
    """Return whether one validated schedule rule is active today."""
    if rule["type"] == "entity":
        return state_of(rule["entity_id"]) == rule.get("state", "on")
    if rule["type"] == "date":
        start, end = rule["start"], rule.get("end", rule["start"])
        now = today.strftime("%m-%d")
        # A range whose end is before its start runs over New Year.
        return start <= now <= end if start <= end else now >= start or now <= end
    offset = (today - easter_sunday(today.year)).days
    return rule["start"] <= offset <= rule.get("end", rule["start"])


def active_occasion(catalog: dict[str, dict[str, Any]], today: date, state_of: Callable[[str], str | None]) -> str:
    """Return the ID of the highest-priority occasion with a matching rule, or "off"."""
    matching = [
        (-pack.get("priority", 0), pack_id)
        for pack_id, pack in catalog.items()
        if any(_rule_matches(rule, today, state_of) for rule in pack.get("schedule", ()))
    ]
    return min(matching)[1] if matching else "off"


def occasion_entities(catalog: dict[str, dict[str, Any]]) -> list[str]:
    """Return every entity an occasion's schedule watches."""
    return sorted(
        {
            rule["entity_id"]
            for pack in catalog.values()
            for rule in pack.get("schedule", ())
            if rule["type"] == "entity"
        }
    )


@dataclass(frozen=True)
class PackKind:
    """One sort of pack: where it lives and which fields it carries beyond the common ones."""

    name: str
    plural: str
    fields: dict[Any, Any]
    builtins: tuple[str, ...]
    overridable: bool = False
    scoped: bool = False  # CSS may only reach elements under .<name>-<id>
    reserved: tuple[str, ...] = ()

    @property
    def schema(self) -> vol.Schema:
        """Schema for a whole <id>.json file."""
        return vol.Schema(
            {
                vol.Required("id"): valid_pack_id,
                vol.Required("name"): clean_text(40),
                vol.Optional("version", default=1): vol.All(strict_int, vol.Range(min=1, max=10_000)),
                vol.Optional("description"): clean_text(256),
                vol.Optional("art_slots"): unique_art_slots,
                **self.fields,
            },
            extra=vol.PREVENT_EXTRA,
        )


CHARACTER = PackKind(
    name="character",
    plural="characters",
    fields={
        vol.Optional("accent"): vol.All(str, vol.Match(r"^#[0-9a-fA-F]{6}$")),
        vol.Optional("words"): _words,
        vol.Optional("ranks"): _bounded_list(32, 60),
        vol.Optional("celebrations"): _bounded_list(32, 60),
    },
    builtins=BUILTIN_CHARACTERS,
    scoped=True,
    reserved=(NO_CHARACTER,),
)

OCCASION = PackKind(
    name="occasion",
    plural="occasions",
    fields={
        vol.Optional("priority", default=0): vol.All(strict_int, vol.Range(min=0, max=100)),
        vol.Optional("schedule", default=list): _schedule,
    },
    builtins=BUILTIN_OCCASIONS,
    overridable=True,
    reserved=SEASON_MODES,
)

KINDS: dict[str, PackKind] = {kind.name: kind for kind in (CHARACTER, OCCASION)}


def _pack_css(css: str, kind: PackKind, pack_id: str) -> str:
    """Return css if it is valid for this kind and, when scoped, stays in its pack. Raises vol.Invalid."""
    validated = checked_css(css, kind.name.title())
    if kind.scoped:
        bad = unscoped_selectors(validated, f"{kind.name}-{pack_id}")
        if bad:
            raise vol.Invalid(f"Every selector must start with body .{kind.name}-{pack_id}; got {bad[0]!r}")
    return validated


def _load_one(pack_dir: Path, resolved_dir: Path, kind: PackKind, pack_id: str) -> dict[str, Any] | None:
    meta_text, _ = read_pack_file(
        pack_dir, resolved_dir, f"{pack_id}.json", max_bytes=MAX_THEME_META_BYTES, required=True
    )
    if meta_text is None:
        return None
    try:
        meta = kind.schema(json.loads(meta_text))
        css_text, css_existed = read_pack_file(
            pack_dir, resolved_dir, f"{pack_id}.css", max_bytes=MAX_THEME_CSS_BYTES, required=False
        )
        if css_existed and css_text is None:
            raise vol.Invalid(f"unreadable or oversized {pack_id}.css")
        css = _pack_css(css_text or "", kind, pack_id)
    except (ValueError, vol.Invalid) as err:
        _LOGGER.warning("Ignoring invalid Flyscreen %s %s: %s", kind.name, pack_id, err)
        return None
    if meta["id"] != pack_id:
        _LOGGER.warning("Ignoring Flyscreen %s %s.json: mismatched id %r", kind.name, pack_id, meta["id"])
        return None
    return {**meta, "css": css}


_CHARACTER_KEYS = ("id", "name", "accent", "words", "ranks", "celebrations")


def apply_characters(
    views: list[dict[str, Any]], catalog: dict[str, dict[str, Any]], default: str = NO_CHARACTER
) -> tuple[list[dict[str, Any]], str]:
    """Attach each page type view's character, and return the CSS of the characters in use.

    A page type view that names no character gets `default`, the panel's own, whose CSS is also
    returned for the other screens. A view naming an unknown character is left as it is.
    The input list is not modified.
    """
    result: list[dict[str, Any]] = []
    used: dict[str, str] = {}
    if default in catalog:
        used[default] = catalog[default]["css"]
    for view in views:
        config = view.get("config") if view.get("page_type") else None
        wanted = config.get("character") or default if isinstance(config, dict) else None
        pack = catalog.get(wanted) if isinstance(wanted, str) else None
        if pack is not None:
            used[pack["id"]] = pack["css"]
            view = {**view, "character": {key: copy.deepcopy(pack[key]) for key in _CHARACTER_KEYS if key in pack}}
        result.append(view)
    return result, "\n".join(css for css in used.values() if css)


async def async_load_catalog(hass: HomeAssistant, kind: PackKind) -> dict[str, dict[str, Any]]:
    """Load every usable pack of one kind from /config/flyscreen/."""
    base_dir = Path(hass.config.path(DOMAIN))
    return await hass.async_add_executor_job(load_catalog, base_dir, kind)


def load_catalog(base_dir: Path, kind: PackKind) -> dict[str, dict[str, Any]]:
    """Return every usable pack of one kind, built-in and user-installed, keyed by ID.

    A user file never replaces a built-in unless the kind is overridable.
    """
    catalog: dict[str, dict[str, Any]] = {}
    builtin_dir = FRONTEND_DIR / kind.plural
    for pack_id in kind.builtins:
        loaded = _load_one(builtin_dir, builtin_dir.resolve(), kind, pack_id)
        if loaded is not None:
            catalog[pack_id] = {**loaded, "builtin": True}
    dirs = resolve_dir_for_read(base_dir, kind.plural)
    if dirs is None:
        return catalog
    pack_dir, resolved = dirs
    for meta_path in sorted(resolved.glob("*.json")):
        pack_id = meta_path.stem
        if meta_path.is_symlink() or not is_valid_pack_id(pack_id):
            continue
        if pack_id in kind.reserved or (pack_id in kind.builtins and not kind.overridable):
            continue
        loaded = _load_one(pack_dir, resolved, kind, pack_id)
        if loaded is not None:
            catalog[pack_id] = {**loaded, "builtin": False}
    return catalog


def list_packs(base_dir: Path, kind: PackKind) -> list[dict[str, Any]]:
    """Return summaries (no CSS) of every pack of one kind, sorted by ID."""
    return [
        {
            "id": pack_id,
            "name": pack["name"],
            "version": pack["version"],
            "description": pack.get("description", ""),
            "builtin": pack["builtin"],
        }
        for pack_id, pack in sorted(load_catalog(base_dir, kind).items())
    ]


def read_pack(base_dir: Path, kind: PackKind, pack_id: str) -> dict[str, Any]:
    """Return one pack's metadata and CSS. Raises PackSourceError."""
    if not is_valid_pack_id(pack_id):
        raise PackSourceError("invalid_id", "ID must match ^[a-z0-9][a-z0-9_-]{0,63}$")
    pack = load_catalog(base_dir, kind).get(pack_id)
    if pack is None:
        raise PackSourceError("not_found", f"{kind.name.title()} {pack_id!r} not found")
    return copy.deepcopy(pack)


def _parse_data(data: dict[str, Any] | str | None) -> dict[str, Any]:
    if isinstance(data, str):
        if len(data.encode("utf-8")) > MAX_THEME_META_BYTES:
            raise vol.Invalid(f"data exceeds maximum size of {MAX_THEME_META_BYTES} bytes")
        try:
            data = json.loads(data) if data.strip() else {}
        except ValueError as err:
            raise vol.Invalid(f"Invalid data JSON: {err}") from err
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise vol.Invalid("data must be an object")
    reserved = {"id", "name", "version", "description"} & data.keys()
    if reserved:
        raise vol.Invalid(f"data must not set {', '.join(sorted(reserved))}")
    return data


def save_pack(
    base_dir: Path,
    kind: PackKind,
    pack_id: str,
    *,
    name: str,
    css: str = "",
    description: str | None = None,
    data: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    """Validate and save one user pack. data holds the kind's own fields. Raises vol.Invalid."""
    valid_pack_id(pack_id)
    if pack_id in kind.reserved:
        raise vol.Invalid(f"{pack_id!r} is reserved")
    if pack_id in kind.builtins and not kind.overridable:
        raise vol.Invalid(f"Built-in {kind.plural} cannot be overwritten; choose another ID")
    validated_css = _pack_css(css, kind, pack_id)
    meta_input = {**_parse_data(data), "id": pack_id, "name": name}
    if description and description.strip():
        meta_input["description"] = description
    meta = kind.schema(meta_input)

    resolved = resolve_dir_for_write(base_dir, kind.plural)
    meta["version"] = next_version(resolved / f"{pack_id}.json")
    meta_text = json.dumps(meta, indent=2) + "\n"
    if len(meta_text.encode("utf-8")) > MAX_THEME_META_BYTES:
        raise vol.Invalid(f"Metadata exceeds maximum size of {MAX_THEME_META_BYTES} bytes")
    write_pack(resolved, pack_id, meta_text, validated_css)
    return {
        "id": pack_id,
        "name": meta["name"],
        "version": meta["version"],
        "warnings": check_css_chrome44_compat(validated_css, label=f"{kind.name.title()} CSS"),
    }


def delete_pack(base_dir: Path, kind: PackKind, pack_id: str) -> bool:
    """Delete one user pack's files; an overridden built-in comes back. Raises vol.Invalid."""
    valid_pack_id(pack_id)
    if pack_id in kind.builtins and not kind.overridable:
        raise vol.Invalid(f"Built-in {kind.plural} cannot be deleted")
    dirs = resolve_dir_for_read(base_dir, kind.plural)
    if dirs is None:
        return False
    deleted = [_safe_unlink(dirs[1] / f"{pack_id}{suffix}", dirs[1]) for suffix in (".json", ".css")]
    return any(deleted)
