"""A tree-walk document says only that no cut set is within the limits, the Events sheet column
holds the truncation mark, and a Monte Carlo run decides "no cut set left" from the number of cut
sets it kept.
"""
import json

import pytest

from fta_web import cli, engine, excel_events, uncertainty
from fta_web.tests.support_1_7_3 import link, node, simple_core
from fta_web.tests.test_fix193_p1 import (ccf_analysis, ccf_tree_some_left, doc_file, paragraphs,
                                          run, seven_and)

NO_VALUE_EN = "so there is no top-event value"
NO_VALUE_JA = "頂上事象の値はありません"
NEUTRAL_EN = "No cut set is within the document's limits (order above 6)."
NEUTRAL_JA = "文書の制限（次数 6 超）内のカットセットはありません。"


def walk_and():
    """An AND of seven events without a repeated event: the headline is the exact tree walk and
    the default order limit leaves no cut set."""
    return node("root", type="Root", logicGate="AND", probability=1.0,
                children=[node("p%d" % i, probability=0.5) for i in range(7)])


def walk_and_with(kind):
    """An AND of seven events whose headline is still the exact tree walk although the document
    has a link, a transfer or a stray field that a quick scan of the structure cannot clear."""
    tree = walk_and()
    kids = tree["children"]
    if kind == "house_link":
        kids.append(node("h", eventKind="house", houseState=True, probability=1.0))
        kids[6]["links"] = [link("h", "AND")]
    elif kind == "dangling_link":
        kids[6]["links"] = [link("nowhere", "AND")]
    elif kind == "leaf_xor":
        kids[6]["logicGate"] = "XOR"
    elif kind == "stale_transfer":
        kids[6]["transferTo"] = "p0"
    return tree


EXACT_KINDS = ["house_link", "dangling_link", "leaf_xor", "stale_transfer"]


class TestAnExactDocumentTheQuickScanCannotClear:
    @pytest.mark.parametrize("kind", EXACT_KINDS)
    @pytest.mark.parametrize("command", ["cutsets", "importance"])
    def test_the_command_line_stays_neutral(self, tmp_path, capsys, command, kind):
        doc = doc_file(tmp_path, walk_and_with(kind))
        code, quantified, _err = run(capsys, "quantify", doc)
        assert code == 0 and "treeWalk" in quantified

        _code, out, _err = run(capsys, command, doc)

        assert NEUTRAL_EN in out
        assert NO_VALUE_EN not in out

    @pytest.mark.parametrize("kind", EXACT_KINDS)
    @pytest.mark.parametrize("lang, needle, absent", [("en", NEUTRAL_EN, NO_VALUE_EN),
                                                      ("ja", NEUTRAL_JA, NO_VALUE_JA)])
    def test_the_report_stays_neutral(self, kind, lang, needle, absent):
        text = paragraphs(simple_core(walk_and_with(kind)), ["headline", "cutsets", "importance"],
                          lang=lang)

        assert text.count(needle) == 2
        assert absent not in text

    def test_a_real_repeated_event_still_says_none_left(self, tmp_path, capsys):
        tree = walk_and_with("house_link")
        tree["children"][5]["links"] = [link("p0", "AND")]
        _code, out, _err = run(capsys, "cutsets", doc_file(tmp_path, tree))

        assert "Every cut set was left out by the document's limits (order above 6)" in out


class TestATreeWalkDocumentWithNoCutSetWithinTheLimits:
    @pytest.mark.parametrize("command", ["cutsets", "importance"])
    def test_the_command_line_does_not_claim_there_is_no_value(self, tmp_path, capsys, command):
        _code, out, _err = run(capsys, command, doc_file(tmp_path, walk_and()))

        assert NEUTRAL_EN in out
        assert NO_VALUE_EN not in out

    def test_quantify_still_has_its_number(self, tmp_path, capsys):
        code, out, _err = run(capsys, "quantify", doc_file(tmp_path, walk_and()))

        assert code == 0 and "0.00781" in out

    @pytest.mark.parametrize("lang, needle, absent", [("en", NEUTRAL_EN, NO_VALUE_EN),
                                                      ("ja", NEUTRAL_JA, NO_VALUE_JA)])
    def test_the_report_sections_are_neutral(self, lang, needle, absent):
        text = paragraphs(simple_core(walk_and()), ["headline", "cutsets", "importance"],
                          lang=lang)

        assert text.count(needle) == 2
        assert absent not in text

    def test_a_document_with_a_repeated_event_keeps_the_none_left_text(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "cutsets", doc_file(tmp_path, seven_and()))

        assert "Every cut set was left out by the document's limits (order above 6)" in out
        assert NEUTRAL_EN not in out


class TestTheEventsSheetColumnHoldsTheMark:
    @pytest.mark.parametrize("sig_figs", [3, 4, 6])
    def test_the_calculated_column_is_wide_enough(self, tmp_path, sig_figs):
        openpyxl = pytest.importorskip("openpyxl")
        core = simple_core(ccf_tree_some_left())
        core.analysis = ccf_analysis(maxOrder=2)
        path = tmp_path / "w.xlsx"

        assert excel_events.export_xlsx(core, str(path), sig_figs) == (True, None)

        sheet = openpyxl.load_workbook(path)["Events"]
        letter = openpyxl.utils.get_column_letter(
            excel_events.EVENT_HEADERS.index("Calculated probability") + 1)
        shown = "1." + "0" * (sig_figs - 1) + "E-04 (MCUB, truncated)"
        assert sheet.column_dimensions[letter].width >= len(shown) + 1


class TestNoCutSetLeftIsDecidedFromTheCountKept:
    def test_a_kept_set_of_probability_zero_is_not_none_left(self):
        tree = node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("big", type="Gate", logicGate="AND", probability=1.0,
                 children=[node("f%d" % i, probability=0.5) for i in range(1, 8)]),
            node("z", probability=0.0), node("z2", probability=0.0, links=[link("z")])])
        result = uncertainty.run(tree, {"cutsets": {"cutoff": 0}}, n=50, seed=1)

        assert result["cutsetsTruncated"] and result["cutsetsKept"] == 2
        assert engine.mc_none_left(result) is None

    def test_no_set_kept_is_none_left(self):
        result = uncertainty.run(seven_and(), {}, n=50, seed=1)

        assert result["cutsetsKept"] == 0
        assert engine.mc_none_left(result) is not None


class TestTheMcJsonKeepsItsDocumentedKeys:
    def test_the_count_kept_stays_out_of_the_json(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, seven_and()), "--json", "--n", "50")

        assert "cutsetsKept" not in json.loads(out)["results"]

    def test_the_api_answer_carries_the_count(self):
        result = uncertainty.run(seven_and(), {}, n=50, seed=1)

        assert result["cutsetsKept"] == 0

    def test_the_api_reference_and_the_route_name_it(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        reference = (root / "docs" / "API_REFERENCE.md").read_text(encoding="utf-8")
        route = (root / "fta_web" / "routes" / "analysis.py").read_text(encoding="utf-8")
        assert "cutsetsKept" in reference and "cutsetsKept" in route


class TestTheMcJsonHasNoZeroHistogram:
    def test_the_histogram_is_empty_when_no_cut_set_is_left(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "mc", doc_file(tmp_path, seven_and()), "--json", "--n", "50")

        result = json.loads(out)["results"]
        assert result["pointEstimate"] is None
        assert result["histogram"] == {"edges": [], "counts": [], "logBins": False}

    def test_the_guide_says_so(self):
        from pathlib import Path
        guide = (Path(__file__).resolve().parents[2] / "docs" / "USER_GUIDE.md").read_text(
            encoding="utf-8")
        assert "the statistics are null" in guide and "histogram is empty" in guide
