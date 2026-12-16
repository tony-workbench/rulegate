"""What happens when the model's service or the store is not there."""

import socket

import pytest
import relate

from rulegate import llm, store


def test_a_model_service_that_cannot_be_reached_is_a_model_error():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again before the call, so nothing listens
    with pytest.raises(llm.ModelError, match="Could not reach"):
        llm._post(f"http://127.0.0.1:{port}/v1", {}, {})


def test_a_model_service_that_does_not_answer_in_time_is_a_model_error(monkeypatch):
    def slow(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(llm, "_open", slow)
    with pytest.raises(llm.ModelError, match="timed out"):
        llm._post("http://127.0.0.1:9/v1", {}, {})


def test_the_store_waits_briefly_for_another_writer(monkeypatch, tmp_path):
    real, tries = relate.connect, []

    def busy_then_free(path):
        tries.append(path)
        if len(tries) < 3:
            raise relate.OperationalError(f"storage locked: {path}/.relate.writer")
        return real(path)

    monkeypatch.setattr(relate, "connect", busy_then_free)
    db = store.connect(str(tmp_path / "graph"))
    assert len(tries) == 3 and db.execute("RETURN 1 AS n").single()["n"] == 1


def test_a_store_that_stays_locked_is_reported_not_hung(monkeypatch, tmp_path):
    def always_busy(path):
        raise relate.OperationalError(f"storage locked: {path}/.relate.writer")

    monkeypatch.setattr(relate, "connect", always_busy)
    monkeypatch.setattr(store.time, "sleep", lambda s: None)
    with pytest.raises(relate.OperationalError, match="storage locked"):
        store.connect(str(tmp_path / "graph"))


def test_a_reply_cut_off_at_the_output_limit_is_asked_for_again_with_a_higher_limit(monkeypatch):
    sent = []

    def post(url, headers, body):
        sent.append(body["generationConfig"]["maxOutputTokens"])
        reason = "MAX_TOKENS" if len(sent) == 1 else "STOP"
        text = '{"rules": [{"id": "a", "text": "Never' if len(sent) == 1 else '{"rules": []}'
        return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": reason}]}

    monkeypatch.setattr(llm, "_post", post)
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert llm.complete("system", "prompt", "gemini", "some-model") == '{"rules": []}'
    assert sent == list(llm.LIMITS)


def test_a_reply_cut_off_twice_is_an_error_not_half_a_reply(monkeypatch):
    monkeypatch.setattr(llm, "_post", lambda url, headers, body: {
        "candidates": [{"content": {"parts": [{"text": '{"rules": ['}]}, "finishReason": "MAX_TOKENS"}]})
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    with pytest.raises(llm.ModelError, match="cut off"):
        llm.complete("system", "prompt", "gemini", "some-model")


def test_anthropic_replies_cut_off_at_max_tokens_are_asked_for_again(monkeypatch):
    sent = []

    def post(url, headers, body):
        sent.append(body["max_tokens"])
        return {"content": [{"type": "text", "text": "{}"}], "stop_reason": "max_tokens" if len(sent) == 1 else "end_turn"}

    monkeypatch.setattr(llm, "_post", post)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    assert llm.complete("system", "prompt", "anthropic", "some-model") == "{}"
    assert sent == list(llm.LIMITS)
