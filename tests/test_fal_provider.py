"""The fal provider: an OpenAI-style chat-completions call through fal.ai, parsed like the others."""

import email.message
import io
import json
import urllib.error

import pytest

from rulegate import llm


@pytest.fixture
def fal(monkeypatch):
    monkeypatch.delenv("RULEGATE_FAKE_MODEL", raising=False)
    monkeypatch.setenv("RULEGATE_PROVIDER", "fal")
    monkeypatch.delenv("RULEGATE_MODEL", raising=False)
    monkeypatch.setenv("FAL_KEY", "test-not-a-key")
    sent = []

    def answer(reply):
        def post(url, headers, body):
            sent.append((url, headers, body))
            return reply
        monkeypatch.setattr(llm, "_post", post)
    return sent, answer


def test_fal_defaults_to_gemini_hydrogen_and_sends_the_key_only_in_a_header(fal):
    sent, answer = fal
    answer({"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}]})
    assert llm.settings() == ("fal", "google/gemini-4-hydrogen")
    assert llm.ask_json(llm.complete, "Answer in JSON.", "ok?") == {"ok": True}
    url, headers, body = sent[0]
    assert url == llm.FAL_URL and headers == {"authorization": "Key test-not-a-key"}
    assert "test-not-a-key" not in str(body) and body["messages"][0]["role"] == "system"


def test_fal_reply_cut_at_the_limit_is_asked_again_with_the_larger_limit(fal):
    sent, answer = fal
    answer({"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]})
    with pytest.raises(llm.ModelStopped):
        llm.complete("s", "p")
    assert [b["max_tokens"] for _, _, b in sent] == list(llm.LIMITS)


def test_fal_reply_stopped_for_another_reason_is_a_stop(fal):
    _, answer = fal
    answer({"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]})
    with pytest.raises(llm.ModelStopped):
        llm.complete("s", "p")


def test_fal_transcribe_sends_the_audio_as_input_audio(fal):
    sent, answer = fal
    answer({"choices": [{"message": {"content": "hello there"}, "finish_reason": "stop"}]})
    assert llm.transcribe(b"ID3fake", "audio/mp3") == "hello there"
    part = sent[0][2]["messages"][0]["content"][0]
    assert part["type"] == "input_audio" and part["input_audio"]["format"] == "mp3"


def test_fal_sends_the_service_tier_only_when_one_is_set(fal, monkeypatch):
    sent, answer = fal
    answer({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    monkeypatch.delenv("RULEGATE_SERVICE_TIER", raising=False)
    llm.complete("s", "p")
    monkeypatch.setenv("RULEGATE_SERVICE_TIER", "flex")
    llm.complete("s", "p")
    assert "service_tier" not in sent[0][2] and sent[1][2]["service_tier"] == "flex"


def test_a_gateway_400_that_wraps_a_timeout_is_worth_another_try(monkeypatch):
    import io
    import urllib.error
    body = b'{"error":{"message":"The operation was aborted","code":504}}'

    def refuse(request, timeout):
        raise urllib.error.HTTPError(llm.FAL_URL, 400, "Bad Request", {}, io.BytesIO(body))
    monkeypatch.delenv("RULEGATE_FAKE_MODEL", raising=False)
    monkeypatch.setattr(llm, "_open", refuse)
    with pytest.raises(llm.ModelUnavailable):
        llm._post(llm.FAL_URL, {}, {})


def test_a_plain_400_is_still_an_error(monkeypatch):
    import io
    import urllib.error

    def refuse(request, timeout):
        raise urllib.error.HTTPError(llm.FAL_URL, 400, "Bad Request", {}, io.BytesIO(b'{"error":{"message":"bad"}}'))
    monkeypatch.delenv("RULEGATE_FAKE_MODEL", raising=False)
    monkeypatch.setattr(llm, "_open", refuse)
    with pytest.raises(llm.ModelError) as caught:
        llm._post(llm.FAL_URL, {}, {})
    assert not isinstance(caught.value, llm.ModelUnavailable)


def test_a_busy_cheap_tier_falls_back_to_the_standard_tier(fal, monkeypatch):
    sent, _ = fal
    monkeypatch.setenv("RULEGATE_SERVICE_TIER", "flex")
    monkeypatch.setattr(llm, "_tier_dropped", False)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    replies = iter([llm.ModelUnavailable("504"), llm.ModelUnavailable("504"),
                    {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}])

    def post(url, headers, body):
        sent.append(dict(body))
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(llm, "_post", post)
    assert llm.complete("s", "p") == "ok"
    assert [b.get("service_tier") for b in sent] == ["flex", "flex", None]
    assert llm.service_tier() == ""


def test_a_provider_error_during_the_reply_is_asked_again(fal, monkeypatch):
    sent, answer = fal
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    replies = iter([{"choices": [{"message": {"content": ""}, "finish_reason": "error"}]},
                    {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}])
    monkeypatch.setattr(llm, "_post", lambda url, headers, body: next(replies))
    assert llm.complete("s", "p") == "ok"


def test_a_busy_cheap_tier_falls_back_for_transcription_too(fal, monkeypatch):
    sent, _ = fal
    monkeypatch.setenv("RULEGATE_SERVICE_TIER", "flex")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    replies = iter([llm.ModelUnavailable("500"), llm.ModelUnavailable("500"),
                    {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}]}])

    def post(url, headers, body):
        sent.append(dict(body))
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(llm, "_post", post)
    assert llm.transcribe(b"abc") == "hello"
    assert [b.get("service_tier") for b in sent] == ["flex", "flex", None]


@pytest.mark.parametrize("asked, waits", [("20", [20]), ("9999", [llm.LONGEST_WAIT]), (None, [2]), ("Wed, 21 Oct 2026 07:28:00 GMT", [2])])
def test_a_busy_service_is_asked_again_after_the_wait_it_names(monkeypatch, asked, waits):
    monkeypatch.setenv("FAL_KEY", "test-not-a-key")
    headers = email.message.Message()
    if asked:
        headers["Retry-After"] = asked
    good = io.BytesIO(json.dumps({"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}).encode())
    replies = iter([urllib.error.HTTPError("u", 429, "busy", headers, io.BytesIO(b"slow down")), good])

    def reply(request, timeout):
        answer = next(replies)
        if isinstance(answer, Exception):
            raise answer
        return answer

    slept = []
    monkeypatch.setattr(llm, "_open", reply)
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    assert llm.complete("s", "p", "fal", "m") == "{}" and slept == waits
