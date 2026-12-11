"""
External review of 1.9.2, finding C1: a silently wrong headline when the cut sets fail.

``cutsets.compute`` can raise (a voting gate over 20,000 combinations, the time
budget, a tree too deep for the recursion). ``engine.summary_with_cut_sets`` then
fell back to the tree walk even for a tree with repeated events or an XOR gate,
where the tree walk is wrong, and reported ``repeatedEvents: []``. The example
below showed 1.2078e-4 (tree walk) where the exact value is 1.0001e-2.

Now such a tree has no headline (``headlineMethod`` is ``incomplete``, with an
``incompleteReason``) in every consumer: the summary, the diagram's top box,
Validation, the report, the workbook, the what-if baseline and the command line.
A coherent tree without repeated events keeps its tree walk, which is exact.
The capped case (the summary's own cap cut the cut sets short) shows the MCUB
in the top box too, marked as an estimate, as the top bar does.
"""
import io
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fta_web import cutsets, diagram_dot, engine, excel_events, lint, report_docx, whatif  # noqa: E402
from fta_web.numfmt import format_prob  # noqa: E402
from fta_web.tests.support_1_7_3 import *  # noqa: E402,F401,F403


def voting(voters, k, q=1e-4, node_id="V"):
    """A k-of-n gate over ``voters`` fresh basic events."""
    return node(node_id, type="Gate", gateType="KOFN", k=k, logicGate="OR", probability=1.0,
                children=[node("%s%d" % (node_id.lower(), i), probability=q) for i in range(voters)])


def repeated_branch():
    """AND(OR(A, B), OR(C) with an OR-link to A): ``A`` is reached twice."""
    return node("g1", type="Gate", logicGate="AND", probability=1.0, children=[
        node("g2", type="Gate", logicGate="OR", probability=1.0, children=[
            node("A", probability=0.01), node("B", probability=0.001)]),
        node("g3", type="Gate", logicGate="OR", probability=1.0, links=[link("A")],
             children=[node("C", probability=0.001)]),
    ])


def example_tree(voters=25, k=5):
    """The review's example: a repeated event beside a 5-of-25 voting gate (53,130
    combinations, over the 20,000 limit, so the cut sets fail with ``kofn``)."""
    return node("root", type="Root", logicGate="OR", probability=1.0,
                children=[repeated_branch(), voting(voters, k)])


def walk_only_tree():
    """The same voting gate with no repeated event: the tree walk is exact."""
    return node("root", type="Root", logicGate="OR", probability=1.0,
                children=[node("a", probability=0.01), voting(25, 5)])


def fail_cut_sets(monkeypatch, reason, exc_type=None):
    def boom(*args, **kwargs):
        if exc_type is not None:
            raise exc_type("deep")
        raise cutsets.CutsetError(reason, "cut sets failed (%s)" % reason)
    monkeypatch.setattr(cutsets, "compute", boom)


def deep_chain(depth, with_link=True):
    """A chain of ``depth`` OR gates over the repeated event ``A`` (a link at the top)."""
    top = node("L0", type="Gate", logicGate="OR", probability=1.0,
               children=[node("A", probability=0.01), node("B", probability=0.01)])
    for i in range(1, depth):
        top = node("L%d" % i, type="Gate", logicGate="OR", probability=1.0,
                   children=[top, node("e%d" % i, probability=0.001)])
    if not with_link:
        return top
    return node("root", type="Root", logicGate="AND", probability=1.0,
                children=[top, node("X", probability=0.5, links=[link("A")])])


def summary_of(tree):
    return engine.summary(tree, None)


def root_block(dot, name="root"):
    """The DOT statement of node ``name``, as text."""
    import re
    match = re.search(r"(?ms)^  %s \[.*?\];\n" % re.escape(name), dot)
    assert match, "no node %r in the DOT" % name
    return match.group(0)


class TestTheSummaryHasNoWrongNumber:
    def test_the_example_is_incomplete_not_the_tree_walk(self):
        s = summary_of(example_tree())

        assert s["headlineMethod"] == "incomplete"
        assert s["headline"] is None and s["mcub"] is None and s["rareEvent"] is None
        assert s["incompleteReason"] == "error"
        assert s["truncatedBy"] == ["error"] and s["truncated"] is True
        assert [e["id"] for e in s["repeatedEvents"]] == ["A"]
        # the tree walk stays, as its own labelled field (it is the wrong number: 1.2078e-4
        # against the exact 1.0001e-2)
        assert 1.2e-4 < s["treeWalk"] < 1.21e-4
        assert "ccfIncomplete" not in s  # not a CCF matter

    def test_a_timeout_is_incomplete_and_says_time(self, monkeypatch):
        fail_cut_sets(monkeypatch, "time")

        s = summary_of(node("root", type="Root", logicGate="OR", probability=1.0,
                            children=[repeated_branch(), node("z", probability=0.2)]))

        assert s["headlineMethod"] == "incomplete" and s["headline"] is None
        assert s["incompleteReason"] == "time"
        assert s["truncatedBy"] == ["time"] and s["capped"] is True
        assert [e["id"] for e in s["repeatedEvents"]] == ["A"]

    def test_a_xor_tree_is_incomplete_too(self, monkeypatch):
        fail_cut_sets(monkeypatch, "kofn")
        tree = node("root", type="Root", logicGate="OR", probability=1.0, gateType="XOR", children=[
            node("a", probability=0.1), node("b", probability=0.2)])

        s = summary_of(tree)

        assert s["nonCoherent"] is True
        assert s["headlineMethod"] == "incomplete" and s["headline"] is None

    @pytest.mark.parametrize("with_link", [True, False])
    def test_a_tree_too_deep_for_the_recursion(self, monkeypatch, with_link):
        """The cut sets raise RecursionError. With a link the tree walk is wrong: no number.
        Without any link, repeated event or XOR the tree walk is exact: it stays."""
        fail_cut_sets(monkeypatch, None, exc_type=RecursionError)

        s = summary_of(deep_chain(40, with_link))

        if with_link:
            assert s["headlineMethod"] == "incomplete" and s["headline"] is None
            assert s["incompleteReason"] == "error"
        else:
            assert s["headlineMethod"] == "treeWalk"
            assert s["headline"] == s["treeWalk"]
            assert "incompleteReason" not in s

    def test_a_really_deep_tree_never_reports_a_bare_tree_walk(self):
        """No monkeypatch: a 1500-level chain over a repeated event."""
        s = summary_of(deep_chain(1500))

        assert s["headlineMethod"] == "incomplete"
        assert s["headline"] is None

    def test_a_coherent_tree_without_repeated_events_keeps_the_tree_walk(self):
        s = summary_of(walk_only_tree())

        assert s["headlineMethod"] == "treeWalk"
        assert s["headline"] == s["treeWalk"] and s["headline"] is not None
        assert s["repeatedEvents"] == [] and s["nonCoherent"] is False
        assert s["truncatedBy"] == ["error"] and "incompleteReason" not in s

    def test_the_summary_of_a_tree_the_cut_sets_can_do_is_unchanged(self):
        s = summary_of(example_tree(voters=8, k=3))  # 56 combinations

        assert s["headlineMethod"] == "mcub" and s["headline"] == s["mcub"]
        assert "incompleteReason" not in s


class TestTheCappedCase:
    @pytest.fixture
    def capped_tree(self, monkeypatch):
        monkeypatch.setitem(engine.SUMMARY_LIMITS, "maxCount", 2)
        return example_tree(voters=6, k=3)

    def test_the_summary_is_a_capped_mcub(self, capped_tree):
        s = summary_of(capped_tree)

        assert s["headlineMethod"] == "mcub" and s["capped"] is True
        assert s["headline"] == s["mcub"] and s["headline"] is not None

    def test_the_top_box_shows_the_same_mcub_marked_capped(self, capped_tree):
        """Was: root_headline returned None for a capped summary, so the top bar showed
        the MCUB and the diagram's top box the unlabelled tree walk."""
        core = simple_core(capped_tree)
        head = engine.diagram_headline(core.get_data(), core.analysis, core.mode)
        summary = engine.summary(core.get_data(), core.analysis)

        assert head["method"] == "mcub" and head["capped"] is True
        assert head["value"] == summary["headline"]

        dot, _ids, root_head = diagram_dot.document_dot(core, style="compact", sig_figs=3)
        assert root_head == head
        top = root_block(dot)
        assert "MCUB, capped" in top
        assert format_prob(head["value"], 3) in top


class TestEveryConsumerAgrees:
    @pytest.fixture
    def core(self):
        return simple_core(example_tree())

    def wrong(self, core):
        return format_prob(engine.summary(core.get_data(), core.analysis)["treeWalk"], 3)

    def test_the_diagram_top_box(self, core):
        head = engine.diagram_headline(core.get_data(), core.analysis, core.mode)

        assert head["method"] == "incomplete" and head["reason"] == "error"
        assert "value" not in head and head["treeWalk"] is not None

        dot, _ids, root_head = diagram_dot.document_dot(core, style="compact", sig_figs=3)
        assert root_head == head
        top = root_block(dot)
        assert diagram_dot.INCOMPLETE_NA in top
        assert self.wrong(core) not in top  # never the bare tree-walk number on the top box

    @pytest.mark.parametrize("style", ["compact", "symbols", "boxes"])
    def test_every_style_of_top_box(self, core, style):
        dot, _ids, _head = diagram_dot.document_dot(core, style=style, sig_figs=3)
        top = root_block(dot)

        assert diagram_dot.INCOMPLETE_NA in top and self.wrong(core) not in top

    def test_validation_reports_the_failed_cut_sets(self, core):
        signal = cutsets.truncation_signal(core.get_data(), core.analysis)

        assert signal == {"truncated": True, "truncatedBy": ["error"], "count": 0}
        issues = lint.run(core.get_data(), core.analysis, extra={"cutsets": signal})
        assert "CUTSETS_TRUNCATED" in [i["code"] for i in issues]

    def test_validation_stays_quiet_for_a_coherent_tree_without_repeated_events(self):
        core = simple_core(walk_only_tree())

        assert cutsets.truncation_signal(core.get_data(), core.analysis) is None

    def test_the_what_if_baseline_has_no_number(self, core):
        entry = whatif.build(core.get_data(), core.analysis, ("k",))
        out = whatif.evaluate(entry, [("A", 2.0)], False)

        assert entry.summary["headlineMethod"] == "incomplete"
        assert entry.cut_sets == []
        assert out["baseline"] is None and out["whatIf"] is None
        assert out["method"] == "incomplete" and out["note"] == "incomplete"

    @pytest.mark.parametrize("lang,needle", [
        ("en", "no top-event probability"),
        ("ja", "頂上事象の発生確率はありません"),
    ])
    def test_the_report(self, core, lang, needle):
        docx = pytest.importorskip("docx")
        png = io.BytesIO()
        pytest.importorskip("PIL.Image").new("RGB", (8, 8), "white").save(png, "PNG")
        options = {"sections": ["headline", "assumptions", "diagram"], "lang": lang,
                   "diagramPng": png.getvalue()}

        data = report_docx.collect_report_data(core, [], options)
        document = docx.Document(io.BytesIO(report_docx.build_report(data, options)))
        paragraphs = [p.text for p in document.paragraphs]
        text = "\n".join(paragraphs)

        assert needle.lower() in text.lower()
        walk = self.wrong(core)
        # the tree-walk value appears only beside its label, never as the headline
        assert [p for p in paragraphs if walk in p and p.strip().startswith(walk)] == []
        assert "MCUB (" not in text.split("\n", 1)[0]

    def test_the_report_headline_line(self, core):
        docx = pytest.importorskip("docx")
        options = {"sections": ["headline"], "lang": "en"}

        data = report_docx.collect_report_data(core, [], options)
        document = docx.Document(io.BytesIO(report_docx.build_report(data, options)))
        text = "\n".join(p.text for p in document.paragraphs)

        assert "[incomplete, no number]" in text
        assert "Tree walk value: %s" % self.wrong(core) in text

    def test_the_workbook(self, core, tmp_path):
        openpyxl = pytest.importorskip("openpyxl")
        path = tmp_path / "w.xlsx"

        assert excel_events.export_xlsx(core, str(path), 3) == (True, None)
        book = openpyxl.load_workbook(path)

        events = book["Events"]
        headers = [c.value for c in events[1]]
        calc = headers.index("Calculated probability")
        assert events[2][calc].value == excel_events.INCOMPLETE_TEXT
        assert "incomplete" in events[2][calc].comment.text or "could not be completed" in events[2][calc].comment.text
        rows = {row[0].value: row for row in book["Analysis"].iter_rows()}
        assert rows["Top event (headline)"][1].value in (None, "")
        assert rows["Top event (headline)"][2].value.startswith("method: incomplete")
        assert "not the top-event probability" in rows["Tree walk"][2].value
        everything = [c.value for sheet in book.worksheets for row in sheet.iter_rows() for c in row
                      if isinstance(c.value, str)]
        assert not any(value.strip() == self.wrong(core) for value in everything)


class TestTheCommandLine:
    def test_quantify_prints_no_number_and_the_reason(self):
        from fta_web import cli

        core = simple_core(example_tree())
        summary = engine.summary(core.get_data(), core.analysis)
        entry = {"file": "x.json", "mode": "FTA", "title": "t",
                 "results": {"summary": summary, "events": []}}

        text = cli.human_block(entry, "quantify", [], 3)

        assert "(incomplete)" in text
        assert "No top-event probability" in text and "(error)" in text


class TestTheCatalogsHaveBothLanguages:
    def test_the_new_keys_exist_in_english_and_japanese(self):
        keys = ["headline.incomplete", "headline.incomplete.walk", "headline.incomplete.reason.time",
                "headline.incomplete.reason.error"]
        shell = (STATIC / "i18n" / "shell17.js").read_text(encoding="utf-8")
        diagram = (STATIC / "i18n" / "diagram.js").read_text(encoding="utf-8")
        main = (STATIC / "main.js").read_text(encoding="utf-8")

        for key in keys:
            assert shell.count("'%s':" % key) == 2, key
        for key in ("diagram17.rootCapped", "diagram17.rootIncomplete"):
            assert diagram.count("'%s':" % key) == 2, key
        for key in ("details.calcCapped", "details.calcCappedTitle", "details.calcIncomplete",
                    "details.calcIncompleteTitle"):
            assert main.count("'%s':" % key) == 2, key
