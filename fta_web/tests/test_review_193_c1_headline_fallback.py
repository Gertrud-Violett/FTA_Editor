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
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=60).stdout
    return json.loads(out)


def _root_headline(headline, same_tree=True):
    script = (
        "const treeA = {id: 'r'}; const treeB = {id: 'r'};\n"
        "const store = {state: {tree: %s}};\n"
        "const headline = %s ? Object.assign({}, %s, {tree: treeA}) : null;\n"
        % ("treeA" if same_tree else "treeB", "true" if headline is not None else "false",
           json.dumps(headline))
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

    def test_an_exact_tree_walk_keeps_showing_the_number(self):
        assert _root_headline({"method": "treeWalk", "value": 0.28}, same_tree=False) is None
        assert _root_headline({"method": "treeWalk", "value": 0.28}, same_tree=True) is None

    def test_nothing_without_a_headline_and_with_a_ccf_gate(self):
        assert _root_headline(None) is None
        assert _root_headline({"method": "mcub", "value": 0.1, "ccfApplied": 1}, same_tree=False) is None
        assert _root_headline({"method": "incomplete", "ccfIncomplete": True, "value": None}) is None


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
        "const isEtaMode = () => %s; const ccfEtaFields = () => ({});\n" % ("true" if eta else "false")
        + "const rootCalculated = () => 0.00012; const refreshHeadline = () => {};\n"
        "function setHeadline(h) { calls.push(h); headline = h; }\n"
        + _fn_source("scheduleHeadline")
        + "\nscheduleHeadline();\nconsole.log(JSON.stringify(calls));\n"
    )


@needs_node
class TestTheHeadlineStatesInTheShell:
    def test_the_first_schedule_is_pending_not_the_tree_walk(self):
        calls = _run(_schedule_script(None, eta=False))

        assert len(calls) == 1 and calls[0]["method"] == "pending" and calls[0]["value"] is None

    def test_a_later_schedule_keeps_the_previous_answer(self):
        assert _run(_schedule_script({"method": "mcub", "value": 0.1}, eta=False)) == []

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

    def test_the_source_reads_the_way_the_tests_above_assume(self):
        main = MAIN_JS.read_text(encoding="utf-8")
        details = (STATIC / "details.js").read_text(encoding="utf-8")

        assert "setHeadline({ value: rootCalculated(), method: 'treeWalk' });" not in main
        assert "'details.calc' + headKey" in details and "details.calcUpdating" in details
        assert "head.updating" in details and "noValue ? '—'" in details
