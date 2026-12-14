"""M4 of the external review: the PNG of the diagram must be the one of the current tree.

Typing a probability in Details and clicking "Render image" (or "Generate" on
the Report tab) without pressing Enter first started a redraw that the picture
did not wait for: the PNG showed the old value while the .docx had new tables.
The real-browser check is fta_web/tests/gui/s_pngfresh.js; here the pieces that
can be checked without a browser: the waiting logic run under Node, and the
wiring pinned at source level.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
STATIC = REPO / "fta_web" / "static" / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _braced(src: str, start: int) -> str:
    """Source from `start` to the brace that closes the first `{` after it."""
    depth = 0
    for i in range(src.index("{", start), len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start : i + 1]
    raise AssertionError("unbalanced braces")


def _node(script: str):
    out = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8",
                         check=True).stdout
    return json.loads(out)


def _settle_source() -> str:
    src = _read(STATIC / "diagram.js")
    return "\n".join(_braced(src, src.index(header)) for header in (
        "function isBusy()", "function releaseIdleWaiters()", "function whenSettled(limitMs)"))


_HARNESS = r"""
let timer = null;
let renderingNow = 0;
const idleWaiters = [];
const SETTLE_LIMIT_MS = 60;
"""


@needs_node
def test_when_settled_is_true_at_once_when_nothing_is_pending():
    script = _HARNESS + _settle_source() + "\nwhenSettled().then((v) => console.log(JSON.stringify(v)));"
    assert _node(script) is True


@needs_node
def test_when_settled_waits_for_the_debounce_and_the_render_that_follows():
    # a redraw is scheduled (timer), starts (renderingNow) and ends: only then true
    script = _HARNESS + _settle_source() + r"""
const log = [];
timer = 1;
whenSettled(2000).then((v) => { log.push('settled:' + v); console.log(JSON.stringify(log)); });
setTimeout(() => { timer = null; renderingNow += 1; log.push('render-started'); }, 10);
setTimeout(() => { renderingNow -= 1; log.push('render-done'); releaseIdleWaiters(); }, 30);
"""
    assert _node(script) == ["render-started", "render-done", "settled:true"]


@needs_node
def test_when_settled_does_not_release_while_a_newer_redraw_is_scheduled():
    # the render that ends is superseded: a new debounce is already running
    script = _HARNESS + _settle_source() + r"""
const log = [];
renderingNow = 1;
whenSettled(2000).then((v) => { log.push('settled:' + v); console.log(JSON.stringify(log)); });
setTimeout(() => { timer = 1; renderingNow -= 1; releaseIdleWaiters(); log.push('first-done'); }, 10);
setTimeout(() => { timer = null; renderingNow += 1; }, 20);
setTimeout(() => { renderingNow -= 1; releaseIdleWaiters(); log.push('second-done'); }, 40);
"""
    assert _node(script) == ["first-done", "second-done", "settled:true"]


@needs_node
def test_when_settled_gives_false_after_the_limit_and_forgets_the_waiter():
    script = _HARNESS + _settle_source() + r"""
renderingNow = 1;
whenSettled(40).then((v) => console.log(JSON.stringify([v, idleWaiters.length])));
"""
    assert _node(script) == [False, 0]


def test_the_png_waits_for_the_redraw_and_is_never_taken_from_a_stale_diagram():
    src = _read(STATIC / "diagram.js")
    png = _braced(src, src.index("async function toPngBlob(options)"))
    assert png.index("if (!(await whenSettled())) return null;") < png.index("buildExportSvg(options)")
    render = _braced(src, src.index("async function render()"))
    assert "renderingNow += 1;" in render
    assert re.search(r"finally \{\s*renderingNow -= 1;\s*releaseIdleWaiters\(\);\s*\}", render)
    assert "whenSettled," in src, "the panel exposes the promise"
    # an edit lands in the store and the same notification schedules its redraw
    assert "schedule();" in _braced(src, src.index("const unsubscribe = store.subscribe("))


def test_render_image_commits_the_edit_and_waits_before_taking_the_picture():
    src = _read(STATIC / "main.js")
    body = _braced(src, src.index("async function actionRenderImage()"))
    assert body.index("await flushPendingEdits();") < body.index("diagramPanel.whenSettled()") \
        < body.index("await diagramPanel.toPngBlob()")
    waiting = body[body.index("diagramPanel.whenSettled()"):body.index("await diagramPanel.toPngBlob()")]
    assert "toast(t('diagram.pngNotCurrent'), 'error');" in waiting and "return;" in waiting


def test_the_report_commits_the_edit_and_gets_its_picture_after_it():
    main = _read(STATIC / "main.js")
    png = _braced(main, main.index("async function diagramPng(options)"))
    assert png.index("await flushPendingEdits();") < png.index("diagramPanel.toPngBlob(options)")
    assert "flushEdits: () => flushPendingEdits()," in main
    report = _read(STATIC / "tabs" / "report.js")
    click = report[report.index("generate.addEventListener('click'"):]
    assert click.index("await ctx.flushEdits();") < click.index("await ctx.diagramPng({ overlay })") \
        < click.index("ctx.api.download('POST', '/report/docx', body)")
    # no picture (not current, or none): the report is sent without diagramPng, as before
    assert "if (png) body.diagramPng = await blobToBase64(png);" in report


def test_the_not_current_message_exists_in_english_and_japanese():
    src = _read(STATIC / "main.js")
    keys = re.findall(r"^\s*'diagram\.pngNotCurrent': '(.+)',$", src, re.M)
    assert len(keys) == 2
    assert not re.search(r"[^\x00-\x7f]", keys[0]) and re.search(r"[぀-ヿ一-鿿]", keys[1])
