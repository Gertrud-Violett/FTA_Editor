"""Loading a file, CCF groups from a file, and ids that contain a slash.

A file written by hand or by another program must either load as the writer meant it or say,
in a load notice the reader sees, what was read as something else. These tests open files
through the API (as the page does) and read the numbers back.
"""
import json
import math
from pathlib import Path

import pytest

from fta_web import ccf, uncertainty
from fta_web.engine import WebCore
from fta_web.state import get_state, reset_state

pytest.importorskip("flask")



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


def summary(client):
    response = client.get("/api/analysis/summary")
    assert response.status_code == 200, body(response)
    return body(response)


def validate_codes(client):
    return [issue["code"] for issue in body(client.get("/api/analysis/validate"))["issues"]]


def kinds(opened):
    return [w["params"]["kind"] for w in opened["sessionWarnings"]]


def all_nodes(tree):
    stack = [tree]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.get("children") or []))


def by_name(tree, name):
    return next(n for n in all_nodes(tree) if n["name"] == name)


def event(node_id, name, probability, **extra):
    out = {"name": name, "probability": probability}
    if node_id is not None:
        out["id"] = node_id
    out.update(extra)
    return out


def top(children, gate="AND", node_id="root"):
    return {"id": node_id, "name": "Top", "logicGate": gate, "children": children}


# ---- an event without an id ---------------------------------------------------------------


def idless_tree(sensor_first):
    pump = event("root_0", "Pump fails", 0.5)
    valve = event("root_1", "Valve fails", 0.001, links=[{"target_id": "root_0", "relation": "OR"}])
    sensor = event(None, "Sensor fails", 1e-6)
    return top([sensor, pump, valve] if sensor_first else [pump, valve, sensor])


def test_an_event_without_an_id_does_not_take_the_id_of_a_later_event(client, tmp_path):
    first = open_doc(client, tmp_path, idless_tree(True), name="first.json")
    walk_first = summary(client)["treeWalk"]
    assert "duplicate_id" not in kinds(first)
    tree = first["tree"]
    assert by_name(tree, "Pump fails")["id"] == "root_0"
    assert by_name(tree, "Valve fails")["links"][0]["target_id"] == "root_0"
    assert by_name(tree, "Sensor fails")["id"] not in ("root_0", "root_1")

    open_doc(client, tmp_path, idless_tree(False), name="last.json")
    walk_last = summary(client)["treeWalk"]
    assert walk_first == pytest.approx(walk_last, rel=1e-12)
    assert walk_first == pytest.approx(1e-6 * 0.5 * (1 - 0.5 * 0.999), rel=1e-9)


def test_an_event_without_an_id_does_not_take_an_id_that_a_link_names_but_no_node_has(client, tmp_path):
    ghost = event("valve", "Valve fails", 0.001, links=[{"target_id": "root_0", "relation": "OR"}])
    tree = top([event(None, "Sensor fails", 1e-6), ghost], gate="OR")
    opened = open_doc(client, tmp_path, tree)
    assert by_name(opened["tree"], "Sensor fails")["id"] != "root_0"


def test_a_transfer_still_points_at_the_event_it_named(client, tmp_path):
    tree = top([
        event(None, "Sensor fails", 1e-6),
        event("root_0", "Pump fails", 0.5),
        {"id": "t", "name": "Moved", "gateType": "TRANSFER", "logicGate": "OR",
         "transferTo": "root_0", "children": []},
    ], gate="OR")
    opened = open_doc(client, tmp_path, tree)
    assert "duplicate_id" not in kinds(opened)
    assert by_name(opened["tree"], "Moved")["transferTo"] == "root_0"
    assert by_name(opened["tree"], "Moved")["calculatedProbability"] == pytest.approx(0.5)


def test_ids_given_to_events_without_one_are_free_and_distinct(client, tmp_path):
    tree = top([
        event(None, "One", 0.1),
        event(None, "Two", 0.2),
        event("root_0_0", "Deep owner", 0.3, children=[]),
        {"name": "Parent", "logicGate": "OR", "children": [
            event(None, "Child one", 0.1), event(None, "Child two", 0.1)]},
    ])
    opened = open_doc(client, tmp_path, tree)
    ids = [n["id"] for n in all_nodes(opened["tree"])]
    assert len(ids) == len(set(ids))
    assert by_name(opened["tree"], "Deep owner")["id"] == "root_0_0"
    assert "duplicate_id" not in kinds(opened)


def test_a_top_event_without_an_id_leaves_a_child_called_root_0_alone(client, tmp_path):
    tree = top([event("root_0", "Real", 0.1, links=[]),
                event("b", "Other", 0.2, links=[{"target_id": "root_0", "relation": "OR"}])])
    del tree["id"]
    opened = open_doc(client, tmp_path, tree)
    assert opened["tree"]["id"] == "root"
    assert by_name(opened["tree"], "Real")["id"] == "root_0"
    assert by_name(opened["tree"], "Other")["links"][0]["target_id"] == "root_0"
    assert by_name(opened["tree"], "Other")["calculatedProbability"] == pytest.approx(1 - 0.9 * 0.8)


def test_the_numeric_id_zero_is_an_id(client, tmp_path):
    tree = top([event(0, "Zero", 0.5),
                event("b", "Valve", 0.001, links=[{"target_id": 0, "relation": "OR"}])])
    opened = open_doc(client, tmp_path, tree)
    assert by_name(opened["tree"], "Zero")["id"] == "0"
    assert "DANGLING_LINK" not in validate_codes(client)
    assert summary(client)["treeWalk"] == pytest.approx(0.5 * (1 - 0.5 * 0.999))


# ---- a child called root under a top event with another id ----------------------------------


def root_child_tree(child_id, relation="AND", via="link"):
    child = event(child_id, "Child", 0.01 if via == "link" else 0.5)
    if via == "link":
        first = event("a", "A", 0.1, links=[{"target_id": child_id, "relation": relation}])
    else:
        first = {"id": "t", "name": "Moved", "gateType": "TRANSFER", "logicGate": "OR",
                 "transferTo": child_id, "children": []}
    return top([first, child], gate="OR", node_id="TOP")


@pytest.mark.parametrize("relation", ["AND", "OR"])
def test_a_link_to_a_child_called_root_follows_it_when_the_top_event_is_renamed(
        client, tmp_path, relation):
    open_doc(client, tmp_path, root_child_tree("b", relation), name="plain.json")
    want = summary(client)
    opened = open_doc(client, tmp_path, root_child_tree("root", relation), name="clash.json")
    got = summary(client)
    assert got["treeWalk"] == pytest.approx(want["treeWalk"], rel=1e-12)
    assert got["headline"] == pytest.approx(want["headline"], rel=1e-12)
    assert opened["tree"]["id"] == "root"
    child = by_name(opened["tree"], "Child")
    assert child["id"] != "root"
    assert by_name(opened["tree"], "A")["links"][0]["target_id"] == child["id"]
    assert "CYCLIC_LINK" not in validate_codes(client)
    moved = [w["params"] for w in opened["sessionWarnings"] if w["params"]["kind"] == "reserved_id"]
    assert len(moved) == 1 and moved[0]["old_id"] == "root" and moved[0]["new_id"] == child["id"]


def test_a_transfer_to_a_child_called_root_follows_it(client, tmp_path):
    open_doc(client, tmp_path, root_child_tree("b", via="transfer"), name="plain.json")
    want = summary(client)["treeWalk"]
    opened = open_doc(client, tmp_path, root_child_tree("root", via="transfer"), name="clash.json")
    assert summary(client)["treeWalk"] == pytest.approx(want, rel=1e-12)
    assert want == pytest.approx(0.75)
    child = by_name(opened["tree"], "Child")
    assert by_name(opened["tree"], "Moved")["transferTo"] == child["id"]
    assert "TRANSFER_CYCLE" not in validate_codes(client)


def test_a_ccf_member_called_root_follows_the_child_that_held_the_id(client, tmp_path):
    tree = top([event("root", "Pump A", 1e-3), event("B", "Pump B", 1e-3)], gate="OR", node_id="TOP")
    group = ccf.make_group("g1", "Feed", 0.1, ("root", "B"), "src")
    opened = open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    child = by_name(opened["tree"], "Pump A")
    listing = body(client.get("/api/ccf/groups"))
    assert listing["groups"][0]["members"] == [child["id"], "B"]
    assert listing["ccf"]["notApplied"] == []


# ---- a gate type without a logicGate ---------------------------------------------------------


def gate_file(gate_type, logic):
    gate = {"id": "root", "name": "Top", "gateType": gate_type, "children": [
        event("a", "A", 1e-3), event("b", "B", 1e-2)]}
    if logic is not None:
        gate["logicGate"] = logic
    return gate


@pytest.mark.parametrize("gate_type", ["AND", "INHIBIT", "PAND"])
@pytest.mark.parametrize("missing", [None, "", "  "])
def test_a_gate_type_without_a_logic_gate_keeps_its_gate(client, tmp_path, gate_type, missing):
    open_doc(client, tmp_path, gate_file(gate_type, "AND"), name="explicit.json")
    want = summary(client)["treeWalk"]
    assert want < 1e-4
    opened = open_doc(client, tmp_path, gate_file(gate_type, missing), name="missing.json")
    assert summary(client)["treeWalk"] == pytest.approx(want, rel=1e-12)
    assert opened["tree"]["gateType"] == gate_type
    assert opened["tree"]["logicGate"] == ("AND" if gate_type in ("AND", "INHIBIT", "PAND") else "OR")
    assert "gate_type_reset" not in kinds(opened)


def test_a_desktop_edit_to_or_still_wins_over_a_stale_gate_type(client, tmp_path):
    opened = open_doc(client, tmp_path, gate_file("AND", "OR"))
    assert "gate_type" not in opened["tree"]
    assert "gate_type_reset" in kinds(opened)


# ---- values of a hand-written file that were read as something else ------------------------------


def house_tree(state, kind="house"):
    house = event("h", "House", 1.0, eventKind=kind)
    if state is not None:
        house["houseState"] = state
    return top([house, event("e", "Event", 1e-3)])


@pytest.mark.parametrize("state", [True, 1, "true", " True ", "1"])
def test_a_house_event_that_reads_as_on_is_on_and_says_so(client, tmp_path, state):
    opened = open_doc(client, tmp_path, house_tree(state))
    assert summary(client)["treeWalk"] == pytest.approx(1e-3)
    assert by_name(opened["tree"], "House")["houseState"] is True
    assert ("house_state_repaired" in kinds(opened)) == (state is not True)


@pytest.mark.parametrize("state", [0, "false", "0"])
def test_a_house_event_that_reads_as_off_is_off(client, tmp_path, state):
    opened = open_doc(client, tmp_path, house_tree(state))
    assert by_name(opened["tree"], "House")["houseState"] is False
    assert summary(client)["treeWalk"] == 0.0
    assert "house_state_repaired" in kinds(opened)


@pytest.mark.parametrize("state", ["maybe", 2, [1], {"on": 1}])
def test_a_house_state_that_is_not_on_or_off_is_named(client, tmp_path, state):
    opened = open_doc(client, tmp_path, house_tree(state))
    assert "house_state_invalid" in kinds(opened)
    assert "LOAD_REPAIR" in validate_codes(client)


def test_a_missing_house_state_is_not_a_notice(client, tmp_path):
    opened = open_doc(client, tmp_path, house_tree(None))
    assert not [k for k in kinds(opened) if k.startswith("house_state")]


def test_an_unknown_quant_model_is_named(client, tmp_path):
    tree = top([event("a", "A", 1e-5, quant={"model": "weibull", "lambda": 1e-6})])
    opened = open_doc(client, tmp_path, tree)
    notices = [w["params"] for w in opened["sessionWarnings"]
               if w["params"]["kind"] == "quant_model_unknown"]
    assert len(notices) == 1 and notices[0]["model"] == '"weibull"' and notices[0]["new_id"] == "a"
    assert "LOAD_REPAIR" in validate_codes(client)


def test_a_quant_model_in_another_case_is_the_known_model(client, tmp_path):
    tree = top([event("a", "A", 1.0, quant={"model": " Rate ", "lambda": 1e-6, "T": 100.0})])
    opened = open_doc(client, tmp_path, tree)
    assert "quant_model_unknown" not in kinds(opened)
    assert by_name(opened["tree"], "A")["probability"] == pytest.approx(1e-4, rel=1e-3)


def test_a_link_relation_with_spaces_is_and(client, tmp_path):
    def doc(relation):
        return top([event("a", "A", 1e-3),
                    event("b", "B", 1e-2, links=[{"target_id": "a", "relation": relation}])],
                   gate="OR")

    open_doc(client, tmp_path, doc("AND"), name="plain.json")
    want = summary(client)["treeWalk"]
    opened = open_doc(client, tmp_path, doc(" and "), name="spaced.json")
    assert summary(client)["treeWalk"] == pytest.approx(want, rel=1e-12)
    assert by_name(opened["tree"], "B")["links"][0]["relation"] == "AND"


def test_a_link_relation_that_is_neither_and_nor_or_is_named(client, tmp_path):
    tree = top([event("a", "A", 1e-3),
                event("b", "B", 1e-2, links=[{"target_id": "a", "relation": "XOR"}])], gate="OR")
    opened = open_doc(client, tmp_path, tree)
    notices = [w["params"] for w in opened["sessionWarnings"]
               if w["params"]["kind"] == "link_relation_invalid"]
    assert len(notices) == 1 and notices[0]["relation"] == '"XOR"' and notices[0]["new_id"] == "b"


# ---- Monte Carlo with an error factor beyond the float range ---------------------------------------


HUGE = 10 ** 400


@pytest.mark.parametrize("field", ["ef", "median", "mean"])
def test_lognormal_params_treats_a_value_beyond_the_float_range_as_unusable(field):
    unc = {"dist": "lognormal", "ef": 3.0}
    if field != "mean":
        unc["median"] = 1e-3
    unc[field] = HUGE
    got = uncertainty.lognormal_params(unc, 1e-3)
    if field == "ef":
        assert got is None
    else:
        assert got is not None and math.isfinite(got["median"]) and got["median"] > 0
        if field == "median":
            assert got["median"] == pytest.approx(1e-3)


@pytest.mark.parametrize("ef", [float("inf"), float("nan"), 1e999])
def test_lognormal_params_refuses_a_non_finite_error_factor(ef):
    assert uncertainty.lognormal_params({"dist": "lognormal", "ef": ef}, 1e-3) is None


@pytest.mark.parametrize("field", ["ef", "median", "mean"])
def test_the_uncertainty_run_survives_a_huge_number_in_the_file(client, tmp_path, field):
    unc = {"dist": "lognormal", "ef": 3}
    if field != "mean":
        unc["median"] = 1e-3
    unc[field] = HUGE
    tree = top([event("a", "A", 1e-3, quant={"model": "fixed", "unc": unc}),
                event("b", "B", 1e-3)], gate="OR")
    path = tmp_path / "huge.json"
    path.write_text(json.dumps({"title": "T", "date": "d", "mode": "FTA", "tree": tree}), encoding="utf-8")
    assert client.post("/api/file/open", json={"path": str(path)}).status_code == 200
    response = client.post("/api/analysis/uncertainty", json={"n": 200, "seed": 1})
    assert response.status_code == 200, body(response)


# ---- CCF groups from a file -------------------------------------------------------------------------


def pump(node_id, name, q=1e-3):
    return event(node_id, name, q, eventKind="basic")


def dup_tree():
    return top([
        {"id": "G1", "name": "Pumps fail", "logicGate": "AND",
         "children": [pump("A", "First A"), pump("B", "Pump B")]},
        {"id": "G2", "name": "Other", "logicGate": "AND",
         "children": [pump("A", "Second A"), pump("D", "Pump D")]},
    ], gate="OR")


def group_status(client, group_id="g1"):
    listing = body(client.get("/api/ccf/groups"))
    return next(g for g in listing["groups"] if g["id"] == group_id)


def reasons(client):
    listing = body(client.get("/api/ccf/groups"))
    return [n.get("code") or n for n in (listing["ccf"].get("notApplied") or [])]


def refused_codes(client):
    listing = body(client.get("/api/ccf/groups"))
    codes = []
    for group in listing["groups"]:
        status = group.get("status") or {}
        for finding in status.get("findings") or status.get("errors") or []:
            codes.append(finding.get("code"))
    return codes


def test_a_group_refused_for_a_repeated_member_id_stays_refused_after_save_and_reopen(client, tmp_path):
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "src")
    open_doc(client, tmp_path, dup_tree(), analysis={"ccfGroups": [group]}, name="dup.json")
    assert "CCF_MEMBER_RENAMED" in validate_codes(client)
    refused = summary(client)["headline"]

    saved = tmp_path / "saved.json"
    assert client.post("/api/file/save-as", json={"path": str(saved)}).status_code == 200
    stored = json.loads(saved.read_text(encoding="utf-8"))["analysis"]["ccfGroups"][0]
    assert stored["unresolvedMembers"] == ["A"]

    reopened = open_doc(client, tmp_path, json.loads(saved.read_text(encoding="utf-8"))["tree"],
                        analysis=json.loads(saved.read_text(encoding="utf-8"))["analysis"],
                        name="again.json")
    assert "CCF_MEMBER_RENAMED" in validate_codes(client)
    assert summary(client)["headline"] == pytest.approx(refused, rel=1e-12)
    listed = body(client.get("/api/ccf/groups"))["groups"][0]
    assert "unresolvedMembers" not in listed
    assert reopened["analysis"]["ccfGroups"][0].get("unresolvedMembers") is None


def test_choosing_the_members_again_ends_the_refusal_and_the_saved_mark(client, tmp_path):
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "src")
    open_doc(client, tmp_path, dup_tree(), analysis={"ccfGroups": [group]}, name="dup.json")
    changed = client.patch("/api/ccf/groups/g1", json={"members": ["A", "B"]})
    assert changed.status_code == 200, body(changed)
    assert "CCF_MEMBER_RENAMED" not in validate_codes(client)
    saved = tmp_path / "saved.json"
    assert client.post("/api/file/save-as", json={"path": str(saved)}).status_code == 200
    stored = json.loads(saved.read_text(encoding="utf-8"))["analysis"]["ccfGroups"][0]
    assert "unresolvedMembers" not in stored


def test_a_group_text_with_an_unpaired_surrogate_is_repaired_on_load_and_saves(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g1", "Feed \ud83d", 0.1, ("A", "B"), "Handbook \ud83d")
    document = {"title": "T", "date": "d", "mode": "FTA", "tree": tree,
                "analysis": {"ccfGroups": [group]}}
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    opened = body(client.post("/api/file/open", json={"path": str(path)}))
    notices = [w["params"] for w in opened["sessionWarnings"] if w["params"]["kind"] == "invalid_text"]
    assert notices and any("ccfGroups" in f for n in notices for f in n["fields"])
    stored = body(client.get("/api/ccf/groups"))["groups"][0]
    assert stored["name"] == "Feed \ufffd" and stored["source"] == "Handbook \ufffd"
    assert client.post("/api/file/save-as", json={"path": str(tmp_path / "ok.json")}).status_code == 200


def test_a_group_without_a_usable_id_can_be_deleted(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    bare = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "")
    del bare["id"]
    numeric = ccf.make_group(7, "Other", 0.1, ("A", "B"), "")
    opened = open_doc(client, tmp_path, tree, analysis={"ccfGroups": [bare, numeric]})
    assert "ccf_group_id" in kinds(opened)
    listing = body(client.get("/api/ccf/groups"))
    ids = [g["id"] for g in listing["groups"]]
    assert all(isinstance(i, str) and i for i in ids) and len(set(ids)) == 2
    # The id is a handle for this session: the group is still refused as before.
    assert "CCF_BAD_PARAMETER" in validate_codes(client)
    for group_id in ids:
        assert client.delete("/api/ccf/groups/" + group_id).status_code == 200
    assert body(client.get("/api/ccf/groups"))["groups"] == []


def test_a_saved_file_keeps_the_group_id_it_was_given(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    bare = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "")
    del bare["id"]
    numeric = ccf.make_group(7, "Other", 0.1, ("A", "B"), "")
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [bare, numeric]})
    saved = tmp_path / "saved.json"
    assert client.post("/api/file/save-as", json={"path": str(saved)}).status_code == 200
    stored = json.loads(saved.read_text(encoding="utf-8"))["analysis"]["ccfGroups"]
    assert "id" not in stored[0] and stored[1]["id"] == 7


def test_two_missing_members_can_be_removed_one_by_one(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B", "X", "Y"), "")
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    first = client.patch("/api/ccf/groups/g1", json={"members": ["A", "B", "Y"]})
    assert first.status_code == 200, body(first)
    second = client.patch("/api/ccf/groups/g1", json={"members": ["A", "B"]})
    assert second.status_code == 200, body(second)
    assert group_status(client)["members"] == ["A", "B"]


def test_a_new_unknown_member_is_still_refused(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B", "X"), "")
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    refused = client.patch("/api/ccf/groups/g1", json={"members": ["A", "B", "X", "Z"]})
    assert refused.status_code == 400
    created = client.post("/api/ccf/groups", json={
        "name": "New", "model": "beta", "beta": 0.1, "members": ["A", "X"]})
    assert created.status_code == 400


def identical_members(client, tmp_path, second_unc):
    a = pump("A", "Pump A")
    b = pump("B", "Pump B")
    if second_unc is not None:
        b["quant"] = {"model": "fixed", "unc": second_unc}
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "")
    open_doc(client, tmp_path, top([a, b], gate="OR"), analysis={"ccfGroups": [group]})
    return body(client.get("/api/ccf/groups"))["ccf"]


@pytest.mark.parametrize("dist", ["none", " None ", ""])
def test_members_with_no_uncertainty_are_identical_whatever_it_is_called(client, tmp_path, dist):
    block = identical_members(client, tmp_path, {"dist": dist})
    assert block["notApplied"] == []
    assert "CCF_MEMBERS_DIFFER" not in validate_codes(client)


def test_members_with_different_uncertainty_still_differ(client, tmp_path):
    identical_members(client, tmp_path, {"dist": "lognormal", "median": 1e-3, "ef": 3.0})
    assert "CCF_MEMBERS_DIFFER" in validate_codes(client)


@pytest.mark.parametrize("stored", [["x"], {"a": 1}, 3.5, None])
def test_a_group_can_be_created_beside_a_group_with_an_odd_id(client, tmp_path, stored):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    odd = ccf.make_group("g1", "Odd", 0.1, ("A", "B"), "")
    odd["id"] = stored
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [odd]})
    # Put the odd id back in the session as a stored value: the route must cope with any file value.
    get_state().core.analysis["ccfGroups"][0]["id"] = stored
    created = client.post("/api/ccf/groups", json={
        "name": "New", "model": "beta", "beta": 0.1, "members": ["A", "B"]})
    assert created.status_code == 200, body(created)
    assert body(created)["group"]["id"] == "g1"


# ---- ids that contain a slash ----------------------------------------------------------------------


def slash_tree():
    return top([event("/x", "Slash x", 0.1), event("x", "Plain x", 0.2),
                event("/y", "Slash y", 0.3), event("a//b", "Double", 0.4)], gate="OR")


def probability_of(client, node_id):
    from urllib.parse import quote
    response = client.get("/api/nodes/" + quote(node_id, safe=""))
    assert response.status_code == 200, (node_id, response.status_code)
    return body(response)["node"]["probability"]


def test_a_node_whose_id_starts_with_a_slash_is_edited_and_not_its_neighbour(client, tmp_path):
    from urllib.parse import quote
    open_doc(client, tmp_path, slash_tree())
    patched = client.patch("/api/nodes/" + quote("/x", safe=""), json={"probability": 0.5})
    assert patched.status_code == 200, (patched.status_code, patched.get_data(as_text=True)[:200])
    assert probability_of(client, "/x") == 0.5
    assert probability_of(client, "x") == 0.2


def test_a_node_whose_id_starts_with_a_slash_is_deleted_and_not_its_neighbour(client, tmp_path):
    from urllib.parse import quote
    open_doc(client, tmp_path, slash_tree())
    deleted = client.delete("/api/nodes/" + quote("/x", safe=""))
    assert deleted.status_code == 200, deleted.status_code
    ids = [n["id"] for n in body(client.get("/api/nodes"))["nodes"]]
    assert "/x" not in ids and "x" in ids


def test_a_node_with_slashes_and_no_shorter_namesake_can_be_read_and_edited(client, tmp_path):
    from urllib.parse import quote
    open_doc(client, tmp_path, slash_tree())
    assert probability_of(client, "/y") == 0.3
    assert probability_of(client, "a//b") == 0.4
    patched = client.patch("/api/nodes/" + quote("/y", safe=""), json={"probability": 0.35})
    assert patched.status_code == 200
    assert probability_of(client, "/y") == 0.35


def test_a_node_with_a_leading_slash_can_be_moved(client, tmp_path):
    from urllib.parse import quote
    parent = {"id": "/p", "name": "Parent", "logicGate": "OR", "children": [event("/c", "C", 0.1)]}
    tree = top([parent, event("/q", "Child", 0.2)], gate="OR")
    open_doc(client, tmp_path, tree)
    moved = client.post("/api/nodes/" + quote("/q", safe="") + "/move",
                        json={"newParentId": "/p", "index": 0})
    assert moved.status_code == 200, (moved.status_code, body(moved))
    shown = body(client.get("/api/state"))["tree"]
    holder = next(n for n in shown["children"] if n["id"] == "/p")
    assert [c["id"] for c in holder["children"]][0] == "/q"


def test_a_ccf_group_whose_id_starts_with_a_slash_is_edited(client, tmp_path):
    from urllib.parse import quote
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("/g", "Feed", 0.1, ("A", "B"), "")
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    patched = client.patch("/api/ccf/groups/" + quote("/g", safe=""), json={"name": "Renamed"})
    assert patched.status_code == 200, patched.status_code


# ---- a repair that comes after another one must see its result ------------------------------------


def dup_link_tree(relations):
    return top([
        {"id": "g", "name": "Gate", "logicGate": "AND",
         "children": [event("a", "A", 1e-3), event("c", "C", 1e-3)]},
        event("b", "B", 1e-2, links=[{"target_id": "a", "relation": r} for r in relations]),
    ], gate="OR")


def node_value(opened, name):
    return by_name(opened["tree"], name)["calculatedProbability"]


def test_a_spaced_and_link_beside_an_or_link_to_the_same_target_is_not_dropped(client, tmp_path):
    open_doc(client, tmp_path, dup_link_tree(["AND", "OR"]), name="plain.json")
    want = summary(client)["headline"]
    opened = open_doc(client, tmp_path, dup_link_tree([" AND ", "OR"]), name="spaced.json")
    assert summary(client)["headline"] == pytest.approx(want, rel=1e-12)
    assert "duplicate_link" not in kinds(opened)
    assert [l["relation"] for l in by_name(opened["tree"], "B")["links"]] == ["AND", "OR"]


def test_a_spaced_and_link_beside_an_and_link_to_the_same_target_is_counted_once(client, tmp_path):
    single = open_doc(client, tmp_path, dup_link_tree(["AND"]), name="single.json")
    opened = open_doc(client, tmp_path, dup_link_tree(["AND", " AND "]), name="twice.json")
    assert node_value(opened, "B") == pytest.approx(node_value(single, "B"), rel=1e-12)
    assert "duplicate_link" in kinds(opened)
    assert len(by_name(opened["tree"], "B")["links"]) == 1


# ---- the kind of an event, and what a repair says about it -----------------------------------------


def notices(opened, kind):
    return [w["params"] for w in opened["sessionWarnings"] if w["params"]["kind"] == kind]


def test_an_event_kind_with_spaces_is_read_as_the_kind(client, tmp_path):
    opened = open_doc(client, tmp_path, house_tree(True, kind=" House "))
    assert summary(client)["treeWalk"] == pytest.approx(1e-3)
    assert by_name(opened["tree"], "House")["eventKind"] == "house"
    assert len(notices(opened, "event_kind_repaired")) == 1


def test_a_house_state_notice_is_true_for_a_house_event_with_spaces_in_its_kind(client, tmp_path):
    opened = open_doc(client, tmp_path, house_tree("yes", kind=" house "))
    assert summary(client)["treeWalk"] == 0.0
    assert len(notices(opened, "house_state_invalid")) == 1


def test_a_house_state_on_an_event_with_children_is_not_commented(client, tmp_path):
    house = event("h", "House", 1.0, eventKind="house", houseState="yes",
                  children=[event("k", "Kid", 0.1)])
    opened = open_doc(client, tmp_path, top([house, event("e", "Event", 1e-3)]))
    assert not [k for k in kinds(opened) if k.startswith("house_state")]


def test_an_unknown_quant_model_on_a_gate_is_not_commented(client, tmp_path):
    gate = {"id": "g", "name": "Gate", "logicGate": "OR", "quant": {"model": "weibull"},
            "children": [event("k", "Kid", 0.1)]}
    opened = open_doc(client, tmp_path, top([gate, event("e", "Event", 1e-3)]))
    assert "quant_model_unknown" not in kinds(opened)


def test_an_unknown_gate_type_is_named(client, tmp_path):
    gate = {"id": "g", "name": "Gate", "logicGate": "OR", "gateType": "NAND",
            "children": [event("k", "Kid", 0.1), event("m", "Mid", 0.2)]}
    opened = open_doc(client, tmp_path, top([gate, event("e", "Event", 1e-3)]))
    found = notices(opened, "gate_type_unknown")
    assert len(found) == 1 and found[0]["gate_type"] == '"NAND"' and found[0]["new_id"] == "g"
    assert "LOAD_REPAIR" in validate_codes(client)


def test_an_unknown_event_kind_is_named(client, tmp_path):
    opened = open_doc(client, tmp_path, top([event("a", "A", 1e-3, eventKind="hause")]))
    found = notices(opened, "event_kind_unknown")
    assert len(found) == 1 and found[0]["event_kind"] == '"hause"' and found[0]["new_id"] == "a"


def test_a_known_gate_type_and_event_kind_are_not_commented(client, tmp_path):
    gate = {"id": "g", "name": "Gate", "logicGate": "AND", "gateType": " and ",
            "children": [event("k", "Kid", 0.1, eventKind="Basic"), event("m", "Mid", 0.2)]}
    opened = open_doc(client, tmp_path, top([gate]))
    assert "gate_type_unknown" not in kinds(opened) and "event_kind_unknown" not in kinds(opened)


def test_the_notices_show_the_value_as_it_is_written_in_the_file(client, tmp_path):
    opened = open_doc(client, tmp_path, house_tree(None, kind="house"))
    opened = open_doc(client, tmp_path, top([event("h", "House", 1.0, eventKind="house",
                                                    houseState=None)]), name="null.json")
    found = notices(opened, "house_state_invalid")[0]
    assert found["value"] == "null" and "None" not in found["message"]
    opened = open_doc(client, tmp_path, house_tree("TRUE"), name="text.json")
    found = notices(opened, "house_state_repaired")[0]
    assert found["value"] == '"TRUE"' and "'TRUE'" not in found["message"]


# ---- text that cannot be saved, in a CCF group, is repaired before the group is read ----------------


def surrogate_pair_tree():
    return top([
        {"id": "G1", "name": "Pumps fail", "logicGate": "AND",
         "children": [pump("A\ud83d", "First A"), pump("B", "Pump B")]},
        {"id": "G2", "name": "Other", "logicGate": "AND",
         "children": [pump("A\ud83d", "Second A"), pump("D", "Pump D")]},
    ], gate="OR")


def save_and_reopen_stays_refused(client, tmp_path, group_id="g1"):
    saved = tmp_path / "saved.json"
    response = client.post("/api/file/save-as", json={"path": str(saved)})
    assert response.status_code == 200, body(response)
    document = json.loads(saved.read_text(encoding="utf-8"))
    open_doc(client, tmp_path, document["tree"], analysis=document["analysis"], name="again.json")
    assert "CCF_MEMBER_RENAMED" in validate_codes(client)


def test_a_group_refused_for_a_repeated_id_with_a_surrogate_stays_refused_and_saves(client, tmp_path):
    group = ccf.make_group("g1", "Feed", 0.1, ("A\ud83d", "B"), "")
    open_doc(client, tmp_path, surrogate_pair_tree(), analysis={"ccfGroups": [group]})
    assert "CCF_MEMBER_RENAMED" in validate_codes(client)
    assert group_status(client)["status"]["applied"] is False
    save_and_reopen_stays_refused(client, tmp_path)


def test_a_group_whose_own_id_has_a_surrogate_stays_refused(client, tmp_path):
    group = ccf.make_group("g\ud83d", "Feed", 0.1, ("A", "B"), "")
    open_doc(client, tmp_path, dup_tree(), analysis={"ccfGroups": [group]})
    assert "CCF_MEMBER_RENAMED" in validate_codes(client)
    assert group_status(client, "g\ufffd")["status"]["applied"] is False
    save_and_reopen_stays_refused(client, tmp_path)


def test_two_ids_that_become_equal_through_the_repair_refuse_the_group_that_names_one(client, tmp_path):
    tree = top([pump("A\ud83d", "First"), pump("A\ud83e", "Second"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g1", "Feed", 0.1, ("A\ud83e", "B"), "")
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    assert "CCF_MEMBER_RENAMED" in validate_codes(client)
    assert group_status(client)["status"]["applied"] is False
    save_and_reopen_stays_refused(client, tmp_path)


def test_a_group_entry_that_is_only_text_with_a_surrogate_does_not_block_saving(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "")
    opened = open_doc(client, tmp_path, tree, analysis={"ccfGroups": ["junk \ud83d", group]})
    assert any("ccfGroups" in f for n in notices(opened, "invalid_text") for f in n["fields"])
    assert client.post("/api/file/save-as", json={"path": str(tmp_path / "ok.json")}).status_code == 200


def test_a_saved_unresolved_member_with_a_surrogate_does_not_block_saving(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g1", "Feed", 0.1, ("A", "B"), "")
    group["unresolvedMembers"] = ["A\ud83d"]
    open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    assert client.post("/api/file/save-as", json={"path": str(tmp_path / "ok.json")}).status_code == 200


# ---- a private key in a group of a file is not trusted ----------------------------------------------


def test_a_session_key_in_a_group_of_a_file_is_ignored(client, tmp_path):
    tree = top([pump("A", "Pump A"), pump("B", "Pump B")], gate="OR")
    group = ccf.make_group("g9", "Feed", 0.1, ("A", "B"), "")
    group["_ccfStoredId"] = {"had": True, "value": "zz\ud83d"}
    opened = open_doc(client, tmp_path, tree, analysis={"ccfGroups": [group]})
    assert group_status(client, "g9")["status"]["applied"] is True
    assert not [f for n in notices(opened, "invalid_text") for f in n["fields"] if "_ccf" in f]
    saved = tmp_path / "saved.json"
    assert client.post("/api/file/save-as", json={"path": str(saved)}).status_code == 200
    stored = json.loads(saved.read_text(encoding="utf-8"))["analysis"]["ccfGroups"][0]
    assert stored["id"] == "g9" and "_ccfStoredId" not in stored


# ---- "apply to all" and a distribution called none ---------------------------------------------------


def test_apply_to_all_treats_a_distribution_called_none_as_no_uncertainty(client, tmp_path):
    tree = top([event("a", "A", 1e-3, eventKind="basic"),
                event("b", "B", 1e-3, eventKind="basic", quant={"model": "fixed", "unc": {"dist": "none"}}),
                event("c", "C", 1e-3, eventKind="basic", quant={"model": "fixed", "unc": {"dist": " "}}),
                event("d", "D", 1e-3, eventKind="basic",
                      quant={"model": "fixed", "unc": {"dist": "lognormal", "ef": 2}})], gate="OR")
    open_doc(client, tmp_path, tree)
    response = client.post("/api/batch/uncertainty", json={"ef": 3})
    assert response.status_code == 200, body(response)
    assert sorted(body(response)["updatedIds"]) == ["a", "b", "c"]
