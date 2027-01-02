"""Uploaded raster artwork under /config/flyscreen/art/<pack>/<slot>.<ext>.

A pack key is <kind>-<id> (theme-comic, character-ninja, occasion-xmas, page-type-star-chart).
CSS refers to a slot as url("art:<slot>"); page types read api.art.<slot>.
"""

import base64
import binascii
import hashlib
import re
from pathlib import Path
from typing import Any

import voluptuous as vol

from .const import MAX_ART_BYTES
from .overlay import PAGE_TYPE_NAME_RE, _atomic_write_text, _safe_unlink, list_installed_page_types_sync
from .packs import KINDS, is_valid_pack_id, load_catalog, resolve_dir_for_read, resolve_dir_for_write
from .themes import load_theme_catalog_sync

ART_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
_PACK_KEY_RE = re.compile(r"^(?:theme|character|occasion|page_type)-[a-z0-9][a-z0-9_-]{0,63}$")
_ART_URL_RE = re.compile(r"""url\(\s*(["']?)art:([a-z0-9_-]+)\1\s*\)""")
_CSS_PIECE_RE = re.compile(r"""/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{};]|[^{};"'/]+|.""", re.DOTALL)


def _sniff(data: bytes) -> str | None:
    """Return the extension matching the image's magic bytes, or None if it is not an accepted type."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _check_names(pack: str, slot: str) -> None:
    """Refuse a pack key or slot that could not be a safe path. Raises vol.Invalid."""
    if not _PACK_KEY_RE.fullmatch(pack):
        raise vol.Invalid("pack must be theme-, character-, occasion- or page-type- followed by its ID")
    if not is_valid_pack_id(slot):
        raise vol.Invalid("slot must be a lowercase slug")


def _pack_dir(base_dir: Path, pack: str) -> tuple[Path, Path] | None:
    root = resolve_dir_for_read(base_dir, "art")
    return resolve_dir_for_read(root[1], pack) if root else None


def read_art(base_dir: Path, pack: str, filename: str) -> tuple[bytes, str] | None:
    """Return (bytes, content type) for one stored image, or None if there is no usable file."""
    slot, _, ext = filename.partition(".")
    if not _PACK_KEY_RE.fullmatch(pack) or not is_valid_pack_id(slot) or ext not in ART_TYPES:
        return None
    dirs = _pack_dir(base_dir, pack)
    if dirs is None:
        return None
    path = dirs[1] / filename
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ART_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return (data, ART_TYPES[ext]) if _sniff(data) == ext else None


def scan_art(base_dir: Path) -> dict[str, dict[str, str]]:
    """Return {pack: {slot: url}} for every usable image; the URL changes with the content."""
    root = resolve_dir_for_read(base_dir, "art")
    if root is None:
        return {}
    found: dict[str, dict[str, str]] = {}
    for pack_dir in sorted(root[1].iterdir()):
        if not _PACK_KEY_RE.fullmatch(pack_dir.name) or pack_dir.is_symlink() or not pack_dir.is_dir():
            continue
        for path in sorted(pack_dir.iterdir()):
            image = read_art(base_dir, pack_dir.name, path.name)
            if image is not None:
                digest = hashlib.sha256(image[0]).hexdigest()[:8]
                found.setdefault(pack_dir.name, {})[path.stem] = (
                    f"/flyscreen/art/{pack_dir.name}/{path.name}?v={digest}"
                )
    return found


def save_art(base_dir: Path, pack: str, slot: str, data: str) -> dict[str, Any]:
    """Store one base64 PNG, JPEG or WebP image, replacing the slot's old one. Raises vol.Invalid."""
    _check_names(pack, slot)
    # Base64 is 4/3 the size; refuse before decoding allocates it all.
    if len(data) > MAX_ART_BYTES * 4 // 3 + 1024:
        raise vol.Invalid(f"image exceeds maximum size of {MAX_ART_BYTES} bytes")
    try:
        raw = base64.b64decode(data.split(",", 1)[-1] if data.startswith("data:") else data, validate=True)
    except (binascii.Error, ValueError) as err:
        raise vol.Invalid("data must be a base64 image") from err
    if len(raw) > MAX_ART_BYTES:
        raise vol.Invalid(f"image exceeds maximum size of {MAX_ART_BYTES} bytes")
    ext = _sniff(raw)
    if ext is None:
        raise vol.Invalid("image must be PNG, JPEG or WebP")
    resolve_dir_for_write(base_dir, "art")
    target = resolve_dir_for_write(base_dir / "art", pack)
    _atomic_write_text(target / f"{slot}.{ext}", raw, target)
    for other in ART_TYPES.keys() - {ext}:
        _safe_unlink(target / f"{slot}.{other}", target)
    return {"pack": pack, "slot": slot, "url": scan_art(base_dir)[pack][slot], "bytes": len(raw)}


def delete_art(base_dir: Path, pack: str, slot: str) -> bool:
    """Delete one slot's image. Returns False when there was none. Raises vol.Invalid."""
    _check_names(pack, slot)
    dirs = _pack_dir(base_dir, pack)
    if dirs is None:
        return False
    deleted = [_safe_unlink(dirs[1] / f"{slot}.{ext}", dirs[1]) for ext in ART_TYPES]
    return any(deleted)


def list_art(base_dir: Path) -> list[dict[str, Any]]:
    """Return every declared art slot with its prompt and current image URL (None when empty)."""
    owners = [(f"theme-{key}", item) for key, item in sorted(load_theme_catalog_sync(base_dir).items())]
    for kind in KINDS.values():
        owners += [(f"{kind.name}-{key}", item) for key, item in sorted(load_catalog(base_dir, kind).items())]
    owners += [
        (f"page-type-{item['name']}", item["manifest"])
        for item in list_installed_page_types_sync(base_dir)
        if item["manifest"] and PAGE_TYPE_NAME_RE.fullmatch(item["name"])
    ]
    images = scan_art(base_dir)
    return [
        {
            **slot,
            "pack": pack,
            "slot": slot["id"],
            "owner": owner.get("name", pack),
            "url": images.get(pack, {}).get(slot["id"]),
        }
        for pack, owner in owners
        for slot in owner.get("art_slots", [])
    ]


def apply_art(css: str, urls: dict[str, str]) -> str:
    """Point url("art:<slot>") at uploaded images, dropping declarations whose image is missing.

    Dropping the whole declaration lets an earlier one in the same rule act as the fallback.
    """
    if "art:" not in css:
        return css
    out: list[str] = []
    declaration = ""
    for piece in [*_CSS_PIECE_RE.findall(css), ""]:
        if piece.startswith("/*"):
            continue  # A comment mentioning art: must not decide the fate of the next declaration.
        if piece not in ("{", "}", ";", ""):
            declaration += piece
            continue
        if all(match[2] in urls for match in _ART_URL_RE.finditer(declaration)):
            out.append(_ART_URL_RE.sub(lambda match: f'url("{urls[match[2]]}")', declaration))
        out.append(piece)
        declaration = ""
    return "".join(out)
