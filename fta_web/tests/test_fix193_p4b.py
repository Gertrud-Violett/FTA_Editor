"""AI assistant: cut replies, placeholders, output-limit fallback, malformed ids.

Nothing here reaches a network: providers are fakes or a loopback server.
"""

from __future__ import annotations

import copy
import json

import pytest

from fta_web import ai_providers_web
from fta_web.tests import test_fix193_p4 as p4
from fta_web.tests.support_1_7_3 import *  # noqa: F401,F403
from fta_web.tests.support_1_7_3 import body, install, node, small_tree

gateway = p4.gateway


def cut_provider(provider, monkeypatch, text, cut=True):
    def send(*args, **kwargs):
        ai_providers_web._record(cut)
        return text, None
    monkeypatch.setattr(provider, "send_message", send)


def chat(client):
    return body(client.post("/api/ai/chat", json={"message": "review"}))


TWO = """Two things.

SUGGESTION: Remove b
DESCRIPTION: Not needed.
ACTION: delete
TARGET: b

SUGGESTION: Remove the other
DESCRIPTION: Cut off here.
ACTION: delete
TARGET: d"""

SPLIT_TARGET = """SUGGESTION: Remove b
DESCRIPTION: Not needed.
ACTION: delete
TARGET: b

SUGGESTION: Remove the other
DESCRIPTION: Cut off here.
ACTION: delete
TARGET:
d"""

NO_LABEL = "ACTION: delete\nTARGET: b\n\nACTION: delete\nTARGET: d"


class TestCutAtEveryCharacter:
    @pytest.mark.parametrize("full", [TWO, SPLIT_TARGET, NO_LABEL])
    def test_nothing_is_offered_that_the_full_reply_does_not_contain(
            self, configured, provider, monkeypatch, full):
        install(small_tree())
        allowed = {"b", "d"}
        for size in range(len(full) + 1):
            cut_provider(provider, monkeypatch, full[:size])
            data = chat(configured)
            targets = [c["targetId"] for c in data["changes"]]
            assert set(targets) <= allowed, (size, full[:size], targets)
            assert len(targets) == len(set(targets)), (size, targets)

    def test_a_reply_cut_right_after_the_action_word_offers_nothing_unfinished(
            self, configured, provider, monkeypatch):
        install(small_tree())
        text = ("SUGGESTION: Remove b\nDESCRIPTION: Not needed.\nACTION: delete\nTARGET: b\n\n"
                "SUGGESTION: Remove it\nDESCRIPTION: x\nACTION: delete")
        cut_provider(provider, monkeypatch, text)
        assert [c["targetId"] for c in chat(configured)["changes"]] == ["b"]

    def test_a_target_on_its_own_line_cut_short_is_not_offered(
            self, configured, provider, monkeypatch):
        install(small_tree())
        text = ("SUGGESTION: Remove b\nDESCRIPTION: Not needed.\nACTION: delete\nTARGET: b\n\n"
                "SUGGESTION: Remove it\nDESCRIPTION: x\nACTION: delete\nTARGET:\nchange")
        cut_provider(provider, monkeypatch, text)
        assert [c["targetId"] for c in chat(configured)["changes"]] == ["b"]

    def test_the_unlabelled_reply_cut_after_the_action_word_leaves_out_its_last_suggestion(
            self, configured, provider, monkeypatch):
        install(small_tree())
        cut_provider(provider, monkeypatch, "ACTION: delete\nTARGET: b\n\nACTION: delete")
        assert chat(configured)["changes"] == []


def numeric_tree():
    return node("root", type="Root", logicGate="OR", probability=1.0, children=[
        node("P-101", probability=0.1, name="Pump"),
        node("e2", probability=0.1, name="Seal"),
    ])


class TestDescriptionNamesTheNode:
    @pytest.mark.parametrize("text", [
        'ACTION: edit\nTARGET: P-101\nDATA: {"id": "P-101", "name": "Pump x"}\nREASON: better',
        'ACTION: edit\nTARGET: P-101\nDATA: {"id": "P-101", "name": "Pump x"}\n'
        'DESCRIPTION: after the action',
        'SUGGESTION: rename\nACTION: edit\nTARGET: P-101\n'
        'DATA: {"id": "P-101", "name": "Pump x"}',
    ])
    def test_a_suggestion_without_a_description_line_shows_the_real_id(
            self, configured, provider, monkeypatch, text):
        install(numeric_tree())
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (text, None))
        [change] = body(configured.post("/api/ai/chat", json={"message": "x"}))["changes"]
        assert "fta_known_id" not in change["description"]
        assert change["data"]["id"] == "P-101"
        assert change["targetId"] == "P-101"


class TestOutputLimitFallbackForEveryName:
    def asked_list(self, gateway):
        return [r["body"].get("max_tokens") or r["body"].get("max_completion_tokens")
                for r in gateway.requests if r["path"].endswith("/chat/completions")]

    def test_a_known_family_with_a_lower_limit_is_asked_again_with_4096(self, client, gateway):
        p4.TestOutputLimit.configure(self, client, gateway, "gpt-4o-2024-05-13")
        install(node("root", type="Root", logicGate="OR", probability=1.0, children=[
            node("e%d" % i, probability=0.01, name="Event number %d with a long name" % i,
                 notes="n" * 300) for i in range(40)]))
        gateway.limit = 4096
        gateway.text = "no json here"

        client.post("/api/ai/update", json={})

        asked = self.asked_list(gateway)
        assert len(asked) == 2 and asked[0] > 4096 and asked[1] == 4096

    def test_a_name_that_hides_a_small_context_ends_at_2000(self, client, gateway):
        p4.TestOutputLimit.configure(self, client, gateway, "prod-chat")
        gateway.limit = 2000

        response = client.post("/api/ai/chat", json={"message": "hi"})

        assert response.status_code == 200, body(response)
        assert self.asked_list(gateway) == [4096, 2000]

    def test_a_step_that_is_not_below_the_last_request_is_skipped(self, client, gateway):
        p4.TestOutputLimit.configure(self, client, gateway, "gpt-4")
        gateway.limit = 1000

        client.post("/api/ai/chat", json={"message": "hi"})

        assert self.asked_list(gateway) == [2000]


class TestUpdateWithMalformedIds:
    @pytest.mark.parametrize("where, value", [
        ("id", ["a"]), ("id", {"x": 1}), ("target_id", ["a"]), ("target_id", {"x": 1})])
    def test_an_id_that_is_a_list_or_object_is_refused_not_a_crash(
            self, configured, provider, monkeypatch, where, value):
        tree = numeric_tree()
        install(tree)
        updated = copy.deepcopy(tree)
        if where == "id":
            updated["children"][1]["id"] = value
        else:
            updated["children"][1]["links"] = [{"target_id": value, "relation": "OR"}]
        monkeypatch.setattr(provider, "send_message", lambda *a, **k: (json.dumps(updated), None))

        response = configured.post("/api/ai/update", json={})

        assert response.status_code == 400, response.get_data(as_text=True)
