"""AI assistant: suggestions, update summary, provider routing, truncation.

Nothing here reaches a network: providers are replaced by fakes or by a
loopback server, and the credentials folder is a temporary one.
"""

from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fta_web import ai_bridge, config
from fta_web.tests.support_1_7_3 import *  # noqa: F401,F403
from fta_web.tests.support_1_7_3 import (
    API_KEY, PROVIDER_NAME, add, apply, body, edit, find, install, link, node, propose,
    simple_core,
)


# ---- derived probability: an edit that leaves it alone ---------------------


def house_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("h", probability=1.0, eventKind="house", houseState=True, name="Fire door"),
        node("b", probability=0.2),
    ])


class TestDerivedProbabilityEcho:
    def test_name_edit_that_repeats_the_house_probability_is_applied(self, configured):
        client = configured
        install(house_tree())
        [index] = propose(edit("h", name="Fire door open", probability=1.0))
        response = apply(client, [index])
        assert response.status_code == 200, json.dumps(body(response))
        assert find(body(client.get("/api/state"))["tree"], "h")["name"] == "Fire door open"

    def test_a_different_house_probability_is_still_refused(self, configured):
        client = configured
        install(house_tree())
        [index] = propose(edit("h", name="Fire door open", probability=0.5))
        response = apply(client, [index])
        assert response.status_code == 400
        assert "house event" in json.dumps(body(response))
        assert find(body(client.get("/api/state"))["tree"], "h")["name"] == "Fire door"

    def test_only_the_echoed_value_is_applied_when_nothing_else_changes(self, configured):
        client = configured
        install(house_tree())
        [index] = propose(edit("h", probability=1.0))
        response = apply(client, [index])
        assert response.status_code == 200, json.dumps(body(response))
        assert body(response)["applied"][0]["message"]


# ---- an add without a probability -----------------------------------------


class TestAddNeedsAProbability:
    def test_an_event_without_a_probability_is_refused(self, configured):
        install(small_tree_for_add())
        [index] = propose(add("g", id="e9", name="New", type="Event"))
        response = apply(configured, [index])
        assert response.status_code == 400
        assert "no probability" in json.dumps(body(response))
        assert find(body(configured.get("/api/state"))["tree"], "e9") is None

    def test_an_event_with_a_probability_is_added(self, configured):
        install(small_tree_for_add())
        [index] = propose(add("g", id="e9", name="New", type="Event", probability=0.2))
        assert apply(configured, [index]).status_code == 200
        assert find(body(configured.get("/api/state"))["tree"], "e9")["probability"] == 0.2

    def test_a_gate_without_a_probability_is_added(self, configured):
        install(small_tree_for_add())
        [index] = propose(add("g", id="g9", name="Sub", type="Gate", logicGate="OR"))
        assert apply(configured, [index]).status_code == 200

    def test_a_reply_adding_a_gate_without_a_probability_shows_the_value_it_gets(
            self, configured, provider, monkeypatch):
        install(small_tree_for_add())
        reply = ("ACTION: add\nTARGET: g\nDATA: {\"id\": \"gate_9\", \"name\": \"Sub gate\", "
                 "\"type\": \"Gate\", \"logicGate\": \"OR\"}\nREASON: grouping")
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (reply, None))
        response = configured.post("/api/ai/chat", json={"message": "add a gate"})
        assert response.status_code == 200, json.dumps(body(response))
        [change] = body(response)["changes"]
        assert change["data"]["probability"] == 0.5


def small_tree_for_add():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("g", type="Gate", logicGate="AND", probability=1.0, children=[
            node("c", probability=0.3),
        ]),
    ])


# ---- an edit whose DATA names another id ----------------------------------


class TestEditIdMismatch:
    def test_data_id_other_than_the_target_is_refused_naming_both(self):
        core = simple_core(small_tree_for_add())
        reason = ai_bridge.change_problem(edit("c", id="g", name="Renamed"), core)
        assert reason and "'c'" in reason and "'g'" in reason

    def test_data_id_equal_to_the_target_is_allowed(self):
        core = simple_core(small_tree_for_add())
        assert ai_bridge.change_problem(edit("c", id="c", name="Renamed"), core) is None

    def test_apply_does_not_touch_the_target_of_a_mismatched_edit(self, configured):
        client = configured
        install(small_tree_for_add())
        [index] = propose(edit("c", id="g", name="Renamed"))
        response = apply(client, [index])
        assert response.status_code == 400
        assert find(body(client.get("/api/state"))["tree"], "c")["name"] == "C"


# ---- depth ----------------------------------------------------------------


def chain(depth):
    leaf = node("n%d" % depth, probability=0.1)
    current = leaf
    for level in range(depth - 1, 0, -1):
        current = node("n%d" % level, [current], type="Gate", logicGate="OR", probability=1.0)
    return node("root", [current], type="Root", logicGate="OR", probability=1.0)


class TestDepthLimit:
    def test_an_add_below_the_deepest_allowed_level_is_refused(self):
        core = simple_core(chain(config.MAX_TREE_DEPTH))
        reason = ai_bridge.change_problem(
            add("n%d" % config.MAX_TREE_DEPTH, id="deeper", name="Too deep", probability=0.1), core)
        assert reason and str(config.MAX_TREE_DEPTH) in reason

    def test_an_add_that_stays_within_the_limit_is_allowed(self):
        core = simple_core(chain(config.MAX_TREE_DEPTH - 1))
        assert ai_bridge.change_problem(
            add("n%d" % (config.MAX_TREE_DEPTH - 1), id="ok", name="Fits", probability=0.1), core) is None

    def test_a_move_that_pushes_a_subtree_past_the_limit_is_refused(self):
        tree = chain(config.MAX_TREE_DEPTH - 1)
        tree["children"].append(node("side", [node("side_leaf")], type="Gate", logicGate="OR", probability=1.0))
        core = simple_core(tree)
        move = AIProposedChange("move", "side", "move", {"parent_id": "n%d" % (config.MAX_TREE_DEPTH - 1)})
        reason = ai_bridge.change_problem(move, core)
        assert reason and str(config.MAX_TREE_DEPTH) in reason


# ---- an Azure placeholder endpoint ----------------------------------------


class TestPlaceholderEndpoint:
    @pytest.mark.parametrize("endpoint", [
        "https://YOUR-RESOURCE.openai.azure.com/openai/deployments/dep",
        "https://res.openai.azure.com/openai/deployments/your-deployment",
    ])
    def test_a_placeholder_endpoint_is_refused_before_any_call(self, client, endpoint, monkeypatch):
        calls = []
        from ai_providers import AIProviderFactory
        target = AIProviderFactory.get_provider("microsoft")
        monkeypatch.setattr(target, "test_connection", lambda *a, **k: calls.append(a) or (True, "ok"))
        response = client.post("/api/ai/credentials", json={
            "provider": "microsoft", "apiKey": API_KEY, "endpoint": endpoint, "model": "dep"})
        assert response.status_code == 400
        assert calls == []
        assert "YOUR-" in json.dumps(body(response)).upper()


# ---- the analysis section's claims ----------------------------------------


def section_for(tree, mode="FTA"):
    core = simple_core(tree, mode)
    return ai_bridge.analysis_section(core.get_data(), mode, core.analysis)


def repeated_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("g1", type="Gate", logicGate="AND", probability=1.0, children=[
            node("x", probability=0.1), node("y", probability=0.2)]),
        node("g2", type="Gate", logicGate="AND", probability=1.0, children=[
            node("x", probability=0.1), node("z", probability=0.3)]),
    ])


def xor_tree():
    return node("root", type="Root", logicGate="OR", gateType="XOR", probability=1.0, children=[
        node("a", probability=0.1), node("b", probability=0.2)])


def plain_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("a", probability=0.1), node("b", probability=0.2)])


class TestAnalysisSectionClaims:
    def test_no_repeat_claim_for_a_tree_without_repeated_events(self):
        assert "counts each repeated event" not in section_for(plain_tree())

    def test_repeat_claim_for_a_tree_with_repeated_events(self):
        assert "counts each repeated event" in section_for(repeated_tree())

    def test_xor_tree_says_the_headline_is_an_upper_value(self):
        text = section_for(xor_tree())
        assert "upper" in text.lower() and "XOR" in text
        assert "counts each repeated event" not in text


# ---- ids a loaded file has and the model must be able to name back --------


def odd_id_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("P-101", probability=0.1, name="Pump", links=[link("原因1")]),
        node("原因1", probability=0.2, name="Cause"),
    ])


def reply_for(target, **data):
    return "ACTION: edit\nTARGET: %s\nDATA: %s\nREASON: better" % (target, json.dumps(data, ensure_ascii=False))


class TestIdsOfALoadedFile:
    def test_an_edit_of_a_node_with_a_dashed_id_becomes_a_card(self, configured, provider, monkeypatch):
        install(odd_id_tree())
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (
            reply_for("P-101", id="P-101", name="Main pump"), None))
        response = configured.post("/api/ai/chat", json={"message": "rename the pump"})
        [change] = body(response)["changes"]
        assert change["targetId"] == "P-101"
        assert change["data"]["id"] == "P-101"
        assert apply(configured, [change["index"]]).status_code == 200
        assert find(body(configured.get("/api/state"))["tree"], "P-101")["name"] == "Main pump"

    def test_an_edit_of_a_node_with_a_japanese_id_becomes_a_card(self, configured, provider, monkeypatch):
        install(odd_id_tree())
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (
            reply_for("原因1", id="原因1", name="Root cause"), None))
        [change] = body(configured.post("/api/ai/chat", json={"message": "rename"}))["changes"]
        assert change["targetId"] == "原因1"

    def test_an_update_that_keeps_those_ids_is_accepted(self, configured, provider, monkeypatch):
        install(odd_id_tree())
        updated = copy.deepcopy(odd_id_tree())
        updated["children"][0]["name"] = "Main pump"
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(updated, ensure_ascii=False), None))
        response = configured.post("/api/ai/update", json={})
        assert response.status_code == 200, json.dumps(body(response))
        assert find(body(response)["tree"], "P-101")["name"] == "Main pump"

    def test_a_new_node_with_a_dashed_id_is_refused_naming_it(self, configured, provider, monkeypatch):
        install(odd_id_tree())
        updated = copy.deepcopy(odd_id_tree())
        updated["children"].append(node("bad-id", probability=0.3))
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(updated, ensure_ascii=False), None))
        response = configured.post("/api/ai/update", json={})
        assert response.status_code == 400
        assert "bad-id" in json.dumps(body(response))


# ---- what the update summary reports ---------------------------------------


def summary_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("a", probability=0.1, links=[link("b")]),
        node("b", probability=0.2),
        node("g", type="Gate", logicGate="AND", probability=1.0, children=[node("c", probability=0.3)]),
    ])


def fields_of(before, after, mode="FTA", node_id="a"):
    changed = ai_bridge.update_summary(before, after, mode)["changed"]
    return [entry["fields"] for entry in changed if entry["id"] == node_id]


class TestUpdateSummary:
    def test_a_links_only_rewrite_is_a_change(self):
        after = summary_tree()
        after["children"][0]["links"] = [link("c", "AND")]
        assert fields_of(summary_tree(), after) == [["links"]]

    def test_notes_are_a_change(self):
        after = summary_tree()
        after["children"][0]["notes"] = "checked"
        assert fields_of(summary_tree(), after) == [["notes"]]

    def test_a_type_change_is_a_change(self):
        after = summary_tree()
        after["children"][0]["type"] = "Intermediate"
        assert fields_of(summary_tree(), after) == [["type"]]

    def test_a_moved_node_is_a_change(self):
        after = summary_tree()
        moved = after["children"].pop(1)
        after["children"][1]["children"].append(moved)
        assert fields_of(summary_tree(), after, node_id="b") == [["parent"]]

    def test_the_branch_probability_counts_in_an_event_tree_only(self):
        before, after = summary_tree(), summary_tree()
        after["children"][2]["probability"] = 0.5
        assert fields_of(before, after, "ETA", node_id="g") == [["probability"]]
        assert fields_of(before, after, "FTA", node_id="g") == []

    def test_an_update_that_only_changes_links_is_offered_for_apply(self, configured, provider, monkeypatch):
        install(summary_tree())
        after = summary_tree()
        after["children"][0]["links"] = [link("c", "AND")]
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(after), None))
        response = configured.post("/api/ai/update", json={"preview": True})
        assert response.status_code == 200, json.dumps(body(response))
        changed = body(response)["updateSummary"]["changed"]
        assert [(c["id"], c["fields"]) for c in changed] == [("a", ["links"])]


class TestUpdateLinks:
    def test_a_new_self_link_is_refused(self, configured, provider, monkeypatch):
        install(summary_tree())
        after = summary_tree()
        after["children"][1]["links"] = [link("b")]
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(after), None))
        response = configured.post("/api/ai/update", json={})
        assert response.status_code == 400
        assert "itself" in json.dumps(body(response))

    def test_a_new_link_to_a_missing_node_is_refused(self, configured, provider, monkeypatch):
        install(summary_tree())
        after = summary_tree()
        after["children"][1]["links"] = [link("ghost")]
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(after), None))
        response = configured.post("/api/ai/update", json={})
        assert response.status_code == 400
        assert "ghost" in json.dumps(body(response))

    def test_a_link_the_document_already_had_is_kept(self, configured, provider, monkeypatch):
        before = summary_tree()
        before["children"][1]["links"] = [link("b")]
        install(before)
        after = copy.deepcopy(before)
        after["children"][0]["name"] = "Renamed"
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(after), None))
        response = configured.post("/api/ai/update", json={})
        assert response.status_code == 200, json.dumps(body(response))


# ---- suggestions that were answered stay answered after a reload ----------


def listed(client):
    return [c["index"] for c in body(client.get("/api/ai/conversation"))["changes"]]


class TestAnsweredSuggestions:
    def test_applied_suggestions_are_not_offered_again(self, configured):
        install(small_tree())
        first, second = propose(edit("b", name="B1"), edit("d", name="D1"))
        assert listed(configured) == [first, second]
        assert apply(configured, [first]).status_code == 200
        assert listed(configured) == [second]

    def test_the_unticked_ones_of_an_applied_card_are_answered_too(self, configured):
        install(small_tree())
        first, second = propose(edit("b", name="B1"), edit("d", name="D1"))
        response = configured.post("/api/ai/changes/apply", json={"indices": [first], "unticked": [second]})
        assert response.status_code == 200, json.dumps(body(response))
        assert listed(configured) == []

    def test_a_dismissed_card_is_not_offered_again(self, configured):
        install(small_tree())
        indices = propose(edit("b", name="B1"), edit("d", name="D1"))
        response = configured.post("/api/ai/changes/dismiss", json={"indices": indices})
        assert response.status_code == 200, json.dumps(body(response))
        assert listed(configured) == []

    def test_a_refused_batch_leaves_the_card_open(self, configured):
        install(small_tree())
        [bad] = propose(edit("b", name="B1", probability=2))
        assert apply(configured, [bad]).status_code == 400
        assert listed(configured) == [bad]

    def test_indices_stay_stable(self, configured):
        install(small_tree())
        first, second, third = propose(edit("b", name="B1"), edit("d", name="D1"), edit("c", name="C1"))
        assert apply(configured, [first]).status_code == 200
        assert apply(configured, [third]).status_code == 200
        assert listed(configured) == [second]
        assert apply(configured, [second]).status_code == 200

    def test_dismiss_rejects_an_unknown_index(self, configured):
        install(small_tree())
        response = configured.post("/api/ai/changes/dismiss", json={"indices": [5]})
        assert response.status_code == 400


# ---- the endpoint decides the host; replies cut off at the limit -----------

_OPENAI_REPLY = {
    "id": "c1", "object": "chat.completion", "created": 0, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop",
                 "message": {"role": "assistant", "content": "openai says hi"}}],
}
_CLAUDE_REPLY = {
    "id": "m1", "type": "message", "role": "assistant", "model": "claude-x",
    "content": [{"type": "text", "text": "claude says hi"}], "stop_reason": "end_turn",
    "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
}
_CLAUDE_MODELS = {"data": [{"id": "claude-gateway-model", "type": "model",
                            "display_name": "G", "created_at": "2025-01-01T00:00:00Z"}],
                  "has_more": False, "first_id": None, "last_id": None}
_GEMINI_REPLY = {"candidates": [{"content": {"parts": [{"text": "gemini says hi"}], "role": "model"},
                                 "finishReason": "STOP", "index": 0}]}
_DEAD = "http://127.0.0.1:9"


class Gateway:
    """A loopback server that answers like the four providers and records
    what it was asked. ``finish`` is how the next replies ended."""

    def __init__(self):
        self.requests = []
        self.finish = "stop"
        self.text = None
        self.limit = None
        self.server = None

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def paths(self):
        return [r["path"].split("?")[0] for r in self.requests]


@pytest.fixture
def gateway(monkeypatch):
    state = Gateway()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _route(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            state.requests.append({"path": self.path, "headers": dict(self.headers.items()),
                                   "body": json.loads(raw) if raw else None})
            path = self.path.split("?")[0]
            cut = state.finish != "stop"
            if path.endswith("/chat/completions"):
                asked = (state.requests[-1]["body"] or {})
                asked = asked.get("max_tokens") or asked.get("max_completion_tokens") or 0
                if state.limit and asked > state.limit:
                    data = json.dumps({"error": {"message": (
                        "max_tokens is too large: %d. This model supports at most %d "
                        "completion tokens." % (asked, state.limit))}}).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                reply = copy.deepcopy(_OPENAI_REPLY)
                reply["choices"][0]["finish_reason"] = "length" if cut else "stop"
                if state.text is not None:
                    reply["choices"][0]["message"]["content"] = state.text
            elif path.endswith("/v1/models"):
                reply = _CLAUDE_MODELS
            elif path.endswith("/v1/messages"):
                reply = copy.deepcopy(_CLAUDE_REPLY)
                reply["stop_reason"] = "max_tokens" if cut else "end_turn"
                if state.text is not None:
                    reply["content"][0]["text"] = state.text
            elif ":generateContent" in path:
                reply = copy.deepcopy(_GEMINI_REPLY)
                reply["candidates"][0]["finishReason"] = "MAX_TOKENS" if cut else "STOP"
                if state.text is not None:
                    reply["candidates"][0]["content"]["parts"][0]["text"] = state.text
            else:
                data = json.dumps({"error": {"message": "no route " + path}}).encode()
                self.send_response(404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _route

    state.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.server.daemon_threads = True
    threading.Thread(target=state.server.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    # The variables that redirect a client's host, aimed at a closed port: a
    # request that ignores the endpoint fails there and never leaves this PC.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", _DEAD)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", _DEAD)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    yield state
    state.server.server_close()


MESSAGES = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]


class TestEndpointDecidesTheHost:
    def test_anthropic_sends_to_the_typed_endpoint(self, gateway):
        pytest.importorskip("anthropic")
        from ai_providers import AIProviderFactory

        provider = AIProviderFactory.get_provider("Anthropic Claude")
        assert provider.send_message("k", gateway.base, "claude-x", MESSAGES) == (
            "claude says hi", None)
        ok, message = provider.test_connection("k", gateway.base, "claude-x")
        models, _warning = provider.get_available_models("k", gateway.base)

        assert ok, message
        assert models == ["claude-gateway-model"]
        assert gateway.paths() == ["/v1/messages", "/v1/messages", "/v1/models"]

    @pytest.mark.parametrize("suffix", ["", "/", "/v1beta", "/v1beta/"])
    def test_gemini_sends_to_the_typed_endpoint(self, gateway, suffix):
        pytest.importorskip("google.genai")
        from ai_providers import AIProviderFactory

        provider = AIProviderFactory.get_provider("Google Gemini")
        endpoint = gateway.base + suffix
        text, error = provider.send_message("AIzaKey", endpoint, "gemini-2.5-flash", MESSAGES)
        ok, message = provider.test_connection("AIzaKey", endpoint, "gemini-2.5-flash")

        assert (text, error) == ("gemini says hi", None)
        assert ok, message
        assert gateway.paths() == [
            "/v1beta/models/gemini-2.5-flash:generateContent"] * 2

    def test_a_saved_gateway_gets_the_key_and_the_tree(self, gateway, client):
        pytest.importorskip("anthropic")
        install(small_tree())
        saved = client.post("/api/ai/credentials", json={
            "provider": "Anthropic Claude", "apiKey": API_KEY,
            "endpoint": gateway.base, "model": "claude-x"})
        assert saved.status_code == 200, body(saved)

        reply = client.post("/api/ai/chat", json={"message": "what is missing?"})

        assert reply.status_code == 200, body(reply)
        assert body(reply)["reply"] == "claude says hi"
        last = gateway.requests[-1]
        headers = {k.lower(): v for k, v in last["headers"].items()}
        assert headers.get("x-api-key") == API_KEY
        assert "what is missing?" in json.dumps(last["body"])


def sent_to(name, store):
    def fake(api_key, endpoint, model, messages, max_tokens=2000):
        store.append({"provider": name, "key": api_key, "messages": copy.deepcopy(messages)})
        return "%s answer" % name, None
    return fake


class TestProviderIsResolvedForEveryRequest:
    def test_a_provider_saved_elsewhere_gets_the_next_request(self, configured, monkeypatch):
        from ai_providers import AIProviderFactory

        calls = []
        openai = AIProviderFactory.get_provider("OpenAI")
        claude = AIProviderFactory.get_provider("Anthropic Claude")
        monkeypatch.setattr(openai, "send_message", sent_to("openai", calls))
        monkeypatch.setattr(claude, "send_message", sent_to("claude", calls))
        monkeypatch.setattr(claude, "test_connection", lambda *a, **k: (True, "ok"))
        install(small_tree())

        # This process talks to Anthropic first.
        saved = configured.post("/api/ai/credentials", json={
            "provider": "Anthropic Claude", "apiKey": "first-provider-key", "model": "claude-x",
            "endpoint": "https://api.anthropic.com"})
        assert saved.status_code == 200, body(saved)
        assert configured.post("/api/ai/chat", json={"message": "alphaquery"}).status_code == 200

        # Another running copy saves OpenAI into the shared file.
        other = ai_bridge.WebAgentHandler()
        assert other.configure("sk-openai-SECOND", "https://api.openai.com/v1", "gpt-4o",
                               "OpenAI") == (True, None)

        assert configured.post("/api/ai/chat", json={"message": "betaquery"}).status_code == 200

        assert [c["provider"] for c in calls] == ["claude", "openai"]
        assert calls[1]["key"] == "sk-openai-SECOND"
        sent_text = json.dumps(calls[1]["messages"])
        assert "alphaquery" not in sent_text and "claude answer" not in sent_text

    def test_the_conversation_stays_with_the_same_recipient(self, configured, monkeypatch):
        from ai_providers import AIProviderFactory

        calls = []
        openai = AIProviderFactory.get_provider("OpenAI")
        monkeypatch.setattr(openai, "send_message", sent_to("openai", calls))
        install(small_tree())

        assert configured.post("/api/ai/chat", json={"message": "alphaquery"}).status_code == 200
        assert configured.post("/api/ai/chat", json={"message": "betaquery"}).status_code == 200

        assert "alphaquery" in json.dumps(calls[1]["messages"])


CUT_REPLY = """Two things.

SUGGESTION: Remove b
DESCRIPTION: Not needed.
ACTION: delete
TARGET: b

SUGGESTION: Remove the other
DESCRIPTION: Cut off here.
ACTION: delete
TARGET: d"""


class TestOutputLimit:
    def configure(self, client, gateway, model):
        install(small_tree())
        saved = client.post("/api/ai/credentials", json={
            "provider": "OpenAI", "apiKey": API_KEY, "endpoint": gateway.base + "/v1",
            "model": model})
        assert saved.status_code == 200, body(saved)
        del gateway.requests[:]

    def asked(self, gateway):
        [request] = [r for r in gateway.requests if r["path"].endswith("/chat/completions")]
        sent = request["body"]
        return sent.get("max_tokens") or sent.get("max_completion_tokens")

    def test_a_cut_reply_is_reported_and_its_last_suggestion_is_not_offered(self, client, gateway):
        self.configure(client, gateway, "gpt-4o")
        gateway.finish = "length"
        gateway.text = CUT_REPLY

        reply = client.post("/api/ai/chat", json={"message": "review"})

        data = body(reply)
        assert reply.status_code == 200, data
        assert data["replyTruncated"] is True
        assert [c["targetId"] for c in data["changes"]] == ["b"]
        assert [c["targetId"] for c in body(client.get("/api/ai/conversation"))["changes"]] == ["b"]

    def test_a_complete_reply_is_not_reported_as_cut(self, client, gateway):
        self.configure(client, gateway, "gpt-4o")
        gateway.text = CUT_REPLY

        data = body(client.post("/api/ai/chat", json={"message": "review"}))

        assert data["replyTruncated"] is False
        assert [c["targetId"] for c in data["changes"]] == ["b", "d"]

    def test_a_chat_asks_for_more_than_2000_tokens(self, client, gateway):
        self.configure(client, gateway, "gpt-4o")
        assert client.post("/api/ai/chat", json={"message": "hi"}).status_code == 200
        assert self.asked(gateway) == 4096

    def test_update_asks_for_what_the_whole_tree_needs(self, client, gateway):
        big = node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("e%d" % i, probability=0.01, name="Event number %d with a long name" % i,
                 notes="n" * 300) for i in range(40)])
        self.configure(client, gateway, "gpt-4.1")
        install(big)
        gateway.text = "no json here"

        client.post("/api/ai/update", json={})

        assert 8000 < self.asked(gateway) <= ai_bridge.MAX_OUTPUT_TOKENS

    def test_the_ask_stays_inside_the_models_ceiling(self, client, gateway):
        big = node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("e%d" % i, probability=0.01, notes="n" * 300) for i in range(40)])
        self.configure(client, gateway, "gpt-4-turbo")
        install(big)
        gateway.text = "no json here"

        client.post("/api/ai/update", json={})

        assert self.asked(gateway) == 4096

    def test_an_update_cut_at_the_limit_says_so(self, client, gateway):
        self.configure(client, gateway, "gpt-4o")
        gateway.finish = "length"
        gateway.text = '{"id": "root", "name": "cut'

        response = client.post("/api/ai/update", json={})

        data = body(response)
        assert response.status_code == 400, data
        assert data["error"]["code"] == "AI_REPLY_TRUNCATED"

    def test_the_cut_off_error_carries_no_excerpt_detail(self, client, gateway):
        self.configure(client, gateway, "gpt-4o")
        gateway.finish = "length"
        gateway.text = '{"id": "root", "name": "cut'

        data = body(client.post("/api/ai/update", json={}))

        assert not data["error"].get("detail")

    def test_gemini_and_anthropic_cut_replies_are_reported(self, gateway):
        from ai_providers import AIProviderFactory

        from fta_web import ai_providers_web

        gateway.finish = "length"
        for name, endpoint, model in (("Anthropic Claude", gateway.base, "claude-x"),
                                      ("Google Gemini", gateway.base, "gemini-2.5-flash")):
            provider = AIProviderFactory.get_provider(name)
            ai_providers_web.reset_cut_off()
            text, error = provider.send_message("k", endpoint, model, MESSAGES)
            assert error is None and text
            assert ai_providers_web.reply_was_cut_off() is True, name


# ---- the conversation of the previous recipient --------------------------------


class TestConversationOfAnotherRecipient:
    def test_the_same_settings_saved_here_after_elsewhere_do_not_get_the_old_turns(
            self, configured, monkeypatch):
        from ai_providers import AIProviderFactory

        calls = []
        openai = AIProviderFactory.get_provider("OpenAI")
        claude = AIProviderFactory.get_provider("Anthropic Claude")
        monkeypatch.setattr(openai, "send_message", sent_to("openai", calls))
        monkeypatch.setattr(openai, "test_connection", lambda *a, **k: (True, "ok"))
        monkeypatch.setattr(claude, "send_message", sent_to("claude", calls))
        monkeypatch.setattr(claude, "test_connection", lambda *a, **k: (True, "ok"))
        install(small_tree())

        saved = configured.post("/api/ai/credentials", json={
            "provider": "Anthropic Claude", "apiKey": "first-provider-key", "model": "claude-x",
            "endpoint": "https://api.anthropic.com"})
        assert saved.status_code == 200, body(saved)
        assert configured.post("/api/ai/chat", json={"message": "alphaquery"}).status_code == 200

        # Another running copy saves OpenAI; this one then saves the same OpenAI settings.
        other = ai_bridge.WebAgentHandler()
        assert other.configure("sk-openai-SECOND", "https://api.openai.com/v1", "gpt-4o",
                               "OpenAI") == (True, None)
        again = configured.post("/api/ai/credentials", json={
            "provider": "OpenAI", "apiKey": "sk-openai-SECOND", "model": "gpt-4o",
            "endpoint": "https://api.openai.com/v1"})
        assert again.status_code == 200, body(again)
        assert configured.post("/api/ai/chat", json={"message": "betaquery"}).status_code == 200

        assert [c["provider"] for c in calls] == ["claude", "openai"]
        sent_text = json.dumps(calls[1]["messages"])
        assert "alphaquery" not in sent_text and "claude answer" not in sent_text


# ---- output ceilings by model family ------------------------------------------


class TestOutputCeilings:
    @pytest.mark.parametrize("model, ceiling", [
        ("openai/gpt-4.1", 32768),
        ("openai/gpt-4o", 16384),
        ("openai/gpt-5", ai_bridge.MAX_OUTPUT_TOKENS),
        ("prod-gpt4o", 16384),
        ("gpt-5-chat-latest", 16384),
        ("openai/o3-mini", ai_bridge.MAX_OUTPUT_TOKENS),
        ("gpt-4", 2000),
        ("gpt-4-turbo", 4096),
    ])
    def test_the_family_is_found_in_the_last_path_segment_and_anywhere_in_it(self, model, ceiling):
        assert ai_bridge.output_ceiling("OpenAI", model) == ceiling

    def test_a_name_of_no_family_has_no_known_ceiling(self):
        assert ai_bridge.known_ceiling("OpenAI", "prod-chat") is None
        assert ai_bridge.output_ceiling("OpenAI", "prod-chat") == 4096

    def big_tree(self, count=40):
        return node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("e%d" % i, probability=0.01, name="Event number %d with a long name" % i,
                 notes="n" * 300) for i in range(count)])

    @pytest.mark.parametrize("model", ["openai/gpt-4.1", "openai/gpt-4o", "prod-gpt4o"])
    def test_update_asks_for_what_the_tree_needs_for_a_gateway_or_deployment_name(
            self, client, gateway, model):
        TestOutputLimit.configure(self, client, gateway, model)
        install(self.big_tree())
        gateway.text = "no json here"

        client.post("/api/ai/update", json={})

        assert 8000 < TestOutputLimit.asked(self, gateway) <= 16384

    def test_gpt_5_chat_is_not_asked_for_more_than_it_gives(self, client, gateway):
        TestOutputLimit.configure(self, client, gateway, "gpt-5-chat-latest")
        install(self.big_tree(80))
        gateway.text = "no json here"

        client.post("/api/ai/update", json={})

        assert TestOutputLimit.asked(self, gateway) == 16384

    def test_a_chat_with_the_original_gpt_4_leaves_room_for_the_prompt(self, client, gateway):
        TestOutputLimit.configure(self, client, gateway, "gpt-4")
        assert client.post("/api/ai/chat", json={"message": "hi"}).status_code == 200
        assert TestOutputLimit.asked(self, gateway) == 2000

    def test_a_model_of_no_known_family_is_asked_again_when_the_limit_is_refused(
            self, client, gateway):
        TestOutputLimit.configure(self, client, gateway, "prod-chat")
        install(self.big_tree())
        gateway.limit = 4096
        gateway.text = "no json here"

        client.post("/api/ai/update", json={})

        asked = [r["body"].get("max_tokens") or r["body"].get("max_completion_tokens")
                 for r in gateway.requests if r["path"].endswith("/chat/completions")]
        assert len(asked) == 2 and asked[0] > 8000 and asked[1] == 4096


# ---- a reply cut off in its last suggestion only ------------------------------

COMPLETE_ONE = """SUGGESTION: Remove b
DESCRIPTION: Not needed.
ACTION: delete
TARGET: b

"""


class TestOnlyTheUnfinishedSuggestionIsDropped:
    def test_a_complete_suggestion_before_a_cut_one_is_kept(self, client, gateway):
        TestOutputLimit.configure(self, client, gateway, "gpt-4o")
        gateway.finish = "length"
        gateway.text = COMPLETE_ONE + "SUGGESTION: Another\nDESCRIPTION: half written"

        data = body(client.post("/api/ai/chat", json={"message": "review"}))

        assert data["replyTruncated"] is True
        assert [c["targetId"] for c in data["changes"]] == ["b"]

    @pytest.mark.parametrize("tail", ["SUGGES", "SUGGESTION:"])
    def test_the_last_suggestion_is_left_out_even_when_it_looks_complete(
            self, client, gateway, tail):
        TestOutputLimit.configure(self, client, gateway, "gpt-4o")
        gateway.finish = "length"
        gateway.text = COMPLETE_ONE + tail

        data = body(client.post("/api/ai/chat", json={"message": "review"}))

        assert data["replyTruncated"] is True
        assert data["changes"] == []

    def test_a_suggestion_cut_in_its_target_is_dropped(self, client, gateway):
        TestOutputLimit.configure(self, client, gateway, "gpt-4o")
        gateway.finish = "length"
        gateway.text = COMPLETE_ONE + "SUGGESTION: Remove d\nDESCRIPTION: x\nACTION: delete\nTARGET: d"

        data = body(client.post("/api/ai/chat", json={"message": "review"}))

        assert [c["targetId"] for c in data["changes"]] == ["b"]


# ---- ids of a loaded file that look like numbers or collide -------------------


def numeric_id_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("P-101", probability=0.1, name="Pump"),
        node("P-1", probability=0.1, name="Valve"),
        node("1.1", probability=0.1, name="Level"),
        node("0.1", probability=0.1, name="Tenth"),
        node("e2", probability=0.1, name="Seal"),
        node("弁", probability=0.1, name="Gate valve"),
    ])


class TestIdsAreReplacedAsWholeValues:
    def chat(self, client, provider, monkeypatch, text):
        install(numeric_id_tree())
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (text, None))
        return body(client.post("/api/ai/chat", json={"message": "improve"}))["changes"]

    def test_a_probability_that_looks_like_an_id_keeps_its_value(self, configured, provider, monkeypatch):
        text = ('ACTION: edit\nTARGET: e2\nDATA: {"id": "e2", "name": "Seal", '
                '"probability": 1.1e-4}\nREASON: better')
        [change] = self.chat(configured, provider, monkeypatch, text)
        assert change["data"] == {"id": "e2", "name": "Seal", "probability": 0.00011}

    def test_a_probability_of_one_tenth_is_kept_beside_an_id_of_0_1(self, configured, provider, monkeypatch):
        text = ('ACTION: edit\nTARGET: e2\nDATA: {"id": "e2", "name": "Seal", '
                '"probability": 0.1}\nREASON: better')
        [change] = self.chat(configured, provider, monkeypatch, text)
        assert change["data"]["probability"] == 0.1

    def test_an_id_written_with_json_escapes_is_the_id_it_names(self, configured, provider, monkeypatch):
        text = ('ACTION: edit\nTARGET: 弁\nDATA: {"id": "\\u5f01", "name": "Valve renamed"}\n'
                'REASON: better')
        [change] = self.chat(configured, provider, monkeypatch, text)
        assert change["targetId"] == "弁"
        assert change["data"]["id"] == "弁"

    def test_a_new_id_that_starts_like_a_known_one_is_not_accepted(self, configured, provider, monkeypatch):
        text = ('ACTION: add\nTARGET: root\nDATA: {"id": "P-10", "name": "New", '
                '"type": "Event", "probability": 0.2}\nREASON: more')
        assert self.chat(configured, provider, monkeypatch, text) == []

    def test_a_known_id_inside_a_link_target_is_accepted(self, configured, provider, monkeypatch):
        text = ('ACTION: edit\nTARGET: e2\nDATA: {"id": "e2", "name": "Seal", '
                '"links": [{"target_id": "P-101", "relation": "OR"}]}\nREASON: link')
        [change] = self.chat(configured, provider, monkeypatch, text)
        assert change["data"]["links"] == [{"target_id": "P-101", "relation": "OR"}]


class TestUpdateWithMalformedContainers:
    @pytest.mark.parametrize("key, value", [
        ("children", 5), ("children", True), ("links", 5), ("links", True)])
    def test_a_container_that_is_not_a_list_is_refused_not_a_crash(
            self, configured, provider, monkeypatch, key, value):
        install(small_tree())
        updated = copy.deepcopy(small_tree())
        updated["children"][0][key] = value
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(updated), None))

        response = configured.post("/api/ai/update", json={})

        assert response.status_code == 400, response.get_data(as_text=True)


# ---- a small probability edited on an event with no model ----------------------


class TestSmallProbabilityEdit:
    @pytest.mark.parametrize("new", [9e-13, 0.0])
    def test_an_edit_of_a_tiny_probability_is_stored(self, configured, new):
        install(node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("a", probability=3e-13), node("b", probability=0.2)]))
        [index] = propose(edit("a", name="A2", probability=new))
        response = apply(configured, [index])
        assert response.status_code == 200, json.dumps(body(response))
        assert find(body(configured.get("/api/state"))["tree"], "a")["probability"] == new

    def test_the_house_echo_is_still_dropped(self, configured):
        install(house_tree())
        [index] = propose(edit("h", name="Fire door open", probability=1.0))
        assert apply(configured, [index]).status_code == 200
