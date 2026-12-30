"""
The probability engine: ``WebCore``, an ``FTACore`` that knows the new
gate kinds, event kinds and rate models, and keeps the document's ``analysis``
settings block.

Why a subclass and not an edit
------------------------------
``fta_web/core/`` is hash-pinned against ``BASELINE.json`` (and ``desktop/``
against its own copy); every behaviour added to it lives here instead. ``WebCore``
overrides exactly three things:

* ``_recalculate_fta_probabilities`` -- the core tree walk, reproduced
  **exactly** for a legacy tree (identity memo, ``visiting`` set, the
  ``gate_only`` cycle fallback, AND-links then OR-links, ``_tidy`` at the same
  points, ``calculatedProbability`` written on the way out), then extended by
  ``gateType``/``eventKind``/``quant``. ``test_engine.py`` proves the legacy
  equivalence on a few hundred random trees with links and cycles. One
  deliberate exception: an OR (gate or OR-links) whose result is
  below ``OR_ACCURATE_BELOW`` is computed without cancellation by
  :func:`or_probability`, because the core's ``1 - Π(1 - p)`` cancels there
  (OR(1e-17, 1e-17) was exactly 0). Such values differ from the core by the
  precision the core lost; every other value is bit-identical.
* ``load_from_json`` -- the core drops unknown *top-level* keys, so the file is
  re-read to recover the ``analysis`` block.
* ``prepare_export_data`` -- adds ``analysis`` beside ``tree``.

Unknown *node* keys already survive the core untouched (``_normalize_node``
edits only the keys it knows), so the new node keys need no loader work.

Semantics added (see node_schema for the key vocabulary)
--------------------------------------------------------
Quant models run first and write the node's ``probability`` (so the desktop
app, which only reads ``probability``, still sees a meaningful number):

* ``fixed``       q as entered (no-op)
* ``rate``        1 - exp(-λT), T defaulting to ``analysis.missionTime``
* ``standby``     min(1, λτ/2); warning ``STANDBY_LARGE_LT`` when λτ > 0.2
* ``repairable``  λ/(λ+μ), μ = ``mu`` or 1/``mttr``

A model whose parameters are missing or invalid keeps the previous
``probability`` and records ``QUANT_PARAM_MISSING``.

Gate types (``gateType`` wins over ``logicGate`` when both are present;
without a valid ``gateType``, ``logicGate`` is read as AND or else OR, exactly
as the core reads it, so an advanced name stored there is not a gate type):
KOFN -- P(at least k of n) by Poisson-binomial DP; XOR -- a+b-2ab (parity for
n != 2, flagged); INHIBIT -- AND over the input and its conditioning child;
PAND -- Πp/n!, always flagged as an approximation; TRANSFER -- the value of
the ``transferTo`` node, through the shared memo (missing target -> 0 and a
warning). A leaf with ``eventKind: house`` is 1 or 0 by ``houseState``.
Both write that derived value into ``probability`` too, so the 1.6 desktop
app (which reads a leaf's ``probability``) shows the same number.

Warnings land in ``self.quant_warnings`` as ``{code, nodeId, params}``.
"""
from __future__ import annotations

import copy
import json
import math
import threading
from typing import Any, Dict, List, Optional, Tuple

try:  # normal package import: ``import fta_web.engine``
    from . import config  # noqa: F401  (puts fta_web/core on sys.path)
    from . import ccf
    from .node_schema import project_logic_gate  # noqa: F401  (re-exported)
    from .node_schema import (
        canonical_mode, drop_duplicate_links, prepare_raw_tree, reconcile_gate_types,
        repair_loaded_values, repair_unsavable_groups, repair_unsavable_text,
        reserve_top_id, _scrub,
    )
except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
    import config  # type: ignore[no-redef]  # noqa: F401
    import ccf  # type: ignore[no-redef]
    from node_schema import project_logic_gate  # type: ignore[no-redef]  # noqa: F401
    from node_schema import (  # type: ignore[no-redef]
        canonical_mode, drop_duplicate_links, prepare_raw_tree, reconcile_gate_types,
        repair_loaded_values, repair_unsavable_groups, repair_unsavable_text,
        reserve_top_id, _scrub,
    )

from FTA_Editor_core import FTACore, _tidy  # noqa: E402


# ---- analysis settings -----------------------------------------------------------

#: AIAG PFMEA (4th ed.) occurrence ranks -> per-item failure probability. The
#: AIAG table gives "failures per 1000 items"; each rank is mapped to the lower
#: edge of its band divided by 1000 (10: >=100/1000, 9: 50/1000, 8: 20/1000,
#: 7: 10/1000, 6: 2/1000, 5: 0.5/1000, 4: 0.1/1000, 3: 0.01/1000,
#: 2: <=0.001/1000). Rank 1 ("failure eliminated through prevention") has no
#: band; 1e-7 is a nominal value. Editable per document (it is saved in the
#: ``analysis`` block) because organisations calibrate their own table.
AIAG_OCCURRENCE_TABLE = {
    "1": 1e-7,
    "2": 1e-6,
    "3": 1e-5,
    "4": 1e-4,
    "5": 5e-4,
    "6": 2e-3,
    "7": 1e-2,
    "8": 2e-2,
    "9": 5e-2,
    "10": 1e-1,
}

TIME_UNITS = ("h", "d", "y")

DEFAULT_ANALYSIS: Dict[str, Any] = {
    "missionTime": 8760.0,  # hours; one year
    "timeUnit": "h",        # display unit only -- stored times are hours
    "cutsets": {"maxOrder": 6, "maxCount": 5000, "cutoff": 1e-15},
    "mc": {"n": 10000, "seed": None},
    "fmeaOccurrenceTable": AIAG_OCCURRENCE_TABLE,
}

MAX_MC_N = 1_000_000
MAX_CUTSET_ORDER = 20
MAX_CUTSET_COUNT = 1_000_000


def default_analysis() -> Dict[str, Any]:
    """A fresh, independent copy of the default ``analysis`` block."""
    return copy.deepcopy(DEFAULT_ANALYSIS)


class AnalysisError(ValueError):
    """An ``analysis`` value failed validation. ``field`` is the dotted key."""

    def __init__(self, field: str, message: str, value: Any = None):
        super().__init__(message)
        self.field = field
        self.value = value


def _finite(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AnalysisError(field, "'%s' must be a number." % field, value)
    try:
        number = float(value)
    except OverflowError:  # an int beyond the float range (a 400-digit literal)
        number = math.inf
    if math.isnan(number) or math.isinf(number):
        raise AnalysisError(field, "'%s' must be a finite number." % field, value)
    return number


def _integer(value: Any, field: str, lo: int, hi: int) -> int:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise AnalysisError(
            field, "'%s' must be an integer between %d and %d." % (field, lo, hi), value
        )
    return value


def _validate_analysis_value(path: Tuple[str, ...], value: Any) -> Any:
    """Validate one leaf (or the occurrence table) of an ``analysis`` patch."""
    field = ".".join(path)
    if path == ("missionTime",):
        number = _finite(value, field)
        if number <= 0:
            raise AnalysisError(field, "'missionTime' must be greater than 0.", value)
        return number
    if path == ("timeUnit",):
        if value not in TIME_UNITS:
            raise AnalysisError(
                field, "'timeUnit' must be one of %s." % ", ".join(TIME_UNITS), value
            )
        return value
    if path == ("cutsets", "maxOrder"):
        return _integer(value, field, 1, MAX_CUTSET_ORDER)
    if path == ("cutsets", "maxCount"):
        return _integer(value, field, 1, MAX_CUTSET_COUNT)
    if path == ("cutsets", "cutoff"):
        number = _finite(value, field)
        if not 0.0 <= number < 1.0:
            raise AnalysisError(field, "'cutsets.cutoff' must be in [0, 1).", value)
        return number
    if path == ("mc", "n"):
        return _integer(value, field, 1, MAX_MC_N)
    if path == ("mc", "seed"):
        return _integer(value, field, 0, 2**63 - 1)
    if len(path) == 2 and path[0] == "fmeaOccurrenceTable":
        if path[1] not in AIAG_OCCURRENCE_TABLE:
            raise AnalysisError(
                field, "Occurrence ranks are '1'..'10'; got '%s'." % path[1], value
            )
        number = _finite(value, field)
        if not 0.0 <= number <= 1.0:
            raise AnalysisError(field, "An occurrence probability must be in [0, 1].", value)
        return number
    raise AnalysisError(field, "Unsupported analysis setting '%s'." % field, value)


def merge_analysis(current: Dict[str, Any], partial: Any,
                   _path: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """Validate ``partial`` and deep-merge it onto a copy of ``current``.

    ``None`` for any key resets it to its default. Raises
    :class:`AnalysisError` on the first bad value; ``current`` is never
    modified, so a failed merge changes nothing.
    """
    field = ".".join(_path) or "analysis"
    if not isinstance(partial, dict):
        raise AnalysisError(field, "'%s' must be an object." % field, partial)
    result = copy.deepcopy(current) if isinstance(current, dict) else {}
    defaults: Any = DEFAULT_ANALYSIS
    for part in _path:
        defaults = defaults.get(part, {}) if isinstance(defaults, dict) else {}
    for key, value in partial.items():
        key = str(key)
        path = _path + (key,)
        default_value = defaults.get(key) if isinstance(defaults, dict) else None
        known_branch = isinstance(default_value, dict)
        if value is None:
            if key not in (defaults or {}) and not (
                len(path) == 2 and path[0] == "fmeaOccurrenceTable"
            ):
                raise AnalysisError(".".join(path), "Unsupported analysis setting '%s'." % ".".join(path))
            if path == ("mc", "seed"):
                result[key] = None
            elif default_value is not None:
                result[key] = copy.deepcopy(default_value)
            else:
                result.pop(key, None)
        elif known_branch:
            result[key] = merge_analysis(result.get(key, default_value), value, path)
        else:
            result[key] = _validate_analysis_value(path, value)
    return result


def coerce_analysis(raw: Any) -> Tuple[Dict[str, Any], List[str]]:
    """The defaults with every *valid* value from ``raw`` applied.

    For loading a file: an invalid or unknown setting is dropped (and named in
    the returned list) instead of refusing the whole document.
    """
    result = default_analysis()
    problems: List[str] = []
    if raw is None:
        return result, problems
    if not isinstance(raw, dict):
        return result, ["analysis"]

    def walk(node: Dict[str, Any], path: Tuple[str, ...]) -> None:
        nonlocal result
        for key, value in node.items():
            sub = path + (str(key),)
            if isinstance(value, dict):
                walk(value, sub)
                continue
            patch: Dict[str, Any] = {}
            cursor = patch
            for part in sub[:-1]:
                cursor = cursor.setdefault(part, {})
            cursor[sub[-1]] = value
            try:
                result = merge_analysis(result, patch)
            except AnalysisError:
                problems.append(".".join(sub))

    walk(raw, ())
    return result, problems


# ---- quantification models ------------------------------------------------------------


_FORMULAS = {
    "fixed": "q",
    "rate": "1 - exp(-λT)",
    "standby": "min(1, λτ/2)",
    "repairable": "λ/(λ+μ)",
}


def _param(quant: Dict[str, Any], key: str) -> Optional[float]:
    value = quant.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:  # an int beyond the float range
        return None
    if math.isnan(value) or math.isinf(value) or value < 0:
        return None
    return value


def derive_quant(node: Dict[str, Any], analysis: Optional[Dict[str, Any]] = None
                 ) -> Dict[str, Any]:
    """What ``node``'s quant model yields: ``{model, q, formula, formulaKey,
    params, warnings}``.

    ``q`` is None when the model cannot be evaluated (the node then keeps its
    previous probability). ``params`` holds the resolved inputs, including a
    ``T`` defaulted from the mission time (with ``TFromMission: true``).
    A node without ``quant`` is the ``fixed`` model on its ``probability``.
    """
    analysis = analysis or DEFAULT_ANALYSIS
    quant = node.get("quant")
    quant = quant if isinstance(quant, dict) else {}
    model = str(quant.get("model") or "fixed").strip().lower()
    if model not in _FORMULAS:
        model = "fixed"
    node_id = str(node.get("id"))
    warnings: List[Dict[str, Any]] = []
    params: Dict[str, Any] = {}
    q: Optional[float] = None

    def missing(*names: str) -> None:
        warnings.append({
            "code": "QUANT_PARAM_MISSING",
            "nodeId": node_id,
            "params": {"model": model, "missing": list(names)},
        })

    lam = _param(quant, "lambda")
    if model == "fixed":
        try:
            q = float(node.get("probability", 0.0))
        except (TypeError, ValueError):
            q = None
        params = {"q": q}
    elif model == "rate":
        t = _param(quant, "T")
        # Only an absent T defaults to the mission time. An own T that is
        # invalid (a string, negative, NaN, inf) is a missing parameter: taking
        # the mission time instead would quietly compute another event.
        from_mission = quant.get("T") is None
        if from_mission:
            t = _param(analysis, "missionTime")
        params = {"lambda": lam, "T": t, "TFromMission": from_mission}
        if lam is None or t is None:
            missing(*[n for n, v in (("lambda", lam), ("T", t)) if v is None])
        else:
            q = -math.expm1(-lam * t)
    elif model == "standby":
        tau = _param(quant, "tau")
        params = {"lambda": lam, "tau": tau}
        if lam is None or tau is None:
            missing(*[n for n, v in (("lambda", lam), ("tau", tau)) if v is None])
        else:
            lt = lam * tau
            q = min(1.0, lt / 2.0)
            params["lambdaTau"] = lt
            if lt > 0.2:
                warnings.append({
                    "code": "STANDBY_LARGE_LT",
                    "nodeId": node_id,
                    "params": {"lambdaTau": lt},
                })
    elif model == "repairable":
        mu = _param(quant, "mu")
        mttr = _param(quant, "mttr")
        if mu is None and mttr:
            mu = 1.0 / mttr
        params = {"lambda": lam, "mu": mu, "mttr": mttr}
        if lam is None or mu is None or (lam + mu) <= 0:
            missing(*[n for n, v in (("lambda", lam), ("mu", mu)) if v is None] or ["mu"])
        else:
            q = lam / (lam + mu)

    if q is not None and (math.isnan(q) or not 0.0 <= q <= 1.0):
        missing("q")
        q = None
    return {
        "model": model,
        "q": q,
        "formula": _FORMULAS[model],
        "formulaKey": "quant.formula." + model,
        "params": params,
        "warnings": warnings,
    }


# ---- gate helpers --------------------------------------------------------------------


def _product(nums) -> float:
    result = 1
    for n in nums:
        result *= n
    return result


#: An OR result below this is recomputed without cancellation (see or_probability).
OR_ACCURATE_BELOW = 1e-3


def or_probability(probs: List[float]) -> float:
    """``1 - Π(1 - p)``: the OR of independent events (a gate or OR-links).

    The plain product form is exact enough for an ordinary result, and it is
    kept there, so legacy trees give bit-identical numbers. For a small
    result it cancels: ``1 - p`` rounds to within 1.1e-16 of 1, so
    OR(1e-15, 1e-15) would come out 1.998e-15 and OR(1e-17, 1e-17) exactly 0 --
    the flush-to-zero the rounding avoids, back through the
    formula. Below :data:`OR_ACCURATE_BELOW` the value is therefore
    recomputed as the union ``r <- r + p(1 - r)``: the same number without
    the cancellation (a few ulp), and with + - * only, so -- unlike
    log1p/expm1, whose last bit depends on the Python build's libm -- every
    build gives the same result.
    """
    product = 1
    for p in probs:
        product *= 1 - p
    naive = 1 - product
    if naive >= OR_ACCURATE_BELOW:
        return naive
    result = 0.0
    for p in probs:
        if not 0.0 <= p < 1.0:  # a certain or malformed input: nothing to recover
            return naive
        result = result + p * (1.0 - result)
    return result


def kofn_probability(probs: List[float], k: int) -> float:
    """P(at least ``k`` of the independent events in ``probs`` occur).

    Poisson-binomial DP: ``dist[j]`` is P(exactly j occurred so far).
    """
    n = len(probs)
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    dist = [1.0] + [0.0] * n
    for i, p in enumerate(probs, start=1):
        for j in range(i, 0, -1):
            dist[j] = dist[j] * (1.0 - p) + dist[j - 1] * p
        dist[0] *= (1.0 - p)
    return min(1.0, max(0.0, math.fsum(dist[k:])))


def pand_divide(product: float, n: int) -> float:
    """``product / n!`` -- the PAND approximation -- without the
    ``OverflowError`` a plain ``/ math.factorial(n)`` raises above n = 170
    (171! does not fit a float). Bit-identical to the plain division below
    that; above it the quotient is computed in log space and underflows to 0.
    """
    if n <= 170:
        return product / math.factorial(n)
    if product <= 0.0:
        return 0.0
    return math.exp(math.log(product) - math.lgamma(n + 1))


def xor_probability(probs: List[float]) -> float:
    """Odd-parity probability; a+b-2ab for the two-input case."""
    result = 0.0
    for p in probs:
        result = result + p - 2.0 * result * p
    return result


# ---- the core subclass ---------------------------------------------------------------


class WebCore(FTACore):
    """``FTACore`` plus the 1.7 node semantics and the ``analysis`` block."""

    #: True while the core walks a tree it was handed, so the preparation of the
    #: raw tree runs once, for the outermost node.
    _reading_tree = False

    def __init__(self) -> None:
        self.analysis: Dict[str, Any] = default_analysis()
        self.quant_warnings: List[Dict[str, Any]] = []
        super().__init__()

    # ---- reading a tree ------------------------------------------------------

    def _normalize_node(self, node, parent_id="root", idx=0):
        """The core's normalisation, after the web layer has settled the ids and
        gates the core would guess at (see ``prepare_raw_tree``). The core
        calls itself once per child, so the preparation runs for the outermost
        call only."""
        if self._reading_tree:
            return super()._normalize_node(node, parent_id, idx)
        self._reading_tree = True
        try:
            prepare_raw_tree(node)
            return super()._normalize_node(node, parent_id, idx)
        finally:
            self._reading_tree = False

    def _canonicalize_root_id(self, root, warnings):
        reserve_top_id(root, warnings)
        super()._canonicalize_root_id(root, warnings)

    # ---- analysis ------------------------------------------------------------

    def get_analysis(self) -> Dict[str, Any]:
        return copy.deepcopy(self.analysis)

    def set_analysis(self, partial: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and deep-merge ``partial``. Raises AnalysisError; atomic."""
        self.analysis = merge_analysis(self.analysis, partial)
        return self.get_analysis()

    # ---- file I/O ------------------------------------------------------------

    def load_from_json(self, file_path):
        self.analysis = default_analysis()
        ok, error = super().load_from_json(file_path)
        if not ok:
            if error == _CORE_ENCODING_ERROR:
                error = _diagnose_unreadable(file_path) or error
            return ok, error
        # "eta" was computed as a fault tree; recalculated below as stored.
        self.mode = canonical_mode(self.mode)
        raw = _read_document(file_path)
        # Text that cannot be encoded (an unpaired surrogate) blocks every save.
        # It is repaired first, so that the ids of the tree, of the load
        # warnings and of the CCF groups are all spelled the same way when the
        # groups are matched to the tree below.
        self.last_load_warnings.extend(repair_unsavable_text(self))
        group_warnings: List[Dict[str, Any]] = []
        if isinstance(raw, dict) and "tree" in raw and "analysis" in raw:
            # CCF groups are taken out before coerce_analysis, which
            # would drop them and name them as invalid; they are kept verbatim.
            rest, raw_groups = ccf.take_groups(raw.get("analysis"))
            ccf.drop_private_keys(raw_groups)
            group_warnings.extend(repair_unsavable_groups(raw_groups))
            self.analysis, problems = coerce_analysis(rest)
            groups, load_warnings = ccf.load_groups(raw_groups)
            group_warnings.extend(load_warnings)
            if groups is not None:
                self.analysis[ccf.ANALYSIS_KEY] = groups
                # Follow the ids the core just repaired (root id one
                # to one; a repeated id cannot be followed and is flagged).
                renamed = ccf.remap_loaded_members(
                    groups, self.last_load_warnings,
                    {str(n.get("id")) for n in self._walk(self.fta_data)})
                # A group without a usable id gets one for this session, so
                # the page can delete it; it stays refused (ccf.assess).
                group_warnings.extend(ccf.assign_session_group_ids(groups))
                # Members the loader could not tell apart in an earlier
                # session, and saved with the file, are still ambiguous.
                for group_id, members in ccf.take_unresolved_members(groups).items():
                    known = renamed.setdefault(group_id, [])
                    known.extend(m for m in members if m not in known)
                if renamed:
                    self.analysis[ccf.RENAMED_KEY] = renamed
            if problems:
                self.last_load_warnings.append({
                    "kind": "analysis_invalid",
                    "old_id": None,
                    "new_id": None,
                    "fields": problems,
                    "message": "Invalid analysis setting(s) were reset to their "
                               "defaults: %s." % ", ".join(problems),
                })
        self.last_load_warnings.extend(group_warnings)
        # A file saved by a newer FTA Editor may hold data this one drops.
        self.last_load_warnings.extend(ccf.format_version_warnings(raw))
        # Values the file wrote in another spelling than the engine reads. A
        # link relation must be read as AND or OR before repeated links are
        # looked for.
        self.last_load_warnings.extend(repair_loaded_values(self.fta_data))
        # A repeated link would be counted twice.
        self.last_load_warnings.extend(drop_duplicate_links(self.fta_data))
        # A desktop edit changes only logicGate: trust it over a stale gateType.
        self.last_load_warnings.extend(reconcile_gate_types(self.fta_data))
        # A notice that names a key or an id carries it as the file spells it;
        # none may keep text that cannot be encoded.
        _scrub(self.last_load_warnings, "", [])
        self.recalculate_probabilities()
        return True, None

    def prepare_export_data(self):
        # No group: title, date, mode, tree, analysis -- byte for byte 1.8.1.
        # With a group: fileFormatVersion 2 is added (see ccf.py).
        return ccf.export_document(super().prepare_export_data(), self.analysis)

    # ---- probability ---------------------------------------------------------

    def _node_index(self) -> Dict[str, Dict[str, Any]]:
        """id -> first node with that id in pre-order: what
        ``find_node_by_id`` returns, without its O(n) walk per link."""
        index: Dict[str, Dict[str, Any]] = {}
        if isinstance(self.fta_data, dict):
            for node in self._walk(self.fta_data):
                index.setdefault(str(node.get("id")), node)
        return index

    def _apply_quant_models(self, index_nodes) -> None:
        for node in index_nodes:
            quant = node.get("quant")
            if not isinstance(quant, dict):
                continue
            derived = derive_quant(node, self.analysis)
            self.quant_warnings.extend(derived["warnings"])
            if derived["model"] != "fixed" and derived["q"] is not None:
                node["probability"] = _tidy(derived["q"])

    def _recalculate_fta_probabilities(self):
        """The core walk, extended. See the module docstring."""
        self.quant_warnings = []
        warnings = self.quant_warnings
        if not isinstance(self.fta_data, dict):
            return
        self._apply_quant_models(list(self._walk(self.fta_data)))
        index = self._node_index()

        memo: Dict[int, float] = {}
        visiting = set()
        gate_only: Dict[int, float] = {}

        def warn(code: str, node: Dict[str, Any], **params: Any) -> None:
            warnings.append({"code": code, "nodeId": str(node.get("id")), "params": params})

        def gate_type_of(node: Dict[str, Any]) -> Optional[str]:
            raw = node.get("gateType")
            if isinstance(raw, str) and raw.strip():
                return raw.strip().upper()
            return None

        def get_prob(node):
            key = id(node)
            if key in memo:
                return memo[key]
            if key in visiting:
                if key in gate_only:
                    return gate_only[key]
                if gate_type_of(node) == "TRANSFER":
                    return None
                if not (node.get("children") or []):
                    return float(node.get("probability", 1.0))
                return None

            visiting.add(key)
            children = node.get("children", []) or []
            gate_type = gate_type_of(node)

            if gate_type == "TRANSFER":
                for child in children:  # evaluated for display; ignored
                    get_prob(child)
                target_id = node.get("transferTo")
                target = index.get(str(target_id)) if target_id not in (None, "") else None
                if target is None or target is node:
                    warn("TRANSFER_MISSING", node, transferTo=target_id)
                    base = 0.0
                else:
                    value = get_prob(target)
                    if value is None:
                        warn("TRANSFER_CYCLE", node, transferTo=target_id)
                        base = 0.0
                    else:
                        base = value
                # Desktop compatibility: the 1.6 app knows nothing of TRANSFER
                # and reads a leaf's ``probability``, so it must hold the
                # derived value. (A TRANSFER node *with* children is still
                # computed from those children by the desktop app; lint flags
                # it as TRANSFER_HAS_CHILDREN.)
                node["probability"] = base
            elif not children:
                if str(node.get("eventKind") or "").lower() == "house":
                    base = 1.0 if node.get("houseState") is True else 0.0
                    node["probability"] = base  # desktop compatibility, as TRANSFER
                else:
                    base = float(node.get("probability", 0.0))
            else:
                child_probs = [p for p in (get_prob(c) for c in children) if p is not None]
                if gate_type is None or gate_type not in (
                    "AND", "OR", "KOFN", "XOR", "INHIBIT", "PAND"
                ):
                    # logicGate is read exactly as the 1.6 core reads it: AND,
                    # else OR. An advanced name there (a hand-written "PAND")
                    # is not a gate type, so such a file computes as in 1.6.
                    gate_value = node.get("logicGate", "OR")
                    gate = str(gate_value).strip().upper() if gate_value else "OR"
                    gate = "AND" if gate == "AND" else "OR"
                else:
                    gate = gate_type

                if gate == "AND":
                    base = _tidy(self._product(child_probs))
                elif gate == "KOFN":
                    k = node.get("k")
                    if isinstance(k, float) and k.is_integer():
                        k = int(k)
                    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
                        warn("KOFN_ARITY", node, k=node.get("k"), n=len(child_probs))
                        k = 1
                    elif k > len(child_probs):
                        warn("KOFN_ARITY", node, k=k, n=len(child_probs))
                    base = _tidy(kofn_probability(child_probs, k))
                elif gate == "XOR":
                    if len(child_probs) != 2:
                        warn("XOR_ARITY", node, n=len(child_probs))
                    base = _tidy(xor_probability(child_probs))
                elif gate == "INHIBIT":
                    conditions = sum(
                        1 for c in children
                        if str(c.get("eventKind") or "").lower() == "conditioning"
                    )
                    if conditions != 1 or len(children) != 2:  # as lint: exactly 2, 1 conditioning
                        warn("INHIBIT_ARITY", node, conditions=conditions, n=len(children))
                    base = _tidy(self._product(child_probs))
                elif gate == "PAND":
                    warn("PAND_APPROX", node, n=len(child_probs))
                    base = _tidy(pand_divide(self._product(child_probs), len(child_probs)))
                else:
                    base = _tidy(or_probability(child_probs))
            gate_only[key] = base

            links = node.get("links", []) or []
            and_probs = []
            or_probs = []
            for l in links:
                tid = l.get("target_id")
                rel = (l.get("relation") or "OR").upper()
                if not tid:
                    continue
                target = index.get(str(tid))
                if not target:
                    continue
                tp = get_prob(target)
                if tp is None:
                    continue
                (and_probs if rel == "AND" else or_probs).append(tp)

            if and_probs:
                base = _tidy(base * self._product(and_probs))
            if or_probs:
                vals = [base] + or_probs
                base = _tidy(or_probability(vals))

            memo[key] = base
            visiting.remove(key)
            gate_only.pop(key, None)
            node["calculatedProbability"] = base
            return base

        get_prob(self.fta_data)

    def node_warnings(self, node_id: str) -> List[Dict[str, Any]]:
        """The last recalculation's warnings for one node."""
        return [w for w in self.quant_warnings if w.get("nodeId") == str(node_id)]


#: What ``FTACore.load_from_json`` says for *any* file it cannot parse --
#: empty, truncated, or a JSON ``null`` -- not only for an encoding problem.
_CORE_ENCODING_ERROR = "Failed to read file with common encodings"


def _diagnose_unreadable(file_path) -> Optional[str]:
    """The real reason the core could not parse ``file_path``, or None.

    Decodes with the core's own encodings (in its order) and reports what
    ``json.loads`` makes of the first decodable text: an empty file, invalid
    JSON (with line and column), or valid JSON that is not an object.
    """
    try:
        with open(file_path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis", "cp1252"):
        try:
            text = data.decode(enc).strip()
        except UnicodeDecodeError:
            continue
        if not text:
            return "The file is empty."
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            return "The file is not valid JSON (line %d, column %d: %s)." % (
                exc.lineno, exc.colno, exc.msg)
        if not isinstance(value, dict):
            return "JSON root must be an object (the file holds %s)." % (
                "null" if value is None else type(value).__name__)
        return None
    return "The file is not text in a supported encoding (UTF-8, Shift_JIS, cp1252)."


def _read_document(file_path) -> Any:
    """Re-read a JSON document the way ``FTACore.load_from_json`` does
    (same encodings, same double-wrap repair). None when unreadable."""
    for enc in ["utf-8-sig", "utf-8", "cp932", "shift_jis", "cp1252"]:
        try:
            with open(file_path, "r", encoding=enc) as f:
                content = f.read().strip()
            try:
                return json.loads(content)
            except json.JSONDecodeError:
                repaired = content
                if repaired.startswith("{{"):
                    repaired = "{" + repaired[2:]
                if repaired.endswith("}}"):
                    repaired = repaired[:-1]
                return json.loads(repaired)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        except Exception:
            return None
    return None


# ---- summary ------------------------------------------


#: Cheaper cut-set caps for the headline, which runs after every edit.
SUMMARY_LIMITS = {"maxCount": 2000, "timeBudgetS": 2.0}


def summary(tree: Dict[str, Any], analysis: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Headline figures for ``tree``.

    Works on a deep copy; ``tree`` is not modified. Shape frozen:
    ``{treeWalk, mcub, rareEvent, headline, headlineMethod, repeatedEvents,
    nonCoherent, approximations, truncated, elapsedMs}``, plus (additive)
    ``truncatedBy`` and ``capped``.

    The headline is the min-cut upper bound when the tree has repeated events
    or an XOR gate (the tree walk then double-counts / is not a probability of
    a coherent structure), otherwise the tree walk. Cut sets run with the
    cheaper :data:`SUMMARY_LIMITS` -- at most ``min(analysis.cutsets.maxCount,
    2000)`` sets and a 2 s budget. Two different things can then cut them short,
    and they are reported separately:

    * ``truncated`` / ``truncatedBy`` -- the **document's own** limits
      (``maxOrder``, ``cutoff``, and ``maxCount`` when it is 2000 or less)
      dropped cut sets: the Cut Sets tab would say the same.
    * ``capped`` -- only the summary's own, cheaper caps (the 2000-set count
      cap under a larger document ``maxCount``, or the 2 s budget) cut the
      computation short: the full analysis may well be complete, the headline
      is just computed from fewer sets.

    If the cut sets fail (a voting gate too large, a tree too deep) or time
    out, ``mcub``/``rareEvent`` are None and ``truncated`` is True.
    The tree walk is then the headline only for a tree without repeated
    events and XOR gates, where it is exact (``capped`` is False: nothing is
    estimated, ``truncatedBy`` still says ``time`` or ``error``). For any other
    tree there is no number (a timeout then also sets ``capped``): ``headlineMethod`` is
    ``incomplete``, ``headline`` is None and ``incompleteReason`` (``time`` or
    ``error``) says why; ``repeatedEvents`` / ``nonCoherent`` are still read
    from the compiled structure, and ``treeWalk`` stays as its own field.

    With an applied CCF group the headline is always the MCUB. If the
    cut sets fail, time out or are ``capped``, ``headline``, ``mcub`` and ``rareEvent`` are
    None, ``headlineMethod`` is ``incomplete``, and ``ccfIncomplete`` and
    ``ccfIncompleteReason`` are set (the tree walk is not the headline then). A
    document with groups also gets ``ccf`` and, when a group is applied,
    ``ccfGates``.
    """
    return summary_with_cut_sets(tree, analysis)[0]


def summary_with_cut_sets(tree: Dict[str, Any], analysis: Optional[Dict[str, Any]] = None
                          ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """``(summary, cut_sets)``: :func:`summary` together with the
    ``cutsets.compute`` result it was derived from (``None`` when the cut
    sets failed or ran out of time), for a caller that wants the headline
    *and* the sets it came from without expanding the tree twice (the AI
    context: ``ai_bridge.analysis_section``). Same caps, same 2 s budget."""
    import time as _time

    try:
        from . import cutsets as _cutsets
    except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
        import cutsets as _cutsets  # type: ignore[no-redef]

    started = _time.perf_counter()
    limits = dict(SUMMARY_LIMITS)
    doc_max_count = _summary_doc_max_count(analysis)
    limits["maxCount"] = min(doc_max_count, SUMMARY_LIMITS["maxCount"])
    timed_out = False
    # A document with an APPLIED CCF group is compiled once here, and the
    # expander's memo is kept for the gate values. Any other document (also one
    # whose groups are all not applied) takes the 1.8.1 call unchanged.
    applied = ccf.any_applied(tree, analysis, "FTA")
    structure = None
    expanders: List[Any] = []
    try:
        if applied:
            try:
                from . import logic as _logic
            except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
                import logic as _logic  # type: ignore[no-redef]
            structure = _logic.compile_tree(tree, analysis)
            result = _cutsets.compute(tree, analysis, limits, structure=structure,
                                      on_expanded=expanders.append)
        else:
            result = _cutsets.compute(tree, analysis, limits)
    except Exception as exc:  # noqa: BLE001 -- the headline must never fail
        timed_out = getattr(exc, "reason", None) == "time"
        result = None
    if result is None:
        failure = "time" if timed_out else "error"
        out = _fallback_summary(tree, analysis, structure, failure)
    else:
        failure = None
        repeated = result["repeatedEvents"]
        non_coherent = result["nonCoherent"]
        # With an applied CCF group the headline is the MCUB of the cut sets,
        # which include the CCF events, also when no event is repeated.
        method = "mcub" if (repeated or non_coherent or applied) else "treeWalk"
        tree_walk = result["treeWalk"]
        by = list(result.get("truncatedBy") or [])
        # A count truncation is the document's own only when the document's
        # maxCount is the cap that was applied.
        capped = "count" in by and doc_max_count > limits["maxCount"]
        if capped:
            by.remove("count")
        out = {
            "treeWalk": tree_walk,
            "mcub": result["mcub"],
            "rareEvent": result["rareEvent"],
            "headline": result["mcub"] if method == "mcub" else tree_walk,
            "headlineMethod": method,
            "repeatedEvents": repeated,
            "nonCoherent": non_coherent,
            "approximations": result["approximations"],
            "truncated": bool(by),
            "truncatedBy": by,
            "capped": capped,
        }
        if capped:
            failure = "summary cap"
        if method == "mcub" and by:
            # The document's own limits left cut sets out of the MCUB: say which limits
            # were applied, so every surface can name them.
            out["limits"] = dict(result["limits"])
            if result["total"] == 0:
                # Nothing is left to bound the top event: no number, never 0.
                out.update({"headline": None, "headlineMethod": "incomplete",
                            "incompleteReason": "limits", "mcub": None, "rareEvent": None})
                failure = "limits"
    # The CCF block (which groups are applied, which are not and why) and
    # ``ccfIncomplete``. Added only for a document with groups.
    fields = ccf.summary_fields(tree, analysis, failure)
    out.update(fields)
    if applied:
        if fields.get("ccfIncomplete"):
            # The cut sets are incomplete, so CCF is not in any number:
            # no headline at all (never the tree walk), the tree walk stays
            # as its own labelled field, and no gate above a member shows a value.
            out.update({"headline": None, "headlineMethod": "incomplete",
                        "mcub": None, "rareEvent": None})
            out["ccfGates"] = _na_gates_of(tree, structure)
        elif structure is not None and expanders and result is not None:
            # Computed after ``compute`` returned, so the top uses the headline's own MCUB.
            gates = ccf.gate_values(structure, expanders[0], result["mcub"])
            if out.get("truncated"):
                for gate in gates.values():
                    if gate.get("method") == "mcub":
                        gate["truncated"] = True
            out["ccfGates"] = gates
        else:
            out["ccfGates"] = _na_gates_of(tree, structure)
    out["elapsedMs"] = round((_time.perf_counter() - started) * 1000.0, 1)
    return out, result


def _na_gates_of(tree: Any, structure: Any) -> Dict[str, Dict[str, str]]:
    """``ccfGates`` of an applied CCF group whose cut sets are incomplete: every
    gate above a member is ``n/a`` (:func:`ccf.na_gates`). When the structure
    could not be compiled (a tree too deep) no gate is known, but the root is
    still above every member, so it alone is ``n/a``: the root's Node Details
    and tree row must not fall back to the bare tree walk."""
    if structure is not None:
        return ccf.na_gates(structure)
    root_id = tree.get("id") if isinstance(tree, dict) else None
    return {} if root_id is None else {str(root_id): {"method": "na"}}


# ---- the top event's value, wherever the root node is shown --------------------------
#
# Every node carries ``calculatedProbability``, the tree walk's value. For a
# tree with repeated events (links, transfers) or an XOR gate the headline is
# the min-cut upper bound instead, so the root's own number disagreed with the
# top bar (Challenger example: 0.0349 in the top box, 0.0684 in the top bar).
# Wherever the root is shown next to the headline -- the diagram's top box,
# Node Details, the report's diagram, the Excel sheets -- the root therefore
# shows the headline, marked MCUB, with the tree-walk value beside it.
#
# Only the root. A cut-set value for every gate would mean one expansion per
# gate (the root's alone may take the whole 2 s budget), and it would be a
# different quantity from the one the engine propagates: a parent's tree-walk
# value is computed from its children's tree-walk values, so the numbers on
# the other boxes still add up along the edges that are drawn.


def root_headline(summary_: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What the root must show instead of its own tree-walk value, or None.

    * ``{"method": "mcub", "value", "treeWalk"}`` when the headline of
      ``summary_`` (a :func:`summary` result) is the MCUB. When only the
      summary's own caps cut the cut sets short (``capped``) the number is an
      estimate from the sets the cap kept, and the answer says so
      (``"capped": True``) -- the top bar shows the same estimate.
    * ``{"method": "incomplete", "reason", "treeWalk"}`` when there is no
      headline (cut sets failed or timed out on a tree where the tree walk is
      wrong): the root shows no number, never its tree-walk value.

    None -- the root keeps its tree-walk label -- when the headline is the
    tree walk (a tree where that is exact), when a CCF gate value covers the
    root, or when the MCUB is not a finite number.
    """
    if not isinstance(summary_, dict):
        return None
    method = summary_.get("headlineMethod")
    if summary_.get("ccfGates"):
        return None  # the root's box is covered by the CCF gate values
    if method == "incomplete":
        reason = summary_.get("incompleteReason") or summary_.get("ccfIncompleteReason")
        head = {"method": "incomplete", "reason": reason, "treeWalk": summary_.get("treeWalk")}
        if reason == "limits":
            head["truncatedBy"] = list(summary_.get("truncatedBy") or [])
            head["limits"] = dict(summary_.get("limits") or {})
        return head
    if method != "mcub":
        return None
    value = summary_.get("headline")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    head = {"method": "mcub", "value": float(value), "treeWalk": summary_.get("treeWalk")}
    if summary_.get("capped"):
        head["capped"] = True
    if summary_.get("truncated"):
        head["truncated"] = True
        head["truncatedBy"] = list(summary_.get("truncatedBy") or [])
        head["limits"] = dict(summary_.get("limits") or {})
    return head


# ---- the texts for a headline that the document's own limits cut short ----------------

#: The short mark of an MCUB computed from fewer cut sets than the tree has.
TRUNCATED_MARK = {"en": "MCUB, truncated", "ja": "MCUB\u3001\u6253\u3061\u5207\u308a"}


def limits_phrase(lang: str, truncated_by: Any, limits: Optional[Dict[str, Any]]) -> str:
    """Which of the document's limits dropped cut sets, in words:
    ``order above 6, probability below 1e-12`` (Japanese: ``\u6b21\u6570 6 \u8d85`` ...). Without the
    applied value (a record that does not carry it) only the limit's name is given."""
    limits = limits or {}
    ja = lang == "ja"
    parts = []
    for kind in ("order", "count", "cutoff"):
        if kind not in (truncated_by or []):
            continue
        key = {"order": "maxOrder", "count": "maxCount", "cutoff": "cutoff"}[kind]
        value = limits.get(key)
        if kind == "cutoff" and value is not None:
            value = "%.6g" % float(value)
        if ja:
            name = {"order": "\u6b21\u6570", "count": "\u4ef6\u6570", "cutoff": "\u78ba\u7387"}[kind]
            tail = {"order": " \u8d85", "count": " \u8d85", "cutoff": " \u672a\u6e80"}[kind]
            parts.append(name if value is None else "%s %s%s" % (name, value, tail))
        else:
            name = {"order": "order", "count": "count", "cutoff": "probability"}[kind]
            if value is None:
                parts.append(name)
            elif kind == "order":
                parts.append("order above %s" % value)
            elif kind == "count":
                parts.append("more than %s sets" % value)
            else:
                parts.append("probability below %s" % value)
    return ("\u3001" if ja else ", ").join(parts)


def truncated_note(lang: str, truncated_by: Any, limits: Optional[Dict[str, Any]],
                   none_left: bool = False, capped: bool = False) -> str:
    """The explanation of a headline the document's limits cut short.
    ``none_left``: every cut set was left out, so there is no number. ``capped``
    adds that the summary's own cap cut it short as well."""
    which = limits_phrase(lang, truncated_by, limits)
    if lang == "ja":
        if none_left:
            return ("\u6587\u66f8\u306e\u5236\u9650\uff08%s\uff09\u306b\u3088\u308a\u3059\u3079\u3066\u306e\u30ab\u30c3\u30c8\u30bb\u30c3\u30c8\u304c\u9664\u5916\u3055\u308c\u305f\u305f\u3081\u3001"
                    "\u9802\u4e0a\u4e8b\u8c61\u306e\u5024\u306f\u3042\u308a\u307e\u305b\u3093\u3002\u5236\u9650\u3092\u7de9\u3081\u3066\u304f\u3060\u3055\u3044\u3002" % which)
        text = ("\u6587\u66f8\u306e\u5236\u9650\uff08%s\uff09\u306b\u3088\u308a\u9664\u5916\u3055\u308c\u305f\u30ab\u30c3\u30c8\u30bb\u30c3\u30c8\u304c\u3042\u308a\u307e\u3059\u3002"
                "\u771f\u306e\u5024\u306f\u3053\u308c\u3088\u308a\u9ad8\u3044\u53ef\u80fd\u6027\u304c\u3042\u308a\u307e\u3059\u3002" % which)
        if capped:
            text += "\u30b5\u30de\u30ea\u30fc\u81ea\u8eab\u306e\u4e0a\u9650\uff082000 \u4ef6 / 2 \u79d2\uff09\u3067\u3082\u6253\u3061\u5207\u3089\u308c\u307e\u3057\u305f\u3002"
        return text
    if none_left:
        return ("Every cut set was left out by the document's limits (%s), so there is no "
                "top-event value. Raise the limits." % which)
    text = ("Cut sets were left out by the document's limits (%s). The true value can be "
            "higher." % which)
    if capped:
        text += " The summary's own cap (2000 sets / 2 s) also cut it short."
    return text


def no_cut_set_note(lang: str, truncated_by: Any, limits: Optional[Dict[str, Any]]) -> str:
    """For a document whose headline is the exact tree walk and whose limits leave no cut set:
    the neutral statement that none is within the limits (the headline has its own number)."""
    which = limits_phrase(lang, truncated_by, limits)
    if lang == "ja":
        return "\u6587\u66f8\u306e\u5236\u9650\uff08%s\uff09\u5185\u306e\u30ab\u30c3\u30c8\u30bb\u30c3\u30c8\u306f\u3042\u308a\u307e\u305b\u3093\u3002" % which
    return "No cut set is within the document's limits (%s)." % which


def exact_headline(tree: Any, analysis: Optional[Dict[str, Any]], cut_result: Any) -> bool:
    """True when the headline of an FTA document is the exact tree walk, which the limits cannot
    take away: its cut-set result has no repeated event, is coherent, and no CCF group is
    applied (the rule :func:`summary_with_cut_sets` gives ``headlineMethod`` by)."""
    if not isinstance(cut_result, dict):
        return False
    return not (cut_result.get("repeatedEvents") or cut_result.get("nonCoherent")
                or ccf.any_applied(tree, analysis, "FTA"))


def bounds_left_out(tree: Any, analysis: Optional[Dict[str, Any]], summary_: Any) -> bool:
    """True when ``summary_`` is an exact tree-walk headline whose cut sets the document's
    limits all left out: the MCUB and the rare-event sum of an empty list are no results, so
    the surfaces that show them leave them out. Decided from the number of cut sets kept,
    never from a value of 0. The summary itself keeps its documented values."""
    if (not isinstance(summary_, dict) or summary_.get("headlineMethod") != "treeWalk"
            or not summary_.get("truncated")):
        return False
    try:
        cut = summary_with_cut_sets(tree, analysis)[1]
    except Exception:  # noqa: BLE001 -- a display decision must not cost the user the export
        return False
    return isinstance(cut, dict) and cut.get("total") == 0


def cut_set_gone_note(lang: str, truncated_by: Any, limits: Optional[Dict[str, Any]],
                      exact_headline: bool) -> str:
    """The note for a cut-set or importance result the limits left empty: the neutral text when
    the headline is the exact tree walk (it has a number), otherwise the none-left text."""
    if exact_headline:
        return no_cut_set_note(lang, truncated_by, limits)
    return truncated_note(lang, truncated_by, limits, none_left=True)


def summary_limit_note(lang: str, summary_: Any) -> str:
    """The note for a summary whose cut sets the document's limits cut short, or "".

    Every cut set gone (``incompleteReason`` or ``ccfIncompleteReason`` is ``limits``): the
    none-left text. Some left (``truncated``): the truncated text, with the summary's own cap
    when that cut it short as well. Nothing cut by the limits: ""."""
    if not isinstance(summary_, dict):
        return ""
    by, limits = summary_.get("truncatedBy"), summary_.get("limits")
    if summary_.get("headlineMethod") == "incomplete":
        reason = summary_.get("incompleteReason") or summary_.get("ccfIncompleteReason")
        return truncated_note(lang, by, limits, none_left=True) if reason == "limits" else ""
    if summary_.get("truncated"):
        return truncated_note(lang, by, limits, capped=bool(summary_.get("capped")))
    return ""


def mc_none_left(result: Any) -> Optional[Dict[str, Any]]:
    """For a Monte Carlo result drawn from cut sets of which the document's limits left none:
    ``{"truncatedBy", "limits"}`` (read from the result's own warning); otherwise None.

    Such a run samples an empty set of cut sets, so its point estimate and every statistic are
    0 -- a value that means "nothing was computed", never "the probability is 0". It is decided
    from the number of cut sets the run kept (``cutsetsKept``), never from a value of 0."""
    if not isinstance(result, dict) or result.get("method") != "cutsets":
        return None
    if not result.get("cutsetsTruncated"):
        return None
    for warning in result.get("warnings") or []:
        if isinstance(warning, dict) and warning.get("code") == "CUTSETS_TRUNCATED":
            params = warning.get("params") or {}
            if result.get("cutsetsKept") != 0:
                return None
            return {"truncatedBy": list(params.get("by") or []),
                    "limits": {"maxOrder": params.get("maxOrder"),
                               "maxCount": params.get("maxCount"),
                               "cutoff": params.get("cutoff")}}
    return None


def may_need_cut_sets(tree: Any, analysis: Optional[Dict[str, Any]] = None) -> bool:
    """False when ``tree`` certainly has no repeated event and no XOR gate,
    so its headline is the tree walk and no cut sets need expanding to know
    it. Conservative: an id used twice, a link, a transfer or an XOR (in
    either gate field) answers True. One pass, no recursion.

    With ``analysis`` (the document's, raw) it also answers True when a CCF
    group is applied: the headline is then the MCUB with the CCF events,
    whatever the tree looks like."""
    if analysis is not None and ccf.any_applied(tree, analysis, "FTA"):
        return True
    seen = set()
    stack = [tree] if isinstance(tree, dict) and tree else []
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id"))
        if node_id in seen or node.get("links"):
            return True
        seen.add(node_id)
        for key in ("gateType", "logicGate"):
            if str(node.get(key) or "").strip().upper() in ("XOR", "TRANSFER"):
                return True
        if node.get("transferTo") not in (None, ""):
            return True
        stack.extend(node.get("children") or [])
    return False


_headline_lock = threading.Lock()
#: The last ``(tree, analysis, summary)`` :func:`diagram_headline` computed.
#: One entry: the diagram is re-requested for the same document on every
#: theme, style, layout and font change, and by the report after the panel.
_headline_cache: List[Any] = []


def diagram_headline(tree: Any, analysis: Optional[Dict[str, Any]] = None,
                     mode: Any = "FTA") -> Optional[Dict[str, Any]]:
    """:func:`root_headline` for a document, or None (ETA mode, a tree whose
    headline is the tree walk). Cut sets that failed on a tree where the tree
    walk is wrong give ``{"method": "incomplete", ...}``: the top box shows
    no number.

    ``tree`` is only read. Costs nothing for a tree without links, transfers
    or XOR gates (:func:`may_need_cut_sets`); otherwise one :func:`summary`,
    at most its 2 s budget, remembered for the next call with the same
    document. A summary that ran out of time is not remembered.
    """
    return root_headline(diagram_summary(tree, analysis, mode))


def diagram_summary(tree: Any, analysis: Optional[Dict[str, Any]] = None,
                    mode: Any = "FTA") -> Optional[Dict[str, Any]]:
    """The :func:`summary` behind the diagram's labels (the headline and,
    with CCF groups, ``ccfGates``), or None where :func:`diagram_headline` is
    None: ETA mode, a tree whose headline is the tree walk. A summary that
    raised on a tree that may need cut sets gives the incomplete record
    (reason ``error``). Same cache, same rules."""
    if canonical_mode(mode) == "ETA" or not may_need_cut_sets(tree, analysis):
        return None
    with _headline_lock:
        if _headline_cache and _headline_cache[0] == tree and _headline_cache[1] == analysis:
            return _headline_cache[2]
    try:
        result = summary_with_cut_sets(tree, analysis)[0]
    except Exception:  # noqa: BLE001 -- a label must never fail the diagram
        # The tree may need cut sets (checked above), so its tree walk is not known to be
        # exact: the top box says "incomplete" instead of printing the bare tree walk.
        return {"headlineMethod": "incomplete", "incompleteReason": "error", "treeWalk": None}
    if "time" not in (result.get("truncatedBy") or []):
        try:
            entry = [copy.deepcopy(tree), copy.deepcopy(analysis), result]
        except Exception:  # noqa: BLE001 -- RecursionError on a tree too deep to copy
            # A label must never fail the diagram: the answer stands, only the cache is skipped.
            return result
        with _headline_lock:
            _headline_cache[:] = entry
    return result


def _summary_doc_max_count(analysis: Optional[Dict[str, Any]]) -> int:
    """The document's ``cutsets.maxCount`` (the default when unset/invalid)."""
    default = DEFAULT_ANALYSIS["cutsets"]["maxCount"]
    cut = analysis.get("cutsets") if isinstance(analysis, dict) else None
    value = cut.get("maxCount") if isinstance(cut, dict) else None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return value


def _fallback_summary(tree: Dict[str, Any], analysis: Optional[Dict[str, Any]],
                      structure: Any, failure: str) -> Dict[str, Any]:
    """The summary when the cut sets failed (``failure``: ``error`` -- a voting
    gate over the combination limit, a tree too deep -- or ``time``).

    The tree walk is the headline only where it is exact: no event reached by
    two paths and no XOR gate. For any other tree -- or one whose structure
    cannot be compiled at all (too deep) -- it is wrong in either direction,
    so there is no headline: ``headlineMethod`` is ``incomplete``,
    ``headline`` / ``mcub`` / ``rareEvent`` are None, ``incompleteReason``
    says why, and the tree-walk value stays only as the labelled ``treeWalk``
    field. ``repeatedEvents`` and ``nonCoherent`` come from the structure,
    which compiles without expanding any cut set."""
    walk_failed = False
    try:
        out = _summary_tree_walk(tree, analysis)
    except Exception:  # noqa: BLE001 -- the headline must never fail (a tree too deep)
        walk_failed = True
        out = {"treeWalk": None, "mcub": None, "rareEvent": None, "headline": None,
               "headlineMethod": "treeWalk", "repeatedEvents": [], "nonCoherent": False,
               "approximations": [], "truncated": False}
    out["truncated"] = True
    out["truncatedBy"] = [failure]
    out["capped"] = failure == "time"

    compiled = True
    try:
        if structure is None:
            try:
                from . import logic as _logic
            except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
                import logic as _logic  # type: ignore[no-redef]
            structure = _logic.compile_tree(tree, analysis)
        out["repeatedEvents"] = structure.repeated_events()
        out["nonCoherent"] = bool(out["nonCoherent"] or structure.non_coherent)
    except Exception:  # noqa: BLE001 -- RecursionError on a tree too deep to compile
        # The structure is unknown. The iterative scan still proves a tree
        # exact when no id repeats and there is no link, transfer or XOR.
        compiled = not may_need_cut_sets(tree, analysis)
    if walk_failed or not compiled or out["repeatedEvents"] or out["nonCoherent"]:
        out.update({"headline": None, "headlineMethod": "incomplete",
                    "mcub": None, "rareEvent": None, "incompleteReason": failure})
    else:
        # The tree walk is exact here and is the headline: nothing is estimated,
        # so a timeout must not mark it "capped" (a quick estimate). ``truncatedBy``
        # still says the cut-set list is unavailable.
        out["capped"] = False
    return out


def _summary_tree_walk(tree: Dict[str, Any], analysis: Optional[Dict[str, Any]]
                       ) -> Dict[str, Any]:
    """The summary from the tree walk alone (the cut sets were unavailable)."""
    core = WebCore()
    core.set_data(copy.deepcopy(tree) if isinstance(tree, dict) else {})
    core.analysis, _problems = coerce_analysis(analysis)
    core.mode = "FTA"
    core.recalculate_probabilities()
    data = core.get_data()
    tree_walk = data.get("calculatedProbability") if isinstance(data, dict) and data else None

    non_coherent = False
    if isinstance(data, dict) and data:
        non_coherent = any(
            str(n.get("gateType") or "").upper() == "XOR" for n in core._walk(data)
        )
    approximations = [
        {"code": w["code"], "nodeId": w["nodeId"], "params": w.get("params", {})}
        for w in core.quant_warnings
        if w["code"] in ("PAND_APPROX", "XOR_ARITY", "STANDBY_LARGE_LT")
    ]
    return {
        "treeWalk": tree_walk,
        "mcub": None,
        "rareEvent": None,
        "headline": tree_walk,
        "headlineMethod": "treeWalk",
        "repeatedEvents": [],
        "nonCoherent": non_coherent,
        "approximations": approximations,
        "truncated": False,
    }
