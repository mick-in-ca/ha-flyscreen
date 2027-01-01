"""Pure Home Assistant Lovelace Sections compiler and visibility evaluator."""

import copy
import json
import logging
import math
import re
from collections.abc import Callable
from typing import Any

import voluptuous as vol
import yaml
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.components.lovelace.const import DOMAIN as LOVELACE_DOMAIN
from homeassistant.components.lovelace.const import MODE_STORAGE, ConfigNotFound
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import config_validation as cv

from .const import DEFAULT_THEME, MAX_TILES, TILE_TYPES
from .layout import LAYOUT_SCHEMA

_LOGGER = logging.getLogger(__name__)
_TILE_TYPE_SET = frozenset(TILE_TYPES)
_THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CONTAINER_TYPES = frozenset({"vertical-stack", "horizontal-stack", "grid", "conditional", "heading"})
_ALLOWED_ACTIONS = frozenset({"toggle", "perform-action", "call-service", "more-info", "none"})
_SERVICE_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}\.[a-z0-9_]{1,64}$")
_FORBIDDEN_TARGET_KEYS = frozenset({"area_id", "device_id", "floor_id", "label_id", "target"})
_TAP_ACTION_ALLOWED_SERVICES: dict[str, frozenset[str]] = {
    "scene": frozenset({"turn_on"}),
    "light": frozenset({"turn_on", "turn_off", "toggle"}),
    "switch": frozenset({"turn_on", "turn_off", "toggle"}),
    "input_boolean": frozenset({"turn_on", "turn_off", "toggle"}),
    "cover": frozenset({"open_cover", "close_cover", "stop_cover", "toggle"}),
    "climate": frozenset({"turn_on", "turn_off", "set_hvac_mode", "set_temperature"}),
    "timer": frozenset({"start", "cancel"}),
    "homeassistant": frozenset({"toggle", "turn_on", "turn_off"}),
}
_TAP_ACTION_HA_TARGET_DOMAINS = frozenset(
    {"light", "switch", "input_boolean", "cover", "climate", "scene", "script", "timer"}
)
_SCRIPT_GENERIC_SERVICES = frozenset({"turn_on", "turn_off", "toggle"})
_SCRIPT_BLOCKED_SERVICES = frozenset({"reload"})
_MAX_TAP_ACTION_TARGETS = 32
_MAX_TAP_ACTION_DATA_BYTES = 2048
_MAX_TAP_ACTION_DATA_DEPTH = 4
_MAX_TAP_ACTION_DATA_ITEMS = 64

MAX_CARD_DEPTH = 16
MAX_CONDITION_DEPTH = 16
MAX_SKIPPED = 200
MAX_VIEW_ITEMS = 256
_USER_CONDITION_WARNING = "Hidden card with 'user' visibility condition (wall panels have no HA user session)"
_SCREEN_IN_OR_WARNING = (
    "Ignored 'screen' visibility condition inside 'or' (cannot preserve OR semantics as a flat AND list)"
)


def _valid_entity_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return cv.entity_id(value.strip())
    except vol.Invalid:
        return None


def _clean_text(value: Any, *, max_len: int = 80) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if 1 <= len(trimmed) <= max_len:
        return trimmed
    return None


def _clean_span(
    raw_grid_options: Any,
    domain: str,
    *,
    include_default: bool = True,
    has_executable_tap_action: bool = False,
) -> int | None:
    """Derive tile span (1 or 2) from HA grid_options.columns."""
    if isinstance(raw_grid_options, dict) and "columns" in raw_grid_options:
        columns = raw_grid_options.get("columns")
        if isinstance(columns, str) and columns.strip().lower() == "full":
            return 2
        if type(columns) is int and columns >= 1:
            return 1 if columns <= 6 else 2
    if include_default and domain == "climate" and not has_executable_tap_action:
        return 2
    return None


def _sanitize_tap_value(value: Any, *, depth: int = 0) -> tuple[bool, Any]:
    """Validate and copy a JSON-safe tap_action data value, rejecting forbidden target keys."""
    if depth > _MAX_TAP_ACTION_DATA_DEPTH:
        return False, None
    if value is None or type(value) is bool or isinstance(value, (int, str)):
        return True, value
    if isinstance(value, float):
        return (True, value) if math.isfinite(value) else (False, None)
    if isinstance(value, list):
        if len(value) > _MAX_TAP_ACTION_DATA_ITEMS:
            return False, None
        out_list: list[Any] = []
        for item in value:
            ok, clean_item = _sanitize_tap_value(item, depth=depth + 1)
            if not ok:
                return False, None
            out_list.append(clean_item)
        return True, out_list
    if isinstance(value, dict):
        if len(value) > _MAX_TAP_ACTION_DATA_ITEMS:
            return False, None
        out_dict: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            if not isinstance(raw_key, str) or raw_key in _FORBIDDEN_TARGET_KEYS:
                return False, None
            ok, clean_val = _sanitize_tap_value(raw_val, depth=depth + 1)
            if not ok:
                return False, None
            out_dict[raw_key] = clean_val
        return True, out_dict
    return False, None


def _parse_explicit_entity_ids(raw: Any) -> list[str] | None:
    """Validate explicit entity_id string or list, rejecting wildcards."""
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned or cleaned.lower() in ("all", "none"):
            return None
        entity_id = _valid_entity_id(cleaned)
        return [entity_id] if entity_id is not None else None
    if isinstance(raw, list):
        if not raw or len(raw) > _MAX_TAP_ACTION_TARGETS:
            return None
        entities: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                return None
            cleaned = item.strip()
            if not cleaned or cleaned.lower() in ("all", "none"):
                return None
            entity_id = _valid_entity_id(cleaned)
            if entity_id is None:
                return None
            entities.append(entity_id)
        return entities
    return None


def resolve_compiled_tap_action(
    tap_action: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any], list[str]] | None:
    """Return (domain, service, clean_data, target_entities) for a safe compiled tap_action."""
    if not isinstance(tap_action, dict):
        return None
    action = tap_action.get("action")
    if action not in ("perform-action", "call-service"):
        return None
    raw_service = tap_action.get("perform_action") or tap_action.get("service")
    if not isinstance(raw_service, str):
        return None
    service_name = raw_service.strip().lower()
    if not _SERVICE_NAME_RE.fullmatch(service_name):
        return None
    domain, _, service = service_name.partition(".")

    raw_data = tap_action.get("data")
    if raw_data is None:
        clean_data: dict[str, Any] = {}
    elif isinstance(raw_data, dict):
        ok, sanitized_data = _sanitize_tap_value(raw_data)
        if not ok or not isinstance(sanitized_data, dict):
            return None
        try:
            encoded = json.dumps(sanitized_data, separators=(",", ":")).encode("utf-8")
        except TypeError, ValueError:
            return None
        if len(encoded) > _MAX_TAP_ACTION_DATA_BYTES:
            return None
        clean_data = sanitized_data
    else:
        return None

    has_entity_id = "entity_id" in clean_data
    explicit_targets: list[str] = []
    if has_entity_id:
        parsed_targets = _parse_explicit_entity_ids(clean_data["entity_id"])
        if parsed_targets is None:
            return None
        explicit_targets = parsed_targets
        clean_data["entity_id"] = parsed_targets[0] if len(parsed_targets) == 1 else parsed_targets

    if domain == "script":
        if service in _SCRIPT_BLOCKED_SERVICES:
            return None
        if service in _SCRIPT_GENERIC_SERVICES:
            if not explicit_targets or not all(e.partition(".")[0] == "script" for e in explicit_targets):
                return None
            return (domain, service, clean_data, explicit_targets)
        if has_entity_id:
            return None
        return (domain, service, clean_data, [f"script.{service}"])

    allowed_services = _TAP_ACTION_ALLOWED_SERVICES.get(domain)
    if allowed_services is None or service not in allowed_services:
        return None
    if not explicit_targets:
        return None
    if domain == "homeassistant":
        if not all(e.partition(".")[0] in _TAP_ACTION_HA_TARGET_DOMAINS for e in explicit_targets):
            return None
    elif not all(e.partition(".")[0] == domain for e in explicit_targets):
        return None
    return (domain, service, clean_data, explicit_targets)


def _merge_raw_action_data(raw: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Merge HA tap_action target and data/service_data, rejecting duplicate entity_id sources."""
    merged: dict[str, Any] = {}
    for source_key in ("service_data", "data"):
        raw_source = raw.get(source_key)
        if raw_source is None:
            continue
        if not isinstance(raw_source, dict):
            return False, {}
        ok, clean_source = _sanitize_tap_value(raw_source)
        if not ok or not isinstance(clean_source, dict):
            return False, {}
        if "entity_id" in clean_source and "entity_id" in merged:
            return False, {}
        merged.update(clean_source)

    raw_target = raw.get("target")
    if raw_target is not None:
        if not isinstance(raw_target, dict):
            return False, {}
        for key, val in raw_target.items():
            if not isinstance(key, str) or key != "entity_id":
                return False, {}
            if "entity_id" in merged:
                return False, {}
            ok, clean_val = _sanitize_tap_value(val)
            if not ok:
                return False, {}
            merged["entity_id"] = clean_val
    return True, merged


def _sanitize_action(
    raw: Any,
    *,
    warnings: list[str] | None = None,
    seen_warnings: set[str] | None = None,
) -> dict[str, Any] | None:
    """Extract safe action fields from an HA tap_action or icon_tap_action dict."""
    if not isinstance(raw, dict):
        return None
    action = raw.get("action")
    if not isinstance(action, str):
        return None
    action = action.strip()
    if action not in _ALLOWED_ACTIONS:
        return None
    sanitized: dict[str, Any] = {"action": action}
    for key in ("perform_action", "service"):
        value = _clean_text(raw.get(key), max_len=120)
        if value is not None:
            sanitized[key] = value
    if raw.get("confirmation"):
        sanitized["confirmation"] = True
    elif "confirmation" in raw:
        sanitized["confirmation"] = False

    if action in ("perform-action", "call-service"):
        ok_data, merged_data = _merge_raw_action_data(raw)
        candidate = dict(sanitized)
        if ok_data and merged_data:
            candidate["data"] = merged_data
        resolved = resolve_compiled_tap_action(candidate) if ok_data else None
        if resolved is not None:
            _domain, _service, clean_data, _targets = resolved
            sanitized["executable"] = True
            if clean_data:
                sanitized["data"] = clean_data
        elif warnings is not None and seen_warnings is not None:
            svc_label = sanitized.get("perform_action") or sanitized.get("service") or "unknown"
            _add_warning(
                warnings,
                seen_warnings,
                f"Ignored unsupported or unsafe tap_action service {svc_label!r}",
            )
    return sanitized


def _parse_float(value: Any) -> float | None:
    """Strictly parse a finite float, rejecting booleans and non-numeric states."""
    if type(value) is bool or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() in ("unavailable", "unknown", "none", "nan", "inf", "-inf"):
            return None
        try:
            num = float(stripped)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(num):
        return None
    return num


def _to_state_values(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        return [item if isinstance(item, str) else str(item) for item in raw]
    return [raw if isinstance(raw, str) else str(raw)]


def _add_warning(warnings: list[str], seen_warnings: set[str], message: str) -> None:
    if message not in seen_warnings and len(warnings) < MAX_SKIPPED:
        seen_warnings.add(message)
        warnings.append(message)


def _append_screen_condition(screen_conditions: list[dict[str, Any]], condition: dict[str, Any]) -> None:
    copied = copy.deepcopy(condition)
    if copied not in screen_conditions:
        screen_conditions.append(copied)


def _collect_condition_entities(
    conditions: Any,
    condition_entities: set[str],
    warnings: list[str],
    seen_warnings: set[str],
    depth: int = 0,
) -> None:
    """Collect entity IDs referenced inside visibility conditions without evaluating state."""
    if not isinstance(conditions, list):
        return
    if depth > MAX_CONDITION_DEPTH:
        _add_warning(warnings, seen_warnings, f"Visibility condition nesting exceeded depth {MAX_CONDITION_DEPTH}")
        return
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        entity_id = _valid_entity_id(cond.get("entity"))
        if entity_id is not None:
            condition_entities.add(entity_id)
        cond_type = cond.get("condition")
        if cond_type == "user":
            _add_warning(warnings, seen_warnings, _USER_CONDITION_WARNING)
        elif cond_type in ("and", "or"):
            _collect_condition_entities(cond.get("conditions"), condition_entities, warnings, seen_warnings, depth + 1)
        elif isinstance(cond_type, str) and cond_type not in ("state", "state_not", "numeric_state", "screen"):
            _add_warning(warnings, seen_warnings, f"Hidden card with unsupported visibility condition {cond_type!r}")


def _collect_subtree_condition_entities(
    card: Any,
    condition_entities: set[str],
    warnings: list[str],
    seen_warnings: set[str],
    depth: int = 0,
) -> None:
    """Collect condition entities from a hidden card subtree so allowlists stay complete."""
    if not isinstance(card, dict):
        _add_warning(warnings, seen_warnings, "Skipped non-object card entry")
        return
    if depth > MAX_CARD_DEPTH:
        _add_warning(warnings, seen_warnings, f"Skipped card nesting deeper than {MAX_CARD_DEPTH}")
        return
    _collect_condition_entities(card.get("visibility"), condition_entities, warnings, seen_warnings)
    if card.get("type") == "conditional":
        _collect_condition_entities(card.get("conditions"), condition_entities, warnings, seen_warnings)
    if isinstance(card.get("card"), dict):
        _collect_subtree_condition_entities(card["card"], condition_entities, warnings, seen_warnings, depth + 1)
    for key in ("cards", "elements"):
        children = card.get(key)
        if isinstance(children, list):
            for child in children:
                _collect_subtree_condition_entities(child, condition_entities, warnings, seen_warnings, depth + 1)


def _evaluate_condition(
    cond: Any,
    state_getter: Callable[[str], State | None] | None,
    condition_entities: set[str],
    screen_conditions: list[dict[str, Any]],
    warnings: list[str],
    seen_warnings: set[str],
    depth: int = 0,
) -> bool:
    """Evaluate one HA visibility condition and collect metadata."""
    if not isinstance(cond, dict):
        _add_warning(warnings, seen_warnings, "Hidden card with non-object visibility condition")
        return False

    raw_entity = cond.get("entity")
    entity_id = _valid_entity_id(raw_entity)
    if entity_id is not None:
        condition_entities.add(entity_id)

    cond_type = cond.get("condition")
    if not isinstance(cond_type, str):
        _add_warning(warnings, seen_warnings, "Hidden card with visibility condition missing 'condition' type")
        return False

    if cond_type == "screen":
        _append_screen_condition(screen_conditions, cond)
        return True

    if cond_type == "user":
        _add_warning(warnings, seen_warnings, _USER_CONDITION_WARNING)
        return False

    if cond_type in ("and", "or"):
        if depth >= MAX_CONDITION_DEPTH:
            _add_warning(warnings, seen_warnings, f"Visibility condition nesting exceeded depth {MAX_CONDITION_DEPTH}")
            return False
        sub = cond.get("conditions")
        if not isinstance(sub, list):
            _add_warning(warnings, seen_warnings, f"Ignored malformed '{cond_type}' visibility condition")
            return False
        results = [
            _evaluate_condition(
                child, state_getter, condition_entities, screen_conditions, warnings, seen_warnings, depth + 1
            )
            for child in sub
        ]
        return all(results) if cond_type == "and" else any(results)

    if cond_type == "state":
        if state_getter is None:
            return True
        if entity_id is None:
            _add_warning(warnings, seen_warnings, "Visibility 'state' condition missing valid entity ID")
            return False
        state_obj = state_getter(entity_id)
        if state_obj is None:
            return False
        has_state = "state" in cond
        has_state_not = "state_not" in cond
        if not has_state and not has_state_not:
            _add_warning(warnings, seen_warnings, f"Visibility 'state' condition for {entity_id} missing state value")
            return False
        if has_state:
            expected = _to_state_values(cond.get("state"))
            if expected is None or state_obj.state not in expected:
                return False
        if has_state_not:
            disallowed = _to_state_values(cond.get("state_not"))
            if disallowed is None or state_obj.state in disallowed:
                return False
        return True

    if cond_type == "state_not":
        if state_getter is None:
            return True
        if entity_id is None:
            _add_warning(warnings, seen_warnings, "Visibility 'state_not' condition missing valid entity ID")
            return False
        state_obj = state_getter(entity_id)
        if state_obj is None:
            return False
        disallowed = _to_state_values(cond.get("state_not", cond.get("state")))
        if disallowed is None:
            _add_warning(warnings, seen_warnings, f"Visibility 'state_not' condition for {entity_id} missing value")
            return False
        return state_obj.state not in disallowed

    if cond_type == "numeric_state":
        if state_getter is None:
            return True
        if entity_id is None:
            _add_warning(warnings, seen_warnings, "Visibility 'numeric_state' condition missing valid entity ID")
            return False
        state_obj = state_getter(entity_id)
        if state_obj is None:
            return False
        numeric_value = _parse_float(state_obj.state)
        if numeric_value is None:
            return False
        has_above = "above" in cond and cond.get("above") is not None
        has_below = "below" in cond and cond.get("below") is not None
        if not has_above and not has_below:
            _add_warning(
                warnings, seen_warnings, f"Visibility 'numeric_state' condition for {entity_id} missing above/below"
            )
            return False
        if has_above:
            above = _parse_float(cond.get("above"))
            if above is None:
                _add_warning(warnings, seen_warnings, f"Invalid 'above' value in numeric_state for {entity_id}")
                return False
            if not (numeric_value > above):
                return False
        if has_below:
            below = _parse_float(cond.get("below"))
            if below is None:
                _add_warning(warnings, seen_warnings, f"Invalid 'below' value in numeric_state for {entity_id}")
                return False
            if not (numeric_value < below):
                return False
        return True

    _add_warning(warnings, seen_warnings, f"Hidden card with unsupported visibility condition {cond_type!r}")
    return False


def _evaluate_conditions(
    conditions: list[dict[str, Any]],
    state_getter: Callable[[str], State | None] | None,
    condition_entities: set[str],
    warnings: list[str],
    seen_warnings: set[str],
) -> tuple[bool, list[dict[str, Any]]]:
    """Evaluate a list of HA visibility conditions with logical AND without short-circuiting."""
    screen_conditions: list[dict[str, Any]] = []
    visible = True
    for cond in conditions:
        if not _evaluate_condition(cond, state_getter, condition_entities, screen_conditions, warnings, seen_warnings):
            visible = False
    return visible, screen_conditions


class _SectionAccumulator:
    """Group compiled items within one HA section into heading-delimited groups."""

    def __init__(self, initial_heading: str = "", initial_icon: str | None = None) -> None:
        self.groups: list[dict[str, Any]] = []
        self._current_heading = initial_heading
        self._current_icon = initial_icon
        self._current_items: list[dict[str, Any]] = []

    def start_heading(self, heading: str, icon: str | None = None) -> None:
        self.flush()
        self._current_heading = heading
        self._current_icon = icon

    def add_item(self, item: dict[str, Any]) -> None:
        self._current_items.append(item)

    def flush(self) -> None:
        if not self._current_items:
            return
        group: dict[str, Any] = {"heading": self._current_heading, "items": self._current_items}
        if self._current_icon is not None:
            group["icon"] = self._current_icon
        self.groups.append(group)
        self._current_items = []


def _card_sparkline(card: dict[str, Any]) -> str | None:
    """Detect built-in HA sparkline cards (sensor line graph and statistics-graph)."""
    card_type = card.get("type")
    if card_type == "sensor":
        graph = card.get("graph")
        if isinstance(graph, str) and graph.strip().lower() == "line":
            return "hourly_line"
        return None
    if card_type == "statistics-graph":
        period = card.get("period")
        stat_types = card.get("stat_types")
        has_change = isinstance(stat_types, (list, tuple)) and "change" in stat_types
        return "daily_bars" if (period == "day" or has_change) else "hourly_line"
    return None


def _extract_card_conditions(card: dict[str, Any]) -> list[dict[str, Any]]:
    combined: list[dict[str, Any]] = []
    raw_visibility = card.get("visibility")
    if isinstance(raw_visibility, list):
        combined.extend(raw_visibility)
    if card.get("type") == "conditional":
        raw_conditions = card.get("conditions")
        if isinstance(raw_conditions, list):
            combined.extend(raw_conditions)
    return combined


def _compile_view_groups(
    view: dict[str, Any],
    *,
    state_getter: Callable[[str], State | None] | None,
    max_tiles: int,
    kept_entity_ids: set[str],
    kept_flat_tiles: list[dict[str, Any]],
    condition_entities: set[str],
    skipped_entities: list[str],
    seen_skipped_entities: set[str],
    skipped_cards: list[str],
    warnings: list[str],
    seen_warnings: set[str],
    state_counters: dict[str, int],
) -> list[dict[str, Any]]:
    """Compile one view's sections and legacy cards into section/group/item dicts."""
    compiled_sections: list[dict[str, Any]] = []

    def walk_card(
        card: Any,
        accumulator: _SectionAccumulator,
        inherited_conditions: list[dict[str, Any]],
        depth: int = 0,
    ) -> bool:
        if not isinstance(card, dict):
            _add_warning(warnings, seen_warnings, "Skipped non-object card entry")
            return False
        if depth > MAX_CARD_DEPTH:
            _add_warning(warnings, seen_warnings, f"Skipped card nesting deeper than {MAX_CARD_DEPTH}")
            return False

        card_type = str(card.get("type", "unknown"))
        local_conditions = _extract_card_conditions(card)
        merged_conditions = inherited_conditions + local_conditions

        visible, _ = _evaluate_conditions(local_conditions, state_getter, condition_entities, warnings, seen_warnings)
        if not visible:
            if isinstance(card.get("card"), dict):
                _collect_subtree_condition_entities(
                    card["card"], condition_entities, warnings, seen_warnings, depth + 1
                )
            for key in ("cards", "elements"):
                children = card.get(key)
                if isinstance(children, list):
                    for child in children:
                        _collect_subtree_condition_entities(
                            child, condition_entities, warnings, seen_warnings, depth + 1
                        )
            return False

        if card_type == "heading":
            heading = _clean_text(card.get("heading")) or _clean_text(card.get("title")) or ""
            icon = _clean_text(card.get("icon"), max_len=64)
            accumulator.start_heading(heading, icon)
            return True

        card_screen_conditions = _collect_inherited_screen_conditions(
            merged_conditions, warnings=warnings, seen_warnings=seen_warnings
        )

        added_any = False
        saw_unsupported_entity = False
        card_grid_options = card.get("grid_options")
        card_tap_action = _sanitize_action(card.get("tap_action"), warnings=warnings, seen_warnings=seen_warnings)
        card_icon_tap_action = _sanitize_action(
            card.get("icon_tap_action"), warnings=warnings, seen_warnings=seen_warnings
        )
        card_icon = _clean_text(card.get("icon"), max_len=64)
        card_sparkline = _card_sparkline(card)

        def record_entity(
            raw_entity: Any,
            raw_name: Any = None,
            raw_icon: Any = None,
            raw_grid_options: Any = None,
            raw_tap_action: Any = None,
            raw_icon_tap_action: Any = None,
        ) -> None:
            nonlocal added_any, saw_unsupported_entity
            entity_id = _valid_entity_id(raw_entity)
            if entity_id is None:
                return
            domain = entity_id.partition(".")[0]
            if domain not in _TILE_TYPE_SET:
                saw_unsupported_entity = True
                if entity_id not in seen_skipped_entities and len(skipped_entities) < MAX_SKIPPED:
                    seen_skipped_entities.add(entity_id)
                    skipped_entities.append(entity_id)
                return

            name = _clean_text(raw_name, max_len=80)
            icon = _clean_text(raw_icon, max_len=64) if raw_icon is not None else card_icon
            grid_options = raw_grid_options if raw_grid_options is not None else card_grid_options
            tap_action = (
                _sanitize_action(raw_tap_action, warnings=warnings, seen_warnings=seen_warnings)
                if raw_tap_action is not None
                else card_tap_action
            )
            icon_tap_action = (
                _sanitize_action(raw_icon_tap_action, warnings=warnings, seen_warnings=seen_warnings)
                if raw_icon_tap_action is not None
                else card_icon_tap_action
            )
            has_executable_tap = bool(tap_action is not None and tap_action.get("executable") is True)
            span = _clean_span(grid_options, domain, has_executable_tap_action=has_executable_tap)
            confirm = bool(tap_action is not None and tap_action.get("confirmation") is True)
            sparkline = card_sparkline if domain == "sensor" else None

            if entity_id not in kept_entity_ids:
                if len(kept_flat_tiles) >= max_tiles:
                    state_counters["truncated"] += 1
                    added_any = True
                    return
                kept_entity_ids.add(entity_id)
                flat_tile: dict[str, Any] = {"entity": entity_id, "type": domain}
                if name is not None:
                    flat_tile["name"] = name
                if icon is not None:
                    flat_tile["icon"] = icon
                if span is not None:
                    flat_tile["span"] = span
                if confirm:
                    flat_tile["confirm"] = True
                if sparkline is not None:
                    flat_tile["sparkline"] = sparkline
                if has_executable_tap and tap_action is not None:
                    flat_tile["tap_action"] = copy.deepcopy(tap_action)
                kept_flat_tiles.append(flat_tile)
            elif confirm or sparkline is not None or has_executable_tap:
                for existing in kept_flat_tiles:
                    if existing["entity"] == entity_id:
                        if confirm:
                            existing["confirm"] = True
                        if sparkline is not None and "sparkline" not in existing:
                            existing["sparkline"] = sparkline
                        if has_executable_tap and "tap_action" not in existing and tap_action is not None:
                            existing["tap_action"] = copy.deepcopy(tap_action)
                        break

            if state_counters["view_items"] < MAX_VIEW_ITEMS:
                item: dict[str, Any] = {"entity": entity_id, "type": domain}
                if name is not None:
                    item["name"] = name
                if icon is not None:
                    item["icon"] = icon
                if span is not None:
                    item["span"] = span
                if confirm:
                    item["confirm"] = True
                if sparkline is not None:
                    item["sparkline"] = sparkline
                if tap_action is not None:
                    item["tap_action"] = tap_action
                if icon_tap_action is not None:
                    item["icon_tap_action"] = icon_tap_action
                if card_screen_conditions:
                    item["screen_conditions"] = copy.deepcopy(card_screen_conditions)
                accumulator.add_item(item)
                state_counters["view_items"] += 1
            added_any = True

        if "entity" in card:
            record_entity(card.get("entity"), card.get("name"))

        raw_entities = card.get("entities")
        if isinstance(raw_entities, list):
            for entry in raw_entities:
                if isinstance(entry, str):
                    record_entity(entry)
                elif isinstance(entry, dict):
                    record_entity(
                        entry.get("entity"),
                        entry.get("name"),
                        entry.get("icon"),
                        entry.get("grid_options"),
                        entry.get("tap_action"),
                        entry.get("icon_tap_action"),
                    )

        if isinstance(card.get("card"), dict):
            if walk_card(card["card"], accumulator, merged_conditions, depth + 1):
                added_any = True

        for key in ("cards", "elements"):
            children = card.get(key)
            if isinstance(children, list):
                for child in children:
                    if walk_card(child, accumulator, merged_conditions, depth + 1):
                        added_any = True

        if (
            not added_any
            and not saw_unsupported_entity
            and card_type not in _CONTAINER_TYPES
            and len(skipped_cards) < MAX_SKIPPED
        ):
            skipped_cards.append(card_type)
        return added_any

    sections = view.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, dict):
                continue
            raw_section_vis = section.get("visibility")
            section_conditions = raw_section_vis if isinstance(raw_section_vis, list) else []
            section_visible, _ = _evaluate_conditions(
                section_conditions, state_getter, condition_entities, warnings, seen_warnings
            )
            section_cards = section.get("cards")
            if not section_visible:
                if isinstance(section_cards, list):
                    for card in section_cards:
                        _collect_subtree_condition_entities(card, condition_entities, warnings, seen_warnings)
                continue
            section_title = _clean_text(section.get("title")) or ""
            accumulator = _SectionAccumulator(section_title)
            if isinstance(section_cards, list):
                for card in section_cards:
                    walk_card(card, accumulator, section_conditions)
            accumulator.flush()
            if accumulator.groups:
                compiled_sections.append({"title": section_title, "groups": accumulator.groups})

    legacy_cards = view.get("cards")
    if isinstance(legacy_cards, list):
        accumulator = _SectionAccumulator("")
        for card in legacy_cards:
            walk_card(card, accumulator, [])
        accumulator.flush()
        if accumulator.groups:
            compiled_sections.append({"title": "", "groups": accumulator.groups})

    # After the cards, so badges cannot crowd them out of the tile limit.
    badges = view.get("badges")
    if isinstance(badges, list):
        accumulator = _SectionAccumulator("")
        for badge in badges:
            walk_card({"type": "entity", "entity": badge} if isinstance(badge, str) else badge, accumulator, [])
        accumulator.flush()
        if accumulator.groups:
            # A heading badge splits the accumulator, but the badges are still one row.
            items = [item for group in accumulator.groups for item in group["items"]]
            chips = {"heading": "", "items": items, "layout": "chips"}
            if compiled_sections:
                compiled_sections[0]["groups"].insert(0, chips)
            else:
                compiled_sections.append({"title": "", "groups": [chips]})

    return compiled_sections


def _collect_inherited_screen_conditions(
    conditions: list[dict[str, Any]],
    *,
    warnings: list[str],
    seen_warnings: set[str],
    inside_or: bool = False,
    depth: int = 0,
) -> list[dict[str, Any]]:
    """Collect screen conditions from top-level and 'and' branches; warn if nested under 'or'."""
    if depth > MAX_CONDITION_DEPTH:
        return []
    found: list[dict[str, Any]] = []
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        cond_type = cond.get("condition")
        if cond_type == "screen":
            if inside_or:
                _add_warning(warnings, seen_warnings, _SCREEN_IN_OR_WARNING)
            else:
                _append_screen_condition(found, cond)
        elif cond_type == "and" and isinstance(cond.get("conditions"), list):
            for nested in _collect_inherited_screen_conditions(
                cond["conditions"], warnings=warnings, seen_warnings=seen_warnings, inside_or=inside_or, depth=depth + 1
            ):
                _append_screen_condition(found, nested)
        elif cond_type == "or" and isinstance(cond.get("conditions"), list):
            _collect_inherited_screen_conditions(
                cond["conditions"], warnings=warnings, seen_warnings=seen_warnings, inside_or=True, depth=depth + 1
            )
    return found


def _is_strategy_only_config(config: dict[str, Any]) -> bool:
    """Return True when a Lovelace config defines a strategy with no static views list."""
    return not isinstance(config.get("views"), list) and "strategy" in config


def resolve_default_dashboard_url_path(hass: HomeAssistant) -> str | None:
    """Return the active Lovelace url_path key for the default Overview dashboard."""
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is not None and LOVELACE_DOMAIN in lovelace.dashboards:
        return LOVELACE_DOMAIN
    return None


def resolve_dashboard_url_path(hass: HomeAssistant, url_path: str | None) -> str | None:
    """Resolve a Lovelace url_path, mapping None to the active default dashboard key."""
    return resolve_default_dashboard_url_path(hass) if url_path is None else url_path


def compile_lovelace_dashboard(
    config: dict[str, Any],
    *,
    state_getter: Callable[[str], State | None] | None = None,
    theme: str = DEFAULT_THEME,
    max_tiles: int = MAX_TILES,
) -> dict[str, Any]:
    """Compile an HA Lovelace Sections config into a Flyscreen layout, views and allowlist."""
    kept_entity_ids: set[str] = set()
    kept_flat_tiles: list[dict[str, Any]] = []
    condition_entities: set[str] = set()
    skipped_entities: list[str] = []
    seen_skipped_entities: set[str] = set()
    skipped_cards: list[str] = []
    warnings: list[str] = []
    seen_warnings: set[str] = set()
    compiled_views: list[dict[str, Any]] = []
    state_counters = {"truncated": 0, "view_items": 0}

    views = config.get("views") if isinstance(config, dict) else None
    if isinstance(config, dict) and _is_strategy_only_config(config):
        strategy = config.get("strategy")
        strategy_type = strategy.get("type") if isinstance(strategy, dict) else None
        label = (
            f"strategy {strategy_type!r}" if isinstance(strategy_type, str) and strategy_type.strip() else "a strategy"
        )
        _add_warning(warnings, seen_warnings, f"Dashboard uses Home Assistant {label} with no static views")
    if isinstance(views, list):
        for view in views:
            if not isinstance(view, dict):
                continue
            compiled_sections = _compile_view_groups(
                view,
                state_getter=state_getter,
                max_tiles=max_tiles,
                kept_entity_ids=kept_entity_ids,
                kept_flat_tiles=kept_flat_tiles,
                condition_entities=condition_entities,
                skipped_entities=skipped_entities,
                seen_skipped_entities=seen_skipped_entities,
                skipped_cards=skipped_cards,
                warnings=warnings,
                seen_warnings=seen_warnings,
                state_counters=state_counters,
            )
            if not compiled_sections:
                continue
            view_entry: dict[str, Any] = {
                "path": _clean_text(view.get("path")) or "",
                "title": _clean_text(view.get("title")) or "",
                "sections": compiled_sections,
            }
            raw_max_columns = view.get("max_columns")
            if type(raw_max_columns) is int and 1 <= raw_max_columns <= 12:
                view_entry["max_columns"] = raw_max_columns
            compiled_views.append(view_entry)

    resolved_theme = theme if isinstance(theme, str) and _THEME_ID_RE.fullmatch(theme) else DEFAULT_THEME
    layout: dict[str, Any] | None = None
    if kept_flat_tiles:
        candidate = {
            "version": 1,
            "theme": resolved_theme,
            "tiles": kept_flat_tiles,
            "views": compiled_views,
        }
        try:
            layout = LAYOUT_SCHEMA(candidate)
        except vol.Invalid as err:
            _add_warning(warnings, seen_warnings, f"Compiled layout failed validation: {err}")
            layout = None

    return {
        "layout": layout,
        "views": compiled_views,
        "tiles": kept_flat_tiles,
        "condition_entities": sorted(condition_entities),
        "allowed_entities": sorted(kept_entity_ids),
        "diagnostics": {
            "imported_count": len(kept_flat_tiles),
            "truncated_count": state_counters["truncated"],
            "skipped_cards": skipped_cards,
            "skipped_entities": skipped_entities,
            "warnings": warnings,
        },
    }


def format_compiled_yaml(compiled: dict[str, Any], *, dashboard_label: str = "") -> str:
    """Format a compiled Lovelace dashboard result as readable YAML for inspection."""
    doc: dict[str, Any] = {}
    layout = compiled.get("layout")
    if isinstance(layout, dict):
        doc["version"] = layout.get("version", 1)
        doc["theme"] = layout.get("theme", DEFAULT_THEME)
    doc["views"] = compiled.get("views", [])
    doc["allowed_entities"] = compiled.get("allowed_entities", [])
    doc["condition_entities"] = compiled.get("condition_entities", [])
    doc["diagnostics"] = compiled.get("diagnostics", {})

    body = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    clean_label = " ".join(dashboard_label.splitlines()).strip()
    if clean_label:
        return f"# Compiled from: {clean_label}\n{body}"
    return body


async def async_load_lovelace_dashboard(
    hass: HomeAssistant,
    url_path: str | None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Load raw config for one Home Assistant Lovelace dashboard."""
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None:
        raise ValueError("dashboard_not_found")
    resolved_url_path = resolve_dashboard_url_path(hass, url_path)
    dashboard = lovelace.dashboards.get(resolved_url_path)
    if dashboard is None:
        raise ValueError("dashboard_not_found")
    try:
        config = await dashboard.async_load(force=force)
    except ConfigNotFound as err:
        if getattr(dashboard, "mode", None) == MODE_STORAGE:
            _LOGGER.warning("Lovelace dashboard %r is auto-generated (no saved config)", url_path)
            raise ValueError("dashboard_auto_generated") from err
        _LOGGER.warning("Lovelace dashboard %r config file not found", url_path)
        raise ValueError("dashboard_load_failed") from err
    except Exception as err:
        detail = str(err) or type(err).__name__
        _LOGGER.warning("Could not load Lovelace dashboard %r: %s", url_path, detail)
        raise ValueError("dashboard_load_failed") from err
    if not isinstance(config, dict):
        raise ValueError("dashboard_load_failed")
    if _is_strategy_only_config(config):
        _LOGGER.warning("Lovelace dashboard %r uses a strategy with no static views", url_path)
        raise ValueError("dashboard_strategy_only")
    return config
