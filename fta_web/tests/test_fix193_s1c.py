"""A Monte Carlo run decides "no cut set left" from the number of cut sets it sampled, not from a
value of 0: a kept cut set of probability 0 is still a cut set."""
import pytest

from fta_web import engine, uncertainty
from fta_web.tests.support_1_7_3 import link, node
from fta_web.tests.test_fix193_p1 import doc_file, run

LIMITS = {"cutsets": {"maxOrder": 4, "cutoff": 0}}


def zero_beside_five_and():
    """An OR of a five-event AND (its last event repeated through a link, so the headline is the
    MCUB) and an event z of probability 0. With order limit 4 and cutoff 0 only z is left."""
    kids = [node("f%d" % i, probability=0.5) for i in range(1, 5)]
    kids.append(node("f5", probability=0.5, links=[link("f1", "AND")]))
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("big", type="Gate", logicGate="AND", probability=1.0, children=kids),
        node("z", probability=0.0)])


def test_a_kept_set_of_probability_zero_is_not_none_left():
    result = uncertainty.run(zero_beside_five_and(), LIMITS, n=50, seed=1)

    assert result["cutsetsTruncated"]
    assert result["cutsetsKept"] == 1
    assert result["pointEstimate"] == 0
    assert engine.mc_none_left(result) is None


def test_the_command_line_does_not_say_every_cut_set_was_left_out(tmp_path, capsys):
    import json
    path = tmp_path / "z.json"
    path.write_text(json.dumps({"title": "z", "date": "2026-12-24", "mode": "FTA",
                                "tree": zero_beside_five_and(), "analysis": LIMITS}),
                    encoding="utf-8")

    _code, out, _err = run(capsys, "mc", str(path), "--n", "50")

    assert "Every cut set was left out" not in out


def walk_and_seven():
    """An AND of seven events without a repeated event: the headline is the exact tree walk and
    the default order limit leaves no cut set."""
    return node("root", type="Root", logicGate="AND", probability=1.0,
                children=[node("p%d" % i, probability=0.5) for i in range(7)])


def walk_or_with_zero():
    """An exact tree-walk document whose limits (with cutoff 0) keep one cut set, of probability 0."""
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("big", type="Gate", logicGate="AND", probability=1.0,
             children=[node("p%d" % i, probability=0.5) for i in range(7)]),
        node("z", probability=0.0)])


ZERO_KEPT = {"cutsets": {"cutoff": 0}}


class TestSecondaryLinesOfAnExactHeadline:
    """No cut set within the limits: the bounds computed from them are no results."""

    def test_the_summary_keeps_its_documented_values_when_no_cut_set_is_kept(self):
        summary = engine.summary(walk_and_seven(), None)

        assert summary["headlineMethod"] == "treeWalk" and summary["truncated"]
        assert summary["mcub"] == 0 and summary["rareEvent"] == 0
        assert engine.bounds_left_out(walk_and_seven(), None, summary)

    def test_a_kept_zero_set_is_not_taken_for_none_left(self):
        summary = engine.summary(walk_or_with_zero(), ZERO_KEPT)

        assert not engine.bounds_left_out(walk_or_with_zero(), ZERO_KEPT, summary)

    def test_the_json_keeps_the_values_of_the_summary(self, tmp_path, capsys):
        import json
        _code, out, _err = run(capsys, "quantify", doc_file(tmp_path, walk_and_seven()), "--json")

        summary = json.loads(out)[0]["results"]["summary"] if isinstance(json.loads(out), list) \
            else json.loads(out)["results"]["summary"]
        assert summary["mcub"] == 0 and "cutSetTotal" not in json.dumps(json.loads(out))

    def test_a_kept_set_of_probability_zero_keeps_its_bound(self):
        summary = engine.summary(walk_or_with_zero(), ZERO_KEPT)

        assert summary["headlineMethod"] == "treeWalk" and summary["truncated"]
        assert summary["mcub"] == 0 and summary["rareEvent"] == 0

    def test_the_command_line_leaves_the_bounds_out(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "quantify", doc_file(tmp_path, walk_and_seven()))

        assert "treeWalk" in out
        assert "mcub" not in out and "rareEvent" not in out

    def test_the_command_line_prints_a_bound_of_a_kept_zero_set(self, tmp_path, capsys):
        _code, out, _err = run(capsys, "quantify", doc_file(tmp_path, walk_or_with_zero(), analysis=ZERO_KEPT))

        assert "mcub" in out and "rareEvent" in out

    @pytest.mark.parametrize("lang, label", [("en", "MCUB value"), ("ja", "MCUB値")])
    def test_the_report_leaves_the_bound_out(self, lang, label):
        from fta_web.tests.support_1_7_3 import simple_core
        from fta_web.tests.test_fix193_p1 import paragraphs

        none_left = paragraphs(simple_core(walk_and_seven()), ["headline"], lang=lang)
        core = simple_core(walk_or_with_zero())
        core.analysis = ZERO_KEPT
        zero_kept = paragraphs(core, ["headline"], lang=lang)

        assert label not in none_left
        assert label + ": 0" in zero_kept


class TestOtherSurfacesLeaveTheEmptyBoundsOut:
    def test_the_text_for_the_ai_says_that_no_cut_set_is_within_the_limits(self):
        from fta_web import ai_bridge

        text = ai_bridge.analysis_section(walk_and_seven(), "FTA", None)
        kept = ai_bridge.analysis_section(walk_or_with_zero(), "FTA", ZERO_KEPT)

        assert "MCUB (min-cut upper bound) for comparison" not in text
        assert "Rare-event approximation" not in text
        assert "No cut set is within the document's limits" in text
        assert "the MCUB is from the sets kept" not in text
        assert "MCUB (min-cut upper bound) for comparison: 0" in kept

    def test_the_excel_sheet_leaves_the_bound_cells_blank(self):
        from fta_web import excel_events
        from fta_web.tests.support_1_7_3 import simple_core

        def cells(tree, analysis=None):
            core = simple_core(tree)
            if analysis:
                core.analysis = analysis
            return {row[0]: row[1] for row in excel_events.analysis_rows(core)}

        gone, kept = cells(walk_and_seven()), cells(walk_or_with_zero(), ZERO_KEPT)

        assert gone["MCUB"] in (None, "") and gone["Rare-event approximation"] in (None, "")
        assert kept["MCUB"] == 0 and kept["Rare-event approximation"] == 0
