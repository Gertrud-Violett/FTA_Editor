"""The headline rule on the server side, second pass: where the limits leave no cut set the
command line, the report and the Monte Carlo statistics show no number, a CCF run says why,
the structure warnings of a Monte Carlo run have words, and the documents state the rule.
"""
import base64
import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from fta_web import ai_bridge, cli, engine, excel_events, report_docx
from fta_web.tests.support_1_7_3 import link, node, simple_core
from fta_web.tests.test_fix193_p1 import (ccf_analysis, ccf_leaf, ccf_tree_none_left,
                                          ccf_tree_some_left, ccf_x_tree, doc_file, paragraphs,
                                          plain_or, run, seven_and, seven_beside_small)

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")

NONE_LEFT_EN = "Every cut set was left out by the document's limits (order above 6)"
NONE_LEFT_JA = "文書の制限（次数 6 超）によりすべてのカットセットが除外されたため"


def structure_tree():
    """A link that loops back to the root and a transfer without a target."""
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("a", probability=0.1, name="Alpha"),
        node("t", type="Gate", gateType="TRANSFER", transferTo="nowhere", name="Jump",
             probability=0.0),
        node("c", probability=0.2, name="Looper", links=[link("root", "OR")]),
    ])


# ---- no cut set left: cutsets, importance and Monte Carlo ------------------------------------


class TestNoCutSetLeftOnTheCommandLine:
    def test_cutsets_prints_no_bound(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "cutsets", doc_file(tmp_path, seven_and()))

        first = next(line for line in out.splitlines() if line.startswith("Cut sets:"))
        assert "MCUB" not in first and "rare-event" not in first
        assert NONE_LEFT_EN in out
        assert "The true value can be higher" not in out

    def test_cutsets_with_some_left_still_prints_the_bound(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "cutsets", doc_file(tmp_path, seven_beside_small()))

        first = next(line for line in out.splitlines() if line.startswith("Cut sets:"))
        assert "MCUB" in first
        assert "The true value can be higher" in out

    def test_importance_says_none_left(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "importance", doc_file(tmp_path, seven_and()))

        assert NONE_LEFT_EN in out
        assert "The true value can be higher" not in out

    def test_mc_prints_no_statistics(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, seven_and()), "--n", "50")

        assert NONE_LEFT_EN in out
        assert "cover only the sets kept" not in out

    def test_mc_json_has_no_zero_statistics(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, seven_and()), "--n", "50", "--json")

        result = json.loads(out)["results"]
        for key in ("pointEstimate", "mean", "median", "p05", "p95"):
            assert result[key] is None, key

    def test_mc_with_some_left_keeps_its_numbers(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, seven_beside_small()), "--n", "50",
                               "--json")

        assert json.loads(out)["results"]["pointEstimate"] > 0


class TestNoCutSetLeftInTheReport:
    def test_the_importance_section_says_none_left(self):
        text = paragraphs(simple_core(seven_and()), ["importance"])

        assert NONE_LEFT_EN in text and "The true value can be higher" not in text

    def test_the_importance_section_says_none_left_in_japanese(self):
        text = paragraphs(simple_core(seven_and()), ["importance"], lang="ja")

        assert NONE_LEFT_JA in text

    def test_the_uncertainty_section_has_no_statistics(self):
        for lang, needle in (("en", NONE_LEFT_EN), ("ja", NONE_LEFT_JA)):
            text = paragraphs(simple_core(seven_and()), ["uncertainty"], lang=lang,
                              extra={"runUncertainty": True, "uncertaintyN": 50})
            assert needle in text, lang
            assert "cover only the sets kept" not in text, lang
            assert "| 0.00" not in text and "| 0 " not in text, lang

    def test_the_uncertainty_section_with_some_left_keeps_the_table(self):
        text = paragraphs(simple_core(seven_beside_small()), ["uncertainty"],
                          extra={"runUncertainty": True, "uncertaintyN": 50})

        assert "Point estimate" in text and "Mean" in text


class TestTheDiagramCaption:
    def test_the_truncated_root_names_the_limit(self):
        text = paragraphs(simple_core(seven_beside_small()), ["diagram"],
                          extra={"diagramPng": PNG})

        assert "Cut sets were left out by the document's limits (order above 6)" in text

    def test_the_truncated_root_names_the_limit_in_japanese(self):
        text = paragraphs(simple_core(seven_beside_small()), ["diagram"], lang="ja",
                          extra={"diagramPng": PNG})

        assert "文書の制限（次数 6 超）により除外されたカットセットがあります" in text

    def test_a_capped_and_truncated_root_names_both(self):
        head = {"method": "mcub", "value": 0.01, "treeWalk": 0.02, "truncated": True,
                "truncatedBy": ["order"], "limits": {"maxOrder": 6}, "capped": True}
        data = report_docx.collect_report_data(simple_core(plain_or()), [],
                                               {"sections": ["diagram"], "diagramPng": PNG})
        data["rootHeadline"] = head
        text = _text_of(report_docx.build_report(data, {"sections": ["diagram"], "lang": "en",
                                                        "sigFigs": 3}))

        assert "order above 6" in text and "cap" in text

    def test_a_root_with_no_number_because_of_the_limits_says_so(self):
        text = paragraphs(simple_core(seven_and()), ["diagram"], extra={"diagramPng": PNG})

        assert NONE_LEFT_EN in text

    def test_ccf_gates_cut_short_say_so(self):
        core = simple_core(ccf_tree_some_left())
        core.analysis = ccf_analysis(maxOrder=2)

        text = paragraphs(core, ["diagram"], extra={"diagramPng": PNG})

        assert "Cut sets were left out by the document's limits (order above 2)" in text

    def test_ccf_gates_with_no_cut_set_left_say_so(self):
        core = simple_core(ccf_tree_none_left())
        core.analysis = ccf_analysis(maxOrder=3)

        text = paragraphs(core, ["diagram"], extra={"diagramPng": PNG})

        assert "Every cut set was left out by the document's limits (order above 3)" in text


def _text_of(blob):
    docx = pytest.importorskip("docx")
    document = docx.Document(io.BytesIO(blob))
    return "\n".join(p.text for p in document.paragraphs)


# ---- a CCF run whose limits left no cut set ---------------------------------------------------


class TestACcfRunWithNoCutSetLeft:
    def doc(self, tmp_path):
        return doc_file(tmp_path, ccf_tree_none_left(), analysis=ccf_analysis(maxOrder=3))

    @pytest.mark.parametrize("command", ["cutsets", "importance", "mc"])
    def test_the_note_names_the_limits_not_the_summary_cap(self, tmp_path, capsys, command):
        extra = ["--n", "50"] if command == "mc" else []
        _code, out, err = run(capsys, command, self.doc(tmp_path), *extra)

        assert "own limits (2 s, 2000 cut sets)" not in out + err
        assert "may be complete" not in out + err
        assert "Every cut set was left out by the document's limits (order above 3)" in out


# ---- the Excel Events sheet --------------------------------------------------------------------


class TestTheEventsSheet:
    def test_a_truncated_gate_value_carries_the_mark(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        core = simple_core(ccf_tree_some_left())
        core.analysis = ccf_analysis(maxOrder=2)
        path = tmp_path / "w.xlsx"

        assert excel_events.export_xlsx(core, str(path), 3) == (True, None)

        sheet = openpyxl.load_workbook(path)["Events"]
        calc = excel_events.EVENT_HEADERS.index("Calculated probability")
        by_id = {row[0].value: row[calc] for row in sheet.iter_rows(min_row=2)}
        for gate in ("G1", "X"):
            cell = by_id[gate]
            assert isinstance(cell.value, float) and cell.value > 0
            assert "MCUB, truncated" in cell.number_format
            assert "order above 2" in cell.comment.text

    def test_an_untruncated_gate_value_stays_a_number(self, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        core = simple_core(ccf_x_tree())
        core.analysis = ccf_analysis()
        path = tmp_path / "w.xlsx"

        assert excel_events.export_xlsx(core, str(path), 3) == (True, None)

        sheet = openpyxl.load_workbook(path)["Events"]
        calc = excel_events.EVENT_HEADERS.index("Calculated probability")
        by_id = {row[0].value: row[calc] for row in sheet.iter_rows(min_row=2)}
        assert isinstance(by_id["G1"].value, float)
        assert "truncated" not in by_id["G1"].number_format


# ---- the warnings of a Monte Carlo run ----------------------------------------------------------


class TestStructureWarnings:
    def warnings(self):
        from fta_web import uncertainty

        core = simple_core(structure_tree())
        result = uncertainty.run(core.get_data(), core.analysis, n=50, seed=1)
        return [w for w in result["warnings"] if w["code"] in ("CYCLIC_LINK", "TRANSFER_MISSING")]

    def test_the_codes_come_from_a_real_run(self):
        assert {w["code"] for w in self.warnings()} == {"CYCLIC_LINK", "TRANSFER_MISSING"}

    def test_each_has_words_with_the_node_name(self):
        names = {"c": "Looper", "t": "Jump"}
        for warning in self.warnings():
            text = report_docx.warning_text("en", warning, names)
            assert "Warning " not in text and warning["code"] not in text
            assert names[warning["nodeId"]] in text

    def test_each_has_japanese_words_with_the_node_name(self):
        names = {"c": "Looper", "t": "Jump"}
        for warning in self.warnings():
            text = report_docx.warning_text("ja", warning, names)
            assert warning["code"] not in text and names[warning["nodeId"]] in text

    def test_the_transfer_loop_has_words(self):
        text = report_docx.warning_text("en", {"code": "TRANSFER_CYCLE", "nodeId": "t", "params": {}},
                                        {"t": "Jump"})

        assert "Jump" in text and "FALSE" in text

    def test_the_report_prints_them(self):
        for lang, needle in (("en", "Looper"), ("ja", "Looper")):
            text = paragraphs(simple_core(structure_tree()), ["uncertainty"], lang=lang,
                              extra={"runUncertainty": True, "uncertaintyN": 50})
            assert needle in text and "CYCLIC_LINK" not in text and "TRANSFER_MISSING" not in text

    def test_mc_prints_them_without_a_doubled_label(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, structure_tree()), "--n", "50")

        assert "warning: Link cycle at Looper" in out
        assert "warning: Transfer Jump has no valid target" in out
        assert "Warning " not in out


# ---- smaller faults of the first pass -------------------------------------------------------------


class TestSmallerFaults:
    def test_the_quantify_warning_names_the_file(self, tmp_path, capsys):
        walk = doc_file(tmp_path, plain_or(), name="walk.json")
        none = doc_file(tmp_path, seven_and(), name="none.json")

        code, _out, err = run(capsys, "quantify", walk, none, "--csv")

        assert code == 1
        warnings = [line for line in err.splitlines() if line.startswith("warning:")]
        assert len(warnings) == 1 and "none.json" in warnings[0]

    def test_the_ai_sentence_ends_with_one_full_stop(self):
        text = ai_bridge.analysis_section(seven_beside_small(), "FTA", None)

        assert "truncated" in text and ".." not in text

    def test_the_assumptions_do_not_say_the_cut_sets_failed_when_the_limits_dropped_them(self):
        text = paragraphs(simple_core(seven_and()), ["assumptions"])

        assert "could not be completed" not in text
        assert "limits" in text

    def test_the_assumptions_keep_the_failure_wording_for_a_failure(self):
        t = report_docx._tr("en")

        assert "could not be completed" in t("repeated.incomplete", list="x")
        assert "limits" in t("repeated.incomplete.limits", list="x")
        assert "限" in report_docx._tr("ja")("repeated.incomplete.limits", list="x")


# ---- the documents --------------------------------------------------------------------------------


def read(name):
    return (DOCS / name).read_text(encoding="utf-8")


class TestTheDocuments:
    def test_the_api_reference_does_not_state_the_old_fallback(self):
        text = read("API_REFERENCE.md")

        assert "Without an applied CCF group, `headline` is then the tree walk" not in text
        assert "is present whenever `headlineMethod` is `incomplete`" not in text
        assert "ccfIncompleteReason" in text

    def test_the_user_guide_has_no_stale_ccf_sentence(self):
        text = read("USER_GUIDE.md")

        assert "are not built in yet" not in text
        assert "unless the tree walk is exact" in text

    def test_the_xml_notes_say_only_some_gates_are_marked(self):
        for name in ("API_REFERENCE.md", "USER_GUIDE.md"):
            text = read(name)
            assert "keeps its tree-walk value" in text, name
        assert "Basic events keep their numbers" not in read("API_REFERENCE.md")
        assert "Basic events keep their numbers" not in read("USER_GUIDE.md")

    def test_the_guide_uses_the_printed_reason(self):
        assert "document limits" in read("USER_GUIDE.md")
