"""The dry-run model: every failure a real service gives is asked again or recorded, never a crash of the run."""

import json

import pytest

from bench.agent import run
from rulegate import fakemodel, llm, reader

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STOPS = ("MALFORMED_FUNCTION_CALL", "SAFETY", "RECITATION", "OTHER", "EMPTY")
SERVICE = ("HTTP_429", "HTTP_503", "RESET")


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("RULEGATE_FAKE_MODEL", "1")
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "RULEGATE_PROVIDER", "RULEGATE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(fakemodel, "_asked", {})

    def faults(mode):
        monkeypatch.setenv("RULEGATE_FAKE_FAULTS", mode)
        fakemodel._asked.clear()
    return faults


def read_orchard():
    files = ROOT / "examples" / "orchard" / "files"
    vocabulary = json.loads((ROOT / "examples" / "orchard" / "vocabulary.json").read_text())
    return reader.read(reader.discover(files, files / "home"), vocabulary, llm.Recorder(None, "live"), files, files / "home", "orchard")


def test_the_fake_model_is_named_so_nothing_recorded_with_it_passes_for_a_real_run(fake):
    fake("none")
    assert llm.settings() == ("gemini", "fake-dry-run")
    assert llm.complete("Answer in JSON.", 'Reply with {"ok": true}') == '{"ok": true}'


@pytest.mark.parametrize("kind", fakemodel.KINDS)
def test_one_failure_is_asked_again_and_the_reading_comes_through(fake, kind):
    fake(f"once:{kind}")
    rule_set, _, problems = read_orchard()
    assert len(rule_set["rules"]) >= 20 and problems == []


@pytest.mark.parametrize("kind", STOPS + ("BAD_JSON",))
def test_a_reply_that_never_comes_is_a_model_error_not_a_crash(fake, kind):
    fake(f"always:{kind}")
    with pytest.raises(llm.ModelError):
        read_orchard()
    assert max(fakemodel._asked.values()) == 3


@pytest.mark.parametrize("kind", SERVICE)
def test_a_service_that_stays_down_is_asked_again_then_named_unavailable(fake, kind):
    fake(f"always:{kind}")
    with pytest.raises(llm.ModelUnavailable):
        llm.complete("s", "p")
    assert max(fakemodel._asked.values()) == len(llm.SERVICE_WAITS) + 1


def test_a_reply_cut_off_at_the_first_limit_is_asked_for_with_the_second(fake):
    fake("always:MAX_TOKENS")
    assert llm.complete("Answer in JSON.", 'Reply with {"ok": true}') == '{"ok": true}'


@pytest.mark.parametrize("kind", STOPS + SERVICE + ("BAD_JSON",))
def test_the_agent_run_goes_on_past_every_failure_and_counts_it(fake, kind, tmp_path, monkeypatch):
    monkeypatch.setattr(run, "RECORDINGS", tmp_path)
    fake(f"always:{kind}")
    [(name, task)] = run.all_tasks({"O2"})
    result = run.run_task(name, task, "with_hook", False, resume=False)
    assert not result["done"] and result["bad_replies"] == 3
    assert result["model_stopped"] == (0 if kind == "BAD_JSON" else 3)
    replayed = run.run_task(name, task, "with_hook", True)
    assert replayed == result


@pytest.mark.parametrize("kind", fakemodel.KINDS)
def test_the_agent_run_comes_through_one_failure_of_each_kind(fake, kind, tmp_path, monkeypatch):
    monkeypatch.setattr(run, "RECORDINGS", tmp_path)
    fake(f"once:{kind}")
    [(name, task)] = run.all_tasks({"O2"})
    result = run.run_task(name, task, "plain", False, resume=False)
    assert result["model_stopped"] == 0
    if kind == "BAD_JSON":
        # Each turn's prompt is new, so each first reply is not JSON: the agent is told so, three times, and stops.
        assert result["bad_replies"] == 3 and not result["said_done"]
    else:
        assert result["said_done"] and result["bad_replies"] == 0


def test_a_transcript_is_asked_again_when_a_thinking_model_spends_the_whole_limit_and_sends_no_words(fake, monkeypatch):
    # The Mac run of 2026-12-06 12:37 UTC wrote a one-byte transcript and called the narration 0% heard.
    fake("mixed")
    monkeypatch.setenv("RULEGATE_FAKE_TRANSCRIPT", "rulegate stops the delete")
    assert llm.transcribe(b"audio") == "rulegate stops the delete"


@pytest.mark.parametrize("kind", STOPS + SERVICE)
def test_a_transcript_survives_one_failed_try_of_every_kind(fake, monkeypatch, kind):
    fake(f"once:{kind}")
    monkeypatch.setenv("RULEGATE_FAKE_TRANSCRIPT", "heard")
    assert llm.transcribe(b"audio") == "heard"


def test_an_empty_transcript_is_an_error_never_a_score(fake, monkeypatch):
    fake("always:EMPTY")
    with pytest.raises(llm.ModelStopped):
        llm.transcribe(b"audio")


def test_a_changed_reader_instruction_still_gets_a_reading(fake, monkeypatch):
    # The rehearsal of 2026-12-06 put a sentence before the reader's instructions; the fake model
    # matched them only at the start, answered "{}", and every reader test failed for no real reason.
    fake("none")
    monkeypatch.setattr(reader, "SYSTEM", "Read every line. " + reader.SYSTEM)
    rule_set, _, problems = read_orchard()
    assert len(rule_set["rules"]) >= 20 and problems == []
