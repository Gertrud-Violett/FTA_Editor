"""The headline when the document's own limits cut the cut sets short, on the server side.

An MCUB headline (repeated events, XOR or an applied CCF group) is computed from the
cut sets the limits (``maxOrder``, ``maxCount``, ``cutoff``) kept. When they dropped
sets and kept some, the number is a lower bound and every surface says so
(``truncated``); when they dropped all of them there is no number at all
(``incomplete`` with the reason ``limits``). The tree-walk headline is exact and is
never marked. Also the command line, the report, the workbook, the XML export, the
DOT text, the AI text and the documents that describe them.
"""
import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from fta_web import (ai_bridge, ccf, cli, cutsets, diagram_dot, engine, excel_events,
                     report_docx, whatif)
from fta_web.tests.support_1_7_3 import link, node, simple_core

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"


# ---- trees -------------------------------------------------------------------------------


def seven_and():
    """AND of seven events at 0.5, the last one linking to the first (a repeated event). The
    only cut set has order 7; the default order limit is 6, so no cut set is left."""
    kids = [node("e%d" % i, probability=0.5) for i in range(1, 7)]
    kids.append(node("e7", probability=0.5, links=[link("e1", "AND")]))
    return node("root", type="Root", logicGate="AND", probability=1.0, children=kids)


def seven_beside_small():
    """The same order-7 cut set beside two small order-1 sets (s links to s2, so s2 is
    repeated). The limit drops the big set and keeps the two small ones."""
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("big", type="Gate", logicGate="AND", probability=1.0,
             children=[node("f%d" % i, probability=0.5) for i in range(1, 8)]),
        node("s", probability=1e-3, links=[link("s2")]),
        node("s2", probability=1e-3),
    ])


def plain_or():
    """An OR of two events: no repeated event, the headline is the tree walk."""
    return node("root", type="Root", logicGate="OR", probability=1.0,
                children=[node("a", probability=0.1), node("b", probability=0.2)])


def doc_file(tmp_path, tree, name="t.json", analysis=None):
    document = {"title": "T", "date": "2026-01-01", "mode": "FTA", "tree": tree}
    if analysis:
        document["analysis"] = analysis
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


BETA = 0.1
QT = 1e-3


def ccf_leaf(node_id, q=QT, **extra):
    return node(node_id, probability=q, name="Pump " + node_id, logicGate="OR", **extra)


def ccf_gate(node_id, kind, children):
    return node(node_id, children, type="Gate", logicGate=kind, gateType=kind,
                probability=0.0, name="Gate " + node_id)


def ccf_analysis(**cutset_limits):
    out = {"ccfGroups": [ccf.make_group("g1", "Feed", BETA, ("A", "B"), "src")]}
    if cutset_limits:
        out["cutsets"] = dict(cutset_limits)
    return out


def ccf_tree_some_left():
    """OR [ G1 = OR(A, B), X (a leaf linking to G1), the order-3 set {C, D, E} ]. With
    ``maxOrder`` 2 the order-3 set is dropped and the rest is kept."""
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        ccf_gate("G1", "OR", [ccf_leaf("A"), ccf_leaf("B")]),
        ccf_leaf("X", 0.01, links=[link("G1", "OR")]),
        ccf_gate("G2", "AND", [ccf_leaf("C", 0.5), ccf_leaf("D", 0.5), ccf_leaf("E", 0.5)]),
    ])


def ccf_tree_none_left():
    """AND [ G1 = AND(A, B), C, D, E ]: every cut set has at least order 4, so ``maxOrder`` 3
    drops them all."""
    return node("root", type="Root", logicGate="AND", probability=1.0, children=[
        ccf_gate("G1", "AND", [ccf_leaf("A"), ccf_leaf("B")]),
        ccf_leaf("C", 0.5), ccf_leaf("D", 0.5), ccf_leaf("E", 0.5),
    ])


def ccf_x_tree():
    """AND [ G1 = AND(A, B), X ] where X (a leaf) links to G1 with AND: X is a gate for the CCF
    gate values."""
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        ccf_gate("G1", "AND", [ccf_leaf("A"), ccf_leaf("B")]),
        ccf_leaf("X", 0.01, links=[link("G1", "AND")]),
    ])


# ---- the summary and the root headline ----------------------------------------------------


class TestTheSummary:
    def test_no_cut_set_left_means_no_number(self):
        s = engine.summary(seven_and(), None)

        assert s["headline"] is None
        assert s["headlineMethod"] == "incomplete"
        assert s["incompleteReason"] == "limits"
        assert s["truncated"] is True and s["truncatedBy"] == ["order"]
        assert s["mcub"] is None and s["rareEvent"] is None
        assert s["treeWalk"] is not None  # kept as its own field, not as the headline

    def test_some_cut_sets_left_is_the_mcub_of_those_and_says_truncated(self):
        s = engine.summary(seven_beside_small(), None)

        assert s["headlineMethod"] == "mcub"
        assert s["truncated"] is True and s["truncatedBy"] == ["order"]
        assert s["headline"] == pytest.approx(1 - (1 - 1e-3) ** 2, rel=1e-9)
        assert "incompleteReason" not in s

    def test_a_tree_walk_headline_is_not_marked(self):
        s = engine.summary(plain_or(), {"cutsets": {"maxOrder": 1}})

        assert s["headlineMethod"] == "treeWalk"
        assert not s.get("truncated") or s.get("incompleteReason") is None
        assert s["headline"] == pytest.approx(1 - 0.9 * 0.8)

    def test_the_summary_cap_and_the_limits_can_both_be_true(self, monkeypatch):
        monkeypatch.setitem(engine.SUMMARY_LIMITS, "maxCount", 1)
        tree = node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("big", type="Gate", logicGate="AND", probability=1.0,
                 children=[node("f%d" % i, probability=0.5) for i in range(1, 8)]),
            node("s", probability=1e-3, links=[link("s2")]),
            node("s2", probability=1e-3), node("s3", probability=2e-3)])

        s = engine.summary(tree, None)

        assert s["headlineMethod"] == "mcub"
        assert s["capped"] is True and s["truncated"] is True and s["truncatedBy"] == ["order"]

    def test_root_headline_of_the_some_left_case(self):
        head = engine.root_headline(engine.summary(seven_beside_small(), None))

        assert head["method"] == "mcub"
        assert head["truncated"] is True and head["truncatedBy"] == ["order"]
        assert head["limits"]["maxOrder"] == 6

    def test_root_headline_of_the_none_left_case(self):
        head = engine.root_headline(engine.summary(seven_and(), None))

        assert head["method"] == "incomplete" and head["reason"] == "limits"
        assert head["truncatedBy"] == ["order"]
        assert "value" not in head

    def test_a_plain_mcub_headline_has_no_truncated_flag(self):
        tree = node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("s", probability=1e-3, links=[link("s2")]), node("s2", probability=1e-3)])

        head = engine.root_headline(engine.summary(tree, None))

        assert head["method"] == "mcub" and "truncated" not in head


class TestWithAnAppliedCcfGroup:
    def test_every_gate_is_na_when_no_cut_set_is_left(self):
        s = engine.summary(ccf_tree_none_left(), ccf_analysis(maxOrder=3))

        assert s["headlineMethod"] == "incomplete" and s["incompleteReason"] == "limits"
        assert s["ccfIncomplete"] is True and s["ccfIncompleteReason"] == "limits"
        gates = s["ccfGates"]
        assert set(gates) >= {"G1", "root"}
        assert all(g["method"] == "na" for g in gates.values())

    def test_the_gates_say_truncated_when_some_are_left(self):
        s = engine.summary(ccf_tree_some_left(), ccf_analysis(maxOrder=2))

        assert s["headlineMethod"] == "mcub" and s["truncated"] is True
        gates = s["ccfGates"]
        assert gates["root"]["truncated"] is True and gates["G1"]["truncated"] is True
        assert gates["root"]["method"] == "mcub"

    def test_no_gate_is_marked_without_a_truncation(self):
        s = engine.summary(ccf_tree_some_left(), ccf_analysis())

        assert not s.get("truncated")
        assert not any(g.get("truncated") for g in s["ccfGates"].values())

    def test_the_gate_text_carries_the_mark(self):
        tree = ccf_tree_some_left()
        s = engine.summary(tree, ccf_analysis(maxOrder=2))
        view = json.loads(json.dumps(tree))

        ccf.substitute_gate_values(view, s["ccfGates"])

        assert "MCUB, CCF, truncated" in view["calculatedProbability"]


# ---- the texts ----------------------------------------------------------------------------


class TestTheTexts:
    def test_the_short_marks(self):
        assert engine.TRUNCATED_MARK["en"] == "MCUB, truncated"
        assert engine.TRUNCATED_MARK["ja"] == "MCUB、打ち切り"

    def test_which_limits_in_both_languages(self):
        limits = {"maxOrder": 6, "maxCount": 2000, "cutoff": 1e-12}
        by = ["order", "count", "cutoff"]

        assert engine.limits_phrase("en", by, limits) == (
            "order above 6, more than 2000 sets, probability below 1e-12")
        assert engine.limits_phrase("ja", by, limits) == "次数 6 超、件数 2000 超、確率 1e-12 未満"

    def test_the_explanations_in_both_languages(self):
        limits = {"maxOrder": 6}

        assert engine.truncated_note("en", ["order"], limits) == (
            "Cut sets were left out by the document's limits (order above 6). "
            "The true value can be higher.")
        assert engine.truncated_note("en", ["order"], limits, none_left=True) == (
            "Every cut set was left out by the document's limits (order above 6), so there is "
            "no top-event value. Raise the limits.")
        assert engine.truncated_note("ja", ["order"], limits) == (
            "文書の制限（次数 6 超）により除外されたカットセットがあります。"
            "真の値はこれより高い可能性があります。")
        assert engine.truncated_note("ja", ["order"], limits, none_left=True) == (
            "文書の制限（次数 6 超）によりすべてのカットセットが除外されたため、"
            "頂上事象の値はありません。制限を緩めてください。")

    def test_the_capped_case_names_both(self):
        text = engine.truncated_note("en", ["count"], {"maxCount": 5}, capped=True)

        assert "more than 5 sets" in text and "summary's own cap" in text

    def test_the_ccf_reason_has_a_text_in_both_languages(self):
        from fta_web import ccf_text

        for lang in ("en", "ja"):
            assert ccf_text.text(lang, "headline.reason.limits")


# ---- the diagram and the AI text ----------------------------------------------------------


def root_block(dot):
    match = re.search(r"(?ms)^  root \[.*?\];\n", dot)
    assert match
    return match.group(0)


class TestDiagramAndAi:
    def test_the_top_box_says_truncated(self):
        core = simple_core(seven_beside_small())

        dot, _ids, head = diagram_dot.document_dot(core, style="compact", sig_figs=3)

        assert head["truncated"] is True
        assert "MCUB, truncated" in root_block(dot)

    def test_the_top_box_has_no_number_when_none_is_left(self):
        core = simple_core(seven_and())

        dot, _ids, head = diagram_dot.document_dot(core, style="compact", sig_figs=3)

        assert head["method"] == "incomplete" and head["reason"] == "limits"
        assert diagram_dot.INCOMPLETE_NA in root_block(dot)

    def test_the_text_given_to_the_ai_marks_a_truncated_headline(self):
        text = ai_bridge.analysis_section(seven_beside_small(), "FTA", None)

        assert "truncated" in text
        assert "Cut sets were left out by the document's limits (order above 6)" in text

    def test_the_text_given_to_the_ai_says_there_is_no_number(self):
        text = ai_bridge.analysis_section(seven_and(), "FTA", None)

        assert ai_bridge.ANALYSIS_NO_NUMBER in text
        assert "Every cut set was left out by the document's limits (order above 6)" in text

    def test_what_if_has_no_baseline_when_no_cut_set_is_left(self):
        core = simple_core(seven_and())
        entry = whatif.build(core.get_data(), core.analysis, ("k",))

        out = whatif.evaluate(entry, [("e2", 2.0)], False)

        assert out["method"] == "incomplete"
        assert out["baseline"] is None and out["whatIf"] is None
        assert out["truncatedBy"] == ["order"]


# ---- the command line ---------------------------------------------------------------------


def run(capsys, *args):
    code = cli.main([str(a) for a in args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


class TestQuantify:
    def test_no_number_exits_1_and_warns_in_every_format(self, tmp_path, capsys):
        doc = doc_file(tmp_path, seven_and())

        for fmt in ([], ["--json"], ["--csv"]):
            code, out, err = run(capsys, "quantify", doc, *fmt)
            assert code == 1, fmt
            assert "Every cut set was left out by the document's limits" in err, fmt

    def test_the_text_says_why_there_is_no_number(self, tmp_path, capsys):
        code, out, _err = run(capsys, "quantify", doc_file(tmp_path, seven_and()))

        assert "(incomplete)" in out
        assert "Every cut set was left out by the document's limits (order above 6)" in out

    def test_the_csv_holds_the_events_only(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "quantify", doc_file(tmp_path, seven_and()), "--csv")

        rows = list(csv.DictReader(io.StringIO(out)))
        assert {r["id"] for r in rows} == {"e%d" % i for i in range(1, 8)}
        assert "root" not in {r["id"] for r in rows}

    def test_a_truncated_headline_is_marked_and_exits_0(self, tmp_path, capsys):
        code, out, err = run(capsys, "quantify", doc_file(tmp_path, seven_beside_small()))

        assert code == 0 and err == ""
        assert "(mcub, truncated)" in out
        assert "Cut sets were left out by the document's limits (order above 6)" in out

    def test_a_clean_tree_is_unchanged(self, tmp_path, capsys):
        code, out, err = run(capsys, "quantify", doc_file(tmp_path, plain_or()))

        assert code == 0 and err == ""
        assert "truncated" not in out and "(incomplete)" not in out

    def test_the_json_summary_keeps_its_shape(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "quantify", doc_file(tmp_path, seven_beside_small()),
                               "--json")

        summary = json.loads(out)["results"]["summary"]
        assert summary["truncated"] is True and summary["truncatedBy"] == ["order"]
        assert "limits" not in summary

    def test_a_leaf_with_a_link_to_a_member_shows_the_gate_value(self, tmp_path, capsys):
        doc = doc_file(tmp_path, ccf_x_tree(), analysis=ccf_analysis())
        gate = engine.summary(ccf_x_tree(), ccf_analysis())["ccfGates"]["X"]

        _code, out, _err = run(capsys, "quantify", doc, "--json")

        rows = {e["id"]: e for e in json.loads(out)["results"]["events"]}
        assert rows["X"]["calculated"] == gate["value"]
        assert rows["X"]["calculatedMethod"].startswith("mcub, CCF")
        assert rows["X"]["calculated"] > 1e-7  # the tree walk of X is 1e-8

    def test_a_leaf_with_a_link_to_a_member_has_no_value_when_none_is_left(self, tmp_path, capsys):
        tree = node("root", type="Root", logicGate="AND", probability=1.0, children=[
            ccf_gate("G1", "AND", [ccf_leaf("A"), ccf_leaf("B")]),
            ccf_leaf("X", 0.01, links=[link("G1", "AND")]),
            ccf_leaf("C", 0.5), ccf_leaf("D", 0.5), ccf_leaf("E", 0.5)])
        doc = doc_file(tmp_path, tree, analysis=ccf_analysis(maxOrder=3))

        code, out, _err = run(capsys, "quantify", doc, "--json")

        rows = {e["id"]: e for e in json.loads(out)["results"]["events"]}
        assert code == 1
        assert rows["X"]["calculated"] is None and rows["X"]["calculatedMethod"] == "n/a (CCF)"


class TestCutsetsImportanceAndMc:
    def test_cutsets_text_says_truncated(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "cutsets", doc_file(tmp_path, seven_beside_small()))

        assert "Cut sets were left out by the document's limits (order above 6)" in out

    def test_importance_text_says_truncated(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "importance", doc_file(tmp_path, seven_beside_small()))

        assert "Importance from truncated cut sets" in out

    def test_importance_json_keeps_its_shape(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "importance", doc_file(tmp_path, seven_beside_small()),
                               "--json")

        assert set(json.loads(out)["results"]) == {"measures"}

    def test_an_infinite_rrw_is_inf_not_missing(self, tmp_path, capsys, monkeypatch):
        import fta_web.importance

        def infinite(_result):
            return [{"id": "a", "name": "A", "q": 0.1, "fv": 1.0, "birnbaum": 1.0, "raw": 1.0,
                     "rrw": None, "rrwInfinite": True, "cutSetCount": 1}]

        monkeypatch.setattr(fta_web.importance, "compute", infinite)
        doc = doc_file(tmp_path, plain_or())

        _code, text, _err = run(capsys, "importance", doc)
        _code, csv_out, _err = run(capsys, "importance", doc, "--csv")

        assert "inf" in text.lower() and "None" not in text
        assert list(csv.DictReader(io.StringIO(csv_out)))[0]["rrw"].lower() == "inf"

    def test_mc_text_prints_the_warnings(self, tmp_path, capsys, monkeypatch):
        import fta_web.uncertainty

        def fake(tree, analysis, n=None, seed=None, time_limit=30, bins=40):
            return {"mean": 1e-3, "median": 1e-3, "p05": 1e-4, "p95": 2e-3, "std": 1e-3,
                    "pointEstimate": 1e-3, "requested": n, "completed": n, "seed": 1,
                    "method": "tree",
                    "warnings": [{"code": "MC_NO_UNCERTAINTY", "params": {}}]}

        monkeypatch.setattr(fta_web.uncertainty, "run", fake)

        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, plain_or()), "--n", "50")

        assert "warning" in out.lower() and "uncertainty" in out.lower()


# ---- the report ---------------------------------------------------------------------------


def paragraphs(core, sections, lang="en", extra=None):
    docx = pytest.importorskip("docx")
    options = dict({"sections": sections, "lang": lang, "sigFigs": 4}, **(extra or {}))
    data = report_docx.collect_report_data(core, [], options)
    document = docx.Document(io.BytesIO(report_docx.build_report(data, options)))
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text for c in row.cells))
    return "\n".join(parts)


class TestTheReport:
    def test_the_headline_is_marked_truncated(self):
        text = paragraphs(simple_core(seven_beside_small()), ["headline"])

        assert "[MCUB, truncated]" in text
        assert "Cut sets were left out by the document's limits (order above 6)" in text

    def test_the_headline_in_japanese(self):
        text = paragraphs(simple_core(seven_beside_small()), ["headline"], lang="ja")

        assert "MCUB、打ち切り" in text
        assert "文書の制限（次数 6 超）により除外されたカットセットがあります" in text

    def test_no_number_when_none_is_left(self):
        text = paragraphs(simple_core(seven_and()), ["headline"])

        assert "Every cut set was left out by the document's limits (order above 6)" in text
        assert "Raise the limits" in text

    def test_the_cut_set_section_says_it(self):
        text = paragraphs(simple_core(seven_beside_small()), ["cutsets"])

        assert "MCUB, truncated" in text and "MCUB (all cut sets)" not in text

    def test_the_importance_section_says_it(self):
        text = paragraphs(simple_core(seven_beside_small()), ["importance"])

        assert "Cut sets were left out by the document's limits (order above 6)" in text

    def test_a_clean_tree_keeps_the_old_wording(self):
        text = paragraphs(simple_core(plain_or()), ["headline", "cutsets"])

        assert "truncated" not in text and "MCUB (all cut sets)" in text

    def test_the_events_table_shows_the_gate_value_of_a_leaf_with_a_link(self):
        core = simple_core(ccf_x_tree())
        core.analysis = ccf_analysis()

        text = paragraphs(core, ["events"], extra={"sigFigs": 4})

        assert "MCUB, CCF" in text

    def test_the_uncertainty_section_prints_the_warnings(self, monkeypatch):
        import fta_web.uncertainty

        def fake(tree, analysis, n=None, seed=None, time_limit=30, bins=40):
            return {"mean": 1e-3, "median": 1e-3, "p05": 1e-4, "p95": 2e-3, "std": 1e-3,
                    "pointEstimate": 1e-3, "requested": n, "completed": n, "seed": 1,
                    "method": "tree", "histogram": {"edges": [0, 1], "counts": [1]},
                    "warnings": [{"code": "MC_NO_UNCERTAINTY", "params": {}}]}

        monkeypatch.setattr(fta_web.uncertainty, "run", fake)

        for lang, needle in (("en", "uncertainty"), ("ja", "不確かさ")):
            text = paragraphs(simple_core(plain_or()), ["uncertainty"], lang=lang,
                              extra={"runUncertainty": True, "uncertaintyN": 50})
            assert needle in text.lower(), lang
            assert report_docx.warning_text(lang, {"code": "MC_NO_UNCERTAINTY", "params": {}}) in text


# ---- the workbook and the XML export ------------------------------------------------------


def xml_root_value(core, tmp_path):
    path = tmp_path / "t.xml"
    assert excel_events.export_xml(core, str(path)) == (True, None)
    return ET.parse(path).getroot().find("Node")


class TestTheExports:
    def test_xml_writes_no_number_when_none_is_left(self, tmp_path):
        top = xml_root_value(simple_core(seven_and()), tmp_path)

        assert top.get("calculatedProbability") == excel_events.INCOMPLETE_TEXT

    def test_xml_marks_a_truncated_root(self, tmp_path):
        top = xml_root_value(simple_core(seven_beside_small()), tmp_path)

        value = top.get("calculatedProbability")
        assert value.endswith("(MCUB, truncated)")
        assert float(value.split()[0]) == pytest.approx(1 - (1 - 1e-3) ** 2, rel=1e-6)

    def test_xml_marks_a_plain_mcub_root(self, tmp_path):
        tree = node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("s", probability=1e-3, links=[link("s2")]), node("s2", probability=1e-3)])

        top = xml_root_value(simple_core(tree), tmp_path)

        assert top.get("calculatedProbability").endswith("(MCUB)")

    def test_xml_substitutes_the_ccf_gate_values(self, tmp_path):
        core = simple_core(ccf_x_tree())
        core.analysis = ccf_analysis()

        top = xml_root_value(core, tmp_path)

        assert "MCUB, CCF" in top.get("calculatedProbability")
        assert float(top.get("calculatedProbability").split()[0]) > 5e-5  # the tree walk is 1e-8

    def test_xml_of_a_tree_walk_headline_stays_numeric(self, tmp_path):
        top = xml_root_value(simple_core(plain_or()), tmp_path)

        assert float(top.get("calculatedProbability")) == pytest.approx(1 - 0.9 * 0.8)

    def test_the_route_writes_the_same_marks(self, tmp_path):
        from fta_web.tests.support_1_7_3 import install

        flask = pytest.importorskip("flask")
        from fta_web.routes.files import files_bp
        from fta_web.state import reset_state

        reset_state()
        install(seven_and())
        app = flask.Flask(__name__)
        app.register_blueprint(files_bp)
        with app.test_client() as client:
            response = client.get("/api/export/xml")

        assert response.status_code == 200
        top = ET.fromstring(response.get_data()).find("Node")
        assert top.get("calculatedProbability") == excel_events.INCOMPLETE_TEXT

    def test_the_workbook_explains_a_truncated_headline(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        path = tmp_path / "w.xlsx"

        assert excel_events.export_xlsx(simple_core(seven_beside_small()), str(path), 3) == (True, None)

        rows = {r[0].value: r for r in openpyxl.load_workbook(path)["Analysis"].iter_rows()}
        note = rows["Top event (headline)"][2].value
        assert "truncated" in note and "order above 6" in note

    def test_the_workbook_explains_that_no_cut_set_is_left(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        path = tmp_path / "w.xlsx"

        assert excel_events.export_xlsx(simple_core(seven_and()), str(path), 3) == (True, None)

        rows = {r[0].value: r for r in openpyxl.load_workbook(path)["Analysis"].iter_rows()}
        assert "Every cut set was left out" in rows["Top event (headline)"][2].value


# ---- the documents ------------------------------------------------------------------------


def read(name):
    return (DOCS / name).read_text(encoding="utf-8")


class TestTheDocuments:
    def test_the_api_reference_states_the_new_rule(self):
        text = read("API_REFERENCE.md")

        assert '"incompleteReason"' in text or "incompleteReason" in text
        assert "limits" in text and "`incomplete`" in text
        assert "MCUB, truncated" in text
        assert "only with an applied CCF group" not in text

    def test_the_user_guide_lists_the_exit_code_and_the_csv_rule(self):
        text = read("USER_GUIDE.md")

        assert "MCUB, truncated" in text
        assert "holds the basic events only" in text
        assert "`quantify` found no top-event value" in text
        assert "it falls back to\n  the tree walk" not in text
        assert "quietly shows the tree walk" not in text
        assert "nothing is reported about truncation" not in text
        assert "the cut sets could not be checked" in text
        assert "could not be checked" in text

    def test_the_ccf_notes_list_the_xml_export(self):
        text = read("CCF.md")

        assert "XML" in text and "n/a (CCF)" in text
