"""AI assistant: a cut reply, the retry with a smaller output limit, and the text
on a suggestion card. Nothing here reaches a network: providers are fakes."""

from __future__ import annotations

import types

import pytest

from fta_web import ai_bridge
from fta_web.tests.support_1_7_3 import *  # noqa: F401,F403

LONG_ID = "P-101"


def handler(known=(LONG_ID, "弁", "1.1"), truncated=False):
    instance = ai_bridge.WebAgentHandler.__new__(ai_bridge.WebAgentHandler)
    instance.known_ids = frozenset(known)
    instance.pending_changes = []
    instance.last_reply_truncated = truncated
    return instance


def fields(change):
    return (change.change_type, change.target_id, change.description, change.data)


LABELLED = (
    'Intro that says change: nothing.\n\n'
    'SUGGESTION: Rename the pump\nDESCRIPTION: Clearer.\nACTION: edit\nTARGET: P-101\n'
    'DATA: {"id": "P-101", "name": "Main pump", "probability": 0.2}\n\n'
    'SUGGESTION: Rename the valve\nACTION: edit\nTARGET: 弁\n'
    'DATA: {"id": "弁", "name": "ポンプ弁"}\n\n'
    'SUGGESTION: Add a seal\nDESCRIPTION: Missing.\nACTION: add\nTARGET: 1.1\n'
    'DATA: {"id": "seal_1", "name": "Seal", "type": "Event", "probability": 0.01}\n\n'
    'SUGGESTION: Remove it\nDESCRIPTION: Not needed.\nACTION: delete\nTARGET: P-101')
UNLABELLED = (
    'ACTION: edit\nTARGET: P-101\nDATA: {"id": "P-101", "name": "Main pump"}\n\n'
    'ACTION: edit\nTARGET: 弁\nDATA: {"id": "弁", "name": "ポンプ弁"}\n\n'
    'ACTION: delete\nTARGET: 1.1\n\n'
    'ACTION: delete\nTARGET: P-101 now')
MIXED = (
    'SUGGESTION: b\nACTION: delete\nTARGET: P-101\n\n'
    'ACTION: edit\nTARGET: 弁\nDATA: {"id": "弁", "name": "x"}\n\n'
    'SUGGESTION: c\nDESCRIPTION: last\nACTION: delete\nTARGET: 1.1')


class TestACutReplyLeavesOutItsLastSuggestion:
    @pytest.mark.parametrize("full", [LABELLED, UNLABELLED, MIXED])
    def test_every_offered_suggestion_is_the_one_at_its_place_in_the_full_reply(self, full):
        whole = [fields(c) for c in handler()._parse_proposed_changes(full)]
        assert len(whole) >= 2
        for size in range(len(full) + 1):
            offered = [fields(c) for c in handler(truncated=True)._parse_proposed_changes(full[:size])]
            assert offered == whole[:len(offered)], (size, full[:size])

    @pytest.mark.parametrize("full", [LABELLED, UNLABELLED, MIXED])
    def test_the_whole_reply_offers_all_but_its_last_suggestion(self, full):
        whole = [fields(c) for c in handler()._parse_proposed_changes(full)]
        offered = [fields(c) for c in handler(truncated=True)._parse_proposed_changes(full)]
        assert offered == whole[:-1]

    @pytest.mark.parametrize("reply", [
        'SUGGESTION: Guard\nACTION: edit\nTARGET: b\nDATA: {"id": "b", "name": "B2", "type": "Event", "notes": "Corrective action: add a guard"}',
        'SUGGESTION: Remove b\nTARGET: b\nACTION: delete',
        'SUGGESTION: Rename\nTARGET: b\nACTION: edit\nDATA: {"id": "b", "name": "Valve"}',
        'ACTION: edit\nTARGET: b\nDATA: {"id": "b", "name": "Valve"}\n\nACTION: delete\nTARGET: c',
    ])
    def test_a_tree_with_plain_ids_gets_what_the_core_parser_reads(self, reply):
        ours = handler(known=())
        core = super(ai_bridge.WebAgentHandler, ours)._parse_proposed_changes(reply)
        got = ours._parse_proposed_changes(reply)
        assert core and [(c.change_type, c.target_id, c.data) for c in got] == [
            (c.change_type, c.target_id, c.data) for c in core]

    def test_a_reply_that_was_not_cut_offers_every_suggestion(self):
        assert len(handler()._parse_proposed_changes(LABELLED)) == 4


class Counting:
    """A provider that answers from a list and records the output limits."""

    def __init__(self, answers, minimum=None):
        self.answers = list(answers)
        self.asked = []
        if minimum is not None:
            self.MIN_MAX_TOKENS = minimum

    def send_message(self, key, endpoint, model, messages, max_tokens=2000):
        self.asked.append(max_tokens)
        return self.answers[min(len(self.asked), len(self.answers)) - 1]


def send(provider, wanted, model="some-unknown-model", name="OpenAI"):
    bound = ai_bridge._BoundProvider(
        types.SimpleNamespace(output_wanted=wanted, last_reply_truncated=False), provider,
        {"api_key": "k", "api_endpoint": "http://127.0.0.1:9", "model": model}, name)
    return bound.send_message("k", "e", model, [])


OK = ("fine", None)
TOO_HIGH = (None, "OpenAI error: Error code: 400 - {'error': {'message': "
                  "'max_tokens is too large: 32000. This model supports at most 16384 completion tokens.'}}")


class TestRetryWithASmallerOutputLimit:
    def test_a_refusal_as_too_high_is_asked_again_with_4096(self):
        provider = Counting([TOO_HIGH, OK])
        assert send(provider, 32000) == OK
        assert provider.asked == [32000, 4096]

    def test_a_second_refusal_is_asked_again_with_2000(self):
        provider = Counting([TOO_HIGH, TOO_HIGH, OK])
        assert send(provider, 32000) == OK
        assert provider.asked == [32000, 4096, 2000]

    def test_a_reply_without_text_is_an_answer_and_is_not_sent_again(self):
        answer = (None, "Anthropic error: the reply contained no text (stop_reason: max_tokens).")
        provider = Counting([answer, OK])
        assert send(provider, 32000) == answer
        assert provider.asked == [32000]

    @pytest.mark.parametrize("error", [
        "OpenAI error: Error code: 413 - {'error': {'message': 'Request too large for max_tokens'}}",
        "OpenAI error: Error code: 429 - {'error': {'message': 'Rate limit: too many output tokens per minute'}}",
        "OpenAI error: Error code: 400 - {'error': {'message': \"Unsupported parameter: 'max_tokens' is "
        "not supported with this model. Use 'max_completion_tokens' instead.\"}}",
        "OpenAI error: Error code: 400 - {'error': {'message': 'Unknown parameter: max_tokens'}}",
        "OpenAI error: Error code: 400 - {'error': {'message': 'Invalid value for temperature'}}",
        "OpenAI error: Error code: 500 - max_tokens is too large",
    ])
    def test_any_other_refusal_is_not_sent_again(self, error):
        provider = Counting([(None, error), OK])
        assert send(provider, 32000) == (None, error)
        assert provider.asked == [32000]

    @pytest.mark.parametrize("error", [
        "Error code: 400 - Invalid 'max_tokens': integer above maximum value. Expected a value <= 16384, but got 20000 instead.",
        "Anthropic error: Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', "
        "'message': 'max_tokens: 20000 > 8192, which is the maximum allowed number of output tokens "
        "for claude-3-haiku'}}",
        "Google Gemini error: 400 INVALID_ARGUMENT. {'error': {'message': 'Unable to submit request "
        "because it has a maxOutputTokens value of 32000 but the supported range is from 1 (inclusive) "
        "to 8193 (exclusive).'}}",
        "OpenAI error: Error code: 400 - {'error': {'message': 'max_completion_tokens is too large: "
        "32000. This model supports at most 16384 completion tokens.'}}",
        "Microsoft Copilot error: Error code: 400 - {'error': {'message': 'max_tokens is too large: 32000'}}",
        "OpenAI error: Error code: 400 - {'error': {'message': 'max_new_tokens must be at most 4096'}}",
    ])
    def test_the_wording_of_each_provider_is_recognised(self, error):
        provider = Counting([(None, error), OK])
        assert send(provider, 20000) == OK
        assert provider.asked == [20000, 4096]

    def test_a_step_that_sends_no_less_is_skipped(self):
        provider = Counting([TOO_HIGH, OK])
        assert send(provider, 3000) == OK
        assert provider.asked == [3000, 2000]

    def test_nothing_is_sent_again_when_nothing_smaller_is_left(self):
        provider = Counting([TOO_HIGH, OK])
        assert send(provider, 2000) == TOO_HIGH
        assert provider.asked == [2000]

    def test_a_step_the_provider_raises_to_what_was_sent_is_skipped(self):
        provider = Counting([TOO_HIGH, OK], minimum=16000)
        assert send(provider, 20000) == OK
        assert provider.asked == [20000, 4096]
        provider = Counting([TOO_HIGH, TOO_HIGH, OK], minimum=16000)
        assert send(provider, 20000) == TOO_HIGH
        assert provider.asked == [20000, 4096]


class TestTheTextOnASuggestionCard:
    def text(self, title):
        return (title + "\nACTION: edit\nTARGET: P-101\n"
                'DATA: {"id": "P-101", "name": "ポンプ", "notes": "弁"}')

    @pytest.mark.parametrize("size", range(0, 121))
    def test_a_missing_description_is_the_original_text_for_every_title_length(self, size):
        reply = "SUGGESTION: " + self.text("N" * size)
        [change] = handler()._parse_proposed_changes(reply)
        expected = reply[len("SUGGESTION: "):].lstrip()[:100]
        assert change.description == expected
        assert "fta_" not in change.description
        assert "\\u" not in change.description
        assert change.data == {"id": "P-101", "name": "ポンプ", "notes": "弁"}

    def test_a_description_line_is_kept_as_written(self):
        reply = ('SUGGESTION: x\nDESCRIPTION: Rename P-101 to ポンプ\nACTION: edit\nTARGET: P-101\n'
                 'DATA: {"id": "P-101", "name": "ポンプ"}')
        [change] = handler()._parse_proposed_changes(reply)
        assert change.description == "Rename P-101 to ポンプ"


class TestTheHeadlineOfAnXorTree:
    @pytest.mark.parametrize("max_order,upper", [(6, True), (1, False)])
    def test_it_is_called_an_upper_value_only_when_no_cut_set_was_left_out(self, max_order, upper):
        def event(node_id, p):
            return {"id": node_id, "name": node_id, "type": "Event", "probability": p, "logicGate": "OR",
                    "notes": "", "links": [], "children": []}

        def gate(node_id, kind, *children, **extra):
            return dict(event(node_id, 1.0), type="Gate", logicGate=kind, children=list(children), **extra)

        tree = gate("root", "OR", gate("x", "OR", event("a", 0.1), event("b", 0.2), gateType="XOR"),
                    gate("g", "AND", event("c", 0.1), event("d", 0.1)))
        text = ai_bridge.analysis_section(tree, "FTA", {"cutsets": {"maxOrder": max_order}})
        assert "treat an XOR as an OR" in text
        assert ("upper value" in text) is upper
        assert ("can be higher" in text) is not upper
