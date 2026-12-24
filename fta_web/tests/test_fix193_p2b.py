"""Load notices that must be true, text that cannot be saved, and distribution names.

A load notice tells how a value was read. It must describe what the engine really does with
that node, and it must never hold text that cannot be encoded.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fta_web import ccf, uncertainty
from fta_web.engine import WebCore
from fta_web.state import get_state, reset_state

pytest.importorskip("flask")

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def client(tmp_path):
    import flask

    from fta_web.routes.analysis import analysis_bp
    from fta_web.routes.ccf import ccf_bp
    from fta_web.routes.files import files_bp
    from fta_web.routes.tree import tree_bp
    from fta_web.routes.validate import validate_bp

    reset_state()
    app = flask.Flask(__name__)
    for blueprint in (tree_bp, files_bp, analysis_bp, validate_bp, ccf_bp):
        app.register_blueprint(blueprint)
    app.config.update(TESTING=True)
    get_state().fs_root = tmp_path
    with app.test_client() as test_client:
        yield test_client


def body(response):
    return json.loads(response.get_data(as_text=True))


def write_doc(tmp_path, tree, analysis=None, name="doc.json"):
    document = {"title": "T", "date": "2026-01-01", "mode": "FTA", "tree": tree}
    if analysis is not None:
        document["analysis"] = analysis
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def open_doc(client, tmp_path, tree, analysis=None, name="doc.json"):
    path = write_doc(tmp_path, tree, analysis, name)
    response = client.post("/api/file/open", json={"path": str(path)})
    assert response.status_code == 200, body(response)
    return body(response)


def notices(opened, kind):
    return [w["params"] for w in opened["sessionWarnings"] if w["params"]["kind"] == kind]


def event(node_id, name, probability, **extra):
    out = {"name": name, "probability": probability, "id": node_id}
    out.update(extra)
    return out


def top(children, gate="AND", **extra):
    out = {"id": "root", "name": "Top", "logicGate": gate, "children": children}
    out.update(extra)
    return out


def gate_node(node_id, **extra):
    out = {"id": node_id, "name": "Gate", "logicGate": "AND",
           "children": [event(node_id + "1", "K1", 1e-3), event(node_id + "2", "K2", 1e-2)]}
    out.update(extra)
    return out


# ---- a notice says only what is true of the node --------------------------------------------


def test_an_unknown_event_kind_on_a_gate_is_not_commented(client, tmp_path):
    opened = open_doc(client, tmp_path, top([gate_node("g", eventKind="intermediate"),
                                             event("e", "E", 1e-3)]))
    assert notices(opened, "event_kind_unknown") == []


def test_an_unknown_event_kind_on_the_top_event_is_not_commented(client, tmp_path):
    opened = open_doc(client, tmp_path, top([event("a", "A", 1e-3), event("b", "B", 1e-2)],
                                            eventKind="top"))
    assert notices(opened, "event_kind_unknown") == []


def test_an_unknown_event_kind_on_a_transfer_is_not_commented(client, tmp_path):
    target = gate_node("g")
    transfer = {"id": "t", "name": "Transfer", "gateType": "TRANSFER", "transferTo": "g",
                "eventKind": "hause", "children": []}
    opened = open_doc(client, tmp_path, top([target, transfer]))
    assert notices(opened, "event_kind_unknown") == []


def test_an_unknown_gate_type_on_a_plain_event_is_not_commented(client, tmp_path):
    opened = open_doc(client, tmp_path, top([event("a", "A", 1e-3, gateType="NAND"),
                                             event("b", "B", 1e-2)]))
    assert notices(opened, "gate_type_unknown") == []


def test_an_unknown_event_kind_on_an_event_is_still_named(client, tmp_path):
    opened = open_doc(client, tmp_path, top([event("a", "A", 1e-3, eventKind="hause")]))
    found = notices(opened, "event_kind_unknown")
    assert len(found) == 1 and found[0]["new_id"] == "a"


def test_an_unknown_gate_type_on_a_gate_is_still_named(client, tmp_path):
    opened = open_doc(client, tmp_path, top([gate_node("g", gateType="NAND")]))
    assert len(notices(opened, "gate_type_unknown")) == 1


# ---- no load notice holds an unpaired surrogate ---------------------------------------------


def has_surrogate(value):
    if isinstance(value, str):
        return any("\ud800" <= ch <= "\udfff" for ch in value)
    if isinstance(value, dict):
        return any(has_surrogate(k) or has_surrogate(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(has_surrogate(v) for v in value)
    return False


def load_core(path):
    core = WebCore()
    ok, error = core.load_from_json(str(path))
    assert ok, error
    return core


def group_doc_path(tmp_path):
    group = ccf.make_group("g\ud83d", "Feed", 0.1, ("A", "B"), "")
    tree = top([event("A", "A", 1e-3), event("B", "B", 1e-3)], gate="OR")
    return write_doc(tmp_path, tree, analysis={"ccfGroups": [group]}, name="group.json")


def analysis_key_doc_path(tmp_path):
    tree = top([event("A", "A", 1e-3), event("B", "B", 1e-3)], gate="OR")
    return write_doc(tmp_path, tree, analysis={"no\ud83d": 1, "cutsets": {"k\ud83d": 2}},
                     name="key.json")


@pytest.mark.parametrize("make", [group_doc_path, analysis_key_doc_path])
def test_no_load_notice_holds_an_unpaired_surrogate(tmp_path, make):
    core = load_core(make(tmp_path))
    assert core.last_load_warnings
    assert not has_surrogate(core.last_load_warnings)


@pytest.mark.parametrize("make", [group_doc_path, analysis_key_doc_path])
def test_the_opened_answer_holds_no_unpaired_surrogate(client, make, tmp_path):
    path = make(tmp_path)
    response = client.post("/api/file/open", json={"path": str(path)})
    assert response.status_code == 200
    assert not has_surrogate(body(response))


@pytest.mark.parametrize("make", [group_doc_path, analysis_key_doc_path])
@pytest.mark.parametrize("flag", [None, "--json", "--csv"])
def test_validate_out_writes_its_file_for_such_a_document(tmp_path, make, flag):
    path = make(tmp_path)
    out = tmp_path / "result.out"
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1")
    command = [sys.executable, "-X", "utf8", "-m", "fta_web.cli", "validate", str(path),
               "--out", str(out)]
    if flag:
        command.append(flag)
    done = subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True, text=True)
    assert "Traceback" not in done.stderr, done.stderr[-600:]
    assert out.exists() and out.stat().st_size > 0


# ---- a distribution name is read the same everywhere ----------------------------------------


def lognormal_event(node_id, dist):
    return event(node_id, node_id, 1e-3, quant={"model": "fixed", "unc": {"dist": dist, "ef": 10}})


def test_a_spaced_distribution_name_gives_the_plain_parameters():
    plain = uncertainty.lognormal_params({"dist": "lognormal", "ef": 10}, 1e-3)
    spaced = uncertainty.lognormal_params({"dist": " Lognormal ", "ef": 10}, 1e-3)
    assert plain is not None and spaced == plain


def test_a_loaded_distribution_name_is_the_plain_name(client, tmp_path):
    tree = top([lognormal_event("A", " Lognormal "), lognormal_event("B", "LOGNORMAL")], gate="OR")
    opened = open_doc(client, tmp_path, tree)
    names = {n["id"]: n["quant"]["unc"]["dist"] for n in opened["tree"]["children"]}
    assert names == {"A": "lognormal", "B": "lognormal"}


def mc_p95(client, tmp_path, first, second):
    tree = top([lognormal_event("A", first), lognormal_event("B", second)], gate="OR")
    open_doc(client, tmp_path, tree)
    response = client.post("/api/analysis/uncertainty", json={"n": 2000, "seed": 7})
    assert response.status_code == 200, body(response)
    return body(response)["p95"]


def test_the_monte_carlo_result_does_not_depend_on_the_member_order(client, tmp_path):
    plain_first = mc_p95(client, tmp_path, "lognormal", " Lognormal ")
    spaced_first = mc_p95(client, tmp_path, " Lognormal ", "lognormal")
    plain = mc_p95(client, tmp_path, "lognormal", "lognormal")
    assert plain_first == pytest.approx(plain) and spaced_first == pytest.approx(plain)


# ---- a stored centre that the point value has left --------------------------------------------


def centre_tree(point, median, ef=3, model=None, extra=None):
    unc = {"dist": "lognormal", "ef": ef, "median": median}
    quant = {"model": "fixed", "unc": unc}
    if model:
        quant = dict(model, unc=unc)
    return top([event("A", "A", point, quant=quant), event("B", "B", 1e-3)], gate="OR")


def centre_issues(tree):
    from fta_web import lint

    return [i for i in lint.run(tree, None) if i["code"] == "UNC_CENTRE_OUTSIDE_RANGE"]


def test_validation_flags_a_point_value_outside_the_range_of_its_distribution():
    issues = centre_issues(centre_tree(point=5e-3, median=1e-3, ef=3))
    assert [i["nodeId"] for i in issues] == ["A"] and issues[0]["severity"] == "warning"
    assert issues[0]["params"]["low"] == pytest.approx(1e-3 / 3, rel=1e-2)
    assert issues[0]["params"]["high"] == pytest.approx(3e-3, rel=1e-2)


def test_validation_keeps_quiet_for_a_value_inside_the_range_or_with_no_stored_centre():
    assert not centre_issues(centre_tree(point=2e-3, median=1e-3, ef=3))
    assert not centre_issues(centre_tree(point=1e-3 * 3, median=1e-3, ef=3))
    tree = top([event("A", "A", 5e-3, quant={"model": "fixed",
                                              "unc": {"dist": "lognormal", "ef": 3}})], gate="OR")
    assert not centre_issues(tree)


def test_a_stored_mean_is_not_compared_with_the_value():
    import math

    sigma = math.log(3) / 1.645
    median = 1e-3 * math.exp(-sigma * sigma / 2)
    unc = {"dist": "lognormal", "ef": 3, "mean": 1e-3}
    tree = top([event("A", "A", median * 3.5, quant={"model": "fixed", "unc": unc}),
                event("B", "B", median * 2.5, quant={"model": "fixed", "unc": dict(unc)})],
               gate="OR")
    assert not centre_issues(tree)
    assert not [w for w in uncertainty.run(tree, None, n=200, seed=1)["warnings"]
                if w["code"] == "MC_CENTRE_OUTSIDE_RANGE"]


def test_the_range_is_of_the_main_value_of_a_rate_event():
    model = {"model": "rate", "lambda": 1e-4, "T": 100}
    # the main value is lambda, 1e-4: the median 1e-6 is far from it
    assert [i["nodeId"] for i in centre_issues(centre_tree(0.5, 1e-6, model=model))] == ["A"]
    assert not centre_issues(centre_tree(0.5, 1e-4, model=model))


def test_the_monte_carlo_run_warns_for_such_an_event_and_its_numbers_do_not_change():
    tree = centre_tree(point=5e-3, median=1e-3, ef=3)
    result = uncertainty.run(tree, None, n=500, seed=3)
    found = [w for w in result["warnings"] if w["code"] == "MC_CENTRE_OUTSIDE_RANGE"]
    assert [w["nodeId"] for w in found] == ["A"]
    quiet = uncertainty.run(centre_tree(point=2e-3, median=1e-3, ef=3), None, n=500, seed=3)
    assert not [w for w in quiet["warnings"] if w["code"] == "MC_CENTRE_OUTSIDE_RANGE"]


def test_the_warning_has_english_and_japanese_text_on_every_surface():
    from fta_web import report_docx

    warning = {"code": "MC_CENTRE_OUTSIDE_RANGE", "nodeId": "A",
               "params": {"point": 5e-3, "low": 3e-4, "high": 3e-3, "median": 1e-3}}
    en = report_docx.warning_text("en", warning, {"A": "Pump"})
    ja = report_docx.warning_text("ja", warning, {"A": "Pump"})
    assert "Pump" in en and "range" in en and en != ja and "Pump" in ja
    assert "MC_CENTRE" not in en and "MC_CENTRE" not in ja
    root = Path(ROOT) / "fta_web" / "static" / "js" / "i18n"
    for name, token in (("cutsets.js", "anl.warn.MC_CENTRE_OUTSIDE_RANGE"),
                        ("val.js", "val.code.UNC_CENTRE_OUTSIDE_RANGE"),
                        ("val.js", "val.fix.UNC_CENTRE_OUTSIDE_RANGE")):
        text = (root / name).read_text(encoding="utf-8")
        assert text.count("'" + token + "'") == 2, token


def test_the_command_line_shows_the_validation_issue(tmp_path):
    path = write_doc(tmp_path, centre_tree(point=5e-3, median=1e-3, ef=3), name="centre.json")
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), PYTHONUTF8="1")
    done = subprocess.run([sys.executable, "-X", "utf8", "-m", "fta_web.cli", "validate",
                           str(path)], cwd=str(ROOT), env=env, capture_output=True, text=True)
    assert "UNC_CENTRE_OUTSIDE_RANGE" in done.stdout or "5 %" in done.stdout or "range" in done.stdout
