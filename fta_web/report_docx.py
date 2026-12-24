"""
The DOCX analysis report.

Two steps, so the slow part never runs under the state lock and the data can
be tested without Word:

* :func:`collect_report_data` -- pure. Reads a document (anything with
  ``get_data()``, ``get_metadata()`` and an ``analysis`` attribute: a
  ``WebCore`` or a :class:`DocSnapshot`), runs the analyses the chosen
  sections need through :func:`try_call`, and returns plain dicts.
* :func:`build_report` -- turns those dicts into ``.docx`` bytes with
  python-docx, which is imported inside the function: the package is an
  optional extra (``uv sync --inexact --extra report``) and the rest of the app must
  import without it.

Analyses of other modules (``cutsets.compute``, ``importance.compute``,
``uncertainty.run``, ``lint.run``, ``engine.summary``) are reached through
:func:`try_call`. A module that does not have the function, or raises
``NotImplementedError``, makes its section say "unavailable" instead of
failing the whole report.

Headings and labels are localized here (``en``/``ja``); with ``ja`` the
East-Asian font of every style is set to Meiryo so Word does not fall back to
a font without Japanese glyphs.
"""
from __future__ import annotations

import copy
import datetime as _dt
import decimal
import importlib
import io
import json
from typing import Any, Callable, Dict, List, Optional, Tuple

try:  # normal package import: ``import fta_web.report_docx``
    from . import ccf, ccf_text
    from .excel_events import event_row, iter_nodes, node_kind, xml_text
    from .numfmt import clamp_sig_figs, format_prob, format_range
except ImportError:  # fallback: ``fta_web/`` itself is on sys.path
    import ccf  # type: ignore[no-redef]
    import ccf_text  # type: ignore[no-redef]
    from excel_events import event_row, iter_nodes, node_kind, xml_text  # type: ignore[no-redef]
    from numfmt import clamp_sig_figs, format_prob, format_range  # type: ignore[no-redef]

#: Shown on the title page. The frozen build has no pyproject to read, so the
#: release number lives here; the integrator bumps it with the release.
TOOL_VERSION = "1.9.3"

SECTIONS = (
    "metadata", "headline", "assumptions", "diagram", "events", "cutsets",
    "importance", "uncertainty", "validation", "traceability",
)
#: Sections that need an FTA analysis; skipped (with a note) in ETA mode.
ANALYSIS_SECTIONS = ("headline", "cutsets", "importance", "uncertainty")
DEFAULT_SECTIONS = tuple(s for s in SECTIONS if s != "uncertainty")

DEFAULT_TOP_CUTSETS = 50
DEFAULT_TOP_IMPORTANCE = 30
MAX_TOP_N = 10000
MAX_REPORT_MC_N = 5000
DEFAULT_REPORT_MC_SECONDS = 30.0
MAX_REPORT_MC_SECONDS = 60.0  # same cap as POST /api/analysis/uncertainty
MAX_DIAGRAM_BYTES = 8 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ---- adapters ------------------------------------------------------------------


def _module(name: str):
    """A sibling module by bare name, through the package when possible."""
    package = __package__ or ""
    if package:
        try:
            return importlib.import_module("%s.%s" % (package, name))
        except ImportError:
            pass
    return importlib.import_module(name)


class Failure(str):
    """The reason of a section that failed: the exception's text, and ``kind`` (``kofn``,
    ``time`` or ``deep``, else None) so a report in another language can say it in its words."""

    kind: Optional[str] = None


def _failure_kind(exc: BaseException) -> Optional[str]:
    reason = getattr(exc, "reason", None)
    if reason in ("kofn", "time"):
        return reason
    if isinstance(exc, (RecursionError, MemoryError)):
        return "deep"
    return None


def try_call(module_name: str, fn_name: str, *args: Any, **kwargs: Any
             ) -> Tuple[Any, Optional[str]]:
    """``(result, None)`` or ``(None, reason)``.

    ``reason`` is ``"unavailable"`` when the module or function is missing or
    raises ``NotImplementedError``/``AttributeError`` (a module that is not
    installed), else a :class:`Failure` reading ``"failed: <message>"``.
    """
    try:
        module = _module(module_name)
        fn = getattr(module, fn_name)
    except (ImportError, AttributeError):
        return None, "unavailable"
    try:
        return fn(*args, **kwargs), None
    except (NotImplementedError, AttributeError):
        return None, "unavailable"
    except Exception as exc:  # the section fails, not the report
        failure = Failure("failed: %s" % exc)
        failure.kind = _failure_kind(exc)
        return None, failure


# ---- document snapshot -----------------------------------------------------------


class DocSnapshot:
    """A detached copy of a document, readable outside the state lock."""

    def __init__(self, tree: Any, analysis: Any, metadata: Dict[str, Any],
                 quant_warnings: Optional[List[Dict[str, Any]]] = None):
        self.fta_data = tree
        self.analysis = analysis
        self.title = metadata.get("title", "")
        self.date = metadata.get("date", "")
        self.mode = metadata.get("mode", "FTA") or "FTA"
        self.quant_warnings = quant_warnings or []

    @classmethod
    def of(cls, core) -> "DocSnapshot":
        """Deep copy of ``core``'s document. Caller holds the lock."""
        return cls(
            copy.deepcopy(core.get_data()),
            copy.deepcopy(getattr(core, "analysis", None) or {}),
            dict(core.get_metadata()),
            copy.deepcopy(getattr(core, "quant_warnings", None) or []),
        )

    def get_data(self):
        return self.fta_data

    def get_metadata(self):
        return {"title": self.title, "date": self.date, "mode": self.mode}


# ---- options ------------------------------------------------------------------------


def _int_in(value: Any, lo: int, hi: int, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, number))


def _time_limit(value: Any) -> float:
    """The report's Monte Carlo time cap in seconds: (0, MAX], default 30."""
    if isinstance(value, bool) or value is None:
        return DEFAULT_REPORT_MC_SECONDS
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_REPORT_MC_SECONDS
    if not number > 0 or number != number:  # also rejects NaN
        return DEFAULT_REPORT_MC_SECONDS
    return min(number, MAX_REPORT_MC_SECONDS)


def normalize_options(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Defaults applied, unknown sections dropped, numbers clamped."""
    raw = raw or {}
    sections = raw.get("sections")
    if isinstance(sections, (list, tuple)):
        chosen = [s for s in SECTIONS if s in {str(x) for x in sections}]
    else:
        chosen = list(DEFAULT_SECTIONS)
    run_mc = bool(raw.get("runUncertainty"))
    if (run_mc or raw.get("uncertainty")) and "uncertainty" not in chosen and not isinstance(sections, (list, tuple)):
        chosen.append("uncertainty")
    top = raw.get("topN") if isinstance(raw.get("topN"), dict) else {}
    lang = str(raw.get("lang") or "en").lower()
    return {
        "sections": chosen,
        "sigFigs": clamp_sig_figs(raw.get("sigFigs")),
        "lang": "ja" if lang.startswith("ja") else "en",
        "topCutsets": _int_in(top.get("cutsets", raw.get("topCutsets")), 1, MAX_TOP_N, DEFAULT_TOP_CUTSETS),
        "topImportance": _int_in(top.get("importance", raw.get("topImportance")), 1, MAX_TOP_N,
                                 DEFAULT_TOP_IMPORTANCE),
        "runUncertainty": run_mc,
        "uncertaintyN": _int_in(raw.get("uncertaintyN"), 1, MAX_REPORT_MC_N, MAX_REPORT_MC_N),
        "uncertaintyTimeLimit": _time_limit(raw.get("uncertaintyTimeLimit")),
        "uncertainty": raw.get("uncertainty") if isinstance(raw.get("uncertainty"), dict) else None,
        "limits": raw.get("limits") if isinstance(raw.get("limits"), dict) else None,
        "diagramPng": raw.get("diagramPng") if isinstance(raw.get("diagramPng"), (bytes, bytearray)) else None,
        "generated": raw.get("generated"),
    }


# ---- data collection -------------------------------------------------------------------


def _formulas() -> Dict[str, str]:
    try:
        return dict(_module("engine")._FORMULAS)
    except Exception:
        return {"fixed": "q", "rate": "1 - exp(-λT)", "standby": "min(1, λτ/2)",
                "repairable": "λ/(λ+μ)"}


def _repeated_names(repeated: Any, names: Dict[str, str]) -> List[str]:
    out = []
    for item in repeated or []:
        if isinstance(item, dict):
            nid = str(item.get("id", ""))
            out.append(item.get("name") or names.get(nid, nid))
        else:
            out.append(names.get(str(item), str(item)))
    return out


def _truncation_signal(tree: Any, analysis: Dict[str, Any], cut_result: Optional[Dict[str, Any]],
                       limits: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``{truncated, truncatedBy, count}`` for lint's CUTSETS_TRUNCATED, as
    the Validation tab gets it (``cutsets.truncation_signal``): about the
    cut sets expanded with the *document's* limits.

    The report's own cut sets are reused when they were expanded with those
    limits (no override): same answer, and with the report's longer budget
    they can complete where the tab's 2 s ran out. Otherwise -- an override,
    or no cut-set section -- the document's signal is computed. None when it
    cannot be (lint then says nothing about truncation, as the tab does).
    """
    doc = analysis.get("cutsets") if isinstance(analysis.get("cutsets"), dict) else {}
    own_limits = not limits or all(doc.get(k) == v for k, v in limits.items())
    if cut_result is not None and own_limits:
        return {"truncated": bool(cut_result.get("truncated")),
                "truncatedBy": list(cut_result.get("truncatedBy") or []),
                "count": cut_result.get("total", len(cut_result.get("cutSets") or []))}
    signal, _reason = try_call("cutsets", "truncation_signal", tree, analysis)
    return signal


#: The reason of an incomplete headline -> its key in ``ccf_text.TEXT``.
_INCOMPLETE_REASON_KEYS = {"time": "headline.reason.time", "error": "headline.reason.error",
                           "summary cap": "headline.reason.cap",
                           "limits": "headline.reason.limits"}


def _ccf_report_data(groups: List[Any], tree: Any, analysis: Dict[str, Any], mode: str,
                     names: Dict[str, str], summary: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The CCF section's data: one row per stored group with its status
    in both languages, and the headline line's state. Pure; the groups are
    judged by ``ccf.assess`` (FTA or ETA mode), so a group that is not applied
    is listed with its reason whatever sections the report has."""
    assessments = ccf.assess(groups, tree, analysis, mode)
    rows = []
    for raw, assessment in zip(groups, assessments):
        raw = raw if isinstance(raw, dict) else {}
        primary = assessment.primary
        reasons = None
        fixes = None
        if not assessment.applied and primary is not None:
            texts = primary.text()
            reasons = {lang: texts[lang]["reason"] for lang in ccf_text.LANGS}
            # What to do about it: the lint fix; the ETA status has none, so it gets a hint.
            fixes = {lang: texts[lang]["fix"] or ccf_text.text(lang, "report.etaHint")
                     for lang in ccf_text.LANGS}
        rows.append({
            "id": assessment.id,
            "name": assessment.name,
            "model": assessment.model,
            "beta": assessment.beta,
            "alpha": assessment.alpha,
            "alphaSum": assessment.alpha_sum,
            "alphaNormalised": any(f.code == "CCF_ALPHA_NORMALISED" for f in assessment.findings),
            "testing": raw.get("testing"),
            "source": raw.get("source"),
            "members": [names.get(m, m) for m in assessment.members],
            "applied": assessment.applied,
            "reasons": reasons,
            "fixes": fixes,
        })
    block = ccf.block(assessments)
    headline = None
    if summary and "ccf" in summary:
        if summary.get("headlineMethod") == "incomplete" and summary.get("ccfIncomplete") is not False:
            # (ccfIncomplete False: no number for another reason, told by the headline itself)
            headline = {"state": "incomplete", "reason": summary.get("ccfIncompleteReason"),
                        "treeWalk": summary.get("treeWalk")}
        elif block["applied"]:
            headline = {"state": "includes", "n": len(block["applied"])}
    return {"groups": rows, "block": block, "headline": headline}


def collect_report_data(core, session_warnings: Optional[List[Dict[str, Any]]] = None,
                        options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything the report shows, as plain data. Does not modify ``core``."""
    opts = options if options and options.get("_normalized") else normalize_options(options)
    sections = list(opts["sections"])
    tree = copy.deepcopy(core.get_data())
    analysis = copy.deepcopy(getattr(core, "analysis", None) or {})
    meta = dict(core.get_metadata())
    mode = meta.get("mode") or "FTA"
    eta = mode == "ETA"
    generated = opts.get("generated") or _dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    data: Dict[str, Any] = {
        "meta": {
            "title": meta.get("title") or "",
            "date": meta.get("date") or "",
            "mode": mode,
            "generated": generated,
            "version": TOOL_VERSION,
        },
        "sections": sections,
        "sigFigs": opts["sigFigs"],
        "lang": opts["lang"],
        "analysis": analysis,
        "unavailable": {},
        "skippedEta": [s for s in sections if eta and s in ANALYSIS_SECTIONS],
        "diagramPng": opts.get("diagramPng"),
    }
    names = {str(n.get("id")): str(n.get("name", "")) for n, _p, _d in iter_nodes(tree)}
    wanted = set(sections) - set(data["skippedEta"])

    summary = None
    ccf_groups = ccf.groups_of(analysis)
    # The events table shows the gate values of a document with CCF groups, so it needs the summary.
    if not eta and (wanted & {"headline", "assumptions", "diagram"}
                    or ("events" in wanted and ccf_groups)):
        summary, reason = try_call("engine", "summary", tree, analysis)
        if summary is None:
            data["unavailable"]["headline"] = reason
    data["summary"] = summary
    data["boundsGone"] = bool(summary and not eta
                              and try_call("engine", "bounds_left_out", tree, analysis, summary)[0])
    data["exactHeadline"] = False  # set below, from the cut-set result
    # The diagram's top box shows the MCUB headline, not the root's tree-walk
    # value, when that is the headline: the caption under the picture says so.
    root_headline, _reason = try_call("engine", "root_headline", summary)
    data["rootHeadline"] = root_headline
    # A document with CCF groups: the CCF section is always part of the report,
    # also in ETA mode (every group "Not applied: ETA mode") and with any chosen sections.
    # No group, no key: the report of a file without groups has no CCF part.
    if ccf_groups:
        data["ccf"] = _ccf_report_data(ccf_groups, tree, analysis, mode, names, summary)
        data["ccfGates"] = bool((summary or {}).get("ccfGates"))

    if "assumptions" in wanted:
        formulas = _formulas()
        models: Dict[str, int] = {}
        for node, _p, _d in iter_nodes(tree):
            if node_kind(node) != "event":
                continue
            quant = node.get("quant") if isinstance(node.get("quant"), dict) else {}
            model = str(quant.get("model") or "fixed").lower()
            models[model] = models.get(model, 0) + 1
        data["assumptions"] = {
            "missionTime": analysis.get("missionTime"),
            "timeUnit": analysis.get("timeUnit") or "h",
            "models": [{"model": m, "count": c, "formula": formulas.get(m, "")}
                       for m, c in sorted(models.items())],
            "approximations": copy.deepcopy((summary or {}).get("approximations") or []),
            "nonCoherent": bool((summary or {}).get("nonCoherent")),
            "repeatedEvents": _repeated_names((summary or {}).get("repeatedEvents"), names),
            "cutsets": copy.deepcopy(analysis.get("cutsets") or {}),
        }

    if "events" in wanted:
        gates = (summary or {}).get("ccfGates") or {}
        data["events"] = []
        for n, p, d in iter_nodes(tree):
            if node_kind(n) != "event":
                continue
            row = event_row(n, p, d)
            gate = gates.get(str(n.get("id")))
            if gate is not None:
                # A leaf with links to a CCF member is a gate: its cut-set value or n/a,
                # never the tree walk (the same as the diagram and the Excel Events sheet).
                if gate.get("method") == "mcub":
                    row["Calculated probability"] = gate.get("value")
                    row["Calculated mark"] = "MCUB, CCF" + (", truncated" if gate.get("truncated") else "")
                else:
                    row["Calculated probability"] = None
                    row["Calculated mark"] = ccf.NA_TEXT
            data["events"].append(row)

    cut_result = None
    if wanted & {"cutsets", "importance"}:
        cut_result, reason = try_call("cutsets", "compute", tree, analysis, opts.get("limits"))
        data["exactHeadline"] = bool(
            not eta and cut_result is not None
            and _module("engine").exact_headline(tree, analysis, cut_result))
        if cut_result is None:
            for s in ("cutsets", "importance"):
                if s in wanted:
                    data["unavailable"][s] = reason
    if "cutsets" in wanted and cut_result is not None:
        rows = list(cut_result.get("cutSets") or [])
        data["cutsets"] = {
            "rows": rows[: opts["topCutsets"]],
            "total": cut_result.get("total", len(rows)),
            "shown": min(len(rows), opts["topCutsets"]),
            "truncated": bool(cut_result.get("truncated")),
            "truncatedBy": cut_result.get("truncatedBy"),
            "mcub": cut_result.get("mcub"),
            "rareEvent": cut_result.get("rareEvent"),
            "limits": copy.deepcopy(cut_result.get("limits") or {}),
        }
    if "importance" in wanted and cut_result is not None:
        measures, reason = try_call("importance", "compute", cut_result)
        if measures is None:
            data["unavailable"]["importance"] = reason
        else:
            measures = sorted(list(measures), key=lambda m: -(m.get("fv") or 0.0))
            data["importance"] = {"rows": measures[: opts["topImportance"]], "total": len(measures),
                                  "cutSets": cut_result.get("total", len(cut_result.get("cutSets") or [])),
                                  "truncated": bool(cut_result.get("truncated")),
                                  "truncatedBy": list(cut_result.get("truncatedBy") or []),
                                  "limits": copy.deepcopy(cut_result.get("limits") or {})}

    if "uncertainty" in wanted:
        result = opts.get("uncertainty")
        reason = None
        if result is None and opts.get("runUncertainty"):
            mc = analysis.get("mc") or {}
            result, reason = try_call(
                "uncertainty", "run", tree, analysis,
                n=min(int(opts.get("uncertaintyN") or MAX_REPORT_MC_N), MAX_REPORT_MC_N),
                seed=mc.get("seed"),
                time_limit=opts.get("uncertaintyTimeLimit") or DEFAULT_REPORT_MC_SECONDS,
            )
        if result is None:
            data["unavailable"]["uncertainty"] = reason or "notRun"
        data["uncertainty"] = result
        data["uncertaintyNoneLeft"] = _module("engine").mc_none_left(result)

    if "validation" in wanted:
        extra = None
        if not eta:
            signal = _truncation_signal(tree, analysis, cut_result, opts.get("limits"))
            extra = {"cutsets": signal} if signal else None
        issues, reason = try_call("lint", "run", tree, analysis, list(session_warnings or []),
                                 mode=mode, extra=extra)
        if issues is None:
            data["unavailable"]["validation"] = reason
            issues = list(session_warnings or [])
            for w in getattr(core, "quant_warnings", None) or []:
                issues.append({"severity": "warning", "code": w.get("code"),
                               "nodeId": w.get("nodeId"), "message": "", "params": w.get("params")})
        data["validation"] = [dict(i) for i in issues]

    if "traceability" in wanted:
        rows = []
        for node, _p, _d in iter_nodes(tree):
            trace = node.get("trace") if isinstance(node.get("trace"), dict) else None
            if not trace or not any(v not in (None, "", []) for v in trace.values()):
                continue
            tags = trace.get("tags")
            rows.append({
                "id": node.get("id"), "name": node.get("name", ""),
                "requirementId": trace.get("requirementId") or "",
                "testRef": trace.get("testRef") or "",
                "owner": trace.get("owner") or "",
                "status": trace.get("status") or "",
                "evidence": trace.get("evidence") or "",
                "tags": ", ".join(str(t) for t in tags) if isinstance(tags, list) else (tags or ""),
            })
        data["traceability"] = rows
    data["names"] = names
    return data


# ---- localization -------------------------------------------------------------------------

L10N: Dict[str, Dict[str, str]] = {
    "en": {
        "reportTitle": "Fault Tree Analysis Report",
        "untitled": "Untitled analysis",
        "date": "Analysis date", "mode": "Mode", "generated": "Generated",
        "tool": "Tool", "toolName": "FTA Editor",
        "headline": "Top-event probability",
        "method.mcub": "MCUB (min-cut upper bound)",
        "method.treeWalk": "Tree walk",
        "method.incomplete": "incomplete, no number",
        "headline.incomplete": "There is no top-event probability: the cut sets could not be "
                               "completed ({reason}), so the tree-walk value is not confirmed and "
                               "may be wrong (it is wrong for a tree with repeated events or XOR "
                               "gates).",
        "headline.incomplete.time": "time limit reached",
        "headline.incomplete.error": "error, for example a voting gate with too many "
                                     "combinations or a tree that is too deep",
        "headline.capped": "Estimate: the summary cut the cut sets short (2000 sets / 2 s); "
                           "see the Cut Sets tab for the full result.",
        "method": "Method", "alt.treeWalk": "Tree walk value", "alt.mcub": "MCUB value",
        "assumptions": "Assumptions",
        "missionTime": "Mission time: {v} h (display unit: {u})",
        "models": "Quantification models used",
        "model.fixed": "Fixed probability", "model.rate": "Constant failure rate",
        "model.standby": "Periodically tested standby", "model.repairable": "Repairable (steady state)",
        "events": "events", "approximations": "Approximations",
        "approx.none": "No approximations were needed.",
        "approx.PAND_APPROX": "Priority-AND gate {id} approximated as Πp/n! (sequence not modelled).",
        "approx.XOR_ARITY": "XOR gate {id} with a number of inputs other than two is evaluated as odd parity.",
        "approx.STANDBY_LARGE_LT": "Standby event {id}: λτ > 0.2, the λτ/2 approximation is inaccurate.",
        "approx.other": "{code} at {id}.",
        "nonCoherent": "The tree contains XOR gates and is non-coherent; cut-set results treat XOR as OR.",
        "repeated": "Repeated events (shared by several branches): {list}. The headline uses the MCUB.",
        "repeated.none": "No repeated events.",
        "repeated.incomplete": "Repeated events (shared by several branches): {list}. The cut sets "
                               "could not be completed, so there is no headline.",
        "repeated.incomplete.limits": "Repeated events (shared by several branches): {list}. "
                                      "The document's limits left out every cut set, so there is "
                                      "no headline.",
        "cutLimits": "Cut-set limits: max order {o}, max count {c}, cutoff {x}.",
        "diagram": "Fault tree diagram", "diagram.none": "Diagram not available.",
        "diagram.rootMcub": "The top box shows the top-event probability by MCUB ({v}), which "
                            "counts each repeated event once, with its tree-walk value ({w}) "
                            "beside it. Every other box shows its tree-walk value.",
        "diagram.rootCapped": "The top box shows an estimate by MCUB ({v}) from the cut sets the "
                              "summary kept (capped), with its tree-walk value ({w}) beside it. "
                              "Every other box shows its tree-walk value.",
        "diagram.rootIncomplete": "The top box shows no number: the headline is incomplete (the "
                                  "tree-walk value, {w}, is not confirmed for this tree). Every "
                                  "other box shows its tree-walk value.",
        "diagram.rootNoneLeft": "The top box shows no number. {note} The tree-walk value, {w}, is "
                                "not confirmed for this tree. Every other box shows its "
                                "tree-walk value.",
        "diagram.rootTruncated": "The top box shows an estimate by MCUB ({v}) from the cut sets the "
                                 "document's limits kept (truncated), with its tree-walk value ({w}) "
                                 "beside it. {note} Every other box shows its tree-walk value.",
        "eventTable": "Basic events",
        "cutsets": "Minimal cut sets",
        "cutsets.summary": "Showing {shown} of {total} cut sets.",
        "cutsets.totals": "MCUB (all cut sets): {mcub}; rare-event approximation: {rare}.",
        "cutsets.totals.truncated": "MCUB, truncated (the cut sets kept): {mcub}; rare-event "
                                    "approximation: {rare}.",
        "cutsets.truncated": "The cut-set list was truncated ({by}).",
        "importance": "Importance measures",
        "importance.summary": "Showing {shown} of {total} events, by Fussell-Vesely.",
        "uncertainty": "Uncertainty (Monte Carlo)",
        "uncertainty.notRun": "Monte Carlo was not run for this report.",
        "uncertainty.partial": "Time limit reached: the result is partial.",
        "warn.CUTSETS_TRUNCATED": "Cut sets were truncated by {by}. Values from the cut sets cover "
                                  "only the sets kept and can read low or high.",
        "warn.MC_NO_UNCERTAINTY": "No event has an uncertainty distribution, so every sample is "
                                  "the same.",
        "warn.MC_CUTSETS_TRUNCATED": "Sampling uses the {used} most probable of {total} cut sets.",
        "warn.MC_CENTRE_OUTSIDE_RANGE": "{node}: the value {point} lies outside the 5 to 95 % "
                                        "range of its distribution ({low} to {high}); "
                                        "sampling is centred on the stored median {median}.",
        "warn.MC_EVENT_NOT_SAMPLED": "{count} uncertain event(s) are in none of the cut sets used "
                                     "for sampling, so their uncertainty is not in the result: "
                                     "{names}.",
        "warn.CYCLIC_LINK": "Link cycle at {node}: the looping link was skipped.",
        "warn.TRANSFER_MISSING": "Transfer {node} has no valid target and counts as FALSE.",
        "warn.TRANSFER_CYCLE": "Transfer {node} loops back on itself and counts as FALSE.",
        "warn.other": "Unrecognised warning code {code}.",
        "histogram": "Histogram",
        "validation": "Validation issues", "validation.none": "No issues found.",
        "traceability": "Traceability", "traceability.none": "No traceability data.",
        "unavailable": "This section is not available in this build ({reason}).",
        "failed": "This section could not be computed: {reason}",
        "sev.error": "error", "sev.warning": "warning", "sev.info": "info",
        "etaSkipped": "Event tree (ETA) mode: this section applies to fault trees only.",
        "col.id": "Id", "col.name": "Name", "col.kind": "Kind", "col.model": "Model",
        "col.params": "Parameters", "col.q": "q", "col.calc": "Calculated",
        "col.source": "Source",
        "col.rank": "#", "col.events": "Events", "col.order": "Order",
        "col.prob": "Probability", "col.share": "Share",
        "col.fv": "FV", "col.birnbaum": "Birnbaum", "col.raw": "RAW", "col.rrw": "RRW",
        "col.count": "Cut sets", "col.stat": "Statistic", "col.value": "Value",
        "col.bin": "Bin", "col.from": "From", "col.to": "To", "col.n": "Count",
        "col.severity": "Severity", "col.code": "Code", "col.node": "Node", "col.message": "Message",
        "col.req": "Requirement", "col.test": "Test ref", "col.owner": "Owner",
        "col.status": "Status", "col.evidence": "Evidence", "col.tags": "Tags",
        "stat.pointEstimate": "Point estimate", "stat.mean": "Mean", "stat.median": "Median",
        "stat.p05": "5th percentile", "stat.p95": "95th percentile", "stat.std": "Std. deviation",
        "stat.n": "Samples", "stat.seed": "Seed", "stat.method": "Method",
    },
    "ja": {
        "reportTitle": "故障の木解析レポート",
        "untitled": "無題の解析",
        "date": "解析日", "mode": "モード", "generated": "作成日時",
        "tool": "ツール", "toolName": "FTA Editor",
        "headline": "頂上事象の発生確率",
        "method.mcub": "MCUB(ミニマルカット上限)",
        "method.treeWalk": "ツリー計算",
        "method.incomplete": "不完全(数値なし)",
        "headline.incomplete": "頂上事象の発生確率はありません。カットセットの計算を完了できず({reason})、"
                               "ツリー計算値は確認できないため誤っている可能性があります"
                               "(重複事象または XOR ゲートのある木では正しくありません)。",
        "headline.incomplete.time": "時間切れ",
        "headline.incomplete.error": "エラー(例: 組み合わせ数が多すぎる投票ゲート、深すぎる木)",
        "headline.capped": "推定値です。サマリーがカットセットを途中で打ち切りました"
                           "(2000 件 / 2 秒)。完全な結果はカットセットタブで確認してください。",
        "method": "算出方法", "alt.treeWalk": "ツリー計算値", "alt.mcub": "MCUB値",
        "assumptions": "前提条件",
        "missionTime": "ミッション時間: {v} h(表示単位: {u})",
        "models": "使用した定量化モデル",
        "model.fixed": "固定確率", "model.rate": "一定故障率",
        "model.standby": "定期試験の待機系", "model.repairable": "修理系(定常)",
        "events": "事象", "approximations": "近似",
        "approx.none": "近似は使用していません。",
        "approx.PAND_APPROX": "優先AND ゲート {id} は Πp/n! で近似しています(順序は考慮しません)。",
        "approx.XOR_ARITY": "入力が2個以外の XOR ゲート {id} は奇数パリティとして計算しています。",
        "approx.STANDBY_LARGE_LT": "待機系事象 {id}: λτ > 0.2 のため λτ/2 近似の精度が低下します。",
        "approx.other": "{id} の {code}。",
        "nonCoherent": "XOR ゲートを含む非コヒーレントな木です。カットセットでは XOR を OR として扱います。",
        "repeated": "重複事象(複数の枝で共有): {list}。頂上事象は MCUB を使用しています。",
        "repeated.none": "重複事象はありません。",
        "repeated.incomplete": "重複事象(複数の枝で共有): {list}。カットセットを完了できなかったため、"
                               "頂上事象の値はありません。",
        "repeated.incomplete.limits": "重複事象(複数の枝で共有): {list}。文書の制限によりすべての"
                                      "カットセットが除外されたため、頂上事象の値はありません。",
        "cutLimits": "カットセットの制限: 最大次数 {o}、最大数 {c}、カットオフ {x}。",
        "diagram": "故障の木の図", "diagram.none": "図はありません。",
        "diagram.rootMcub": "最上段の箱は、重複事象を1回だけ数える MCUB による頂上事象の発生確率 ({v}) と、"
                            "その横にツリー計算値 ({w}) を示します。その他の箱はツリー計算値です。",
        "diagram.rootCapped": "最上段の箱は、サマリーが残したカットセットから求めた MCUB の推定値 ({v}) と、"
                              "その横にツリー計算値 ({w}) を示します。その他の箱はツリー計算値です。",
        "diagram.rootIncomplete": "最上段の箱に数値はありません。頂上事象は不完全です"
                                  "(この木ではツリー計算値 {w} は確認できていません)。"
                                  "その他の箱はツリー計算値です。",
        "diagram.rootNoneLeft": "最上段の箱に数値はありません。{note}この木のツリー計算値 {w} は確認できて"
                                "いません。その他の箱はツリー計算値です。",
        "diagram.rootTruncated": "最上段の箱は、文書の制限で打ち切られた後に残ったカットセットから求めた "
                                 "MCUB の推定値 ({v}) と、その横にツリー計算値 ({w}) を示します。"
                                 "{note}その他の箱はツリー計算値です。",
        "eventTable": "基本事象",
        "cutsets": "ミニマルカットセット",
        "cutsets.summary": "{total} 件中 {shown} 件を表示。",
        "cutsets.totals": "MCUB(全カットセット): {mcub}、レアイベント近似: {rare}。",
        "cutsets.totals.truncated": "MCUB、打ち切り(残ったカットセット): {mcub}、レアイベント近似: {rare}。",
        "cutsets.truncated": "カットセットの一覧は打ち切られています({by})。",
        "importance": "重要度",
        "importance.summary": "{total} 事象中 {shown} 件を FV 順に表示。",
        "uncertainty": "不確かさ(モンテカルロ)",
        "uncertainty.notRun": "このレポートではモンテカルロ計算を実行していません。",
        "uncertainty.partial": "時間制限に達したため、結果は途中までのものです。",
        "warn.CUTSETS_TRUNCATED": "カットセットは {by} で打ち切られています。カットセットから求めた値は"
                                  "残ったセットのみを対象としており、実際の値より低くなることも高くなることもあります。",
        "warn.MC_NO_UNCERTAINTY": "不確かさ分布を持つ事象がないため、すべてのサンプルが同じ値になります。",
        "warn.MC_CUTSETS_TRUNCATED": "{total} 件のカットセットのうち、確率の高い {used} 件でサンプリングしています。",
        "warn.MC_CENTRE_OUTSIDE_RANGE": "{node}: 値 {point} は分布の 5〜95 % 範囲({low}〜{high})の外にあります。"
                                        "サンプリングは値ではなく保存された中央値 {median} を中心に行います。",
        "warn.MC_EVENT_NOT_SAMPLED": "不確かさを持つ {count} 件の事象はサンプリングに使うどのカットセットにも"
                                     "含まれないため、その不確かさは結果に反映されていません: {names}。",
        "warn.CYCLIC_LINK": "{node} でリンクが循環しています。循環するリンクは無視しました。",
        "warn.TRANSFER_MISSING": "転送 {node} に有効な転送先がないため、偽(FALSE)として扱います。",
        "warn.TRANSFER_CYCLE": "転送 {node} が自身に戻る循環になっているため、偽(FALSE)として扱います。",
        "warn.other": "未知の警告コード {code}。",
        "histogram": "ヒストグラム",
        "validation": "検証結果", "validation.none": "問題は見つかりませんでした。",
        "traceability": "トレーサビリティ", "traceability.none": "トレーサビリティ情報はありません。",
        "unavailable": "この版ではこの節は利用できません({reason})。",
        "failed": "この節は計算できませんでした({reason})。",
        "failed.deep": "木が深すぎます(最大 {n} 階層)",
        "sev.error": "エラー", "sev.warning": "警告", "sev.info": "お知らせ",
        "val.DANGLING_LINK": "リンク先のノード {targetId} が存在しません。",
        "val.TRANSFER_MISSING": "このトランスファーゲートの参照先ノードがありません。",
        "val.TRANSFER_CYCLE": "このトランスファーは({transferTo} を通って)自分自身に戻るため、0 として計算されます。",
        "val.INHIBIT_ARITY": "INHIBIT ゲートには入力 1 つと条件事象 1 つがちょうど必要です(子 {n} 個、うち条件事象 {conditions} 個)。",
        "val.KOFN_ARITY": "K-out-of-N の設定がありえない値です: 入力 {n} 個に対して k = {k}。",
        "val.XOR_ARITY": "XOR ゲートには入力がちょうど 2 つ必要です(現在 {n} 個)。",
        "val.QUANT_PARAM_MISSING": "{model}モデルの値が足りません: {missing}。代わりに以前の確率を使っています。",
        "val.PROBABILITY_OUT_OF_RANGE": "この確率は 0 から 1 の間の数値ではないため、これを使う計算結果はすべて正しくありません。",
        "val.CYCLIC_LINK": "{targetName} へのリンクがループになっています。計算ではこのリンクを飛ばすので、結果は近似値です。",
        "val.TRANSFER_HAS_CHILDREN": "このトランスファーゲートには子が {n} 個あります。計算では無視されます。",
        "val.HOUSE_HAS_CHILDREN": "この家形事象には子が {n} 個あるため、オン/オフの設定が無視されます。",
        "val.SINGLE_INPUT_GATE": "この {gate} ゲートの入力は 1 つだけなので、ゲートの意味がありません。",
        "val.DEFAULT_PROBABILITY": "確率が初期値の 1.0 のままです。まだ値を入れていない可能性があります。",
        "val.PARENT_PROBABILITY_IGNORED": "ここに入力した確率 ({probability}) は使われません。値は下の入力から計算されます ({calculated})。",
        "val.STANDBY_LARGE_LT": "待機系の λτ が {lambdaTau} で 0.2 を超えているため、λτ/2 の式は正確ではありません。",
        "val.UNC_CENTRE_OUTSIDE_RANGE": "値 {point} は分布の 5〜95 % 範囲({low}〜{high}、中央値 {median})の外にあります。"
                                        "モンテカルロは値ではなく保存された中央値を中心にサンプリングします。",
        "val.RATE_IMPLAUSIBLE": "故障率 λ = {lambda}/h は大きすぎる可能性があります(q = {q})。単位を確認してください(1 FIT = 1e-9/h、/y は 8760 h で割った値)。",
        "val.NONCOHERENT_XOR": "ツリーに XOR ゲートが {count} 個あります。カットセットの結果は近似値です。",
        "val.CUTSETS_TRUNCATED": "カットセットの一覧が途中で打ち切られました ({reason})。カットセットから求めた値は、実際の値より低くなることも高くなることもあります。",
        "val.ETA_BRANCH_SUM": "このノードの下の分岐確率の合計が 1 ではなく {sum} です。",
        "val.LOAD_REPAIR": "ファイルに問題があり、開くときに修復しました。",
        "val.LOAD_REPAIR.duplicate_id": "同じ ID {old_id} のノードが 2 つあったため、開くときにこのノードを {new_id} に変更しました。",
        "val.LOAD_REPAIR.root_id": "開くときにトップ事象の ID {old_id} を {new_id} に変更しました。",
        "val.LOAD_REPAIR.analysis_invalid": "無効な解析設定を初期値に戻しました: {fields}。",
        "val.LOAD_REPAIR.gate_type_reset": "このゲートは {logicGate} ですが、保存されていたゲート種類は {gateType} でした(デスクトップ版で変更されたと思われます)。古いゲート種類を外し、{logicGate} で計算しています。",
        "val.LOAD_REPAIR.gate_type_reset.ai": "AI アシスタントがこのゲートを {logicGate} に変更しましたが、保存されていたゲート種類は {gateType} でした。古いゲート種類を外し、{logicGate} で計算しています。AI の編集を元に戻すと、この通知も消えます。",
        "val.LOAD_REPAIR.gate_type_promoted": "このゲートは、AND/OR 用の旧ゲート欄に {gateType} と保存されていました(手作業または他のプログラムによる編集)。{gateType} ゲートとして扱い、旧ゲート欄は {logicGate} にしました。",
        "val.LOAD_REPAIR.gate_type_promoted.ai": "AI アシスタントが AND/OR 用の旧ゲート欄に {gateType} と書き込みました。{gateType} ゲートとして扱い、旧ゲート欄は {logicGate} にしました。AI の編集を元に戻すと、この通知も消えます。",
        "val.LOAD_REPAIR.duplicate_link": "このノードから {targetName} への同じリンク({relation})が重複していました。二重に計算されていたため、開くときに重複分を削除しました。",
        "val.LOAD_REPAIR.invalid_text": "保存できない文字(絵文字や記号の片割れ = 対になっていないサロゲート)があったため、開くときに置換文字に置き換えました: {fields}。",
        "val.LOAD_REPAIR.reserved_id": "ID「{old_id}」はトップ事象用に予約されていますが、「{name}」が使っていました。開くときに {new_id} に変更し、このノードへのリンクも追従させました。",
        "val.LOAD_REPAIR.house_state_repaired": "この確定事象の状態が {value} と書かれていました。開くときに {state} として読み取りました。",
        "val.LOAD_REPAIR.house_state_invalid": "この確定事象の状態({value})は true でも false でもないため、オフとして扱います。設定し直してください。",
        "val.LOAD_REPAIR.quant_model_unknown": "この事象の確率モデル({model})は未知のため、固定確率として計算しています。",
        "val.LOAD_REPAIR.event_kind_repaired": "この事象の種類が {value} と書かれていました。開くときに {event_kind} として読み取りました。",
        "val.LOAD_REPAIR.event_kind_unknown": "この事象の種類({event_kind})は未知のため、基本事象として計算しています。",
        "val.LOAD_REPAIR.gate_type_unknown": "このノードのゲート種別({gate_type})は未知のため、AND/OR 欄から読み取っています(AND でなければ OR)。",
        "val.LOAD_REPAIR.link_relation_invalid": "このノードのリンクの関係 {relation} は AND でも OR でもないため、OR として扱います。",
        "val.LOAD_REPAIR.newer_format": "このファイルはより新しい版の FTA Editor で保存されました。保存するとデータが失われる可能性があります。",
        "val.LOAD_REPAIR.ccf_invalid": "ファイルの ccfGroups が一覧ではないため、無視しました。",
        "val.LOAD_REPAIR.ccf_group_id": "ファイル内の CCF グループ「{group_name}」には使える ID がありません。このセッションでは {group_id} と表示し、適用していません。削除して作り直してください。",
        "val.by.order": "最大次数",
        "val.by.count": "最大件数",
        "val.by.cutoff": "カットオフ",
        "val.by.time": "時間切れ",
        "val.by.error": "計算失敗",
        "val.model.fixed": "固定確率",
        "val.model.rate": "故障率",
        "val.model.standby": "定期試験される待機系",
        "val.model.repairable": "修理可能",
        "val.LINKS_REMOVED": "削除されたノード {targetId} へのリンクを、この事象から外しました。",
        "val.UNDEVELOPED_EVENT": "未展開事象です。これより先の原因は解析していません。",
        "val.PAND_APPROX": "優先 AND は AND × 1/{n}! で近似しています(事象の順序は厳密には扱いません)。",
        "etaSkipped": "イベントツリー(ETA)モード: この節は故障の木にのみ適用されます。",
        "col.id": "ID", "col.name": "名前", "col.kind": "種類", "col.model": "モデル",
        "col.params": "パラメータ", "col.q": "q", "col.calc": "計算値",
        "col.source": "出典",
        "col.rank": "#", "col.events": "事象", "col.order": "次数",
        "col.prob": "確率", "col.share": "寄与率",
        "col.fv": "FV", "col.birnbaum": "Birnbaum", "col.raw": "RAW", "col.rrw": "RRW",
        "col.count": "カットセット数", "col.stat": "統計量", "col.value": "値",
        "col.bin": "区間", "col.from": "下限", "col.to": "上限", "col.n": "度数",
        "col.severity": "重大度", "col.code": "コード", "col.node": "ノード", "col.message": "メッセージ",
        "col.req": "要求ID", "col.test": "試験参照", "col.owner": "担当者",
        "col.status": "状態", "col.evidence": "エビデンス", "col.tags": "タグ",
        "stat.pointEstimate": "点推定値", "stat.mean": "平均", "stat.median": "中央値",
        "stat.p05": "5パーセンタイル", "stat.p95": "95パーセンタイル", "stat.std": "標準偏差",
        "stat.n": "試行回数", "stat.seed": "シード", "stat.method": "手法",
    },
}


def _tr(lang: str) -> Callable[..., str]:
    table = L10N.get(lang, L10N["en"])

    def t(key: str, **kw: Any) -> str:
        text = table.get(key, L10N["en"].get(key, key))
        for name, value in kw.items():
            text = text.replace("{%s}" % name, str(value))
        return text

    return t


def _severity_text(lang: str, issue: Dict[str, Any]) -> str:
    """An issue's severity word in ``lang`` (an unknown severity is shown as it is)."""
    severity = issue.get("severity")
    key = "sev.%s" % severity
    return _tr(lang)(key) if key in L10N["en"] else severity


_PARAM_SYMBOLS = {"lambda": "λ", "T": "T", "tau": "τ", "mu": "μ", "mttr": "MTTR", "q": "q"}


def _failure_text(lang: str, reason: Any) -> str:
    """Why a section failed, in ``lang``: the exception's own text in English, and in
    Japanese the page's sentence for a voting gate that is too large, the time limit or a tree
    that is too deep (any other failure keeps its text)."""
    text = str(reason)[len("failed:"):].strip()
    kind = getattr(reason, "kind", None)
    if lang != "ja" or kind is None:
        return text
    if kind == "deep":
        return _tr(lang)("failed.deep", n=_module("config").MAX_TREE_DEPTH)
    return _module("i18n").localize_message("ANALYSIS_TOO_LARGE:%s" % kind, text, lang)


def _issue_params(code: Any, params: Dict[str, Any],
                  names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """An issue's parameters as the Validation tab words them in Japanese: lists joined, a
    link's target named from its id (the id when the node has no name), the truncating limits
    and the quantification model and its missing values in words."""
    t = _tr("ja")
    out: Dict[str, Any] = {}
    for key, value in params.items():
        if isinstance(value, bool):
            out[key] = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            out[key] = ", ".join(str(v) for v in value)
        elif value is None:
            out[key] = "-"
        elif not isinstance(value, dict):
            out[key] = value
    if "targetId" in out and "targetName" not in out:
        target = str(out["targetId"])
        out["targetName"] = (names or {}).get(target) or target
    if code == "CUTSETS_TRUNCATED" and isinstance(out.get("reason"), str):
        out["reason"] = ", ".join(
            (t("val.by.%s" % token) if "val.by.%s" % token in L10N["ja"] else token)
            for token in (part.strip() for part in out["reason"].split(",")) if token)
    if code == "QUANT_PARAM_MISSING" and isinstance(params.get("model"), str):
        model = params["model"]
        missing = params.get("missing")
        ids = missing if isinstance(missing, (list, tuple)) else [] if missing is None else [missing]
        names = ["μ / MTTR" if i == "mu" and model == "repairable" else _PARAM_SYMBOLS.get(i, str(i))
                 for i in ids]
        out["model"] = t("val.model.%s" % model) if "val.model.%s" % model in L10N["ja"] else model
        out["missing"] = ", ".join(names) if names else "-"
    return out


def _issue_message(lang: str, issue: Dict[str, Any],
                   names: Optional[Dict[str, str]] = None) -> str:
    """An issue's message in ``lang``. English is the message the checker wrote. In Japanese a
    CCF issue brings its own Japanese text, any other code has its Japanese sentence in
    ``L10N`` (the Validation tab's words, filled from the issue's parameters; a repair notice
    has one for each kind, and for each cause of a kind), and a code or kind with none keeps the
    checker's message. ``names`` maps a node id to its name, for a link's target."""
    message = issue.get("message") or ""
    if lang != "ja":
        return message
    params = issue.get("params") if isinstance(issue.get("params"), dict) else {}
    own = params.get("text")
    if isinstance(own, dict) and isinstance(own.get("ja"), dict) and own["ja"].get("message"):
        return str(own["ja"]["message"])
    code = issue.get("code")
    kind = params.get("kind") if isinstance(params.get("kind"), str) else None
    cause = params.get("cause") if isinstance(params.get("cause"), str) else None
    keys = []
    if kind:
        if cause:
            keys.append("val.%s.%s.%s" % (code, kind, cause))
        keys.append("val.%s.%s" % (code, kind))
    if not kind or code != "LOAD_REPAIR":
        keys.append("val.%s" % code)
    template = next((L10N["ja"][k] for k in keys if k in L10N["ja"]), None)
    if template is None:
        return message
    return _module("lint").format_message(template, _issue_params(code, params, names))


def warning_text(lang: str, warning: Dict[str, Any],
                 names: Optional[Dict[str, str]] = None) -> str:
    """One analysis warning (``{code, nodeId, params}`` of an uncertainty run) as a sentence
    in ``lang``, the same words as the Uncertainty tab. ``names`` maps a node id to its
    name, which stands in for ``{node}``; without a name the id is used."""
    t = _tr(lang)
    code = str(warning.get("code"))
    params = format_range(dict(warning.get("params") or {}))
    key = "warn." + code
    if key not in L10N["en"]:
        return t("warn.other", code=code)
    if code == "CUTSETS_TRUNCATED":
        params["by"] = _module("engine").limits_phrase(lang, params.get("by"), params)
    node_id = warning.get("nodeId")
    if node_id is not None:
        params["node"] = (names or {}).get(str(node_id)) or str(node_id)
    return t(key, **params)


# ---- DOCX building -------------------------------------------------------------------------


def _set_east_asian_font(style, font_name: str) -> None:
    from docx.oxml.ns import qn

    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)
    # A theme attribute outranks the explicit name in Word; drop it.
    rfonts.attrib.pop(qn("w:eastAsiaTheme"), None)


def _repeat_header(row) -> None:
    from docx.oxml.ns import qn

    tr_pr = row._tr.get_or_add_trPr()
    el = tr_pr.makeelement(qn("w:tblHeader"), {})
    el.set(qn("w:val"), "true")
    tr_pr.append(el)


def _table(doc, headers: List[str], rows: List[List[Any]]):
    table = doc.add_table(rows=1, cols=len(headers))
    for style_name in ("Light Grid Accent 1", "Table Grid"):
        try:
            table.style = doc.styles[style_name]
            break
        except KeyError:
            continue
    head = table.rows[0]
    for cell, text in zip(head.cells, headers):
        cell.text = str(text)
        for run in cell.paragraphs[0].runs:
            run.bold = True
    _repeat_header(head)
    for row in rows:
        cells = table.add_row().cells
        for cell, value in zip(cells, row):
            cell.text = "" if value is None else str(value)
    return table


def _note(doc, text: str, italic: bool = True):
    para = doc.add_paragraph()
    run = para.add_run(text)
    run.italic = italic
    return para


def _params_text(row: Dict[str, Any], fp: Callable[[Any], str]) -> str:
    parts = []
    for header, label in (("λ (/h)", "λ"), ("T (h)", "T"), ("τ (h)", "τ"), ("μ (/h)", "μ"),
                          ("MTTR (h)", "MTTR")):
        if row.get(header) is not None:
            parts.append("%s=%s" % (label, fp(row[header])))
    return ", ".join(parts)


def _node_label(issue: Dict[str, Any], names: Dict[str, str]) -> str:
    nid = issue.get("nodeId")
    if nid in (None, ""):
        return ""
    name = issue.get("nodeName") or names.get(str(nid))
    return "%s (%s)" % (name, nid) if name else str(nid)


def _xml_safe(value: Any) -> Any:
    """``value`` with every string (dict keys too) through ``xml_text``.

    python-docx raises on a character XML cannot hold -- a \\x0b pasted into
    a trace field, \\x01 or a lone surrogate from a hand-edited file -- so
    one such character anywhere lost the whole report.
    """
    if isinstance(value, Failure):
        safe = Failure(xml_text(str(value)))
        safe.kind = value.kind
        return safe
    if isinstance(value, str):
        return xml_text(value)
    if isinstance(value, dict):
        return {(xml_text(k) if isinstance(k, str) else k): _xml_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_xml_safe(v) for v in value]
    return value


#: The six sentences of the Assumptions box, in its order.
_ASSUMPTION_KEYS = ("assume.model", "assume.qt", "assume.beta", "assume.split",
                    "assume.headline", "assume.sampling")


def _beta_text(beta: Any) -> str:
    """beta for the Parameters cell: three significant figures for a number
    (0.1 reads ``0.1``, 1/3 reads ``0.333``), anything else as it is stored. Never
    raises: an int too big for a float (``10 ** 400``, a hand-edited file) reads
    ``1.00e+400``."""
    if isinstance(beta, (int, float)) and not isinstance(beta, bool):
        try:
            return "%.3g" % beta
        except OverflowError:
            return "{:.3g}".format(decimal.Decimal(beta))
    return str(beta)


def _alpha_text(g: Dict[str, Any], tx: Callable[..., str]) -> str:
    """The Parameters cell of an alpha group: ``α = (0.955,
    0.034, 0.011)`` with the stored numbers, and ``; sum 1.0005, each α
    divided by the sum`` when the group was normalised. The numbers print with
    12 significant digits (like the sum), so a 7-digit published value keeps
    all its digits. A stored list that is not a list of numbers from 0 to 1
    reads as the JSON it is, a missing one as ``—``."""
    alpha = g.get("alpha")
    if alpha is None:
        return "—"
    if not isinstance(alpha, list) or not all(ccf.beta_is_valid(a) for a in alpha):
        return json.dumps(alpha, ensure_ascii=False)
    text = tx("report.alpha.parameters", values=", ".join("%.12g" % a for a in alpha))
    if g.get("alphaNormalised"):
        text += "; " + tx("report.alpha.sum", sum="%.12g" % g["alphaSum"])
    return text


def _testing_text(g: Dict[str, Any], tx: Callable[..., str]) -> str:
    """The Testing scheme cell: for an alpha group the scheme in words (a value
    that is not one of the two schemes is shown as stored), ``—`` for beta."""
    testing = g.get("testing")
    if g.get("model") == "alpha":
        if testing in ccf.TESTING_SCHEMES:
            return tx("report.testing.%s" % testing)
        return tx("report.testing.none") if testing in (None, "") else str(testing)
    return "—" if testing in (None, "") else testing


def _write_ccf_section(doc, ccf_data: Dict[str, Any], lang: str, t: Callable[..., str]) -> None:
    """The CCF section of the report, written right after the
    Assumptions: the per-group table (name, model, parameters, testing scheme,
    source, members, status), the line ``Not applied: <reason>. Results exclude
    this group.`` for each group that is not applied, the formulas with their
    sources and pages (and, once, ``assume.alpha`` with the alpha formulas when the
    document has an alpha group), the six assumptions, the note on
    overlapping CCF events (and one line per applied alpha group of 3 or 4 members) and
    the CCF note. Always written for a document with groups (also
    in ETA mode), so that a group that was left out cannot go unmentioned."""
    tx = lambda key, **kw: ccf_text.text(lang, key, **kw)  # noqa: E731
    doc.add_heading(tx("report.heading"), 1)
    rows = []
    for g in ccf_data.get("groups") or []:
        model = g.get("model")
        model_text = (tx("model.beta") if model == "beta"
                      else tx("model.alpha") if model == "alpha" else str(model))
        params = (tx("param.beta", beta=_beta_text(g.get("beta"))) if model == "beta"
                  else _alpha_text(g, tx) if model == "alpha" else "")
        if g.get("applied"):
            status = tx("applied")
        else:
            reasons = g.get("reasons") or {}
            status = tx("notApplied", reason=reasons.get(lang) or reasons.get("en") or "")
        rows.append([g.get("name"), model_text, params, _testing_text(g, tx),
                     g.get("source") or "", ", ".join(map(str, g.get("members") or [])), status])
    _table(doc, [t("col.name"), t("col.model"), t("col.params"), tx("report.testing"),
                 t("col.source"), tx("col.members"), t("col.status")], rows)
    for g in ccf_data.get("groups") or []:
        if not g.get("applied"):
            reasons = g.get("reasons") or {}
            para = doc.add_paragraph()
            para.add_run("%s: " % g.get("name")).bold = True
            para.add_run(tx("report.notApplied",
                            reason=reasons.get(lang) or reasons.get("en") or ""))
            fixes = g.get("fixes") or {}
            fix = fixes.get(lang) or fixes.get("en")
            if fix:  # after the fixed headline sentence, which stays intact
                para.add_run(("" if lang == "ja" else " ") + fix)
    alpha_groups = [g for g in ccf_data.get("groups") or [] if g.get("model") == "alpha"]
    doc.add_heading(tx("report.formulas"), 2)
    for key in ("report.formula.independent", "report.formula.event", "report.formula.check"):
        doc.add_paragraph(tx(key), style="List Bullet")
    if alpha_groups:  # the alpha formulas with source and page follow the beta formulas
        doc.add_paragraph(tx("assume.alpha"), style="List Bullet")
    doc.add_heading(tx("report.assumptions"), 2)
    for key in _ASSUMPTION_KEYS:  # assume.alpha is under "Formulas" and is not repeated here
        doc.add_paragraph(tx(key), style="List Bullet")
    doc.add_paragraph(tx("report.overlap"))
    for g in alpha_groups:  # overlapping CCF events arise from 3 members on
        if g.get("applied") and 3 <= len(g.get("members") or []) <= 4:
            doc.add_paragraph(tx("report.alpha.overlap", group=g.get("name"),
                                 n=len(g["members"])))
    _note(doc, ccf_text.note(lang))


def build_report(doc_data: Dict[str, Any], options: Optional[Dict[str, Any]] = None) -> bytes:
    """The report as ``.docx`` bytes. Needs python-docx."""
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE
    from docx.shared import Cm, Pt

    doc_data = _xml_safe(doc_data)
    options = options or {}
    lang = options.get("lang") or doc_data.get("lang") or "en"
    sf = clamp_sig_figs(options.get("sigFigs", doc_data.get("sigFigs", 3)))
    t = _tr(lang)
    engine_mod = _module("engine")

    def fp(value: Any) -> str:
        return format_prob(value, sf)

    sections = list(doc_data.get("sections") or DEFAULT_SECTIONS)
    unavailable = doc_data.get("unavailable") or {}
    skipped = set(doc_data.get("skippedEta") or [])
    names = doc_data.get("names") or {}
    ccf_data = doc_data.get("ccf") or {}  # only for a document with CCF groups

    def ev_name(event: Dict[str, Any]) -> str:
        """An event's name in the report language (CCF events: ``CCF: <group>``)."""
        if ccf_data and isinstance(event.get("ccf"), dict):
            return ccf.display_name(event, lang)
        return str(event.get("name") or event.get("id"))

    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.size = Pt(10)
    if lang == "ja":
        for style in doc.styles:
            try:
                if style.type in (WD_STYLE_TYPE.PARAGRAPH, WD_STYLE_TYPE.CHARACTER,
                                  WD_STYLE_TYPE.TABLE):
                    _set_east_asian_font(style, "Meiryo")
            except Exception:
                continue

    def unavailable_note(section: str) -> bool:
        if section in skipped:
            _note(doc, t("etaSkipped"))
            return True
        if section in unavailable and doc_data.get(section) is None:
            reason = unavailable[section]
            if section == "uncertainty" and reason == "notRun":
                _note(doc, t("uncertainty.notRun"))
            elif str(reason).startswith("failed:"):
                _note(doc, t("failed", reason=_failure_text(lang, reason)))
            else:
                _note(doc, t("unavailable", reason=reason))
            return True
        return False

    meta = doc_data.get("meta") or {}
    # ---- title page / metadata ----
    doc.add_heading(t("reportTitle"), 0)
    # A file can hold a non-string title ("title": 123); python-docx wants text.
    doc.add_heading(xml_text(meta.get("title")) or t("untitled"), 1)
    if "metadata" in sections:
        for key, value in (("date", meta.get("date")), ("mode", meta.get("mode")),
                           ("generated", meta.get("generated")),
                           ("tool", "%s %s" % (t("toolName"), meta.get("version") or TOOL_VERSION))):
            para = doc.add_paragraph()
            para.add_run(t(key) + ": ").bold = True
            para.add_run(str(value or ""))

    # ---- headline ----
    if "headline" in sections:
        doc.add_heading(t("headline"), 1)
        summary = doc_data.get("summary")
        if not unavailable_note("headline") and summary:
            method = summary.get("headlineMethod") or "treeWalk"
            para = doc.add_paragraph()
            run = para.add_run(fp(summary.get("headline")))
            run.bold = True
            run.font.size = Pt(16)
            ccf_head = ccf_data.get("headline") or {}
            if ccf_head.get("state") == "incomplete":
                # No number; the CCF-free tree walk is shown, labelled as such.
                para.add_run("   " + ccf_text.text(lang, "report.incomplete"))
                reason_key = _INCOMPLETE_REASON_KEYS.get(str(ccf_head.get("reason")), "headline.reason.error")
                doc.add_paragraph("%s: %s" % (
                    ccf_text.text(lang, "headline.walk", reason=ccf_text.text(lang, reason_key)),
                    fp(ccf_head.get("treeWalk"))))
                if ccf_head.get("reason") == "limits":
                    doc.add_paragraph(engine_mod.truncated_note(
                        lang, summary.get("truncatedBy"), summary.get("limits"), none_left=True))
            elif method == "incomplete":
                # The cut sets failed or timed out on a tree where the tree walk is wrong:
                # no number, the reason, and the tree-walk value only as a labelled figure.
                para.add_run("   [%s]" % t("method.incomplete"))
                reason = summary.get("incompleteReason")
                if reason == "limits":
                    doc.add_paragraph(engine_mod.truncated_note(
                        lang, summary.get("truncatedBy"), summary.get("limits"), none_left=True))
                else:
                    doc.add_paragraph(t("headline.incomplete", reason=t(
                        "headline.incomplete." + ("time" if reason == "time" else "error"))))
                if summary.get("treeWalk") is not None:
                    doc.add_paragraph("%s: %s" % (t("alt.treeWalk"), fp(summary.get("treeWalk"))))
            elif ccf_head.get("state") == "includes":
                n = ccf_head.get("n") or 0
                includes = (ccf_text.text(lang, "headline.includes1") if n == 1
                            else ccf_text.text(lang, "headline.includes", n=n))
                separator = "、" if lang == "ja" else ", "
                mark = engine_mod.TRUNCATED_MARK.get(lang, engine_mod.TRUNCATED_MARK["en"]) \
                    if summary.get("truncated") else t("method.mcub")
                para.add_run("   [%s%s%s]" % (mark, separator, includes))
                if summary.get("truncated"):
                    doc.add_paragraph(engine_mod.truncated_note(
                        lang, summary.get("truncatedBy"), summary.get("limits"),
                        capped=bool(summary.get("capped"))))
            else:
                truncated = method == "mcub" and bool(summary.get("truncated"))
                para.add_run("   [%s]" % (
                    engine_mod.TRUNCATED_MARK.get(lang, engine_mod.TRUNCATED_MARK["en"]) if truncated
                    else t("method." + ("mcub" if method == "mcub" else "treeWalk"))))
                alt_key = "treeWalk" if method == "mcub" else "mcub"
                alt = summary.get(alt_key)
                if alt is not None and not (alt_key == "mcub" and doc_data.get("boundsGone")):
                    doc.add_paragraph("%s: %s" % (t("alt." + alt_key), fp(alt)))
                if truncated:
                    doc.add_paragraph(engine_mod.truncated_note(
                        lang, summary.get("truncatedBy"), summary.get("limits"),
                        capped=bool(summary.get("capped"))))
                elif summary.get("capped") and method == "mcub":
                    doc.add_paragraph(t("headline.capped"))

    # ---- assumptions ----
    if "assumptions" in sections and doc_data.get("assumptions"):
        a = doc_data["assumptions"]
        doc.add_heading(t("assumptions"), 1)
        doc.add_paragraph(t("missionTime", v=a.get("missionTime"), u=a.get("timeUnit")),
                          style="List Bullet")
        cut = a.get("cutsets") or {}
        if cut:
            doc.add_paragraph(t("cutLimits", o=cut.get("maxOrder"), c=cut.get("maxCount"),
                                x=fp(cut.get("cutoff"))), style="List Bullet")
        doc.add_heading(t("models"), 2)
        for m in a.get("models") or []:
            doc.add_paragraph("%s (%s): %s — %d %s" % (
                t("model." + m["model"]), m["model"], m.get("formula") or "", m["count"], t("events")),
                style="List Bullet")
        doc.add_heading(t("approximations"), 2)
        approx = a.get("approximations") or []
        if not approx and not a.get("nonCoherent"):
            doc.add_paragraph(t("approx.none"), style="List Bullet")
        for item in approx:
            code = item.get("code")
            nid = str(item.get("nodeId"))
            label = "%s (%s)" % (names.get(nid, nid), nid)
            key = "approx." + str(code)
            text = t(key, id=label) if key in L10N["en"] else t("approx.other", code=code, id=label)
            doc.add_paragraph(text, style="List Bullet")
        if a.get("nonCoherent"):
            doc.add_paragraph(t("nonCoherent"), style="List Bullet")
        rep = a.get("repeatedEvents") or []
        gone = (doc_data.get("summary") or {}).get("headlineMethod") == "incomplete"
        summary_ = doc_data.get("summary") or {}
        by_limits = gone and "limits" in (summary_.get("incompleteReason"),
                                          summary_.get("ccfIncompleteReason"))
        key = ("repeated.incomplete.limits" if by_limits
               else "repeated.incomplete" if gone else "repeated")
        doc.add_paragraph(t(key, list=", ".join(rep)) if rep else t("repeated.none"),
                          style="List Bullet")

    # ---- CCF groups ----
    if ccf_data:
        _write_ccf_section(doc, ccf_data, lang, t)

    # ---- diagram ----
    if "diagram" in sections:
        doc.add_heading(t("diagram"), 1)
        png = doc_data.get("diagramPng")
        placed = False
        if png:
            try:
                doc.add_picture(io.BytesIO(bytes(png)), width=Cm(16))
                placed = True
            except Exception:
                placed = False
        if not placed:
            _note(doc, t("diagram.none"))
        elif doc_data.get("ccfGates"):
            # The boxes above a CCF member show the cut-set MCUB, or n/a (CCF).
            note = engine_mod.summary_limit_note(lang, doc_data.get("summary"))
            _note(doc, ccf_text.text(lang, "diagram.ccfGates") + (" " if note and lang != "ja" else "")
                  + note)
        elif doc_data.get("rootHeadline"):
            head = doc_data["rootHeadline"]
            by_limits = head.get("method") == "incomplete" and head.get("reason") == "limits"
            if by_limits:
                key, note = "diagram.rootNoneLeft", engine_mod.truncated_note(
                    lang, head.get("truncatedBy"), head.get("limits"), none_left=True)
            elif head.get("truncated"):
                key, note = "diagram.rootTruncated", engine_mod.truncated_note(
                    lang, head.get("truncatedBy"), head.get("limits"),
                    capped=bool(head.get("capped")))
            else:
                key, note = ("diagram.rootIncomplete" if head.get("method") == "incomplete"
                             else "diagram.rootCapped" if head.get("capped")
                             else "diagram.rootMcub"), ""
            _note(doc, t(key, v=fp(head.get("value")), w=fp(head.get("treeWalk")), note=note))

    # ---- events ----
    if "events" in sections and doc_data.get("events") is not None:
        doc.add_heading(t("eventTable"), 1)
        rows = []
        for r in doc_data["events"]:
            calc = fp(r.get("Calculated probability"))
            mark = r.get("Calculated mark")
            if mark:
                calc = mark if r.get("Calculated probability") is None else "%s (%s)" % (calc, mark)
            rows.append([r.get("Id"), r.get("Name"), r.get("Event kind") or "",
                         r.get("Model") or "", _params_text(r, fp),
                         fp(r.get("Base probability")), calc,
                         r.get("Source") or ""])
        _table(doc, [t("col.id"), t("col.name"), t("col.kind"), t("col.model"), t("col.params"),
                     t("col.q"), t("col.calc"), t("col.source")], rows)

    # ---- cut sets ----
    if "cutsets" in sections:
        doc.add_heading(t("cutsets"), 1)
        cs = doc_data.get("cutsets")
        if not unavailable_note("cutsets") and cs:
            doc.add_paragraph(t("cutsets.summary", shown=cs.get("shown"), total=cs.get("total")))
            gone = bool(cs.get("truncated")) and not cs.get("total")
            if not gone and (cs.get("mcub") is not None or cs.get("rareEvent") is not None):
                doc.add_paragraph(t("cutsets.totals.truncated" if cs.get("truncated")
                                    else "cutsets.totals", mcub=fp(cs.get("mcub")),
                                    rare=fp(cs.get("rareEvent"))))
            if cs.get("truncated"):
                by = cs.get("truncatedBy")
                by_text = ", ".join(map(str, by)) if isinstance(by, (list, tuple)) else (by or "")
                _note(doc, t("cutsets.truncated", by=by_text))
                _note(doc, engine_mod.cut_set_gone_note(lang, by, cs.get("limits"),
                                                        bool(doc_data.get("exactHeadline")))
                      if gone else engine_mod.truncated_note(lang, by, cs.get("limits")))
            rows = []
            for c in cs.get("rows") or []:
                events = " · ".join(ev_name(e) for e in c.get("events") or [])
                share = c.get("share")
                rows.append([c.get("rank"), events, c.get("order"), fp(c.get("probability")),
                             "" if share is None else "%.1f%%" % (float(share) * 100)])
            _table(doc, [t("col.rank"), t("col.events"), t("col.order"), t("col.prob"),
                         t("col.share")], rows)

    # ---- importance ----
    if "importance" in sections:
        doc.add_heading(t("importance"), 1)
        imp = doc_data.get("importance")
        if not unavailable_note("importance") and imp:
            doc.add_paragraph(t("importance.summary", shown=len(imp.get("rows") or []),
                                total=imp.get("total")))
            if imp.get("truncated"):
                if imp.get("cutSets"):
                    _note(doc, engine_mod.truncated_note(lang, imp.get("truncatedBy"),
                                                         imp.get("limits")))
                else:
                    _note(doc, engine_mod.cut_set_gone_note(
                        lang, imp.get("truncatedBy"), imp.get("limits"),
                        bool(doc_data.get("exactHeadline"))))
            # RRW is null with rrwInfinite when removing the event makes the
            # top event impossible: that is ∞, not "missing".
            rows = [[m.get("id"), ev_name(m) if ccf_data else m.get("name"),
                     fp(m.get("q")), fp(m.get("fv")),
                     fp(m.get("birnbaum")), fp(m.get("raw")),
                     "∞" if m.get("rrwInfinite") and m.get("rrw") is None else fp(m.get("rrw")),
                     m.get("cutSetCount")] for m in imp.get("rows") or []]
            _table(doc, [t("col.id"), t("col.name"), t("col.q"), t("col.fv"), t("col.birnbaum"),
                         t("col.raw"), t("col.rrw"), t("col.count")], rows)

    # ---- uncertainty ----
    if "uncertainty" in sections:
        doc.add_heading(t("uncertainty"), 1)
        unc = doc_data.get("uncertainty")
        if not unavailable_note("uncertainty") and unc:
            # uncertainty.run reports a time-capped run through truncatedByTime;
            # ``completed`` is the sample count, not a flag.
            if unc.get("truncatedByTime"):
                _note(doc, t("uncertainty.partial"))
            none_left = doc_data.get("uncertaintyNoneLeft")
            if none_left:
                _note(doc, engine_mod.truncated_note(lang, none_left.get("truncatedBy"),
                                                     none_left.get("limits"), none_left=True))
            for warning in unc.get("warnings") or []:
                if isinstance(warning, dict):
                    if none_left and warning.get("code") == "CUTSETS_TRUNCATED":
                        continue  # its "values cover only the sets kept" has no sets to cover
                    _note(doc, warning_text(lang, warning, names))
            rows = []
            for key in ("pointEstimate", "mean", "median", "p05", "p95", "std"):
                if key in unc and not none_left:
                    rows.append([t("stat." + key), fp(unc.get(key))])
            completed, requested = unc.get("completed"), unc.get("requested")
            if completed is not None:
                samples = str(completed)
                if requested is not None and requested != completed:
                    samples = "%s / %s" % (completed, requested)
                rows.append([t("stat.n"), samples])
            for key in ("seed", "method"):
                if unc.get(key) is not None:
                    rows.append([t("stat." + key), str(unc.get(key))])
            _table(doc, [t("col.stat"), t("col.value")], rows)
            if unc.get("ccfSampling"):  # say it where the numbers are
                _note(doc, ccf_text.text(lang, "assume.sampling"))
            hist = {} if none_left else unc.get("histogram") or {}
            edges, counts = hist.get("edges") or [], hist.get("counts") or []
            if counts and len(edges) == len(counts) + 1:
                doc.add_heading(t("histogram"), 2)
                _table(doc, [t("col.bin"), t("col.from"), t("col.to"), t("col.n")],
                       [[i + 1, fp(edges[i]), fp(edges[i + 1]), counts[i]]
                        for i in range(len(counts))])

    # ---- validation ----
    if "validation" in sections and doc_data.get("validation") is not None:
        doc.add_heading(t("validation"), 1)
        issues = doc_data["validation"]
        if not issues:
            _note(doc, t("validation.none"), italic=False)
        else:
            _table(doc, [t("col.severity"), t("col.code"), t("col.node"), t("col.message")],
                   [[_severity_text(lang, i), i.get("code"), _node_label(i, names),
                     _issue_message(lang, i, names)]
                    for i in issues])

    # ---- traceability ----
    if "traceability" in sections and doc_data.get("traceability") is not None:
        doc.add_heading(t("traceability"), 1)
        rows = doc_data["traceability"]
        if not rows:
            _note(doc, t("traceability.none"), italic=False)
        else:
            _table(doc, [t("col.id"), t("col.name"), t("col.req"), t("col.test"), t("col.owner"),
                         t("col.status"), t("col.evidence"), t("col.tags")],
                   [[r["id"], r["name"], r["requirementId"], r["testRef"], r["owner"],
                     r["status"], r["evidence"], r["tags"]] for r in rows])

    # The document's own properties name the analysis, not the library's template.
    now = _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0, tzinfo=None)
    props = doc.core_properties
    props.title = (xml_text(meta.get("title")) or t("untitled"))[:255]
    props.author = props.last_modified_by = "FTA Editor"
    props.comments = ""
    props.created = props.modified = now

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ---- server-side diagram fallback ---------------------------------------------------------


def diagram_dot_text(core, sig_figs: int = 3) -> Optional[str]:
    """Compact-style DOT for ``core``, or None.

    ``core`` is a document nobody else is changing: the caller's own (the
    CLI) or a :class:`DocSnapshot`. The top box shows the MCUB headline when
    that is the headline (``diagram_dot.document_dot``), which can take the
    summary's 2 s -- so the route draws from its snapshot, outside the lock.
    """
    try:
        dd = _module("diagram_dot")
        dot, _id_map, _headline = dd.document_dot(core, style="compact", sig_figs=sig_figs)
        return dot
    except Exception:
        return None


def render_png(dot_text: Optional[str]) -> Optional[bytes]:
    """PNG from native Graphviz, or None when it is missing or fails."""
    if not dot_text:
        return None
    try:
        rendering = _module("rendering")
        if not rendering.probe_native_dot():
            return None
        image = rendering.render_native(dot_text, "png")
        return image if image[:8] == PNG_SIGNATURE else None
    except Exception:
        return None
