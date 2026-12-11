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

    def test_the_second_review_keys_exist_in_english_and_japanese(self):
        shell = (STATIC / "i18n" / "shell17.js").read_text(encoding="utf-8")
        main = (STATIC / "main.js").read_text(encoding="utf-8")

        for key in ("headline.updating", "headline.unchecked", "headline.unchecked.walk"):
            assert shell.count("'%s':" % key) == 2, key
        for key in ("details.calcPending", "details.calcPendingTitle", "details.calcUnchecked",
                    "details.calcUncheckedTitle", "details.calcUpdating"):
            assert main.count("'%s':" % key) == 2, key

    def test_the_japanese_texts_say_the_calculation_failed_not_that_the_cut_sets_failed(self):
        """A cut set is a result, not an actor: "カットセットが失敗しました" read oddly."""
        shell = (STATIC / "i18n" / "shell17.js").read_text(encoding="utf-8")

        assert "カットセットが失敗" not in shell
        assert "カットセットの計算に失敗しました({reason})" in shell
        for name in ("main.js", "i18n/diagram.js", "i18n/shell17.js"):
            assert "カットセットが失敗" not in (STATIC / name).read_text(encoding="utf-8"), name


# ---------------------------------------------------------------------------------------
# Second review of C1
# ---------------------------------------------------------------------------------------


class TestADeepTreeNeverFailsTheDiagramLabel:
    def test_the_diagram_summary_of_a_chain_too_deep_to_copy_is_the_incomplete_record(self):
        """``copy.deepcopy`` of a chain of 260+ levels raises RecursionError; it was
        outside the try of ``diagram_summary`` although a label must never fail the diagram."""
        tree = deep_chain(1500)

        summary = engine.diagram_summary(tree, None, "FTA")
        head = engine.diagram_headline(tree, None, "FTA")

        assert summary is not None and summary["headlineMethod"] == "incomplete"
        assert head["method"] == "incomplete" and head["reason"] == "error"

    def test_a_summary_that_raises_on_a_tree_that_may_need_cut_sets_is_incomplete_not_the_tree_walk(
            self, monkeypatch):
        """Was: None, so the top box printed the bare (possibly wrong) tree walk."""
        def boom(*args, **kwargs):
            raise RuntimeError("the summary failed")
        monkeypatch.setattr(engine, "summary_with_cut_sets", boom)
        tree = node("root", type="Root", logicGate="OR", probability=1.0,
                    children=[repeated_branch(), node("raise-z", probability=0.2)])
        assert engine.may_need_cut_sets(tree) is True

        summary = engine.diagram_summary(tree, None, "FTA")
        head = engine.diagram_headline(tree, None, "FTA")

        assert summary["headlineMethod"] == "incomplete" and summary["incompleteReason"] == "error"
        assert head["method"] == "incomplete" and head["reason"] == "error" and "value" not in head
        core = simple_core(tree)
        dot, _ids, root_head = diagram_dot.document_dot(core, style="compact", sig_figs=3)
        assert root_head == head
        assert diagram_dot.INCOMPLETE_NA in root_block(dot, "root")

    def test_a_summary_that_raises_on_an_exact_tree_keeps_the_tree_walk(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("the summary failed")
        monkeypatch.setattr(engine, "summary_with_cut_sets", boom)
        tree = node("raise-exact", type="Root", logicGate="OR", probability=1.0,
                    children=[node("raise-a", probability=0.01), node("raise-b", probability=0.02)])
        assert engine.may_need_cut_sets(tree) is False

        assert engine.diagram_summary(tree, None, "FTA") is None
        assert engine.diagram_headline(tree, None, "FTA") is None

    def test_a_deep_chain_of_a_few_hundred_levels(self):
        head = engine.diagram_headline(deep_chain(300), None, "FTA")

        assert head is not None and head["method"] in ("incomplete", "mcub")


class TestATimeoutOnAnExactTreeWalkIsNotAnEstimate:
    def test_the_headline_is_the_tree_walk_and_is_not_capped(self, monkeypatch):
        fail_cut_sets(monkeypatch, "time")

        s = summary_of(walk_only_tree())

        assert s["headlineMethod"] == "treeWalk" and s["headline"] == s["treeWalk"]
        assert s["capped"] is False
        assert s["truncated"] is True and s["truncatedBy"] == ["time"]  # the cut-set list is unavailable

    def test_a_tree_that_is_not_exact_keeps_the_capped_flag(self, monkeypatch):
        fail_cut_sets(monkeypatch, "time")

        s = summary_of(example_tree())

        assert s["headlineMethod"] == "incomplete" and s["capped"] is True


class TestTheTextsFitBothCases:
    """The summary may be incomplete because the tree walk is wrong (repeated events,
    XOR) or because nothing could be computed (a tree too deep): never say only the first."""

    @pytest.fixture
    def core(self):
        return simple_core(example_tree())

    def test_the_validation_text_for_failed_cut_sets_says_either_direction(self, core):
        signal = cutsets.truncation_signal(core.get_data(), core.analysis)

        issue = [i for i in lint.run(core.get_data(), core.analysis, extra={"cutsets": signal})
                 if i["code"] == "CUTSETS_TRUNCATED"][0]

        assert "underestimated" not in issue["message"]
        assert "wrong, in either direction" in issue["message"] and "(error)" in issue["message"]
        assert issue["params"]["reason"] == "error"

    def test_a_timeout_says_the_same(self, monkeypatch, core):
        fail_cut_sets(monkeypatch, "time")
        signal = cutsets.truncation_signal(core.get_data(), core.analysis)

        issue = [i for i in lint.run(core.get_data(), core.analysis, extra={"cutsets": signal})
                 if i["code"] == "CUTSETS_TRUNCATED"][0]

        assert signal["truncatedBy"] == ["time"] and "(time)" in issue["message"]
        assert "either direction" in issue["message"]

    def test_a_limit_that_cut_the_list_short_still_says_underestimated(self, core):
        issue = [i for i in lint.run(core.get_data(), core.analysis, extra={"cutsets": {
            "truncated": True, "truncatedBy": ["order", "count"], "count": 3}})
                 if i["code"] == "CUTSETS_TRUNCATED"][0]

        assert issue["message"].endswith("results may be underestimated.")

    def test_the_command_line(self, core):
        from fta_web import cli

        entry = {"file": "x.json", "mode": "FTA", "title": "t", "results": {
            "summary": engine.summary(core.get_data(), core.analysis), "events": []}}

        text = cli.human_block(entry, "quantify", [], 3)

        assert "tree-walk value is not confirmed and may be wrong" in text
        assert "tree walk is wrong for this tree" not in text

    def test_the_workbook_notes(self):
        assert "not confirmed" in excel_events.INCOMPLETE_WALK_NOTE
        assert "is wrong for this tree" not in excel_events.INCOMPLETE_WALK_NOTE
        assert "not confirmed" in excel_events.root_comment({"method": "incomplete", "reason": "error"})

    @pytest.mark.parametrize("lang,needle,absent", [
        ("en", "not confirmed and may be wrong", "is wrong for this tree"),
        ("ja", "確認できないため誤っている可能性があります", "ツリー計算は正しくありません"),
    ])
    def test_the_report_texts(self, lang, needle, absent):
        for key in ("headline.incomplete", "diagram.rootIncomplete"):
            text = report_docx.L10N[lang][key]
            assert absent not in text, (lang, key)
        assert needle in report_docx.L10N[lang]["headline.incomplete"]
        assert "{w}" in report_docx.L10N[lang]["diagram.rootIncomplete"]
        assert "カットセットが失敗" not in report_docx.L10N["ja"]["headline.incomplete"]


# ---------------------------------------------------------------------------------------
# The browser's rules, run in node
# ---------------------------------------------------------------------------------------

import csv  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
MAIN_JS = STATIC / "main.js"


def _fn_source(name, is_async=False):
    """The source of the top-level function ``name`` of main.js."""
    source = MAIN_JS.read_text(encoding="utf-8")
    pattern = r"^%sfunction %s\(.*?\n\}" % ("async " if is_async else "", name)
    return re.search(pattern, source, re.S | re.M).group(0)


def _run(script):
    # The script goes in on stdin: a long one (a deep tree) would not fit a Windows command line.
    out = subprocess.run(["node", "--input-type=module"], input=script, capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=60).stdout
    return json.loads(out)


#: The tree on screen after an edit that added an OR-link to A (the review's example, in short):
#: a tree that may need cut sets.
LINKED_TREE = {"id": "r", "children": [
    {"id": "g1", "children": [{"id": "A"}, {"id": "B"}]},
    {"id": "g2", "children": [{"id": "C"}], "links": [{"target_id": "A", "relation": "OR"}]}]}
#: ... and a tree whose tree walk is exact.
EXACT_TREE = {"id": "r", "children": [{"id": "A"}, {"id": "B"}]}


def _shell_stubs(ccf_groups=0, ccf_info=None, eta=False):
    """What main.js's rootHeadline() and currentTreeMayNeedCutSets() read: the real copy of
    the server's rule, with stand-ins for the CCF state."""
    return (
        "const ccfGroupsStored = () => new Array(%d).fill({});\n" % ccf_groups
        # (an answer of GET /api/ccf/groups for the very tree and analysis on screen, or none)
        + "const info = %s;\n" % json.dumps(ccf_info)
        + "let ccfInfo = info ? Object.assign({}, info, {tree: store.state.tree, analysis: store.state.analysis}) : null;\n"
        + "const isEtaMode = () => %s;\n" % ("true" if eta else "false")
        + "".join(_fn_source(name) + "\n" for name in (
            "treeMayNeedCutSets", "currentTreeMayNeedCutSets", "headlineIsCurrent", "ccfInfoIsCurrent",
            "rootMayShowTreeWalk"))
    )


def _root_headline(headline, same_tree=True, current=LINKED_TREE, ccf_groups=0, ccf_info=None, eta=False):
    """rootHeadline() with the tree ``current`` on screen, for a headline computed for that very tree
    (``same_tree``) or for an earlier one (an edit or another file was opened)."""
    script = (
        "const treeA = {id: 'r'}; const treeB = %s;\n" % json.dumps(current)
        + "const store = {state: {tree: treeB}};\n"
        + "const headline = %s ? Object.assign({}, %s, {tree: %s}) : null;\n"
        % ("true" if headline is not None else "false", json.dumps(headline), "treeB" if same_tree else "treeA")
        + _shell_stubs(ccf_groups, ccf_info, eta)
        + _fn_source("rootHeadline")
        + "\nconsole.log(JSON.stringify(rootHeadline()));\n"
    )
    return _run(script)


@needs_node
class TestTheRootNeverShowsABareNumberWhileTheAnswerIsMissing:
    """main.js rootHeadline(), the rule behind Node Details of the root."""

    def test_before_the_first_answer_there_is_no_number(self):
        assert _root_headline({"method": "pending", "value": None}) == {
            "value": None, "pending": True, "unchecked": False}

    def test_after_a_failed_request_there_is_no_number(self):
        assert _root_headline({"method": "unchecked", "value": None, "walk": 0.1}) == {
            "value": None, "pending": False, "unchecked": True}

    def test_an_incomplete_headline_stays_incomplete_after_an_edit_marked_updating(self):
        head = {"method": "incomplete", "value": None, "incompleteReason": "error"}

        assert _root_headline(head, same_tree=True) == {"value": None, "incomplete": True, "updating": False}
        assert _root_headline(head, same_tree=False) == {"value": None, "incomplete": True, "updating": True}

    def test_an_mcub_headline_stays_mcub_after_an_edit_marked_updating_without_the_old_number(self):
        head = {"method": "mcub", "value": 0.0684}

        assert _root_headline(head, same_tree=True) == {"value": 0.0684, "capped": False}
        assert _root_headline(head, same_tree=False) == {"value": None, "capped": False, "updating": True}
        assert _root_headline(dict(head, capped=True), same_tree=False) == {
            "value": None, "capped": True, "updating": True}

    def test_an_exact_tree_walk_of_this_tree_keeps_showing_the_number(self):
        assert _root_headline({"method": "treeWalk", "value": 0.28}, same_tree=True) is None
        assert _root_headline({"method": "treeWalk", "value": 0.28}, same_tree=True, current=LINKED_TREE) is None

    def test_an_exact_tree_walk_of_an_earlier_tree_is_judged_by_the_tree_on_screen(self):
        """The review's last gap: the answer on screen was an exact tree walk, then an edit
        added a link (or another file was opened). The tree walk of the tree now on screen is
        wrong, so the root must not print it: no number, marked as pending. If the tree on
        screen is still exact, its tree walk shows at once."""
        head = {"method": "treeWalk", "value": 0.28}

        assert _root_headline(head, same_tree=False, current=LINKED_TREE) == {
            "value": None, "pending": True, "unchecked": False}
        assert _root_headline(head, same_tree=False, current=EXACT_TREE) is None

    @pytest.mark.parametrize("head", [
        {"method": "mcub", "value": 0.0684}, {"method": "mcub", "value": 0.0684, "capped": True},
        {"method": "incomplete", "value": None, "incompleteReason": "error"}])
    def test_an_earlier_answer_of_any_kind_gives_way_to_a_tree_that_is_exact_now(self, head):
        assert _root_headline(head, same_tree=False, current=EXACT_TREE) is None

    def test_an_event_tree_headline_is_never_pending(self):
        head = {"method": "treeWalk", "value": 0.28, "eta": True}

        assert _root_headline(head, same_tree=False, current=LINKED_TREE, eta=True) is None
        # ... but an event-tree headline left over after switching to a fault tree is judged like any other
        assert _root_headline(head, same_tree=False, current=LINKED_TREE) == {
            "value": None, "pending": True, "unchecked": False}

    def test_a_ccf_group_that_may_be_applied_counts_as_needing_cut_sets(self):
        head = {"method": "treeWalk", "value": 0.28}
        pending = {"value": None, "pending": True, "unchecked": False}

        # one group stored, the server has not said yet whether it applies: wait
        assert _root_headline(head, same_tree=False, current=EXACT_TREE, ccf_groups=1) == pending
        # the server said, for this very tree: nothing is applied -> exact
        none_applied = {"applied": [], "notApplied": [{"id": "g1"}]}
        assert _root_headline(head, same_tree=False, current=EXACT_TREE, ccf_groups=1,
                              ccf_info=none_applied) is None
        applied = {"applied": [{"id": "g1"}], "notApplied": []}
        assert _root_headline(head, same_tree=False, current=EXACT_TREE, ccf_groups=1,
                              ccf_info=applied) == pending

    def test_no_headline_and_a_ccf_flag_are_no_reason_to_show_the_number(self):
        """Was: null (the number stays) for all three, on the theory that ccfGate() covers the
        root. It does not once the headline is stale or the group is gone: the review's last gap."""
        pending = {"value": None, "pending": True, "unchecked": False}

        assert _root_headline(None) == pending
        assert _root_headline(None, current=EXACT_TREE) is None
        # fresh: the CCF answer shows its own display (ccfGate may replace it by the gate value)
        assert _root_headline({"method": "mcub", "value": 0.1, "ccfApplied": 1}) == {
            "value": 0.1, "capped": False}
        assert _root_headline({"method": "incomplete", "ccfIncomplete": True, "value": None}) == {
            "value": None, "incomplete": True, "updating": False}
        # stale: no number, and none of the old document's wording
        assert _root_headline({"method": "mcub", "value": 0.1, "ccfApplied": 1}, same_tree=False) == pending
        assert _root_headline({"method": "incomplete", "ccfIncomplete": True, "value": None},
                              same_tree=False) == pending


def _plain(node_id, children=None, **extra):
    out = {"id": node_id, "children": children or []}
    out.update(extra)
    return out


def _chain(depth, link=False):
    top = _plain("e0", links=[{"target_id": "x"}] if link else [])
    for i in range(1, depth):
        top = _plain("e%d" % i, [top])
    return top


#: Trees fed to engine.may_need_cut_sets and to its copy in main.js; the answers must agree.
MAY_NEED_TREES = [
    None, {}, [], "x", 5, _plain("r"),
    _plain("r", [_plain("a"), _plain("b", [_plain("c")])]),
    # an id used twice: beside each other, deep, as a number and as a string
    _plain("r", [_plain("a"), _plain("a")]),
    _plain("r", [_plain("g", [_plain("a")]), _plain("h", [_plain("i", [_plain("a")])])]),
    _plain("r", [_plain("r")]),
    _plain("r", [_plain(1), _plain("1")]),
    _plain("r", [{"children": []}, {"children": []}]),  # no id at all, twice
    # links: a list, an empty list, an empty/non-empty object, a string, 0
    _plain("r", [_plain("a", links=[{"target_id": "b", "relation": "OR"}]), _plain("b")]),
    _plain("r", [_plain("a", links=[]), _plain("b")]),
    _plain("r", [_plain("a", links={}), _plain("b")]),
    _plain("r", [_plain("a", links={"x": 1}), _plain("b")]),
    _plain("r", [_plain("a", links="x"), _plain("b")]),
    _plain("r", [_plain("a", links=0), _plain("b")]),
    _plain("r", [_plain("a", links=None), _plain("b")]),
    # XOR and TRANSFER in either gate field, with case and blanks
    _plain("r", [_plain("a"), _plain("b")], gateType="XOR"),
    _plain("r", [_plain("a"), _plain("b")], logicGate="XOR"),
    _plain("r", [_plain("a"), _plain("b")], logicGate=" xor "),
    _plain("r", [_plain("g", [_plain("a")], gateType="Transfer"), _plain("b")]),
    _plain("r", [_plain("a"), _plain("b")], gateType="TRANSFER", logicGate="OR"),
    _plain("r", [_plain("a"), _plain("b")], gateType="KOFN", logicGate="OR", k=1),
    _plain("r", [_plain("a"), _plain("b")], gateType="", logicGate="AND"),
    _plain("r", [_plain("a"), _plain("b")], gateType=None, logicGate=None),
    _plain("r", [_plain("a"), _plain("b")], gateType=0, logicGate=[]),
    _plain("r", [_plain("a"), _plain("b")], gateType="XORX"),
    # characters Python's str.strip() removes and JS trim() does not (the server says XOR), and the
    # one JS trim() removes and Python does not (the server says no XOR)
    _plain("r", [_plain("a"), _plain("b")], gateType="XOR\u001f"),
    _plain("r", [_plain("a"), _plain("b")], gateType="\u0085XOR"),
    _plain("r", [_plain("a"), _plain("b")], logicGate="\u001c\u001dtransfer\u001e"),
    _plain("r", [_plain("a"), _plain("b")], gateType=chr(0x3000) + "XOR" + chr(0x2003) + chr(0xA0)),
    _plain("r", [_plain("a"), _plain("b")], gateType=chr(0xFEFF) + "XOR"),
    _plain("r", [_plain("a"), _plain("b")], gateType=chr(0x180E) + "XOR"),
    # transferTo: set, empty, null, 0
    _plain("r", [_plain("a", transferTo="other"), _plain("b")]),
    _plain("r", [_plain("a", transferTo=""), _plain("b")]),
    _plain("r", [_plain("a", transferTo=None), _plain("b")]),
    _plain("r", [_plain("a", transferTo=0), _plain("b")]),
    # children that are not nodes, or not a list
    _plain("r", [None, "x", 3, [], _plain("a")]),
    _plain("r", [None, "x", _plain("a"), _plain("a")]),
    {"id": "r", "children": "ab"}, {"id": "r", "children": {"a": 1}}, {"id": "r", "children": None},
    # deep chains: exact, and with a link at the bottom
    _chain(400), _chain(400, link=True),
]


@needs_node
class TestTheClientRuleIsTheServers:
    """main.js treeMayNeedCutSets() is a copy of engine.may_need_cut_sets(): the same trees go
    through both and the answers are compared."""

    def test_the_same_trees_give_the_same_answers(self):
        script = (
            _fn_source("treeMayNeedCutSets")
            + "\nconst trees = %s;\n" % json.dumps(MAY_NEED_TREES)
            + "console.log(JSON.stringify(trees.map((t) => [treeMayNeedCutSets(t, false), treeMayNeedCutSets(t, true)])));\n"
        )

        client = _run(script)

        server = [engine.may_need_cut_sets(tree) for tree in MAY_NEED_TREES]
        assert [c[0] for c in client] == server
        assert all(c[1] is True for c in client)
        assert True in server and False in server  # the list covers both answers

    def test_an_applied_ccf_group_makes_both_answer_true(self):
        tree = _plain("root", [_plain("G1", [_plain("A", probability=1e-3), _plain("B", probability=1e-3)],
                                      logicGate="AND", probability=1.0), _plain("C", probability=0.0)],
                      logicGate="OR", probability=1.0, type="Root")
        group = {"id": "g1", "name": "Feed pumps", "model": "beta", "beta": 0.1, "alpha": None,
                 "testing": None, "members": ["A", "B"], "source": "test"}
        tree = _with_basics(tree)

        assert engine.may_need_cut_sets(tree) is False
        assert engine.may_need_cut_sets(tree, {"ccfGroups": [group]}) is True
        # a group that is not applied (a beta that is no number) changes nothing
        assert engine.may_need_cut_sets(tree, {"ccfGroups": [dict(group, beta="abc")]}) is False
        script = (
            _fn_source("treeMayNeedCutSets")
            + "\nconst tree = %s;\n" % json.dumps(tree)
            + "console.log(JSON.stringify([treeMayNeedCutSets(tree, false), treeMayNeedCutSets(tree, true)]));\n"
        )
        assert _run(script) == [False, True]


def _with_basics(tree):
    """``tree`` with the fields a real node has (name, type, notes, links)."""
    import copy
    out = copy.deepcopy(tree)
    stack = [out]
    while stack:
        n = stack.pop()
        n.setdefault("name", n["id"])
        n.setdefault("type", "Event")
        n.setdefault("notes", "")
        n.setdefault("links", [])
        n.setdefault("logicGate", "OR")
        stack.extend(n["children"])
    return out


def _headline_script(headline, sig="3"):
    """renderHeadline and renderHeadlineCcf of main.js over a stand-in DOM."""
    source = MAIN_JS.read_text(encoding="utf-8")
    ccf_keys = re.search(r"^const CCF_REASON_KEYS = .*?;$", source, re.M).group(0)
    return (
        "function el() { const e = {textContent: '', title: '', hidden: false, previousElementSibling: null,"
        " classList: {contains: () => false}, removeAttribute() { this.title = ''; }, setAttribute() {},"
        " children: {}, querySelector(s) { return this.children[s] || (this.children[s] = el()); }};"
        " return e; }\n"
        "const dom = {};\n"
        "const $ = (s) => dom[s] || (dom[s] = el());\n"
        "const t = (k, p) => k + (p ? '|' + JSON.stringify(p) : '');\n"
        "const formatProb = (v) => 'P(' + v + ')';\n"
        "const getSigFigs = () => %s; const advanced = true; const language = 'en';\n" % sig
        + "let ccfInfo = null; const headline = %s;\n" % json.dumps(headline)
        + ccf_keys + "\n"
        + _fn_source("renderHeadline") + "\n" + _fn_source("renderHeadlineCcf") + "\n"
        + "renderHeadline();\n"
        "console.log(JSON.stringify({value: $('#headline-value').textContent, badgeHidden: $('#headline-badge').hidden,"
        " ccf: $('#headline-ccf').textContent, ccfHidden: $('#headline-ccf').hidden,"
        " walkHidden: $('#headline-walk').hidden,"
        " walkLabel: $('#headline-walk').querySelector('.headline__walk-label').textContent,"
        " walkValue: $('#headline-walk').querySelector('.headline__walk-value').textContent,"
        " markerHidden: $('#headline-marker').hidden}));\n"
    )


@needs_node
class TestTheTopBarNeverShowsABareNumber:
    def test_before_the_first_answer_it_says_updating_with_no_number(self):
        out = _run(_headline_script({"method": "pending", "value": None}))

        assert out["value"] == "—" and out["ccf"] == "headline.updating" and not out["ccfHidden"]
        assert out["walkHidden"] is True and out["badgeHidden"] is True

    def test_after_a_failed_request_it_says_it_could_not_be_checked_and_marks_the_walk(self):
        out = _run(_headline_script({"method": "unchecked", "value": None, "walk": 0.00012}))

        assert out["value"] == "—"
        assert out["ccf"] == "headline.unchecked" and not out["ccfHidden"]
        assert out["walkHidden"] is False
        assert out["walkLabel"] == "headline.unchecked.walk" and out["walkValue"] == "P(0.00012)"

    def test_an_incomplete_answer_shows_the_reason_and_no_number(self):
        out = _run(_headline_script({"method": "incomplete", "value": None, "incompleteReason": "time",
                                     "walk": 0.00012, "capped": True, "truncated": True}))

        assert out["value"] == "—" and out["ccf"] == "headline.incomplete"
        assert "headline.incomplete.reason.time" in out["walkLabel"]
        assert out["markerHidden"] is True  # no "quick estimate" note beside it

    def test_an_exact_tree_walk_after_a_timeout_is_no_quick_estimate(self):
        out = _run(_headline_script({"method": "treeWalk", "value": 0.0101, "capped": False,
                                     "truncated": False}))

        assert out["value"] == "P(0.0101)" and out["markerHidden"] is True and out["ccfHidden"] is True


def _schedule_script(first, eta, state_tree="'T'"):
    return (
        "const calls = [];\n"
        "const store = {state: {tree: %s}};\n" % state_tree
        + "let headline = %s; let headlineTimer = null; const HEADLINE_DEBOUNCE_MS = 400;\n" % json.dumps(first)
        + "const window = {clearTimeout() {}, setTimeout() { return 1; }};\n"
        "const ccfEtaFields = () => ({});\n"
        + "const rootCalculated = () => 0.00012; const refreshHeadline = () => {};\n"
        "function setHeadline(h) { calls.push(h); headline = h; }\n"
        + _shell_stubs(eta=eta)
        + _fn_source("scheduleHeadline")
        + "\nscheduleHeadline();\nconsole.log(JSON.stringify(calls));\n"
    )


@needs_node
class TestTheHeadlineStatesInTheShell:
    def test_the_first_schedule_is_pending_not_the_tree_walk(self):
        calls = _run(_schedule_script(None, eta=False))

        assert len(calls) == 1 and calls[0]["method"] == "pending" and calls[0]["value"] is None

    def test_a_later_schedule_keeps_a_wait_that_is_already_pending(self):
        linked = json.dumps(LINKED_TREE)

        assert _run(_schedule_script({"method": "pending", "value": None}, eta=False, state_tree=linked)) == []

    def test_a_later_schedule_replaces_an_old_answer_without_a_number_too(self):
        """Was kept: the top bar went on showing "no number" with the PREVIOUS document's labelled
        tree walk (incomplete) or "could not be checked" beside it (unchecked). Now: updating."""
        linked = json.dumps(LINKED_TREE)
        for head in ({"method": "incomplete", "value": None, "walk": 0.3},
                     {"method": "incomplete", "value": None, "ccfIncomplete": True, "ccfApplied": 1},
                     {"method": "unchecked", "value": None, "walk": 0.3}, {"method": "no-such-method"}):
            calls = _run(_schedule_script(head, eta=False, state_tree=linked))

            assert len(calls) == 1, head
            assert calls[0]["method"] == "pending" and calls[0]["value"] is None, head
            assert "walk" not in calls[0], head

    def test_a_headline_that_is_already_current_is_left_alone(self):
        script = _schedule_script({"method": "incomplete", "value": None}, eta=False,
                                  state_tree=json.dumps(LINKED_TREE))
        script = script.replace("let headline = {", "let headline = {tree: store.state.tree, ", 1)

        assert _run(script) == []

    def test_after_an_edit_to_a_tree_that_may_need_cut_sets_the_old_number_is_replaced_by_updating(self):
        """The top bar never keeps the PREVIOUS tree's number while a new answer is pending."""
        linked = json.dumps(LINKED_TREE)
        for head in ({"method": "mcub", "value": 0.1, "alt": 0.2, "tree": "other"},
                     {"method": "mcub", "value": 0.1, "capped": True},
                     {"method": "treeWalk", "value": 0.28}):
            calls = _run(_schedule_script(head, eta=False, state_tree=linked))

            assert len(calls) == 1, head
            assert calls[0]["method"] == "pending" and calls[0]["value"] is None, head

    def test_after_an_edit_to_a_tree_that_is_exact_its_tree_walk_shows_at_once(self):
        exact = json.dumps(EXACT_TREE)
        for head in ({"method": "mcub", "value": 0.1}, {"method": "treeWalk", "value": 0.28},
                     {"method": "incomplete", "value": None}, {"method": "unchecked", "value": None}):
            calls = _run(_schedule_script(head, eta=False, state_tree=exact))

            assert len(calls) == 1, head
            assert calls[0]["method"] == "treeWalk" and calls[0]["value"] == 0.00012, head
            assert not calls[0].get("eta"), head

    def test_an_event_tree_shows_its_tree_walk_at_once(self):
        calls = _run(_schedule_script(None, eta=True))

        assert calls[0]["method"] == "treeWalk" and calls[0]["value"] == 0.00012

    def test_a_fault_tree_after_an_event_tree_is_pending_again(self):
        calls = _run(_schedule_script({"method": "treeWalk", "value": 0.3, "eta": True}, eta=False))

        assert calls[0]["method"] == "pending"

    def test_a_failed_summary_request_is_unchecked_not_a_tree_walk(self):
        script = (
            "const calls = [];\n"
            "const store = {state: {tree: {}}};\n"
            "let headline = null; let headlineTimer = null; let headlineSeq = 0; let sessionLost = false;\n"
            "const isEtaMode = () => false; const ccfEtaFields = () => ({});\n"
            "const rootCalculated = () => 0.00012;\n"
            "const api = {get: async () => { throw new Error('offline'); }};\n"
            "function setHeadline(h) { calls.push(h); headline = h; }\n"
            + _fn_source("refreshHeadline", is_async=True)
            + "\nawait refreshHeadline();\nconsole.log(JSON.stringify(calls));\n"
        )

        calls = _run(script)

        assert len(calls) == 1
        assert calls[0]["method"] == "unchecked" and calls[0]["value"] is None
        assert calls[0]["walk"] == 0.00012

    @pytest.mark.parametrize("edit_meanwhile, expected_calls", [(False, 1), (True, 0)])
    def test_an_answer_for_an_earlier_tree_never_reaches_the_screen(self, edit_meanwhile, expected_calls):
        """An edit lands while the request is out: the answer is for the tree before it. It must not
        be shown (as the old MCUB, unmarked) nor combined with the new tree's value."""
        script = (
            "const calls = [];\n"
            "const store = {state: {tree: {id: 'r'}, analysis: {}}};\n"
            "let headline = null; let headlineTimer = null; let headlineSeq = 0; let sessionLost = false;\n"
            "const isEtaMode = () => false; const ccfEtaFields = () => ({});\n"
            "const rootCalculated = () => 0.00012;\n"
            "const ccfHeadlineFields = () => ({});\n"
            "const api = {get: async () => {\n"
            "  if (%s) store.state = Object.assign({}, store.state, {tree: {id: 'r'}});\n"
            "  return {headlineMethod: 'mcub', headline: 0.0684, treeWalk: 0.03, repeatedEvents: [{id: 'A'}]};\n"
            "}};\n"
            "function setHeadline(h) { calls.push(h); headline = h; }\n" % ("true" if edit_meanwhile else "false")
            + _fn_source("refreshHeadline", is_async=True)
            + "\nawait refreshHeadline();\nconsole.log(JSON.stringify(calls));\n"
        )

        calls = _run(script)

        assert len(calls) == expected_calls
        if calls:
            assert calls[0]["method"] == "mcub" and calls[0]["value"] == 0.0684

    def test_the_source_reads_the_way_the_tests_above_assume(self):
        main = MAIN_JS.read_text(encoding="utf-8")
        details = (STATIC / "details.js").read_text(encoding="utf-8")

        assert "setHeadline({ value: rootCalculated(), method: 'treeWalk' });" not in main
        assert "'details.calc' + headKey" in details and "details.calcUpdating" in details
        assert "head.updating" in details and "noValue ? '—'" in details


# ---------------------------------------------------------------------------------------
# Review round 4: ONE default-deny rule, tested over the whole grid of states
# ---------------------------------------------------------------------------------------

#: The headline left over from the document before (method and flags, as refreshHeadline sets them).
GRID_PREVIOUS = {
    "none": None,
    "pending": {"method": "pending", "value": None},
    "treeWalk": {"method": "treeWalk", "value": 0.28},
    "treeWalkCcf": {"method": "treeWalk", "value": 0.28, "ccfApplied": 1, "ccfGates": {}},
    "mcub": {"method": "mcub", "value": 0.0684, "alt": 0.03},
    "mcubCapped": {"method": "mcub", "value": 0.0684, "capped": True},
    "mcubCcf": {"method": "mcub", "value": 0.05, "ccfApplied": 1,
                "ccfGates": {"r": {"method": "mcub", "value": 0.05}}},
    "incomplete": {"method": "incomplete", "value": None, "incompleteReason": "error", "walk": 0.3},
    "incompleteCcf": {"method": "incomplete", "value": None, "ccfIncomplete": True, "ccfApplied": 1,
                      "ccfReason": "time", "walk": 0.3, "ccfGates": {"r": {"method": "na"}}},
    "unchecked": {"method": "unchecked", "value": None, "walk": 0.3},
    "unknown": {"method": "added-later", "value": 0.4},
}
GRID_TREES = ("exact", "links", "applied", "stored")  # "applied"/"stored": one CCF group on an exact tree
GRID_INFO = ("none", "oldEmpty", "oldApplied", "current")  # GET /api/ccf/groups: for which tree it answered


def _grid_script():
    """The REAL root-display functions of main.js over every cell of the grid; the two lines of
    Node Details and of the tree row that read them are mirrored (checked against their sources)."""
    source = MAIN_JS.read_text(encoding="utf-8")
    ccf_keys = re.search(r"^const CCF_REASON_KEYS = .*?;$", source, re.M).group(0)
    names = ("treeMayNeedCutSets", "currentTreeMayNeedCutSets", "headlineIsCurrent", "ccfInfoIsCurrent",
             "rootMayShowTreeWalk", "rootHeadline", "scheduleHeadline", "ccfHeadlineFresh", "ccfGate",
             "ccfGatePending", "renderHeadline", "renderHeadlineCcf")
    prelude = (
        "function el() { const e = {textContent: '', title: '', hidden: false, previousElementSibling: null,"
        " classList: {contains: () => false}, removeAttribute() { this.title = ''; }, setAttribute() {},"
        " children: {}, querySelector(s) { return this.children[s] || (this.children[s] = el()); }};"
        " return e; }\n"
        "let dom = {};\n"
        "const $ = (s) => dom[s] || (dom[s] = el());\n"
        "const t = (k, p) => k + (p ? '|' + JSON.stringify(p) : '');\n"
        "const formatProb = (v) => 'P(' + v + ')'; const getSigFigs = () => 3;\n"
        "const advanced = true; const language = 'en';\n"
        "let store = {state: null}; let headline = null; let ccfInfo = null; let headlineTimer = null;\n"
        "let groups = []; const ccfGroupsStored = () => groups; const ccfReasonText = () => '';\n"
        "const HEADLINE_DEBOUNCE_MS = 400; const window = {clearTimeout() {}, setTimeout() { return 1; }};\n"
        "const isEtaMode = () => false; const ccfEtaFields = () => ({});\n"
        "const rootCalculated = () => 0.00012; const refreshHeadline = () => {};\n"
        "const ancestorsOfMembers = () => new Set(['r']);\n"
        "function setHeadline(next) { headline = next && typeof next === 'object' ? {...next} : null; renderHeadline(); }\n"
        + ccf_keys + "\n"
        + "".join(_fn_source(name) + "\n" for name in names)
    )
    cell = r"""
const LINKED = %s; const EXACT = %s; const PREVIOUS = %s;
const out = [];

// Node Details of the root (details.js): the number printed, then the CCF gate may replace it.
function detailsRoot() {
  const head = rootHeadline();
  const noValue = head && (head.value === null || head.value === undefined);
  let text = noValue ? '—' : head ? 'MCUB(' + head.value + ')' : 'WALK';
  let gated = false;
  const gate = ccfGate('r');
  if (gate) { text = gate.method === 'mcub' ? 'GATE(' + gate.value + ')' : 'NA'; gated = true; }
  else if (ccfGatePending('r')) { text = '—'; gated = true; }
  return {text, gated};
}
// The root row of the tree panel (tree.js buildItem): the CCF row text first, else the walk, marked or not.
function rootRow() {
  if (groups.length > 0) {
    const gate = ccfGate('r');
    if (gate) return {text: 'GATE', marked: false, gated: true};
    if (ccfGatePending('r')) return {text: '—', marked: false, gated: true};
  }
  return {text: 'WALK', marked: Boolean(rootHeadline()), gated: false};
}
function bar() {
  return {value: $('#headline-value').textContent, ccf: $('#headline-ccf').textContent,
    ccfHidden: $('#headline-ccf').hidden, walkHidden: $('#headline-walk').hidden};
}
function state() {
  return {plain: rootHeadline() === null, details: detailsRoot(), row: rootRow()};
}

for (const prevName of Object.keys(PREVIOUS)) {
  // false: computed for an earlier tree and analysis; true: for the tree and analysis on screen;
  // 'otherAnalysis': for the SAME tree object but another analysis (a CCF edit): stale as well.
  for (const variant of (PREVIOUS[prevName] ? [false, true, 'otherAnalysis'] : [false])) {
    const fresh = variant === true;
    for (const treeName of %s) {
      for (const infoName of %s) {
        const analysis = {id: 'now'}; const oldAnalysis = {id: 'before'};
        const tree = JSON.parse(JSON.stringify(treeName === 'links' ? LINKED : EXACT));
        const oldTree = {id: 'r'};
        store = {state: {tree, analysis}};
        groups = treeName === 'applied' || treeName === 'stored' ? [{id: 'g1'}] : [];
        const current = {tree, analysis, applied: treeName === 'applied' ? [{id: 'g1'}] : [],
          notApplied: treeName === 'stored' ? [{id: 'g1'}] : []};
        ccfInfo = infoName === 'none' ? null
          : infoName === 'oldEmpty' ? {tree: oldTree, analysis: oldAnalysis, applied: [], notApplied: []}
          : infoName === 'oldApplied' ? {tree: oldTree, analysis: oldAnalysis, applied: [{id: 'g1'}], notApplied: []}
          : current;
        headline = PREVIOUS[prevName]
          ? {...PREVIOUS[prevName], tree: fresh || variant === 'otherAnalysis' ? tree : oldTree,
             analysis: fresh ? analysis : oldAnalysis} : null;
        dom = {};
        renderHeadline();
        const barBefore = bar();
        const before = state();
        headlineTimer = null;
        scheduleHeadline();   // what the page does when the document changes (a no-op for a current headline)
        dom = {}; renderHeadline();
        out.push({prev: prevName, fresh, variant, tree: treeName, info: infoName, barBefore, before,
          after: state(), bar: bar(), method: headline.method, afterFresh: headlineIsCurrent(),
          needsCuts: currentTreeMayNeedCutSets()});
      }
    }
  }
}
console.log(JSON.stringify(out));
""" % (json.dumps(LINKED_TREE), json.dumps(EXACT_TREE), json.dumps(GRID_PREVIOUS),
       json.dumps(list(GRID_TREES)), json.dumps(list(GRID_INFO)))
    return prelude + cell


def _grid_needs_cuts(tree, info):
    """The oracle: does the tree on screen need cut sets (the server's rule plus 'a group may apply')?"""
    if tree == "links":
        return True
    if tree == "applied":
        return True  # applied, or not yet known
    if tree == "stored":
        return info != "current"  # known not to apply only once the answer for this tree is in
    return False


def _grid_plain_allowed(prev, fresh, tree, info):
    """The oracle of the rule: a plain number only where it is positively known to be right."""
    flags = prev in ("treeWalkCcf", "mcubCcf", "incompleteCcf")
    if fresh and flags:
        return False
    if fresh and prev not in ("pending", "treeWalk"):
        # A fresh answer of the server that is not the tree walk (MCUB, incomplete, unchecked, a
        # method added later) wins over the client's scan, even where the scan says "exact".
        return False
    if not _grid_needs_cuts(tree, info):
        return True  # (a) the tree walk is exact
    applied_known = info == "current" and tree == "applied"
    return bool(fresh and prev == "treeWalk" and not applied_known)  # (b)


@pytest.fixture(scope="module")
def cells():
    return _run(_grid_script())


@needs_node
class TestTheWholeGridOfStatesNeverShowsABareNumber:
    """previous headline x stale/fresh x current tree x CCF status: the real functions of main.js decide;
    the only cells with a plain root number are 'the tree on screen is exact' and 'the headline for it
    is fresh and says the tree walk'."""

    def test_the_grid_has_every_cell(self, cells):
        expected = (len(GRID_PREVIOUS) - 1) * 3 + 1  # stale, fresh, same tree with another analysis
        assert len(cells) == expected * len(GRID_TREES) * len(GRID_INFO) == 496
        assert {c["variant"] for c in cells} == {False, True, "otherAnalysis"}
        assert {c["info"] for c in cells} == set(GRID_INFO) and {c["tree"] for c in cells} == set(GRID_TREES)
        assert any(_grid_plain_allowed(c["prev"], c["fresh"], c["tree"], c["info"]) for c in cells)
        assert not all(_grid_plain_allowed(c["prev"], c["fresh"], c["tree"], c["info"]) for c in cells)

    def test_the_client_rule_matches_the_oracle(self, cells):
        for c in cells:
            assert c["needsCuts"] is _grid_needs_cuts(c["tree"], c["info"]), c

    def test_the_root_may_show_its_tree_walk_only_where_it_is_known_to_be_right(self, cells):
        """Both Node Details and the root row, in the state the page is in when the document changes
        (the leftover headline) AND right after scheduleHeadline() has replaced it."""
        for c in cells:
            allowed = _grid_plain_allowed(c["prev"], c["fresh"], c["tree"], c["info"])
            before = c["before"]
            assert before["plain"] is allowed, c
            # Node Details: a plain number (WALK) iff allowed and no CCF display replaces it
            assert (before["details"]["text"] == "WALK") == (allowed and not before["details"]["gated"]), c
            # the row: the walk is marked unless it is allowed or a CCF display replaces the text
            row = before["row"]
            assert (row["text"] == "WALK" and not row["marked"]) == (allowed and not row["gated"]), c
            assert row["marked"] is (not allowed and not row["gated"]), c
            # after the page has caught up with the document: the same rule, on what it set
            after = c["after"]
            allowed_after = (not c["needsCuts"] and not (c["fresh"] and c["prev"] in (
                "treeWalkCcf", "mcubCcf", "incompleteCcf"))) if not c["fresh"] else allowed
            assert after["plain"] is allowed_after, c
            assert (after["details"]["text"] == "WALK") == (allowed_after and not after["details"]["gated"]), c
            assert after["row"]["marked"] is (not allowed_after and not after["row"]["gated"]), c

    def test_the_review_case_a_stale_ccf_incomplete_headline_on_a_tree_with_links(self, cells):
        """An applied group whose cut sets timed out ('CCF incomplete'), then a document with links and
        no group: the root said nothing was wrong and printed the bare tree walk."""
        for prev in ("incompleteCcf", "mcubCcf", "treeWalkCcf"):
            for info in GRID_INFO:
                cell = next(c for c in cells if (c["prev"], c["fresh"], c["tree"], c["info"]) == (prev, False, "links", info))
                assert cell["before"]["plain"] is False, cell
                assert cell["before"]["details"]["text"] == "—" and cell["before"]["row"]["marked"] is True, cell

    @pytest.mark.parametrize("prev", ["mcub", "mcubCapped", "incomplete", "unchecked", "unknown"])
    def test_a_fresh_answer_that_is_not_the_tree_walk_beats_a_client_scan_that_says_exact(self, cells, prev):
        """The scan may disagree with the server on hand-edited input (a gate type the server
        strips and the browser does not): the root then showed the bare tree walk for good."""
        found = [c for c in cells if c["prev"] == prev and c["fresh"] and c["tree"] == "exact"]

        assert len(found) == len(GRID_INFO)
        for c in found:
            assert c["needsCuts"] is False, c  # the client scan says "exact" ...
            assert c["before"]["plain"] is False and c["after"]["plain"] is False, c  # ... the answer wins
            assert c["before"]["details"]["text"] != "WALK" and c["before"]["row"]["marked"] is True, c

    def test_a_headline_for_the_same_tree_but_another_analysis_is_stale(self, cells):
        """Removing the analysis comparison from headlineIsCurrent() must fail a test: an exact
        tree walk of the same tree object under another analysis is not current."""
        found = [c for c in cells if c["variant"] == "otherAnalysis"]

        assert found and all(c["fresh"] is False for c in found)
        for c in found:
            if c["tree"] == "links" and c["prev"] in ("treeWalk", "mcub", "incomplete"):
                assert c["before"]["plain"] is False, c
                assert c["before"]["details"]["text"] != "WALK", c
            if c["tree"] == "exact" and c["prev"] in ("mcub", "incomplete", "unchecked"):
                # stale: the exact tree on screen shows its tree walk at once (not the old answer)
                assert c["before"]["plain"] is True, c

    def test_the_top_bar_has_no_number_and_none_of_the_old_document_while_it_waits(self, cells):
        for c in cells:
            if c["fresh"]:
                if c["prev"] in ("pending", "incomplete", "incompleteCcf", "unchecked"):
                    assert c["bar"]["value"] == "—", c  # a fresh answer without a number keeps showing none
                continue
            if c["prev"] == "none" or c["needsCuts"]:
                assert c["bar"]["value"] == "—" and c["bar"]["ccf"] == "headline.updating", c
                assert c["bar"]["walkHidden"] is True, c  # no labelled tree walk of the previous document
                assert c["method"] == "pending" and (c["afterFresh"] is True or c["prev"] == "pending"), c
            else:
                assert c["bar"]["value"] == "P(0.00012)" and c["bar"]["ccfHidden"] is True, c  # exact: at once
                assert c["method"] == "treeWalk", c

    def test_the_leftover_bar_before_scheduleHeadline_is_never_asked_for_a_new_document(self, cells):
        """Documentation of the order the page runs in: the store subscriber calls scheduleHeadline() in
        the same tick as the document change, so the leftover bar is never painted for the new tree."""
        main = MAIN_JS.read_text(encoding="utf-8")
        assert "if (docChanged) {\n    scheduleCcfInfo();\n    scheduleHeadline();" in main

    def test_the_two_readers_mirror_the_sources_they_stand_for(self):
        details = (STATIC / "details.js").read_text(encoding="utf-8")
        tree = (STATIC / "tree.js").read_text(encoding="utf-8")
        main = MAIN_JS.read_text(encoding="utf-8")

        assert "calcOut.textContent = noValue ? '—' : formatProbability(head ? head.value : calculated);" in details
        assert "calcOut.textContent = gate.method === 'mcub' ? formatProbability(gate.value) : t('details.ccfNa');" in details
        assert "shell.rootHeadline()" in details and "shell.ccfGatePending(node.id)" in details
        assert "return Boolean(shell && typeof shell.rootHeadline === 'function' && shell.rootHeadline());" in tree
        # neither reader asks the CCF gate whether the plain number may show
        assert "ccfGate" not in _fn_source("rootMayShowTreeWalk") and "ccfGatePending" not in _fn_source("rootMayShowTreeWalk")
        assert "ccfGate" not in _fn_source("rootHeadline")
        assert "function rootMayShowTreeWalk()" in main

    def test_the_tooltip_is_true_for_the_trees_that_are_marked(self):
        """Only a tree that may need cut sets is marked (see the grid: an exact tree never is), so the
        words say 'may have', not 'has'."""
        en = _catalog_line("en", "tree.probWalkTitle")
        ja = _catalog_line("ja", "tree.probWalkTitle")

        assert "this tree may have repeated events, links, transfers, XOR gates or CCF groups" in en
        assert "for this tree (" not in en
        assert "含まれている可能性があり" in ja and "（重複事象・リンク・XOR・CCF のいずれかを含む）" not in ja


# ---------------------------------------------------------------------------------------
# Review round 2: the root row of the tree panel, a CCF tree too deep to compile, the texts
# ---------------------------------------------------------------------------------------

UX3 = STATIC / "i18n" / "ux3.js"


def _catalog_line(lang_block, key):
    """The text of ``key`` in the ``en`` or ``ja`` block of ux3.js."""
    source = UX3.read_text(encoding="utf-8")
    start = source.index("\n  " + lang_block + ": {")
    end = source.index("\n  },", start)
    match = re.search(r"^\s*'%s': '(.*)',$" % re.escape(key), source[start:end], re.M)
    assert match, (lang_block, key)
    return match.group(1)


class TestTheRootRowOfTheTreePanelIsMarked:
    def test_the_tooltip_says_in_words_what_the_value_is_and_where_the_probability_is(self):
        en = _catalog_line("en", "tree.probWalkTitle")
        ja = _catalog_line("ja", "tree.probWalkTitle")

        assert "{value}" in en and "{value}" in ja
        assert "Tree-walk value" in en and "not the top-event probability" in en
        assert "bar at the top" in en and "Node Details" in en
        assert "ツリー計算値" in ja and "頂上事象の確率ではありません" in ja
        assert "画面上部のバー" in ja and "詳細" in ja
        assert _catalog_line("en", "tree.probWalkMark") and _catalog_line("ja", "tree.probWalkMark")

    def test_only_the_root_row_gets_the_mark_and_it_follows_the_root_headline(self):
        tree = (STATIC / "tree.js").read_text(encoding="utf-8")
        item = re.search(r"^  function buildItem\(.*?\n  \}", tree, re.S | re.M).group(0)

        assert "id === ctx.rootId && rootMarked" in item
        assert "rootMarked = !ctx.eta && rootShowsHeadline();" in item
        assert "shell.rootHeadline()" in tree and "dataset: { walk: shown.mark }" in item
        assert ".fta-tree-prob[data-walk]::before" in tree
        # the headline arrives after the tree: the row is redrawn when the mark changes
        assert "window.addEventListener('fta:headline', onRootMark);" in tree
        assert "window.removeEventListener('fta:headline', onRootMark);" in tree


class TestACcfTreeThatCannotBeCompiled:
    def test_the_root_has_no_number_when_the_structure_is_too_deep(self, monkeypatch):
        """An applied CCF group, cut sets that fail, and a tree too deep to compile: no gate is
        known, but the root must not fall back to the bare tree walk in Node Details."""
        from fta_web import logic

        def too_deep(*args, **kwargs):
            raise RecursionError("too deep")

        monkeypatch.setattr(logic, "compile_tree", too_deep)
        group = {"id": "g1", "name": "Feed pumps", "model": "beta", "beta": 0.1, "alpha": None,
                 "testing": None, "members": ["A", "B"], "source": "test"}
        tree = _with_basics(_plain("root", [
            _plain("G1", [_plain("A", probability=1e-3), _plain("B", probability=1e-3)],
                   logicGate="AND", probability=1.0),
            _plain("C", probability=0.0)], logicGate="OR", probability=1.0, type="Root"))

        out = engine.summary(tree, {"ccfGroups": [group]})

        assert out["headlineMethod"] == "incomplete" and out["headline"] is None
        assert out["ccfIncomplete"] is True
        assert out["ccfGates"] == {"root": {"method": "na"}}
        # the diagram's top box is covered by the same gate value: no tree walk there either
        assert engine.root_headline(out) is None


# ---------------------------------------------------------------------------------------
# The Report tab's "Export events CSV": the root's calculatedProbability is the tree-walk value
# ---------------------------------------------------------------------------------------

REPORT_JS = STATIC / "tabs" / "report.js"


def _csv_run(head_json, tree):
    """The REAL csvCell, CSV_COLUMNS, rootCalculatedNote and eventsCsv of report.js, fed the
    answer of shell.rootHeadline() the way the button's click handler does; the rows by header."""
    report = REPORT_JS.read_text(encoding="utf-8")
    common = (STATIC / "tabs" / "analysis_common.js").read_text(encoding="utf-8")

    def function(src, name):
        found = re.search(r"^(?:export )?function %s\(.*?\n\}" % name, src, re.S | re.M)
        return found.group(0).replace("export ", "", 1)

    script = (
        function(common, "csvCell") + "\n"
        + re.search(r"const CSV_COLUMNS = \[.*?\];", report, re.S).group(0) + "\n"
        + function(report, "rootCalculatedNote") + "\n" + function(report, "eventsCsv") + "\n"
        + "const head = %s;\n" % head_json + "const tree = %s;\n" % json.dumps(tree)
        + "console.log(JSON.stringify(eventsCsv(tree, rootCalculatedNote(head))));\n"
    )
    text = _run(script)
    header, *rows = list(csv.reader(io.StringIO(text)))
    return header, [dict(zip(header, row)) for row in rows]


@needs_node
class TestTheEventsCsvMarksTheRootsTreeWalk:
    TREE = {"id": "root", "name": "Top", "logicGate": "OR", "probability": 1, "calculatedProbability": 0.25,
            "children": [{"id": "root_0", "name": "A", "probability": 0.1, "calculatedProbability": 0.1,
                          "children": []}]}

    def test_the_note_is_a_new_last_column_and_the_other_columns_keep_their_order(self):
        header, _rows = _csv_run("null", self.TREE)

        assert header[-1] == "calculatedProbabilityNote"
        assert header[:23] == ["id", "name", "parentId", "depth", "nodeType", "gateType", "k", "eventKind",
                               "model", "lambda", "T", "tau", "mu", "mttr", "probability",
                               "calculatedProbability", "requirementId", "testRef", "owner", "status",
                               "tags", "fmeaId", "rpn"]

    def test_where_the_tree_walk_is_the_top_event_probability_there_is_no_note(self):
        _header, rows = _csv_run("null", self.TREE)

        assert [r["calculatedProbabilityNote"] for r in rows] == ["", ""]
        assert rows[0]["calculatedProbability"] == "0.25"

    @pytest.mark.parametrize("head,word", [
        ('{"value": 0.07, "capped": false}', "not the top-event probability"),
        ('{"value": null, "incomplete": true, "updating": false}', "not the top-event probability"),
        ('{"value": null, "pending": true, "unchecked": false}', "not confirmed"),
        ('{"value": null, "pending": false, "unchecked": true}', "not confirmed"),
        ('{"value": null, "incomplete": true, "updating": true}', "not confirmed"),
    ])
    def test_the_root_row_says_the_value_is_not_the_top_event_probability(self, head, word):
        _header, rows = _csv_run(head, self.TREE)

        assert word in rows[0]["calculatedProbabilityNote"]
        assert rows[0]["calculatedProbability"] == "0.25"  # the number itself is unchanged
        assert rows[1]["calculatedProbabilityNote"] == "" and rows[1]["calculatedProbability"] == "0.1"

    def test_the_click_handler_asks_the_shell_for_the_root_headline(self):
        report = REPORT_JS.read_text(encoding="utf-8")

        assert "rootCalculatedNote(window.ftaShell?.rootHeadline?.())" in report
        assert "eventsCsv(tree, rootNote)" in report
