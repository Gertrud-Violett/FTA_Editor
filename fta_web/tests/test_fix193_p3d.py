"""A failure-rate unit is read exactly or chosen by the user, never guessed; the numbers of a
"value outside its range" message are shown with the digits that decided it.

The header tables (``fix193_p3d_headers.txt``, ``fix193_p3e_headers.txt``) hold hand-written answers: a header may be
read as no unit where a unit was hoped for, but a wrong unit is a failure.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fta_web import fmea_import, lint, numfmt, report_docx, uncertainty

ROOT = Path(__file__).resolve().parents[2]
HEADERS = [Path(__file__).with_name(n) for n in ("fix193_p3d_headers.txt", "fix193_p3e_headers.txt")]
UNITS = ("h", "y", "FIT", "FPMH")


def table():
    rows = []
    for line in "\n".join(f.read_text(encoding="utf-8") for f in HEADERS).splitlines():
        if line.strip():
            header, expected = line.rsplit("|", 1)
            rows.append((header, expected.strip()))
    return rows


ROWS = table()


def test_the_header_tables_are_complete():
    assert len(ROWS) == 1028
    assert {e for _h, e in ROWS} <= set(UNITS) | {"none", "unsup"}


@pytest.mark.parametrize("header,expected", ROWS)
def test_a_header_is_read_as_its_unit_or_as_none_never_as_another(header, expected):
    got = fmea_import.header_lambda_unit(header)
    if expected in UNITS:
        assert got in (None, expected), (header, got)
    else:
        assert got is None, (header, got)


REQUIRED = {
    "\u03bb (/h)": "h",
    "\u03bb [1/h]": "h",
    "Failure rate (FIT)": "FIT",
    "Total failure rate [FIT]": "FIT",
    "Component failure rate (FIT)": "FIT",
    "\u03bb/h": "h",
    "\u03bb in FIT": "FIT",
    "FIT rate": "FIT",
    "\u6545\u969c\u7387\uff08\u5358\u4f4d\uff1aFIT\uff09": "FIT",
    "\u6545\u969c\u7387\u3010FIT\u3011": "FIT",
    "\u03bb_DU (1/h)": "h",
    "\u6545\u969c\u7387 (/\u6642\u9593)": "h",
    "\u6545\u969c\u7387 (10^-6/\u6642\u9593)": "FPMH",
    "\u03bb (10^-6/h)": "FPMH",
    "\u03bb (x10^-6 per hour)": "FPMH",
    "10^-6 per hour": "FPMH",
    "\u03bb (\u00d710\u207b\u2076/h)": "FPMH",
    "\u03bb (1E-6/h)": "FPMH",
    "\u03bb (FPMH)": "FPMH",
    "Failures per million hours": "FPMH",
    "\u03bb (/y)": "y",
    "\u6545\u969c\u7387 (/\u5e74)": "y",
    "\u03bb (1e-9/h)": "FIT",
    "\u03bb (10\u207b\u2079/h)": "FIT",
    "failure rate 1E-6 per hour": "FPMH",
}


@pytest.mark.parametrize("header,unit", sorted(REQUIRED.items()))
def test_the_required_headers_are_read(header, unit):
    assert fmea_import.header_lambda_unit(header) == unit


NOT_A_UNIT = [
    "\u03bb", "Lambda", "Failure rate", "\u6545\u969c\u7387", "\u03bb (%)", "\u03bb (ppm)",
    "\u03bb (1/h) x 1000", "\u03bb (1/h) x10^-6", "\u03bb (1000 FIT)", "\u03bb (10 FIT)",
    "\u03bb (kFIT)", "\u03bb (thousand FIT)", "\u03bb (1/h) \u00d710\u207b\u2076",
    "\u03bb (FIT) and (1/h)", "\u03bb (1/h) [FIT]", "\u03bb (10^-5/h)", "\u03bb (10^-6/year)",
    "\u03bb (/day)", "\u03bb (per million cycles)", "\u6545\u969c\u7387 (10\u4e07\u6642\u9593)",
    "\u03bb (1/h) 2.5e-06", "\u03bb (1/h) in 100 FIT", "\u03bb (h)", "\u03bb [1/h] 10 years",
    "Pump A/B failure rate (FIT)", "\u03bb (FIT) (60% UCL)", "\u03bb (A-1)", "\u03bb (H-1)", "Failure rate (F/A)",
    "Failure rate 10-6 (1/h)", "\u6545\u969c\u7387\uff08\uff05\uff09\uff08/\u5e74\uff09", "log(\u03bb) (1/h)", "\u03bb\u00d71000 (/h)",
]


@pytest.mark.parametrize("header", NOT_A_UNIT)
def test_a_header_with_no_unit_or_anything_unknown_in_it_is_read_as_none(header):
    assert fmea_import.header_lambda_unit(header) is None


def test_the_size_of_the_values_is_not_a_unit():
    assert not hasattr(fmea_import, "suggest_lambda_unit")
    assert not hasattr(fmea_import, "header_lambda_scale")
    assert not hasattr(fmea_import, "FIT_MEDIAN_THRESHOLD")


# ---- the server ------------------------------------------------------------------------


CSV = "ID,Item,Mode,Lambda\nA-1,Pump,Leak,120\nA-2,Valve,Stuck,300\n"
MAPPING = {"id": "ID", "item": "Item", "mode": "Mode", "lambda": "Lambda"}


@pytest.fixture
def client(tmp_path):
    flask = pytest.importorskip("flask")
    from fta_web.routes.files import files_bp
    from fta_web.routes.fmea import fmea_bp
    from fta_web.routes.tree import tree_bp
    from fta_web.state import get_state, reset_state

    reset_state()
    app = flask.Flask(__name__)
    for bp in (tree_bp, files_bp, fmea_bp):
        app.register_blueprint(bp)
    app.config.update(TESTING=True)
    get_state().fs_root = tmp_path
    (tmp_path / "fit.csv").write_bytes(CSV.encode("utf-8"))
    (tmp_path / "head.csv").write_bytes(CSV.replace("Lambda", "\u03bb (FIT)").encode("utf-8"))
    with app.test_client() as test_client:
        yield test_client


def post(client, path, **extra):
    body = {"path": str(path), "mapping": MAPPING, "parentId": "root", "update": True}
    body.update(extra)
    response = client.post("/api/fmea/import" + extra.pop("query", ""), json=body)
    return response.status_code, json.loads(response.get_data(as_text=True))


def test_the_server_refuses_a_lambda_column_without_a_unit_in_both_languages(client, tmp_path):
    for query, words in (("", "Choose the unit"), ("?lang=ja", "\u5358\u4f4d")):
        body = {"path": str(tmp_path / "fit.csv"), "mapping": MAPPING, "parentId": "root",
                "update": True}
        response = client.post("/api/fmea/import" + query, json=body)
        payload = json.loads(response.get_data(as_text=True))
        assert response.status_code == 400, payload
        assert payload["error"]["code"] == "INVALID_FIELD"
        assert payload["error"]["detail"]["field"] == "lambdaUnit"
        assert payload["error"]["detail"]["reason"] == "lambda_unit_missing"
        assert words in payload["error"]["message"], payload["error"]["message"]
    ja = json.loads(client.post("/api/fmea/import?lang=ja", json=body).get_data(as_text=True))
    assert "Choose" not in ja["error"]["message"]
    blank = client.post("/api/fmea/import", json=dict(body, lambdaUnit=""))
    assert blank.status_code == 400


def test_the_server_imports_with_a_unit_and_without_a_lambda_column(client, tmp_path):
    ok = client.post("/api/fmea/import", json={
        "path": str(tmp_path / "fit.csv"), "mapping": MAPPING, "parentId": "root",
        "update": True, "lambdaUnit": "FIT"})
    assert ok.status_code == 200, ok.get_data(as_text=True)
    no_lambda = {k: v for k, v in MAPPING.items() if k != "lambda"}
    again = client.post("/api/fmea/import", json={
        "path": str(tmp_path / "fit.csv"), "mapping": no_lambda, "parentId": "root",
        "update": True})
    assert again.status_code == 200, again.get_data(as_text=True)
    bad = client.post("/api/fmea/import", json={
        "path": str(tmp_path / "fit.csv"), "mapping": MAPPING, "parentId": "root",
        "lambdaUnit": "day"})
    assert bad.status_code == 400


def test_apply_import_does_not_assume_a_unit():
    tree = {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "probability": 1.0,
            "children": []}
    rows = [{"ID": "A", "Item": "Pump", "Mode": "Leak", "Lambda": "120"}]
    with pytest.raises(fmea_import.FmeaImportError) as info:
        fmea_import.apply_import(tree, rows, MAPPING, "root", None, "x")
    assert info.value.reason == "lambda_unit_missing"
    assert tree["children"] == []


def test_the_preview_names_a_unit_only_from_a_header_and_never_from_the_values(client, tmp_path):
    plain = json.loads(client.post("/api/fmea/preview",
                                   json={"path": str(tmp_path / "fit.csv")}).get_data(as_text=True))
    named = json.loads(client.post("/api/fmea/preview",
                                   json={"path": str(tmp_path / "head.csv")}).get_data(as_text=True))
    assert plain["columnUnit"] == {}
    assert named["columnUnit"] == {"\u03bb (FIT)": "FIT"}
    for key in ("suggestedLambdaUnit", "lambdaUnitFromHeader", "columnUnitUnsupported",
                "columnSuggestedUnit"):
        assert key not in plain and key not in named


# ---- the numbers of "value outside its range" -------------------------------------------


UNC = {"dist": "lognormal", "ef": 3, "median": 1e-3}


def numbers(text):
    return re.findall(r"\d+\.\d+(?:e-?\d+)?|\d+e-?\d+", text)


def close_call():
    """The point value lies a few millionths outside the high edge of its range."""
    params = uncertainty.centre_outside_range(UNC, 0.0030000036)
    assert params is not None and params["point"] != params["high"]
    return params


def assert_exact(text, params):
    shown = numbers(text)
    assert len(shown) == 4, text
    assert sorted(float(s) for s in shown) == sorted(params.values()), (text, params)
    assert shown[0] != shown[2], text  # the point is not shown equal to an edge


def tree_with_event(point):
    def leaf(node_id, name, probability, quant=None):
        node = {"id": node_id, "name": name, "type": "Event", "probability": probability,
                "logicGate": "OR", "notes": "", "links": [], "children": []}
        if quant:
            node["quant"] = quant
        return node

    return {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "probability": 1.0,
            "notes": "", "links": [],
            "children": [leaf("A", "Pump", point, {"model": "fixed", "unc": dict(UNC)}),
                         leaf("B", "Valve", 1e-3)]}


def test_the_validation_message_shows_the_digits_that_decided_it():
    params = close_call()
    issues = [i for i in lint.run(tree_with_event(0.0030000036), None)
              if i["code"] == "UNC_CENTRE_OUTSIDE_RANGE"]
    assert len(issues) == 1
    assert_exact(issues[0]["message"], issues[0]["params"])
    assert_exact(lint.format_message(lint.MESSAGES["UNC_CENTRE_OUTSIDE_RANGE"], params), params)


def test_the_word_report_shows_those_digits_in_english_and_japanese():
    params = close_call()
    issue = [i for i in lint.run(tree_with_event(0.0030000036), None)
             if i["code"] == "UNC_CENTRE_OUTSIDE_RANGE"][0]
    en = report_docx._issue_message("en", issue, {"A": "Pump"})
    ja = report_docx._issue_message("ja", issue, {"A": "Pump"})
    assert_exact(en, params)
    assert_exact(ja, params)
    assert "5\u301c95" in ja and "5 to 95" in en
    warning = {"code": "MC_CENTRE_OUTSIDE_RANGE", "nodeId": "A", "params": params}
    for lang in ("en", "ja"):
        assert_exact(report_docx.warning_text(lang, warning, {"A": "Pump"}), params)


def test_the_command_line_shows_those_digits(tmp_path):
    doc = tmp_path / "close.json"
    doc.write_text(json.dumps({"title": "close", "date": "2026-12-24", "mode": "FTA",
                               "tree": tree_with_event(0.0030000036)}), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1")
    done = subprocess.run([sys.executable, "-X", "utf8", "-m", "fta_web.cli", "validate",
                           str(doc)], cwd=str(ROOT), env=env, capture_output=True, text=True)
    line = [ln for ln in done.stdout.splitlines() if "5 to 95" in ln]
    assert line, done.stdout + done.stderr
    assert_exact(line[0], close_call())


def test_a_number_that_needs_only_three_figures_is_shown_with_three():
    params = uncertainty.centre_outside_range(UNC, 5e-3)
    text = lint.format_message(lint.MESSAGES["UNC_CENTRE_OUTSIDE_RANGE"], params)
    assert "0.00500" in text and "3.33e-4" in text and "0.00300" in text, text


def test_the_browser_formatter_writes_the_same_text_as_the_server():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    cases = [close_call(), uncertainty.centre_outside_range(UNC, 5e-3),
             uncertainty.centre_outside_range({"dist": "lognormal", "ef": 5, "median": 2e-7}, 1e-3)]
    module = (ROOT / "fta_web" / "static" / "js" / "numfmt.js").as_uri()
    script = ("import(%s).then(m => {const cases = JSON.parse(process.argv[1]);"
              "process.stdout.write(JSON.stringify(cases.map(c => [3, 4, 6].map("
              "sf => m.formatRange(c, sf)))));});" % json.dumps(module))
    done = subprocess.run([node, "--input-type=module", "-e", script, json.dumps(cases)],
                          capture_output=True, timeout=120)
    assert done.returncode == 0, done.stderr
    js = json.loads(done.stdout.decode("utf-8"))
    for params, shown in zip(cases, js):
        for sf, text in zip((3, 4, 6), shown):
            assert text == numfmt.format_range(params, sf)
            assert {float(v) for v in text.values()} == set(params.values())
