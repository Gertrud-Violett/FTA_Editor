"""
The 1.7 node-key vocabulary and its validators -- one place for both.

Every key here is optional on a node. A node without any of them behaves
exactly as it did in 1.6 (and as it does in the desktop app), which is what
keeps files round-trippable between the two:

==============  ===========================================================
``gateType``    AND, OR, KOFN, XOR, INHIBIT, PAND or TRANSFER
``k``           vote threshold for KOFN (integer >= 1)
``transferTo``  target node id for TRANSFER (same file only)
``eventKind``   basic, house, undeveloped or conditioning
``houseState``  true/false for a house event
``quant``       ``{model, lambda, T, tau, mu, mttr, source, unc: {dist,
                median, mean, ef}}``
``trace``       ``{requirementId, testRef, owner, status, evidence, tags[]}``
``fmea``        ``{id, item, mode, cause, severity, occurrence, detection,
                rpn, source}``
==============  ===========================================================

``logicGate`` stays AND/OR only -- the AI validator and the desktop app accept
nothing else -- and is always the *projection* of ``gateType``
(:func:`project_logic_gate`), so a reader that only knows ``logicGate`` still
gets the closest coherent answer.

λ (``quant.lambda``) is always stored **per hour**. ``mu`` is a repair rate,
also per hour; ``T``, ``tau`` and ``mttr`` are hours. The UI converts from
per-year and FIT; nothing on disk ever carries another unit.

``static/js/schema.js`` mirrors the constants below. Change both together.

Validators raise :class:`errors.ApiError` with ``INVALID_FIELD`` and a
``detail.field`` naming the offending (dotted) key, exactly like the
validators in ``routes/tree.py``. The ``partial`` validators accept ``None``
for a sub-key, meaning "remove it" (see :func:`merge_partial`).
"""
from __future__ import annotations

import copy
import json
import math
import re
from typing import Any, Dict, List, Optional

try:  # normal package import: ``import fta_web.node_schema``
    from .errors import INVALID_FIELD, ApiError
except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
    from errors import INVALID_FIELD, ApiError  # type: ignore[no-redef]


# ---- vocabulary ------------------------------------------------------------

GATE_TYPES = ("AND", "OR", "KOFN", "XOR", "INHIBIT", "PAND", "TRANSFER")
EVENT_KINDS = ("basic", "house", "undeveloped", "conditioning")
QUANT_MODELS = ("fixed", "rate", "standby", "repairable")
TRACE_STATUS = ("draft", "reviewed", "approved")
UNC_DISTS = ("none", "lognormal")
#: The two keys of ``quant.unc`` that hold a value of the event's main parameter.
UNC_CENTRES = ("median", "mean")

#: gateType -> the AND/OR the legacy ``logicGate`` field carries.
_PROJECTION = {
    "AND": "AND",
    "INHIBIT": "AND",
    "PAND": "AND",
    "OR": "OR",
    "KOFN": "OR",
    "XOR": "OR",
    "TRANSFER": "OR",
}

#: Every 1.7 node key, in the order ``_node_view`` emits them.
NODE_KEYS = (
    "gateType",
    "k",
    "transferTo",
    "eventKind",
    "houseState",
    "quant",
    "trace",
    "fmea",
)

#: The keys whose PATCH merges partially rather than replacing.
PARTIAL_KEYS = ("quant", "trace", "fmea")

_QUANT_NUMBERS = ("lambda", "T", "tau", "mu", "mttr")
_UNC_NUMBERS = ("median", "mean", "ef")
_TRACE_STRINGS = ("requirementId", "testRef", "owner", "evidence")
_FMEA_STRINGS = ("id", "item", "mode", "cause", "source")
_FMEA_RANKS = ("severity", "occurrence", "detection")

MAX_TEXT = 4000
MAX_TAGS = 64


def project_logic_gate(gate_type: Any) -> str:
    """The AND/OR ``logicGate`` a ``gateType`` projects to. Unknown -> OR."""
    if not isinstance(gate_type, str):
        return "OR"
    return _PROJECTION.get(gate_type.strip().upper(), "OR")


def canonical_mode(mode: Any) -> str:
    """A document mode as ``POST /api/metadata`` stores it: "ETA" in any case
    or spacing is "ETA", anything else "FTA". The engine computes an event
    tree only for the exact string "ETA" while the analysis endpoints and the
    CLI compare case-insensitively, so a file saying "eta" was computed as a
    fault tree and refused as an event tree."""
    return "ETA" if str(mode or "").strip().upper() == "ETA" else "FTA"


# ---- helpers -----------------------------------------------------------------


def _invalid(field: str, message: str, value: Any = None) -> ApiError:
    detail: Dict[str, Any] = {"field": field}
    if value is not None:
        detail["value"] = value
    return ApiError(INVALID_FIELD, message, 400, detail)


def _number(value: Any, field: str, *, minimum: float = 0.0,
            exclusive_min: bool = False) -> float:
    """A finite real number >= ``minimum`` (or > when ``exclusive_min``)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(field, "'%s' must be a number." % field, value)
    try:
        number = float(value)
    except OverflowError:  # an int beyond the float range (a 400-digit literal)
        number = math.inf
    if math.isnan(number) or math.isinf(number):
        raise _invalid(field, "'%s' must be a finite number." % field, value)
    if number < minimum or (exclusive_min and number == minimum):
        op = ">" if exclusive_min else ">="
        raise _invalid(field, "'%s' must be %s %g." % (field, op, minimum), value)
    return number


#: An unpaired UTF-16 surrogate. Python keeps one that JSON spells
#: (``"\\ud83d"``, half of an emoji) -- a *paired* escape becomes one astral
#: character -- but it cannot be encoded as UTF-8, so a document holding one
#: could not be saved, exported or printed any more.
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def refuse_unsavable_text(value: str, field: str) -> str:
    """``value``, or a 400 ``INVALID_FIELD`` naming ``field`` when it holds an
    unpaired surrogate (see :data:`_LONE_SURROGATE`). Every validator of
    stored text goes through here."""
    found = _LONE_SURROGATE.search(value)
    if found:
        raise _invalid(
            field,
            "'%s' contains an unpaired surrogate (U+%04X), which cannot be saved."
            % (field, ord(found.group())),
        )
    return value


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise _invalid(field, "'%s' must be a string." % field, value)
    if len(value) > MAX_TEXT:
        raise _invalid(field, "'%s' is longer than %d characters." % (field, MAX_TEXT))
    return refuse_unsavable_text(value, field)


def _object(value: Any, field: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid(field, "'%s' must be an object." % field)
    return value


def _unknown_keys(value: Dict[str, Any], allowed, field: str) -> None:
    unknown = sorted(k for k in value if k not in allowed)
    if unknown:
        raise ApiError(
            INVALID_FIELD,
            "Unsupported key(s) in '%s': %s." % (field, ", ".join(unknown)),
            400,
            {"field": field, "fields": unknown},
        )


# ---- scalar keys ---------------------------------------------------------------


#: The relations a link can have (``routes/tree.py`` re-exports them).
VALID_RELATIONS = ("AND", "OR")


def validate_links(value: Any) -> List[Dict[str, Any]]:
    """Normalize links to the on-disk shape.

    Accepts ``target_id`` or ``targetId`` on input and always stores
    ``target_id``, which is what ``FTACore`` reads and writes. Targets are
    deliberately not resolved: dangling and circular links are legal.

    What ``PATCH /api/nodes`` and ``POST /api/nodes`` accept as ``links``.
    The AI's suggested links go through it as well, and are then held to
    more (``ai_bridge.proposed_links``: the target must exist and must not
    be the node itself).
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiError(
            INVALID_FIELD, "'links' must be a list.", 400, {"field": "links"}
        )

    links: List[Dict[str, Any]] = []
    seen = set()
    for position, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ApiError(
                INVALID_FIELD,
                "Each link must be an object with 'target_id' and 'relation'.",
                400,
                {"field": "links", "index": position},
            )
        target_id = raw.get("target_id", raw.get("targetId"))
        if target_id is None or str(target_id).strip() == "":
            raise ApiError(
                INVALID_FIELD,
                "Each link needs a non-empty 'target_id'.",
                400,
                {"field": "links", "index": position},
            )
        refuse_unsavable_text(str(target_id), "links")
        relation = raw.get("relation") or "OR"
        if not isinstance(relation, str):
            relation = str(relation)
        relation = relation.strip().upper()
        if relation not in VALID_RELATIONS:
            raise ApiError(
                INVALID_FIELD,
                "A link 'relation' must be 'AND' or 'OR'.",
                400,
                {"field": "links", "index": position, "value": raw.get("relation")},
            )
        # The engine applies every link, so a repeated one would be counted
        # twice (an AND-link twice multiplies by q twice). Refused, as the
        # UI's links editor refuses it.
        if (str(target_id), relation) in seen:
            raise ApiError(
                INVALID_FIELD,
                "'%s' is already linked with relation %s; a link may appear only once."
                % (target_id, relation),
                400,
                {"field": "links", "index": position},
            )
        seen.add((str(target_id), relation))
        links.append({"target_id": str(target_id), "relation": relation})
    return links


def validate_gate_type(value: Any) -> Optional[str]:
    """One of :data:`GATE_TYPES` (case-insensitive), or None/"" to remove it."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value.strip().upper() not in GATE_TYPES:
        raise _invalid(
            "gateType",
            "'gateType' must be one of %s." % ", ".join(GATE_TYPES),
            value,
        )
    return value.strip().upper()


def validate_k(value: Any) -> Optional[int]:
    """KOFN vote threshold: an integer >= 1, or None to remove it."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _invalid("k", "'k' must be an integer of at least 1.", value)
    return value


def validate_transfer_to(value: Any) -> Optional[str]:
    """A node id (not resolved here -- a dangling transfer is a lint, not a 400)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise _invalid("transferTo", "'transferTo' must be a node id.", value)
    text = refuse_unsavable_text(str(value).strip(), "transferTo")
    if not text:
        return None
    return text


def validate_event_kind(value: Any) -> Optional[str]:
    """One of :data:`EVENT_KINDS` (case-insensitive), or None/"" to remove it."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value.strip().lower() not in EVENT_KINDS:
        raise _invalid(
            "eventKind",
            "'eventKind' must be one of %s." % ", ".join(EVENT_KINDS),
            value,
        )
    return value.strip().lower()


def validate_house_state(value: Any) -> Optional[bool]:
    """A real boolean, or None to remove it."""
    if value is None:
        return None
    if not isinstance(value, bool):
        raise _invalid("houseState", "'houseState' must be true or false.", value)
    return value


# ---- partial object keys --------------------------------------------------------


def validate_quant(partial: Any) -> Optional[Dict[str, Any]]:
    """Validate a (partial) ``quant`` object. ``None`` removes the whole key.

    Sub-keys set to ``None`` survive validation and mean "remove this key" to
    :func:`merge_partial`. ``unc`` is itself partial the same way.
    """
    if partial is None:
        return None
    partial = _object(partial, "quant")
    _unknown_keys(partial, ("model",) + _QUANT_NUMBERS + ("source", "unc"), "quant")
    out: Dict[str, Any] = {}
    for key, value in partial.items():
        field = "quant." + key
        if value is None:
            out[key] = None
        elif key == "model":
            if not isinstance(value, str) or value.strip().lower() not in QUANT_MODELS:
                raise _invalid(
                    field, "'%s' must be one of %s." % (field, ", ".join(QUANT_MODELS)), value
                )
            out[key] = value.strip().lower()
        elif key in ("T", "tau", "mttr"):
            out[key] = _number(value, field, exclusive_min=True)
        elif key in _QUANT_NUMBERS:
            out[key] = _number(value, field)
        elif key == "source":
            out[key] = _text(value, field)
        elif key == "unc":
            out[key] = _validate_unc(value)
    return out


def _validate_unc(partial: Any) -> Dict[str, Any]:
    partial = _object(partial, "quant.unc")
    _unknown_keys(partial, ("dist",) + _UNC_NUMBERS, "quant.unc")
    out: Dict[str, Any] = {}
    for key, value in partial.items():
        field = "quant.unc." + key
        if value is None:
            out[key] = None
        elif key == "dist":
            if not isinstance(value, str) or value.strip().lower() not in UNC_DISTS:
                raise _invalid(
                    field, "'%s' must be one of %s." % (field, ", ".join(UNC_DISTS)), value
                )
            out[key] = value.strip().lower()
        elif key == "ef":
            # An error factor is the p95/median ratio: 1 means no spread.
            out[key] = _number(value, field, minimum=1.0)
        else:
            out[key] = _number(value, field, exclusive_min=True)
    return out


def validate_trace(partial: Any) -> Optional[Dict[str, Any]]:
    """Validate a (partial) ``trace`` object. ``None`` removes the whole key."""
    if partial is None:
        return None
    partial = _object(partial, "trace")
    _unknown_keys(partial, _TRACE_STRINGS + ("status", "tags"), "trace")
    out: Dict[str, Any] = {}
    for key, value in partial.items():
        field = "trace." + key
        if value is None:
            out[key] = None
        elif key == "status":
            if not isinstance(value, str) or value.strip().lower() not in TRACE_STATUS:
                raise _invalid(
                    field, "'%s' must be one of %s." % (field, ", ".join(TRACE_STATUS)), value
                )
            out[key] = value.strip().lower()
        elif key == "tags":
            if not isinstance(value, list) or len(value) > MAX_TAGS:
                raise _invalid(field, "'trace.tags' must be a list of strings.")
            tags = []
            for tag in value:
                if not isinstance(tag, str):
                    raise _invalid(field, "'trace.tags' must be a list of strings.")
                tag = refuse_unsavable_text(tag.strip(), field)
                if tag and tag not in tags:
                    tags.append(tag[:200])
            out[key] = tags
        else:
            out[key] = _text(value, field)
    return out


def validate_fmea(partial: Any) -> Optional[Dict[str, Any]]:
    """Validate a (partial) ``fmea`` object. ``None`` removes the whole key.

    Severity/occurrence/detection are AIAG ranks 1..10; ``rpn`` is accepted
    as given (an imported sheet's own value) as a non-negative integer.
    """
    if partial is None:
        return None
    partial = _object(partial, "fmea")
    _unknown_keys(partial, _FMEA_STRINGS + _FMEA_RANKS + ("rpn",), "fmea")
    out: Dict[str, Any] = {}
    for key, value in partial.items():
        field = "fmea." + key
        if value is None:
            out[key] = None
        elif key in _FMEA_RANKS or key == "rpn":
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, bool) or not isinstance(value, int):
                raise _invalid(field, "'%s' must be an integer." % field, value)
            if key in _FMEA_RANKS and not 1 <= value <= 10:
                raise _invalid(field, "'%s' must be between 1 and 10." % field, value)
            if key == "rpn" and value < 0:
                raise _invalid(field, "'fmea.rpn' must not be negative.", value)
            out[key] = value
        elif key == "id":
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise _invalid(field, "'fmea.id' must be a string.", value)
            out[key] = _text(str(value), field)
        else:
            out[key] = _text(value, field)
    return out


#: key -> validator, for the PATCH/create field registry in routes/tree.py.
VALIDATORS = {
    "gateType": validate_gate_type,
    "k": validate_k,
    "transferTo": validate_transfer_to,
    "eventKind": validate_event_kind,
    "houseState": validate_house_state,
    "quant": validate_quant,
    "trace": validate_trace,
    "fmea": validate_fmea,
}


# ---- merging --------------------------------------------------------------------


def merge_partial(existing: Any, patch: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge a validated partial object onto ``existing`` and return a new dict.

    A ``None`` value removes that sub-key; a dict value merges recursively
    into a dict already there (so ``{"unc": {"ef": 3}}`` keeps ``unc.dist``);
    anything else replaces. Neither argument is mutated. A sub-object left
    empty by removals is dropped too, so ``{}`` never lingers on disk.
    """
    result: Dict[str, Any] = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    for key, value in (patch or {}).items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict):
            merged = merge_partial(result.get(key), value)
            if merged:
                result[key] = merged
            else:
                result.pop(key, None)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _is_fixed(quant: Any) -> bool:
    model = quant.get("model") if isinstance(quant, dict) else None
    return str(model or "fixed").strip().lower() == "fixed"


def merge_quant(existing: Any, patch: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """:func:`merge_partial` for a ``quant`` object, plus one rule.

    ``unc.median`` and ``unc.mean`` are values of the event's main parameter: q
    for the fixed model, λ for the others. When the patch moves the event
    between the fixed model and a λ model the stored centre is a value of the
    other parameter (a q read as a rate per hour, or the reverse), so it is
    dropped unless the same patch sets one; ``unc.dist`` and ``unc.ef`` stay and
    an empty centre means the point value.
    """
    merged = merge_partial(existing, patch)
    if _is_fixed(existing) == _is_fixed(merged):
        return merged
    unc = merged.get("unc")
    if not isinstance(unc, dict):
        return merged
    given = (patch or {}).get("unc")
    given = given if isinstance(given, dict) else {}
    for key in UNC_CENTRES:
        if given.get(key) is None:
            unc.pop(key, None)
    if not unc:
        merged.pop("unc", None)
    return merged


def drop_uncertainty_centre(quant: Any) -> bool:
    """Remove ``unc.median`` and ``unc.mean`` from ``quant`` in place; True when one was there."""
    unc = quant.get("unc") if isinstance(quant, dict) else None
    if not isinstance(unc, dict):
        return False
    found = False
    for key in UNC_CENTRES:
        if unc.pop(key, None) is not None:
            found = True
    if not unc:
        quant.pop("unc", None)
    return found


# ---- AI full-tree update merge-back -------------------------------------------------

#: What an AI full-tree rewrite is not asked to reproduce and usually drops.
MERGE_BACK_KEYS = (
    "gateType", "k", "transferTo", "eventKind", "houseState", "quant", "trace", "fmea",
)


#: The gate types logicGate (AND/OR only) can never hold: one found there is
#: promoted to gateType by :func:`reconcile_gate_types`.
_PROMOTABLE = tuple(g for g in GATE_TYPES if g not in ("AND", "OR"))


def _promote(node: Dict[str, Any], gate_type: str, cause: str) -> Dict[str, Any]:
    """Move an advanced gate name out of ``logicGate`` into ``gateType``;
    the ``gate_type_promoted`` warning that says so."""
    projected = project_logic_gate(gate_type)
    node["gateType"] = gate_type
    node["logicGate"] = projected
    node_id = str(node.get("id"))
    where = ("set by the AI assistant" if cause == "ai"
             else "written by hand or by another program")
    return {
        "kind": "gate_type_promoted",
        "old_id": node_id,
        "new_id": node_id,
        "name": node.get("name"),
        "gateType": gate_type,
        "logicGate": projected,
        "cause": cause,
        "message": "Node %r: logicGate held %s (%s), but it holds only AND or OR; "
                   "%s is now the gate type and logicGate is %s."
                   % (node_id, gate_type, where, gate_type, projected),
    }


def reconcile_gate_types(tree: Any, cause: str = "desktop") -> List[Dict[str, Any]]:
    """Make every node's ``gateType`` and ``logicGate`` agree. Mutates
    ``tree``; returns load warnings (``kind`` ``gate_type_reset`` or
    ``gate_type_promoted``; ``cause``: ``desktop`` for a loaded file, ``ai``
    for an AI edit -- it picks the message).

    The 1.6 desktop app edits only ``logicGate`` and keeps unknown keys, so a
    file edited there can carry a stale ``gateType`` (a KOFN whose gate the
    user switched to AND). The web engine follows ``gateType``, which would
    silently discard the desktop edit -- so ``logicGate`` is trusted, and the
    ``gateType`` goes together with the ``k``/``transferTo`` that only it used.

    The desktop app only ever writes AND or OR, so only those values can be a
    desktop edit. Any other ``logicGate`` (a hand-written ``"PAND"`` beside
    gateType PAND) keeps the ``gateType`` and is set to its projection,
    without a warning.

    No 1.6 program writes an advanced gate name into ``logicGate`` either, so
    one there without a ``gateType`` (a hand edit) means that gate: it is
    *promoted* to the ``gateType`` and ``logicGate`` becomes its projection
    (``gate_type_promoted``). Any other value is left alone; the engine reads
    it as 1.6 does (AND, else OR).
    """
    warnings: List[Dict[str, Any]] = []
    stack = [tree] if isinstance(tree, dict) else []
    seen = set()
    while stack:
        node = stack.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        stack.extend(reversed([c for c in node.get("children") or [] if isinstance(c, dict)]))
        gate_type = node.get("gateType")
        if gate_type is None or (isinstance(gate_type, str) and not gate_type.strip()):
            raw = str(node.get("logicGate") or "").strip().upper()
            if raw in _PROMOTABLE:
                warnings.append(_promote(node, raw, cause))
            continue
        logic = str(node.get("logicGate") or "OR").strip().upper()
        projected = project_logic_gate(gate_type)
        if logic not in ("AND", "OR"):
            node["logicGate"] = projected
            continue
        if projected == logic:
            continue
        node.pop("gateType", None)
        dropped = ["gateType"]
        for key in ("k", "transferTo"):
            if key in node:
                node.pop(key)
                dropped.append(key)
        node_id = str(node.get("id"))
        where = ("set by the AI assistant" if cause == "ai"
                 else "probably changed in the desktop editor")
        warnings.append({
            "kind": "gate_type_reset",
            "old_id": node_id,
            "new_id": node_id,
            "name": node.get("name"),
            "gateType": gate_type,
            "logicGate": logic,
            "dropped": dropped,
            "cause": cause,
            "message": "Node %r: its gate is %s (%s) but the "
                       "stored gate type was %s; the gate type was dropped and %s is used."
                       % (node_id, logic, where, str(gate_type), logic),
        })
    return warnings


def drop_duplicate_links(tree: Any) -> List[Dict[str, Any]]:
    """Drop every repeated link -- same ``target_id``, same effective relation
    -- keeping the first. Mutates ``tree``; returns one load warning
    (``kind: "duplicate_link"``) per link dropped.

    The engine applies every link it finds, so a repeated link counted as a
    second independent event: an AND-link twice multiplied by its target's
    probability twice. The UI's links editor and ``PATCH /api/nodes`` refuse
    a duplicate; a file can still carry one. "Effective" is what the engine
    does with the relation: "AND" (any case) is AND, anything else OR.
    """
    warnings: List[Dict[str, Any]] = []
    stack = [tree] if isinstance(tree, dict) else []
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        stack.extend(reversed([c for c in node.get("children") or [] if isinstance(c, dict)]))
        links = node.get("links")
        if not isinstance(links, list) or len(links) < 2:
            continue
        kept: List[Any] = []
        seen = set()
        for link in links:
            target = link.get("target_id") if isinstance(link, dict) else None
            if target in (None, ""):
                kept.append(link)
                continue
            relation = "AND" if str(link.get("relation") or "OR").upper() == "AND" else "OR"
            if (str(target), relation) in seen:
                node_id = str(node.get("id"))
                warnings.append({
                    "kind": "duplicate_link",
                    "old_id": node_id,
                    "new_id": node_id,
                    "name": node.get("name"),
                    "targetId": str(target),
                    "relation": relation,
                    "message": "Node %r linked to %r (%s) more than once; the repeated "
                               "link was removed (it was counted twice)."
                               % (node_id, str(target), relation),
                })
                continue
            seen.add((str(target), relation))
            kept.append(link)
        if len(kept) != len(links):
            node["links"] = kept
    return warnings


def _scrub(value: Any, path: str, changed: List[str], skip: Optional[str] = None) -> Any:
    """``value`` with every unpaired surrogate -- in strings and dict keys, at
    any depth -- replaced by U+FFFD. Dicts and lists are repaired in place
    (and returned); the dotted path of every repaired text is appended to
    ``changed``. ``skip`` names a dict key left alone (a node's children)."""
    if isinstance(value, str):
        fixed = _LONE_SURROGATE.sub("\ufffd", value)
        if fixed != value:
            changed.append(path)
        return fixed
    if isinstance(value, list):
        for position, item in enumerate(value):
            value[position] = _scrub(item, path, changed)
        return value
    if isinstance(value, dict):
        before = len(changed)
        entries = []
        for key, item in value.items():
            new_key = _LONE_SURROGATE.sub("\ufffd", key) if isinstance(key, str) else key
            sub_path = "%s.%s" % (path, new_key) if path else str(new_key)
            if new_key != key:
                changed.append(sub_path)
            entries.append((new_key, item if key == skip else _scrub(item, sub_path, changed)))
        if len(changed) != before:
            value.clear()
            value.update(entries)
        return value
    return value


def repair_unsavable_groups(groups: Any) -> List[Dict[str, Any]]:
    """Replace every unpaired surrogate in the raw ``ccfGroups`` value of a
    file (every entry, whatever it is, and every key and text in it) with
    U+FFFD, in place. Returns load warnings (``kind: "invalid_text"``), one per
    group, ``fields`` listing the dotted keys repaired.

    It runs before the groups are read, so that a member id, a group id and the
    ids of the tree are all spelled the way the repaired tree spells them.
    """
    warnings: List[Dict[str, Any]] = []
    if not isinstance(groups, list):
        return warnings
    for position, group in enumerate(groups):
        label = _LONE_SURROGATE.sub("\ufffd", group["id"]) if isinstance(group, dict) \
            and isinstance(group.get("id"), str) and group["id"] else position
        changed: List[str] = []
        groups[position] = _scrub(group, "ccfGroups.%s" % label, changed)
        if changed:
            fields = list(dict.fromkeys(changed))
            warnings.append({
                "kind": "invalid_text",
                "old_id": None,
                "new_id": None,
                "fields": fields,
                "message": "A CCF group held text that cannot be saved (an unpaired "
                           "surrogate); it was replaced with U+FFFD in %s." % ", ".join(fields),
            })
    return warnings


def repair_unsavable_text(core: Any) -> List[Dict[str, Any]]:
    """Replace every unpaired surrogate in a loaded document with U+FFFD.

    Python keeps one that JSON spells, but it cannot be encoded: the document
    could not be saved, exported or printed. Every node's text (ids, links
    and nested objects included), the title and the date are repaired in
    place, as are the load warnings already recorded (they reach the page,
    the CLI and the report). Returns load warnings (``kind:
    "invalid_text"``, ``fields``: the dotted keys repaired): one per node,
    one for the title/date. Two ids that become equal are told apart again
    the way the core tells duplicate ids apart.
    """
    warnings: List[Dict[str, Any]] = []
    ids_changed = False
    tree = getattr(core, "fta_data", None)
    stack = [tree] if isinstance(tree, dict) else []
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        old_id = node.get("id")
        changed: List[str] = []
        _scrub(node, "", changed, skip="children")
        if changed:
            ids_changed = ids_changed or node.get("id") != old_id
            fields = list(dict.fromkeys(changed))
            node_id = str(node.get("id"))
            warnings.append({
                "kind": "invalid_text",
                "old_id": node_id,
                "new_id": node_id,
                "name": node.get("name"),
                "fields": fields,
                "message": "Node %r: text that cannot be saved (an unpaired surrogate) "
                           "was replaced with U+FFFD in %s." % (node_id, ", ".join(fields)),
            })
        stack.extend(reversed([c for c in node.get("children") or [] if isinstance(c, dict)]))

    fields = []
    for attr in ("title", "date"):
        changed = []
        setattr(core, attr, _scrub(getattr(core, attr, None), attr, changed))
        if changed:
            fields.append(attr)
    if fields:
        warnings.append({
            "kind": "invalid_text",
            "old_id": None,
            "new_id": None,
            "fields": fields,
            "message": "The document's %s held text that cannot be saved (an unpaired "
                       "surrogate); it was replaced with U+FFFD." % " and ".join(fields),
        })
    _scrub(getattr(core, "last_load_warnings", None), "", [])
    if ids_changed:
        core._dedupe_node_ids(tree, warnings)
    return warnings


# ---- reading a file written by hand or by another program -------------------------------------

#: The id the loader gives the top event. The frozen core keeps the same literal.
TOP_ID = "root"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _child_nodes(node: Dict[str, Any]) -> List[Dict[str, Any]]:
    children = node.get("children")
    return [c for c in children if isinstance(c, dict)] if isinstance(children, list) else []


def prepare_raw_tree(root: Any) -> None:
    """Settle what the core would otherwise guess, in the raw tree and before
    the core reads it.

    * An event without an id gets ``<parent id>_<position>`` from the core,
      without looking at the ids the file itself gives. It would take the id of
      a later event, and every link to that event would then point at the
      wrong node. Here every id the file states is reserved first, and an
      event without one takes the first free ``<parent id>_<n>`` from its
      position on, and so does an id that a link or a transfer names although
      no node has it. The number 0 is an id like any other.
    * A node that states a ``gateType`` and no ``logicGate`` is that gate; the
      core would fill the empty field with OR and the stale-gate check would
      then drop an AND gate the file stated.
    """
    if not isinstance(root, dict):
        return
    taken = set()
    stack = [root]
    seen = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        raw = node.get("id")
        if _is_number(raw) and not raw:
            node["id"] = raw = str(raw)
        if raw:
            taken.add(str(raw))
        # A name that a link or a transfer uses is not free either, whether or
        # not a node has it: an id taken from it would be linked to by mistake.
        if node.get("transferTo"):
            taken.add(str(node["transferTo"]))
        for link in node.get("links") or []:
            if isinstance(link, dict) and link.get("target_id") not in (None, ""):
                taken.add(str(link["target_id"]))
        stack.extend(_child_nodes(node))

    stack = [(root, TOP_ID, 0)]
    seen = set()
    while stack:
        node, parent_id, position = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if not node.get("id"):
            number = position
            while "%s_%d" % (parent_id, number) in taken:
                number += 1
            node["id"] = "%s_%d" % (parent_id, number)
            taken.add(node["id"])
        gate_type = node.get("gateType")
        if (isinstance(gate_type, str) and gate_type.strip().upper() in GATE_TYPES
                and not str(node.get("logicGate") or "").strip()):
            node["logicGate"] = project_logic_gate(gate_type)
        children = node.get("children")
        if isinstance(children, list):
            for index in range(len(children) - 1, -1, -1):
                if isinstance(children[index], dict):
                    stack.append((children[index], str(node["id"]), index))


def reserve_top_id(root: Any, warnings: List[Dict[str, Any]]) -> None:
    """Free the id ``root`` for the top event.

    The loader renames the top event to ``root``. When another event of the
    file already has that id, the first one (in tree order, the one every link
    to ``root`` resolved to) is renamed first and the links and transfers to it
    follow. Without that the links would be read as links to the top event: a
    cycle, or a gate that is no longer the one the file described. Appends one
    ``reserved_id`` load warning.
    """
    if not isinstance(root, dict) or str(root.get("id")) == TOP_ID:
        return
    holder = None
    taken = set()
    stack = [root]
    seen = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        taken.add(str(node.get("id")))
        if holder is None and node is not root and str(node.get("id")) == TOP_ID:
            holder = node
        stack.extend(reversed(_child_nodes(node)))
    if holder is None:
        return
    new_id = "root_event"
    number = 2
    while new_id in taken:
        new_id = "root_event%d" % number
        number += 1
    holder["id"] = new_id
    followed = 0
    for node in _all_nodes(root):
        for link in node.get("links") or []:
            if isinstance(link, dict) and str(link.get("target_id")) == TOP_ID:
                link["target_id"] = new_id
                followed += 1
        if node.get("transferTo") is not None and str(node.get("transferTo")) == TOP_ID:
            node["transferTo"] = new_id
            followed += 1
    warnings.append({
        "kind": "reserved_id",
        "old_id": TOP_ID,
        "new_id": new_id,
        "name": holder.get("name"),
        "followed": followed,
        "message": "Node %r (%s) was renamed to %r when the file was opened, because %r is "
                   "the top event's id; %d link(s) and transfer(s) to it follow."
                   % (TOP_ID, holder.get("name"), new_id, TOP_ID, followed),
    })


def _all_nodes(root: Any):
    stack = [root] if isinstance(root, dict) else []
    seen = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        stack.extend(reversed(_child_nodes(node)))


def _house_reading(value: Any) -> Optional[bool]:
    """True or False when ``value`` plainly says on or off, else None."""
    if _is_number(value):
        return {1: True, 0: False}.get(value)
    if isinstance(value, str):
        return {"1": True, "true": True, "0": False, "false": False}.get(value.strip().lower())
    return None


def _written(value: Any) -> str:
    """``value`` the way the file writes it (``null``, ``"TRUE"``, ``[1]``), for a notice."""
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _is_event_leaf(node: Dict[str, Any]) -> bool:
    """A node the engine computes from its own fields: no children, not a transfer."""
    return not node.get("children") and str(node.get("gateType") or "").strip().upper() != "TRANSFER"


def repair_loaded_values(tree: Any) -> List[Dict[str, Any]]:
    """Read the values of a loaded tree the way their writer meant them, and
    name every one that cannot be read. Mutates ``tree``; returns load warnings.
    A notice is given only for what the engine really does with the node: a
    house state on an event with children, a probability model on a gate, an
    event kind on a gate or a transfer, or a gate type on a plain event has no
    effect and is not commented.

    * ``eventKind``: a known kind with spaces or in another case becomes the
      plain kind (a notice only when spaces were removed, ``event_kind_repaired``,
      because the engine reads the kind without trimming it); any other value is
      named on an event without children (``event_kind_unknown``) -- the engine
      computes it as a basic one.
    * ``gateType`` that is not one of the gate types: named on a node with
      children (``gate_type_unknown``) -- the gate is read from its ``logicGate``.
    * ``quant.unc.dist`` that is ``none`` or ``lognormal`` with spaces or in
      another case becomes the plain name, as every reader of it expects.
    * ``houseState`` of a house event: 1, 0, "true" and "false" (in any case
      and spacing) become a real boolean (``house_state_repaired``); any other
      value is left and named (``house_state_invalid``) -- the engine counts
      only a real ``true`` as on, so it would be off without a word.
    * ``quant.model`` of an event: a known model in another case or with spaces
      is normalised; an unknown one is named (``quant_model_unknown``) -- it is
      computed as a fixed probability.
    * a link ``relation`` with spaces around AND or OR is normalised; any other
      one is named (``link_relation_invalid``) and read as OR.

    Values are shown as the file writes them (``null``, ``"TRUE"``).
    """
    warnings: List[Dict[str, Any]] = []

    def warn(kind: str, node: Dict[str, Any], text: str, **extra: Any) -> None:
        node_id = str(node.get("id"))
        warnings.append(dict({
            "kind": kind, "old_id": node_id, "new_id": node_id,
            "name": node.get("name"),
            "message": "Node %r: %s" % (node_id, text),
        }, **extra))

    for node in _all_nodes(tree):
        kind = node.get("eventKind")
        if kind not in (None, ""):
            plain = kind.strip().lower() if isinstance(kind, str) else None
            if plain in EVENT_KINDS:
                if plain != kind:
                    node["eventKind"] = plain
                    if kind.strip() != kind:
                        warn("event_kind_repaired", node,
                             "eventKind %s was read as %s." % (_written(kind), _written(plain)),
                             value=_written(kind), event_kind=_written(plain))
            elif _is_event_leaf(node):
                warn("event_kind_unknown", node,
                     "eventKind %s is not one of %s; the event is computed as a basic event."
                     % (_written(kind), ", ".join(EVENT_KINDS)), event_kind=_written(kind))

        gate_type = node.get("gateType")
        if (not _is_event_leaf(node) and gate_type not in (None, "")
                and not (isinstance(gate_type, str) and not gate_type.strip())):
            if not isinstance(gate_type, str) or gate_type.strip().upper() not in GATE_TYPES:
                warn("gate_type_unknown", node,
                     "gateType %s is not one of %s; the gate is read from its logicGate (AND, else OR)."
                     % (_written(gate_type), ", ".join(GATE_TYPES)), gate_type=_written(gate_type))

        leaf = _is_event_leaf(node)
        if leaf and "houseState" in node and str(node.get("eventKind") or "").lower() == "house":
            value = node["houseState"]
            if not isinstance(value, bool):
                state = _house_reading(value)
                if state is None:
                    warn("house_state_invalid", node,
                         "houseState %s is neither true nor false; the event counts as off."
                         % _written(value), value=_written(value))
                else:
                    node["houseState"] = state
                    warn("house_state_repaired", node,
                         "houseState %s was read as %s." % (_written(value), str(state).lower()),
                         value=_written(value), state=state)

        quant = node.get("quant")
        unc = quant.get("unc") if isinstance(quant, dict) else None
        if isinstance(unc, dict) and isinstance(unc.get("dist"), str):
            plain_dist = unc["dist"].strip().lower()
            if plain_dist in UNC_DISTS:
                unc["dist"] = plain_dist
        if isinstance(quant, dict) and quant.get("model") not in (None, ""):
            model = quant["model"]
            text = model.strip().lower() if isinstance(model, str) else None
            if text in QUANT_MODELS:
                quant["model"] = text
            elif leaf:
                warn("quant_model_unknown", node,
                     "quant.model %s is not one of %s; the event is computed as fixed."
                     % (_written(model), ", ".join(QUANT_MODELS)), model=_written(model))

        for link in node.get("links") or []:
            relation = link.get("relation") if isinstance(link, dict) else None
            if relation is None or relation == "":
                continue
            shown = relation.strip().upper() if isinstance(relation, str) else None
            if shown in ("AND", "OR"):
                link["relation"] = shown
            else:
                if not isinstance(relation, str):
                    link["relation"] = "OR"
                warn("link_relation_invalid", node,
                     "link relation %s is neither AND nor OR; it is read as OR." % _written(relation),
                     relation=_written(relation), target_id=str(link.get("target_id")))
    return warnings


def merge_back_node_keys(before: Dict[str, Any], after: Dict[str, Any]) -> int:
    """Copy the 1.7 keys from ``before`` onto the same-id nodes of ``after``
    wherever ``after`` lacks them. Mutates ``after``; returns how many fields
    were restored.

    ``gateType`` (and ``k`` with it) is restored only while it still projects
    to the node's new ``logicGate``: an AI that turned an AND into an OR meant
    it, and a stale KOFN would silently overrule that.
    """
    def walk(node):
        stack = [node]
        while stack:
            current = stack.pop()
            if isinstance(current, dict):
                yield current
                stack.extend(reversed(current.get("children") or []))

    old_by_id: Dict[str, Dict[str, Any]] = {}
    for node in walk(before or {}):
        old_by_id.setdefault(str(node.get("id")), node)

    restored = 0
    for node in walk(after or {}):
        old = old_by_id.get(str(node.get("id")))
        if old is None:
            continue
        gate_ok = True
        if "gateType" not in node and old.get("gateType"):
            new_gate = str(node.get("logicGate") or "OR").strip().upper()
            gate_ok = project_logic_gate(old["gateType"]) == new_gate
        for key in MERGE_BACK_KEYS:
            if key in node or key not in old:
                continue
            if key in ("gateType", "k", "transferTo") and not gate_ok:
                continue
            node[key] = copy.deepcopy(old[key])
            restored += 1
    return restored
