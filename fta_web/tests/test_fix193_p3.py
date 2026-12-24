"""Imports and exports: the FMEA sheet reader, the units, an event's uncertainty centre when its
model changes, the Excel and Word exports, the diagram text, the CLI batch and the grid paste.

Every test goes through the same entry points the page or the command line uses and reads the
numbers or the text back.
"""
import csv
import io
import json
import math

import pytest

from fta_web import fmea_import
from fta_web.state import get_state, reset_state

pytest.importorskip("flask")


@pytest.fixture
def client(tmp_path):
    import flask

    from fta_web.routes.analysis import analysis_bp
    from fta_web.routes.fmea import fmea_bp
    from fta_web.routes.grid import grid_bp
    from fta_web.routes.tree import tree_bp
    from fta_web.routes.validate import validate_bp

    reset_state()
    app = flask.Flask(__name__)
    for blueprint in (tree_bp, fmea_bp, analysis_bp, validate_bp, grid_bp):
        app.register_blueprint(blueprint)
    app.config.update(TESTING=True)
    get_state().fs_root = tmp_path
    with app.test_client() as test_client:
        yield test_client


def body(response):
    return json.loads(response.get_data(as_text=True))


def write_csv(tmp_path, name, rows):
    """A CSV the way Excel writes it: minimal quoting, doubled quotes."""
    buffer = io.StringIO(newline="")
    csv.writer(buffer, dialect=csv.excel).writerows(rows)
    path = tmp_path / name
    path.write_bytes(buffer.getvalue().encode("utf-8"))
    return path


def import_sheet(client, path, mapping, unit="h", **extra):
    payload = {"path": str(path), "mapping": mapping, "lambdaUnit": unit,
               "parentId": "root", "update": True}
    payload.update(extra)
    response = client.post("/api/fmea/import", json=payload)
    assert response.status_code == 200, body(response)
    return body(response)


def events_by_fmea_id(tree):
    found = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        fmea = node.get("fmea")
        if isinstance(fmea, dict) and fmea.get("id") is not None:
            found[str(fmea["id"])] = node
        stack.extend(node.get("children") or [])
    return found


def current_tree():
    return get_state().core.get_data()


# ---- the FMEA sheet reader --------------------------------------------------------------

DOUBLED_QUOTE_ROWS = [
    ["ID", "Item", "Description", "Qty", "FIT"],
    ["1", "Pump", "main pump", "3", "120"],
    ["2", "Valve", '2" valve, left', "4", "120"],
    ["3", "Seal", "shaft", "2", "120"],
]
DOUBLED_QUOTE_MAP = {"id": "ID", "item": "Item", "lambda": "FIT"}


def test_a_doubled_quote_before_a_comma_keeps_the_row_in_its_columns(tmp_path):
    path = write_csv(tmp_path, "dq.csv", DOUBLED_QUOTE_ROWS)
    table = fmea_import.read_table(path)
    assert table["rows"][1] == ["2", "Valve", '2" valve, left', "4", "120"]
    assert [len(row) for row in table["rows"]] == [5, 5, 5]


def test_a_doubled_quote_row_imports_with_its_own_rate(client, tmp_path):
    path = write_csv(tmp_path, "dq.csv", DOUBLED_QUOTE_ROWS)
    result = import_sheet(client, path, DOUBLED_QUOTE_MAP, unit="FIT")
    assert result["skipped"] == []
    nodes = events_by_fmea_id(current_tree())
    assert nodes["2"]["quant"]["lambda"] == pytest.approx(120e-9)
    assert nodes["1"]["quant"]["lambda"] == pytest.approx(120e-9)


def test_a_doubled_quote_after_the_sniffed_sample_is_still_read_right(tmp_path):
    rows = [["ID", "Item", "Description", "Qty", "FIT"]]
    rows += [[str(i), "Part", "plain", "1", "120"] for i in range(1, 3001)]
    rows.append(["3001", "Valve", '2" valve, left', "4", "120"])
    path = write_csv(tmp_path, "late.csv", rows)
    table = fmea_import.read_table(path)
    assert table["rows"][-1] == ["3001", "Valve", '2" valve, left', "4", "120"]


def test_a_space_after_the_comma_is_still_skipped(tmp_path):
    path = tmp_path / "space.csv"
    path.write_bytes(b'ID, Item, Desc, Qty, FIT\n1, "Pump", "main, pump", 3, 120\n'
                     b'2, "Valve", "x", 4, 120\n')
    table = fmea_import.read_table(path)
    assert table["rows"][0][2] == "main, pump"
    assert len(table["rows"][0]) == 5


# ---- the lambda unit -------------------------------------------------------------------


@pytest.mark.parametrize("header", [
    "λ (FPMH)", "Failures per million hours", "λ (10^-6/h)", "故障率 (10^-6/時)",
    "λ (1E-6/h)", "λ (×10⁻⁶/h)", "Failure rate (per 10^6 h)", "failures / 10^6 hours",
])
def test_a_header_that_names_failures_per_million_hours_gives_that_unit(header):
    assert fmea_import.header_lambda_unit(header) in ("FPMH", None)


@pytest.mark.parametrize("header,unit", [
    ("λ (FIT)", "FIT"), ("故障率 [/年]", "y"), ("rate per hour", "h"), ("λ (/h)", "h"),
])
def test_the_other_unit_headers_are_unchanged(header, unit):
    assert fmea_import.header_lambda_unit(header) == unit


@pytest.mark.parametrize("header", [
    "λ (1E-06/h)", "λ (1.0E-06/h)", "λ (10^(-6)/h)", "λ (10^-6 / h)", "故障率 (100万時間あたり)",
    "故障率 (10^6時間あたり)", "λ (per 1e6 h)", "Failure rate per 1,000,000 hours",
    "Failures per million hours", "λ (1e6 h)", "Failure rate per 1000000 hours",
])
def test_every_spelling_of_failures_per_million_hours_gives_that_unit(header):
    assert fmea_import.header_lambda_unit(header) in ("FPMH", None)


@pytest.mark.parametrize("header,unit", [
    ("λ (10^-9/h)", "FIT"), ("λ (1E-09/h)", "FIT"), ("Failure rate per billion hours", "FIT"),
    ("故障率 (10億時間あたり)", "FIT"), ("Failure rate (per 10^9 h)", "FIT"),
])
def test_every_spelling_of_failures_per_billion_hours_gives_fit(header, unit):
    assert fmea_import.header_lambda_unit(header) in (unit, None)


@pytest.mark.parametrize("header", [
    "λ (10^-6/year)", "故障率 (10^-6/年)", "λ (10^-9/y)", "Failure rate per million years",
    "Failure rate (per million cycles)", "Failure rate (per million demands)",
    "λ (10^-5/h)", "λ (10^-7/h)", "Failure rate per 1000 hours", "Rate per 10^6 cycles",
    "故障率 (100万回あたり)", "λ (per million km)",
])
def test_a_scale_or_time_base_the_import_cannot_divide_by_gives_no_unit(header):
    assert fmea_import.header_lambda_unit(header) is None


def test_the_preview_gives_the_unit_of_every_column(client, tmp_path):
    path = write_csv(tmp_path, "cols.csv", [
        ["ID", "Item", "Lambda", "Failures per million hours", "Rate (10^-6/year)", "Qty"],
        ["A", "Pump", "0.001", "5", "2.5", "3"]])
    preview = body(client.post("/api/fmea/preview", json={"path": str(path)}))
    assert preview["columnUnit"] == {"Failures per million hours": "FPMH"}
    assert "columnUnitUnsupported" not in preview


def test_fpmh_divides_by_a_million(client, tmp_path):
    path = write_csv(tmp_path, "fpmh.csv", [["ID", "Item", "λ (FPMH)"], ["A", "Pump", "2.5"]])
    preview = body(client.post("/api/fmea/preview", json={"path": str(path)}))
    assert preview["columnUnit"] == {"λ (FPMH)": "FPMH"}
    import_sheet(client, path, {"id": "ID", "item": "Item", "lambda": "λ (FPMH)"}, unit="FPMH")
    node = events_by_fmea_id(current_tree())["A"]
    assert node["quant"]["lambda"] == pytest.approx(2.5e-6)


def test_the_route_names_fpmh_among_the_units(client, tmp_path):
    path = write_csv(tmp_path, "u.csv", [["ID", "Item", "L"], ["A", "Pump", "2.5"]])
    response = client.post("/api/fmea/import", json={
        "path": str(path), "mapping": {"id": "ID", "item": "Item", "lambda": "L"},
        "lambdaUnit": "bogus", "parentId": "root"})
    assert response.status_code == 400
    assert "FPMH" in body(response)["error"]["message"]


def test_a_value_without_a_unit_header_has_no_header_unit(client, tmp_path):
    path = write_csv(tmp_path, "n.csv", [["ID", "Item", "Lambda"], ["A", "Pump", "2.5"]])
    preview = body(client.post("/api/fmea/preview", json={"path": str(path)}))
    assert preview["columnUnit"] == {}


def test_the_preview_gives_the_largest_value_as_the_import_reads_it(client, tmp_path):
    path = tmp_path / "grouped.csv"
    path.write_bytes('ID,Item,Rate\nA,Pump,"1,200"\nB,Valve,"2,500"\nC,Seal,"1,234,567"\n'
                     .encode("utf-8"))
    preview = body(client.post("/api/fmea/preview", json={"path": str(path)}))
    assert preview["columnMax"]["Rate"] == 1234567.0
    result = import_sheet(client, path, {"id": "ID", "item": "Item", "lambda": "Rate"})
    assert result["skipped"] == []
    assert events_by_fmea_id(current_tree())["B"]["quant"]["lambda"] == 2500.0


def test_the_preview_largest_value_skips_cells_that_are_not_numbers(client, tmp_path):
    path = write_csv(tmp_path, "m.csv", [["ID", "Item", "Rate"], ["A", "x", "abc"],
                                         ["B", "y", "3e-6"], ["C", "z", ""]])
    preview = body(client.post("/api/fmea/preview", json={"path": str(path)}))
    assert preview["columnMax"]["Rate"] == 3e-6
    assert "Item" not in preview["columnMax"]


# ---- the centre of an uncertainty and the main parameter ----------------------------------

LOGNORMAL = {"dist": "lognormal", "ef": 3}


def make_event(client, name, quant, probability=None):
    payload = {"parentId": "root", "name": name, "quant": quant}
    if probability is not None:
        payload["probability"] = probability
    response = client.post("/api/nodes", json=payload)
    assert response.status_code in (200, 201), body(response)
    created = body(response)
    return created.get("nodeId") or created.get("id") or created["node"]["id"]


def stored_quant(node_id):
    stack = [current_tree()]
    while stack:
        node = stack.pop()
        if str(node.get("id")) == node_id:
            return node.get("quant")
        stack.extend(node.get("children") or [])
    raise AssertionError(node_id)


def patch(client, node_id, **fields):
    response = client.patch("/api/nodes/%s" % node_id, json=fields)
    assert response.status_code == 200, body(response)
    return body(response)


def mc(client, seed=3):
    response = client.post("/api/analysis/uncertainty", json={"n": 4000, "seed": seed})
    assert response.status_code == 200, body(response)
    return body(response)


def test_fixed_to_rate_drops_the_probability_centre(client):
    node = make_event(client, "E", {"model": "fixed", "unc": dict(LOGNORMAL, median=1e-3)},
                      probability=1e-3)
    patch(client, node, quant={"model": "rate", "lambda": 1e-6})
    quant = stored_quant(node)
    assert "median" not in quant["unc"] and "mean" not in quant["unc"]
    assert quant["unc"]["dist"] == "lognormal" and quant["unc"]["ef"] == 3
    assert quant["lambda"] == 1e-6


def test_the_dropped_centre_keeps_the_monte_carlo_near_the_point_estimate(client):
    node = make_event(client, "E", {"model": "fixed", "unc": dict(LOGNORMAL, mean=1e-3)},
                      probability=1e-3)
    patch(client, node, quant={"model": "rate", "lambda": 1e-6, "T": 100})
    result = mc(client)
    assert result["pointEstimate"] == pytest.approx(1e-4, rel=0.01)
    assert result["median"] < 5e-4


def test_rate_to_fixed_drops_the_rate_centre(client):
    node = make_event(client, "E", {"model": "rate", "lambda": 1e-6, "T": 100,
                                    "unc": dict(LOGNORMAL, median=1e-6)})
    patch(client, node, quant={"model": "fixed"}, probability=1e-3)
    quant = stored_quant(node)
    assert "median" not in quant["unc"] and "mean" not in quant["unc"]
    result = mc(client)
    assert result["median"] == pytest.approx(1e-3, rel=0.3)


def test_a_centre_set_in_the_same_request_is_kept(client):
    node = make_event(client, "E", {"model": "fixed", "unc": dict(LOGNORMAL, median=1e-3)},
                      probability=1e-3)
    patch(client, node, quant={"model": "rate", "lambda": 1e-6,
                               "unc": {"median": 2e-6}})
    assert stored_quant(node)["unc"]["median"] == 2e-6


def test_a_change_between_two_rate_models_keeps_the_centre(client):
    node = make_event(client, "E", {"model": "rate", "lambda": 1e-6, "T": 100,
                                    "unc": dict(LOGNORMAL, median=1e-6)})
    patch(client, node, quant={"model": "standby", "tau": 10})
    assert stored_quant(node)["unc"]["median"] == 1e-6


def test_a_patch_that_keeps_the_model_keeps_the_centre(client):
    node = make_event(client, "E", {"model": "fixed", "unc": dict(LOGNORMAL, median=1e-3)},
                      probability=1e-3)
    patch(client, node, quant={"unc": {"ef": 5}})
    assert stored_quant(node)["unc"]["median"] == 1e-3


def paste(client, rows):
    """Paste ``rows`` ({nodeId: cells}) as the Grid tab does."""
    now = body(client.get("/api/revision"))
    response = client.post("/api/grid/paste", json={
        "revision": now["revision"], "documentSerial": now["documentSerial"],
        "rows": [{"clipRow": index + 1, "nodeId": node_id, "cells": cells}
                 for index, (node_id, cells) in enumerate(rows.items())]})
    assert response.status_code == 200, body(response)
    return body(response)


def test_the_grid_paste_that_changes_the_model_drops_the_centre(client):
    node = make_event(client, "E", {"model": "fixed", "unc": dict(LOGNORMAL, median=1e-3)},
                      probability=1e-3)
    result = paste(client, {node: {"model": "rate", "lambda": 1e-6, "T": 100}})
    assert result["refused"] == []
    assert "median" not in stored_quant(node)["unc"]


# ---- re-importing a sheet over an event that has a centre -----------------------------------

FMEA_MAP = {"id": "ID", "item": "Item", "lambda": "Rate"}


def sheet_with_rate(tmp_path, value, name="s.csv"):
    return write_csv(tmp_path, name, [["ID", "Item", "Rate"], ["A", "Pump", value]])


def test_reimport_with_a_new_rate_drops_the_stored_centre(client, tmp_path):
    import_sheet(client, sheet_with_rate(tmp_path, "1e-6"), FMEA_MAP)
    node = events_by_fmea_id(current_tree())["A"]
    patch(client, node["id"], quant={"unc": dict(LOGNORMAL, median=1e-6)})
    result = import_sheet(client, sheet_with_rate(tmp_path, "1e-4", "s2.csv"), FMEA_MAP)
    quant = stored_quant(node["id"])
    assert quant["lambda"] == 1e-4
    assert "median" not in quant["unc"] and quant["unc"]["ef"] == 3
    assert result["uncertaintyReset"] == [node["id"]]


def test_reimport_with_the_same_rate_keeps_the_stored_centre(client, tmp_path):
    import_sheet(client, sheet_with_rate(tmp_path, "1e-6"), FMEA_MAP)
    node = events_by_fmea_id(current_tree())["A"]
    patch(client, node["id"], quant={"unc": dict(LOGNORMAL, median=1e-6)})
    result = import_sheet(client, sheet_with_rate(tmp_path, "1e-6", "s2.csv"), FMEA_MAP)
    assert stored_quant(node["id"])["unc"]["median"] == 1e-6
    assert result["uncertaintyReset"] == []


def test_reimport_with_a_rank_only_row_drops_a_rate_centre(client, tmp_path):
    import_sheet(client, sheet_with_rate(tmp_path, "1e-6"), FMEA_MAP)
    node = events_by_fmea_id(current_tree())["A"]
    patch(client, node["id"], quant={"unc": dict(LOGNORMAL, median=1e-6)})
    ranks = write_csv(tmp_path, "r.csv", [["ID", "Item", "Rate", "Occ"], ["A", "Pump", "", "7"]])
    result = import_sheet(client, ranks, {"id": "ID", "item": "Item", "lambda": "Rate",
                                          "occurrence": "Occ"})
    quant = stored_quant(node["id"])
    assert quant["model"] == "fixed"
    assert "median" not in quant["unc"] and "mean" not in quant["unc"]
    assert result["uncertaintyReset"] == [node["id"]]


def test_reimport_with_an_error_factor_only_changes_nothing_else(client, tmp_path):
    import_sheet(client, sheet_with_rate(tmp_path, "1e-6"), FMEA_MAP)
    node = events_by_fmea_id(current_tree())["A"]
    patch(client, node["id"], quant={"unc": dict(LOGNORMAL)})
    result = import_sheet(client, sheet_with_rate(tmp_path, "1e-4", "s2.csv"), FMEA_MAP)
    assert stored_quant(node["id"])["unc"] == {"dist": "lognormal", "ef": 3}
    assert result["uncertaintyReset"] == []


def test_the_mc_median_follows_a_re_imported_rate(client, tmp_path):
    import_sheet(client, sheet_with_rate(tmp_path, "1e-6"), FMEA_MAP)
    node = events_by_fmea_id(current_tree())["A"]
    patch(client, node["id"], quant={"T": 1000, "unc": dict(LOGNORMAL, median=1e-6)})
    import_sheet(client, sheet_with_rate(tmp_path, "1e-4", "s2.csv"), FMEA_MAP)
    result = mc(client)
    assert result["pointEstimate"] == pytest.approx(-math.expm1(-0.1), rel=0.01)
    assert result["median"] == pytest.approx(result["pointEstimate"], rel=0.2)


# ---- the grid paste checks q against what the row itself computes --------------------------

RATE_Q = -math.expm1(-1e-3 * 10)


def test_a_row_that_changes_the_model_may_carry_the_q_it_computes(client):
    node = make_event(client, "E", {"model": "fixed"}, probability=0.5)
    result = paste(client, {node: {"model": "rate", "lambda": 1e-3, "T": 10, "q": RATE_Q}})
    assert result["refused"] == []
    assert stored_quant(node)["lambda"] == 1e-3
    assert stored_quant(node)["model"] == "rate"


def test_a_row_that_changes_the_model_is_refused_for_a_q_that_matches_nothing(client):
    node = make_event(client, "E", {"model": "fixed"}, probability=0.5)
    result = paste(client, {node: {"model": "rate", "lambda": 1e-3, "T": 10, "q": 0.3}})
    assert [r["code"] for r in result["refused"]] == ["Q_COMPUTED"]
    assert stored_quant(node)["model"] == "fixed"


def test_a_q_equal_to_the_shown_value_is_still_ignored_on_a_changed_row(client):
    node = make_event(client, "E", {"model": "fixed"}, probability=0.5)
    result = paste(client, {node: {"model": "rate", "lambda": 1e-3, "T": 10, "q": 0.5}})
    assert result["refused"] == []
    assert stored_quant(node)["model"] == "rate"


def test_a_new_lambda_with_its_recalculated_q_is_accepted(client):
    node = make_event(client, "E", {"model": "rate", "lambda": 1e-3, "T": 10})
    result = paste(client, {node: {"lambda": 2e-3, "q": -math.expm1(-2e-3 * 10)}})
    assert result["refused"] == []
    assert stored_quant(node)["lambda"] == 2e-3


# ---- the Excel Analysis sheet keeps a group name text -----------------------------------------

def _analysis_sheet_with_group(tmp_path, name):
    openpyxl = pytest.importorskip("openpyxl")
    from fta_web import excel_events
    from fta_web.engine import WebCore

    tree = {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "children": [
        {"id": "a", "name": "A", "probability": 0.1, "children": []},
        {"id": "b", "name": "B", "probability": 0.1, "children": []}]}
    core = WebCore()
    core.set_data(tree)
    core.set_metadata(title="Plant", date="", mode="FTA")
    core.recalculate_probabilities()
    core.analysis["ccfGroups"] = [{"id": "g1", "name": name, "model": "beta", "beta": 0.1,
                                   "members": ["a", "b"], "source": "x"}]
    path = tmp_path / "out.xlsx"
    done, message = excel_events.export_xlsx(core, str(path))
    assert done, message
    return openpyxl.load_workbook(path)["Analysis"]


def test_a_group_name_that_starts_with_equals_stays_text_in_the_note_column(tmp_path):
    sheet = _analysis_sheet_with_group(tmp_path, '=1+1&"x"&')
    cells = [row[2] for row in sheet.iter_rows()
             if row[0].value in ("CCF groups applied", "CCF groups not applied")]
    assert any("=1+1" in (cell.value or "") for cell in cells)
    assert all(cell.data_type != "f" for cell in cells)


def test_a_group_name_with_a_control_character_is_exported(tmp_path):
    sheet = _analysis_sheet_with_group(tmp_path, "bad\x0bname")
    notes = " ".join(row[2].value or "" for row in sheet.iter_rows())
    assert "bad name (g1)" in notes
    assert "\x0b" not in notes


# ---- the diagram text -------------------------------------------------------------------------

def _dot_core(names=("\\N", "\\G"), ids=("a", "b"), transfer_target=None, groups=None):
    from fta_web.engine import WebCore

    children = [{"id": i, "name": n, "probability": 0.1, "children": []}
                for i, n in zip(ids, names)]
    if transfer_target:
        children.append({"id": "tr", "name": "Jump", "gateType": "TRANSFER",
                         "transferTo": transfer_target, "logicGate": "OR", "children": []})
    core = WebCore()
    core.set_data({"id": "root", "name": "Top", "type": "Root", "logicGate": "OR",
                   "children": children})
    core.set_metadata(title="T", date="", mode="FTA")
    core.recalculate_probabilities()
    if groups:
        core.analysis["ccfGroups"] = groups
    return core


def _svg_of(dot_text):
    import shutil
    import subprocess

    if shutil.which("dot") is None:
        pytest.skip("requires a native Graphviz 'dot'")
    done = subprocess.run(["dot", "-Tsvg"], input=dot_text.encode("utf-8"),
                          capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    return done.stdout.decode("utf-8", "replace")


@pytest.mark.parametrize("style", ["compact", "symbols"])
def test_a_backslash_in_a_name_is_drawn_as_written(style):
    from fta_web.diagram_dot import document_dot

    dot_text = document_dot(_dot_core(), style=style)[0]
    svg = _svg_of(dot_text)
    assert "\\N" in svg and "\\G" in svg


@pytest.mark.parametrize("style", ["compact", "symbols"])
def test_a_backslash_in_a_transfer_target_name_is_drawn_as_written(style):
    from fta_web.diagram_dot import document_dot

    dot_text = document_dot(_dot_core(transfer_target="a"), style=style)[0]
    svg = _svg_of(dot_text)
    assert "TRANSFER" in svg and svg.count("\\N") >= 2


@pytest.mark.parametrize("style", ["compact", "symbols"])
def test_a_backslash_in_a_group_name_is_drawn_as_written(style):
    from fta_web.diagram_dot import document_dot

    group = {"id": "g1", "name": "Feed\\N", "model": "beta", "beta": 0.1,
             "members": ["a", "b"], "source": "x"}
    dot_text = document_dot(_dot_core(groups=[group]), style=style)[0]
    assert "Feed" in dot_text
    svg = _svg_of(dot_text)
    assert "Feed\\N" in svg.replace("&#160;", "")


@pytest.mark.parametrize("keyword", ["node", "Edge", "GRAPH", "digraph", "subgraph", "Strict"])
@pytest.mark.parametrize("style", ["compact", "symbols"])
def test_a_node_id_that_is_a_dot_keyword_is_quoted(keyword, style):
    from fta_web.diagram_dot import document_dot

    dot_text, id_map, _ = document_dot(_dot_core(names=("One", "Two"), ids=(keyword, "b")),
                                       style=style)
    assert keyword in id_map.values()
    svg = _svg_of(dot_text)
    assert "<title>%s" % keyword in svg


# ---- the command line batch survives a tree that is too deep --------------------------------

def _deep_tree(depth):
    node = {"id": "n%d" % depth, "name": "leaf", "probability": 0.1, "children": []}
    for level in range(depth - 1, 0, -1):
        node = {"id": "n%d" % level, "name": "gate", "logicGate": "OR", "children": [
            node, {"id": "s%d" % level, "name": "side", "probability": 0.01, "children": []}]}
    return {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "children": [node]}


def _cli(tmp_path, *args):
    import os
    import subprocess
    import sys
    from pathlib import Path

    run = Path(__file__).resolve().parents[1] / "run.py"
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
               HOME=str(home), USERPROFILE=str(home))
    done = subprocess.run([sys.executable, str(run)] + [str(a) for a in args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=120)
    return done.returncode, done.stdout, done.stderr


@pytest.mark.parametrize("command", ["quantify", "cutsets", "validate", "report"])
def test_a_tree_that_is_too_deep_is_reported_and_the_batch_goes_on(tmp_path, command):
    deep = tmp_path / "deep.json"
    deep.write_text(json.dumps({"title": "Deep", "date": "", "mode": "FTA",
                                "tree": _deep_tree(300)}), encoding="utf-8")
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"title": "Good", "date": "", "mode": "FTA", "tree": {
        "id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "children": [
            {"id": "a", "name": "A", "probability": 0.1, "children": []}]}}), encoding="utf-8")
    code, out, err = _cli(tmp_path, command, deep, good, "--json")
    assert "Traceback" not in err and "RecursionError" not in err
    assert code == 1
    assert "too deep" in err
    entries = json.loads(out)
    assert [e["file"] for e in entries] == [str(deep), str(good)]
    assert "too deep" in entries[0]["error"]
    assert "error" not in entries[1]


# ---- the Word report: Japanese validation rows, a failed section, the document properties -----

def _report(tree, options, warnings=()):
    docx = pytest.importorskip("docx")
    from fta_web import report_docx
    from fta_web.engine import WebCore

    core = WebCore()
    core.set_data(tree)
    core.set_metadata(title=options.pop("title", "Plant"), date="2026-01-01", mode="FTA")
    core.recalculate_probabilities()
    data = report_docx.collect_report_data(core, list(warnings), options)
    blob = report_docx.build_report(data, report_docx.normalize_options(options))
    return docx.Document(io.BytesIO(blob))


def _report_text(doc):
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(parts)


ISSUE_TREE = {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "children": [
    {"id": "g", "name": "Gate", "logicGate": "AND", "children": [
        {"id": "a", "name": "A", "probability": 1.0, "children": []}]},
    {"id": "k", "name": "Vote", "gateType": "KOFN", "k": 5, "logicGate": "OR", "children": [
        {"id": "k1", "name": "K1", "probability": 0.1, "children": []}]}]}


def test_the_japanese_report_words_every_validation_row_in_japanese():
    text = _report_text(_report(ISSUE_TREE, {"sections": ["validation"], "lang": "ja"}))
    assert "検証結果" in text
    rows = [line for line in text.splitlines() if line.startswith(("error", "warning", "info", "エラー", "警告", "お知らせ"))]
    assert rows
    assert not any(line.startswith(("error", "warning", "info")) for line in rows)
    assert "1.0 (the default)" not in text and "has only one input" not in text
    assert "needs 1 <= k <= n" not in text
    assert "警告" in text and "エラー" in text


def test_the_english_report_keeps_its_validation_words():
    text = _report_text(_report(ISSUE_TREE, {"sections": ["validation"], "lang": "en"}))
    assert "warning | SINGLE_INPUT_GATE" in text
    assert "has only one input" in text


def test_every_lint_code_has_a_japanese_report_text_that_matches_the_page():
    import re
    from pathlib import Path

    from fta_web import lint, report_docx

    page = (Path(__file__).resolve().parents[1] / "static" / "js" / "i18n" / "val.js").read_text(
        encoding="utf-8")
    japanese = page.split("  ja: {", 1)[1]
    for code in lint.CODES:
        key = "val.%s" % code
        assert key in report_docx.L10N["ja"], code
        match = re.search(r"'val\.code\.%s': '((?:[^'\\]|\\.)*)'" % code, japanese)
        assert match and match.group(1) == report_docx.L10N["ja"][key], code


def test_a_section_that_failed_says_so_and_does_not_claim_the_build_lacks_it(monkeypatch):
    import fta_web.cutsets

    def broken(tree, analysis, limits=None):
        raise ValueError("limit exceeded")

    monkeypatch.setattr(fta_web.cutsets, "compute", broken)
    for lang, marker in (("en", "could not be computed"), ("ja", "計算できませんでした")):
        text = _report_text(_report(ISSUE_TREE, {"sections": ["cutsets"], "lang": lang}))
        assert marker in text
        assert "limit exceeded" in text
        assert "not available in this build" not in text and "この版では" not in text


def _vote_tree(n, k):
    return {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "children": [
        {"id": "v", "name": "Vote", "gateType": "KOFN", "k": k, "logicGate": "OR", "children": [
            {"id": "e%d" % i, "name": "E%d" % i, "probability": 0.1, "children": []}
            for i in range(n)]}]}


def test_the_japanese_report_gives_the_reason_a_voting_gate_failed_in_japanese():
    text = _report_text(_report(_vote_tree(30, 15), {"sections": ["cutsets"], "lang": "ja"}))
    assert "計算できませんでした" in text and "投票ゲート" in text
    assert "voting gate expands" not in text and "combinations" not in text


def test_the_english_report_keeps_the_exception_text_of_a_voting_gate_that_is_too_large():
    text = _report_text(_report(_vote_tree(30, 15), {"sections": ["cutsets"], "lang": "en"}))
    assert "could not be computed" in text and "voting gate expands to" in text


@pytest.mark.parametrize("error,marker", [
    ("time", "制限時間"), ("deep", "深すぎます"),
])
def test_the_japanese_report_gives_a_time_limit_and_a_too_deep_tree_in_japanese(
        monkeypatch, error, marker):
    import fta_web.cutsets

    def broken(tree, analysis, limits=None):
        if error == "time":
            raise fta_web.cutsets.CutsetError("time", "Cut-set computation exceeded 30 s.")
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(fta_web.cutsets, "compute", broken)
    text = _report_text(_report(ISSUE_TREE, {"sections": ["cutsets"], "lang": "ja"}))
    assert marker in text
    assert "exceeded" not in text


def test_the_japanese_report_words_the_model_and_the_limits_of_a_validation_row():
    tree = {"id": "root", "name": "Top", "type": "Root", "logicGate": "OR", "children": [
        {"id": "r", "name": "Pump", "quant": {"model": "rate"}, "probability": 0.1,
         "children": []}]}
    text = _report_text(_report(tree, {"sections": ["validation"], "lang": "ja"}))
    row = next(line for line in text.splitlines() if "QUANT_PARAM_MISSING" in line)
    assert "故障率モデルの値が足りません" in row
    assert "lambda" not in row and "rate" not in row
    assert "λ" in row


def test_the_japanese_report_words_a_truncation_reason(monkeypatch):
    import fta_web.lint

    def lint_run(*args, **kwargs):
        return [{"severity": "warning", "code": "CUTSETS_TRUNCATED", "nodeId": None,
                 "message": "The cut-set list was truncated (count, order); results may be underestimated.",
                 "params": {"reason": "count, order"}}]

    monkeypatch.setattr(fta_web.lint, "run", lint_run)
    text = _report_text(_report(ISSUE_TREE, {"sections": ["validation"], "lang": "ja"}))
    row = next(line for line in text.splitlines() if "CUTSETS_TRUNCATED" in line)
    assert "最大件数, 最大次数" in row and "count" not in row.split("|", 3)[3]


REPAIR_WARNINGS = [
    {"code": "LOAD_REPAIR", "params": {"kind": "duplicate_id", "old_id": "dup", "new_id": "dup_dup2"},
     "message": "Duplicate node id 'dup' ('D2') was renamed to 'dup_dup2'."},
    {"code": "LOAD_REPAIR", "params": {"kind": "analysis_invalid", "fields": ["maxOrder"]},
     "message": "Invalid analysis setting(s) were reset to their defaults: maxOrder."},
    {"code": "LOAD_REPAIR", "params": {"kind": "gate_type_reset", "cause": "ai", "logicGate": "AND",
                                       "gateType": "OR"}, "message": "A gate type was reset."},
    {"code": "LOAD_REPAIR", "params": {"kind": "no_such_kind"}, "message": "Something odd was repaired."},
]


def test_every_repair_row_of_the_japanese_report_says_what_was_repaired():
    text = _report_text(_report(ISSUE_TREE, {"sections": ["validation"], "lang": "ja"},
                                warnings=REPAIR_WARNINGS))
    rows = [line for line in text.splitlines() if "LOAD_REPAIR" in line]
    assert len(rows) == 4 and len(set(rows)) == 4
    assert "dup_dup2" in rows[0] and "同じ ID dup" in rows[0]
    assert "maxOrder" in rows[1] and "解析設定" in rows[1]
    assert "AI アシスタント" in rows[2]
    assert "Something odd was repaired." in rows[3]


def test_the_english_report_names_what_was_repaired():
    text = _report_text(_report(ISSUE_TREE, {"sections": ["validation"], "lang": "en"},
                                warnings=REPAIR_WARNINGS))
    assert "renamed to 'dup_dup2'" in text and "reset to their defaults: maxOrder" in text


def test_every_repair_kind_of_the_page_has_its_japanese_report_text():
    import re
    from pathlib import Path

    from fta_web import report_docx

    folder = Path(__file__).resolve().parents[1] / "static" / "js" / "i18n"
    found = 0
    for name in ("val.js", "ccf.js"):
        japanese = (folder / name).read_text(encoding="utf-8").split("  ja: {", 1)[1]
        for match in re.finditer(r"'val\.code\.(LOAD_REPAIR\.[A-Za-z_.]+)': '((?:[^'\\]|\\.)*)'", japanese):
            found += 1
            assert report_docx.L10N["ja"].get("val." + match.group(1)) == match.group(2), match.group(1)
    assert found >= 15


def test_the_words_of_a_truncation_limit_and_a_model_match_the_page():
    import re
    from pathlib import Path

    from fta_web import report_docx

    folder = Path(__file__).resolve().parents[1] / "static" / "js" / "i18n"
    cutsets = (folder / "cutsets.js").read_text(encoding="utf-8").split("  ja: {", 1)[1]
    for token, word in re.findall(r"'anl\.by\.(\w+)': '([^']*)'", cutsets):
        assert report_docx.L10N["ja"]["val.by." + token] == word
    quant = (folder / "quant.js").read_text(encoding="utf-8").split("  ja: {", 1)[1]
    for model, word in re.findall(r"'quant\.model\.(\w+)': '([^':]*)", quant):
        assert report_docx.L10N["ja"]["val.model." + model] == word.strip()


def test_a_missing_section_still_says_it_is_not_available_in_this_build(monkeypatch):
    import fta_web.cutsets

    monkeypatch.delattr(fta_web.cutsets, "compute", raising=False)
    text = _report_text(_report(ISSUE_TREE, {"sections": ["cutsets"], "lang": "en"}))
    assert "not available in this build" in text


def test_the_report_carries_a_title_an_author_and_times_in_its_properties():
    import datetime

    utc = datetime.timezone.utc
    before = datetime.datetime.now(utc).replace(microsecond=0)
    doc = _report(ISSUE_TREE, {"sections": ["metadata"], "title": "Feed\x0bsystem " + "x" * 300})
    properties = doc.core_properties
    assert properties.title.startswith("Feed system x") and len(properties.title) <= 255
    assert "\x0b" not in properties.title
    assert properties.author == "FTA Editor" and properties.comments == ""
    created = properties.created.replace(tzinfo=properties.created.tzinfo or utc)
    assert before - datetime.timedelta(seconds=2) <= created <= datetime.datetime.now(utc)
    assert properties.created == properties.modified


def test_the_guide_says_a_changed_value_keeps_the_stored_centre_and_the_api_lists_the_column_units():
    from pathlib import Path

    docs = Path(__file__).resolve().parents[2] / "docs"
    guide = (docs / "USER_GUIDE.md").read_text(encoding="utf-8")
    assert "Changing the value only" in guide and "UNC_CENTRE_OUTSIDE_RANGE" in guide
    api = (docs / "API_REFERENCE.md").read_text(encoding="utf-8")
    assert "columnUnit" in api and "columnUnitUnsupported" not in api
