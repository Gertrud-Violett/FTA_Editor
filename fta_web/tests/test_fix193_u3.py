"""The number reader, the clipboard reader and the paste plan of the Grid tab, run in Node."""
import json
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static" / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def _node(script: str):
    out = subprocess.run(["node", "--input-type=module", "-"], input=script, capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=60).stdout
    return json.loads(out)


def _parse_numbers(texts):
    script = (
        "import { parseNumberText } from %s;\n" % json.dumps((STATIC / "numfmt.js").as_uri())
        + "const input = %s;\n" % json.dumps(texts)
        + "console.log(JSON.stringify(input.map((t) => { const r = parseNumberText(t);"
          " return r.ok ? r.value : null; })));"
    )
    return dict(zip(texts, _node(script)))


def _clipboard(texts):
    script = (
        "import { parseClipboard } from %s;\n" % json.dumps((STATIC / "tabs" / "grid_paste.js").as_uri())
        + "const input = %s;\n" % json.dumps(texts)
        + "console.log(JSON.stringify(input.map((t) => parseClipboard(t))));"
    )
    return dict(zip(texts, _node(script)))


@needs_node
def test_superscript_subscript_and_circled_digits_are_not_numbers():
    refused = ["0.05\u00b2", "0.01\u00b9", "10\u00b3", "5\u2074", "1\u2080", "\u2460", "0.1\u2461", "1e\u00b3", "5\u00b2%"]
    got = _parse_numbers(refused)
    assert all(v is None for v in got.values()), got


def _folds_into_a_digit_but_is_not_a_digit():
    """Every code point that NFKC turns into ordinary digits although Unicode does not call it a decimal digit."""
    found = []
    for cp in range(0x110000):
        if 0xD800 <= cp < 0xE000:
            continue
        ch = chr(cp)
        folded = unicodedata.normalize("NFKC", ch)
        if folded != ch and any(c in "0123456789" for c in folded) and unicodedata.category(ch) != "Nd":
            found.append(ch)
    return found


@needs_node
def test_every_character_that_folds_into_digits_is_refused_inside_a_number():
    chars = _folds_into_a_digit_but_is_not_a_digit()
    assert "\u3251" in chars and "\u32b1" in chars and "\u24ea" in chars
    texts = ["0.05" + ch for ch in chars] + [ch + "5" for ch in chars]
    got = _parse_numbers(texts)
    read = sorted("U+%04X" % ord(t[4] if t.startswith("0.05") else t[0]) for t, v in got.items() if v is not None)
    assert read == [], read


@needs_node
def test_circled_numbers_21_to_50_are_not_numbers():
    texts = ["0.02\u3251", "0.02\u32b1", "0.05\u325f", "0.05\u32bf", "\u3251", "\U0001F101" + "5"]
    got = _parse_numbers(texts)
    assert all(v is None for v in got.values()), got


@needs_node
def test_full_width_and_plain_numbers_are_still_read():
    got = _parse_numbers(["\uff10\uff0e\uff10\uff15", "\uff15\uff05", "0.05", "1/1000", "0,05", "1e-3"])
    assert got == {"\uff10\uff0e\uff10\uff15": 0.05, "\uff15\uff05": 0.05, "0.05": 0.05, "1/1000": 0.001,
                   "0,05": 0.05, "1e-3": 0.001}


@needs_node
def test_a_quote_that_is_never_closed_is_read_as_written():
    got = _clipboard(['"X valve\nY valve\nZ valve', '"X valve\tfixed\t0.1\n"Y valve\tfixed\t0.2'])
    assert got['"X valve\nY valve\nZ valve'] == [['"X valve'], ['Y valve'], ['Z valve']]
    assert got['"X valve\tfixed\t0.1\n"Y valve\tfixed\t0.2'] == [['"X valve', 'fixed', '0.1'], ['"Y valve', 'fixed', '0.2']]


@needs_node
def test_a_quote_followed_by_more_text_is_read_as_written():
    got = _clipboard(['"A" valve', '"A" valve\tx\n2" valve', '"A"valve\n"B"'])
    assert got['"A" valve'] == [['"A" valve']]
    assert got['"A" valve\tx\n2" valve'] == [['"A" valve', 'x'], ['2" valve']]
    assert got['"A"valve\n"B"'] == [['"A"valve'], ['B']]


@needs_node
def test_excel_quoting_is_still_read():
    text = '"line one\nline ""two""\tafter tab"\n"1\t2"\t20\tsrc-q\n"7"\n""\t5\n"a"'
    got = _clipboard([text, '"x"\t"y"', '"x"\r\n"y"'])
    assert got[text] == [['line one\nline "two"\tafter tab'], ['1\t2', '20', 'src-q'], ['7'], ['', '5'], ['a']]
    assert got['"x"\t"y"'] == [['x', 'y']]
    assert got['"x"\r\n"y"'] == [['x'], ['y']]


@needs_node
def test_a_pasted_model_cell_decides_how_q_of_the_same_row_is_read():
    script = (
        "import { planPaste } from %s;\n" % json.dumps((STATIC / "tabs" / "grid_paste.js").as_uri())
        + """
const row = { model: 'rate', probability: 0.0139 };
const read = {
  model: (t) => ({ ok: true, value: t.trim() }),
  q: (t, r) => (r.model !== 'fixed' && Math.abs(Number(t) - r.probability) < 0.005 ? { ok: true, ignore: true } : { ok: true, value: Number(t) }),
};
const plan = (rows, columns) => planPaste({ rows, anchorRow: 0, anchorCol: 0, order: ['n1'], columns, rowFor: () => row, read });
console.log(JSON.stringify({
  both: plan([['fixed', '0.01']], ['model', 'q']),
  qOnly: plan([['0.01']], ['q']),
  rateAgain: plan([['rate', '0.01']], ['model', 'q']),
}));
"""
    )
    out = _node(script)
    assert out["both"]["requestRows"][0]["cells"] == {"model": "fixed", "q": 0.01}
    assert out["qOnly"]["requestRows"] == []
    assert out["rateAgain"]["requestRows"][0]["cells"] == {"model": "rate"}
