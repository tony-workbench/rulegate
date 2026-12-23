"""One model call, with no SDK: the request goes out with urllib.

Provider and model come from RULEGATE_PROVIDER and RULEGATE_MODEL. The key comes
from the provider's usual environment variable and is only ever put in a request
header: it is never written to a file, a recording, a log or an error message.
"""

import base64
import hashlib
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

DEFAULT_PROVIDER = "gemini"
DEFAULT_MODELS = {"gemini": "gemini-4-hydrogen", "fal": "google/gemini-4-hydrogen"}
KEYS = {"gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "anthropic": ("ANTHROPIC_API_KEY",), "fal": ("FAL_KEY",)}
# fal.ai's OpenAI-compatible route to OpenRouter models, such as google/gemini-4-hydrogen.
FAL_URL = "https://fal.run/openrouter/router/openai/v1/chat/completions"


class ModelError(Exception):
    pass


class ModelStopped(ModelError):
    """The model answered but gave no usable reply: it stopped for a reason other than finishing or the
    output limit, such as MALFORMED_FUNCTION_CALL or SAFETY. The service worked; this one reply failed."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"The model stopped for this reason: {reason}.")
        self.reason = reason


class ModelUnavailable(ModelError):
    """The service did not answer: too many requests, a server error, or no connection. Worth trying again later.
    `wait` is the number of seconds the service asked for (Retry-After), 0 when it named none."""

    def __init__(self, message: str, wait: float = 0) -> None:
        super().__init__(message)
        self.wait = wait


# How many times complete() asks again when the service is unavailable, and the waits between, in seconds.
SERVICE_WAITS = (2, 5, 15, 30, 60)
# The longest wait a service may ask for with Retry-After, in seconds.
LONGEST_WAIT = 120


def _asked_wait(headers):
    """The seconds a Retry-After header asks for, at most LONGEST_WAIT; 0 for none, or for a date."""
    try:
        return min(max(float(headers.get("retry-after") or 0), 0), LONGEST_WAIT)
    except (ValueError, AttributeError):
        return 0


def fake() -> bool:
    """True when RULEGATE_FAKE_MODEL is set: calls go to rulegate.fakemodel and never leave the machine."""
    return os.environ.get("RULEGATE_FAKE_MODEL", "") not in ("", "0")


def settings() -> tuple[str, str]:
    """(provider, model) from the environment."""
    provider = os.environ.get("RULEGATE_PROVIDER", DEFAULT_PROVIDER).strip().lower()
    if provider not in KEYS:
        raise ModelError(f"RULEGATE_PROVIDER must be one of {', '.join(sorted(KEYS))}, not {provider!r}.")
    if fake():
        return "gemini", "fake-dry-run"
    model = os.environ.get("RULEGATE_MODEL") or DEFAULT_MODELS.get(provider)
    if not model:
        raise ModelError(f"Set RULEGATE_MODEL to the {provider} model to use.")
    return provider, model


def _key(provider):
    if fake():
        return "fake-model-needs-no-key"
    for name in KEYS[provider]:
        if os.environ.get(name):
            return os.environ[name]
    raise ModelError(f"No key: set {' or '.join(KEYS[provider])}.")


# Seconds to wait for each address of the service to accept a connection. A network whose IPv6 route
# is broken can leave a connect waiting for minutes; with this, the next address is tried instead.
CONNECT_WAIT = 15
# Seconds to wait for the reply once connected (a thinking model can take a while).
READ_WAIT = 300
# The address family that last connected, per host, tried first next time.
_worked = {}


def _connect(address, timeout=None, source_address=None, *args, **kwargs):
    """Like socket.create_connection, but each address gets CONNECT_WAIT seconds, IPv4 is tried before
    IPv6 unless IPv6 is what worked last for this host, and the socket then waits READ_WAIT for the reply."""
    host, port = address
    read_wait = timeout if isinstance(timeout, (int, float)) else READ_WAIT
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    first = _worked.get(host, socket.AF_INET)
    infos.sort(key=lambda info: info[0] != first)
    tried = []
    for family, kind, proto, _, sockaddr in infos:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(CONNECT_WAIT, read_wait))
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(read_wait)
            _worked[host] = family
            return sock
        except OSError as error:
            sock.close()
            tried.append(f"{'IPv6' if family == socket.AF_INET6 else 'IPv4'} ({error or 'timed out'})")
    raise OSError(f"no address of {host} accepted a connection within {CONNECT_WAIT} seconds; tried "
                  + (", ".join(tried) or "none, the name has no address"))


def connected_over(host: str) -> str | None:
    """'IPv4' or 'IPv6': how the last call to host connected, or None before any call."""
    family = _worked.get(host)
    return None if family is None else ("IPv6" if family == socket.AF_INET6 else "IPv4")


class _Connection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect


class _Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Connection, req, context=self._context)


_opener = urllib.request.build_opener(_Handler())


def _open(request, timeout):
    """urllib's urlopen, with the connection rules of _connect for https."""
    return _opener.open(request, timeout=timeout)


def _post(url, headers, body):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"content-type": "application/json", **headers})
    if fake():
        from . import fakemodel
        opener = fakemodel.urlopen
    else:
        opener = _open
    try:
        with opener(request, timeout=READ_WAIT) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        # The body explains the failure; the request (and its key header) is not repeated.
        text = error.read().decode(errors="replace")
        message = f"{error.code} from the model: {text[:500]}"
        # A gateway (fal.ai) can wrap the provider's timeout or overload in a 400 whose body names it,
        # as in {"error": {"message": "The operation was aborted", "code": 504}}: that is worth another try too.
        try:
            inner = int((json.loads(text).get("error") or {}).get("code") or 0)
        except (ValueError, TypeError, AttributeError):
            inner = 0
        busy = any(code == 429 or code >= 500 for code in (error.code, inner))
        if busy:
            raise ModelUnavailable(message, _asked_wait(error.headers)) from None
        raise ModelError(message) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        # No connection, a name that does not resolve, a connection reset, or no answer in time.
        raise ModelUnavailable(f"Could not reach the model: {getattr(error, 'reason', error)}") from None
    except json.JSONDecodeError:
        raise ModelError("The model's service sent a reply that is not JSON.") from None


# Output limits, in tokens. A reply that reaches the first limit is asked for once more with the
# second, instead of being parsed cut short. A thinking model spends part of the limit on thinking
# that is not in the reply, so a reply can be cut off well before its text is that long.
LIMITS = (16000, 48000)


# A cheaper service tier (RULEGATE_SERVICE_TIER, such as "flex") waits behind other traffic. When one
# call finds the service busy TIER_TRIES times in a row, this process stops asking for the tier and
# uses the standard one for the rest of its calls, so a long run does not keep timing out.
TIER_TRIES = 2
_tier_dropped = False


def service_tier() -> str:
    """The service tier to ask for, or "" for the standard one."""
    return "" if _tier_dropped else os.environ.get("RULEGATE_SERVICE_TIER", "").strip()


def _drop_service_tier():
    global _tier_dropped
    if not _tier_dropped:
        _tier_dropped = True
        print(f"rulegate: the {os.environ.get('RULEGATE_SERVICE_TIER')} tier was busy {TIER_TRIES} times in a row; "
              "using the standard tier from now on in this run", file=sys.stderr)


def complete(system: str, prompt: str, provider: str | None = None, model: str | None = None) -> str:
    """Send one prompt and return the whole reply text; a reply cut off at the output limit is never returned.

    A service that is unavailable (429, a 5xx, no connection) is asked again after SERVICE_WAITS; then
    ModelUnavailable. A reply the model gives up on raises ModelStopped, which the caller may ask again.
    """
    if not provider or not model:
        provider, model = settings()
    key = _key(provider)
    busy = 0
    for wait in (*SERVICE_WAITS, None):
        try:
            for limit in LIMITS:
                text, cut = _ask(provider, model, key, system, prompt, limit)
                if not cut:
                    return text
            raise ModelStopped("MAX_TOKENS (the reply was cut off at the output limit of "
                               f"{LIMITS[-1]} tokens, twice; split the input into smaller parts)")
        except ModelUnavailable as error:
            if wait is None:
                raise
            busy += 1
            if busy >= TIER_TRIES and service_tier():
                _drop_service_tier()
            time.sleep(0 if fake() else max(wait, error.wait))


def ask_json(complete_fn: Callable[[str, str], str], system: str, prompt: str, tries: int = 3) -> dict:
    """The JSON object in a reply, asking again up to `tries` times when the model gives up or the reply
    is not JSON. complete_fn(system, prompt) -> text, such as a Recorder (which keeps the last reply)."""
    for attempt in range(tries):
        try:
            return parse_json(complete_fn(system, prompt))
        except ModelUnavailable:
            raise
        except ModelError:
            if attempt == tries - 1:
                raise


def _ask(provider, model, key, system, prompt, limit):
    """(reply text, whether it stopped at the output limit)."""
    if provider == "fal":
        return _openai_style(model, key, [{"role": "system", "content": system},
                                          {"role": "user", "content": prompt}], limit, json_reply=True)
    if provider == "gemini":
        return _gemini(model, key, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": limit},
        })
    reply = _post(
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
        {"model": model, "max_tokens": limit, "system": system, "messages": [{"role": "user", "content": prompt}]},
    )
    text = "".join(block.get("text", "") for block in reply.get("content", []) if block.get("type") == "text")
    return text, reply.get("stop_reason") == "max_tokens"


def _gemini(model, key, body):
    """(reply text, whether it stopped at the output limit) for one Gemini request."""
    reply = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                  {"x-goog-api-key": key}, body)
    try:
        candidate = reply["candidates"][0]
        text = "".join(part.get("text", "") for part in candidate.get("content", {}).get("parts", []))
    except (KeyError, IndexError):
        raise ModelError(f"No text in the reply: {json.dumps(reply)[:500]}") from None
    reason = candidate.get("finishReason", "STOP")
    if reason not in ("STOP", "MAX_TOKENS"):
        raise ModelStopped(reason)
    if not text and reason != "MAX_TOKENS":
        raise ModelStopped("EMPTY (the reply had no text)")
    return text, reason == "MAX_TOKENS"


def _openai_style(model, key, messages, limit, json_reply=False):
    """(reply text, whether it stopped at the output limit) for one chat-completions request through fal.ai."""
    body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": limit}
    if json_reply:
        body["response_format"] = {"type": "json_object"}
    tier = service_tier()
    if tier:  # e.g. "flex": half price, a little slower, where the provider offers it
        body["service_tier"] = tier
    reply = _post(FAL_URL, {"authorization": f"Key {key}"}, body)
    try:
        choice = reply["choices"][0]
        content = choice.get("message", {}).get("content") or ""
        text = content if isinstance(content, str) else "".join(c.get("text", "") for c in content)
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ModelError(f"No text in the reply: {json.dumps(reply)[:500]}") from None
    reason = choice.get("finish_reason") or "stop"
    if reason == "error":
        # The gateway's provider failed part way (OpenRouter's finish_reason "error"): the service, not
        # the model's answer, so it is asked again with the waits for an unavailable service.
        raise ModelUnavailable(f"the provider failed during the reply: {json.dumps(reply.get('error') or {})[:300]}")
    if reason not in ("stop", "length"):
        raise ModelStopped(reason)
    if not text and reason != "length":
        raise ModelStopped("EMPTY (the reply had no text)")
    return text, reason == "length"


def transcribe(audio: bytes, mime: str = "audio/mp3",
               ask: str = "Write down, word for word, everything that is said in this audio.",
               tries: int = 3) -> str:
    """The words said in `audio` (bytes), from a Gemini model that takes audio.

    Goes through the same checks as complete(): a reply cut at the output limit (a thinking model can
    spend the whole limit on thinking and send no text) is asked again with the larger limit, a reply
    the model gives up on or that is empty is asked again up to `tries` times, and a service that is
    unavailable is waited for. Never returns an empty transcript.
    """
    provider, model = settings()
    if provider not in ("gemini", "fal"):
        raise ModelError("Transcription needs RULEGATE_PROVIDER=gemini or fal (a model that takes audio).")
    key = _key(provider)
    data = base64.b64encode(audio).decode()
    if provider == "fal":
        audio_format = mime.split("/")[-1].replace("mpeg", "mp3")
        def ask_once(limit):
            return _openai_style(model, key, [{"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": data, "format": audio_format}},
                {"type": "text", "text": ask}]}], limit)
    else:
        def ask_once(limit):
            return _gemini(model, key, {
                "contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": mime, "data": data}},
                                                         {"text": ask}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": limit},
            })
    busy = 0
    for attempt in range(tries):
        try:
            for wait in (*SERVICE_WAITS, None):
                try:
                    for limit in LIMITS:
                        text, cut = ask_once(limit)
                        if not cut and text.strip():
                            return text.strip()
                        if not cut:
                            raise ModelStopped("EMPTY (the transcript had no words)")
                    raise ModelStopped(f"MAX_TOKENS (cut off at {LIMITS[-1]} tokens, twice)")
                except ModelUnavailable as error:
                    if wait is None:
                        raise
                    busy += 1
                    if busy >= TIER_TRIES and service_tier():
                        _drop_service_tier()
                    time.sleep(0 if fake() else max(wait, error.wait))
        except ModelStopped:
            if attempt == tries - 1:
                raise


def parse_json(text: str) -> dict:
    """The JSON object in a reply, with any code fence around it removed."""
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    start = text.find("{")
    if start < 0:
        raise ModelError("The reply holds no JSON object.")
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except json.JSONDecodeError as error:
        raise ModelError(f"The reply is not valid JSON: {error}") from None


def digest(system: str, prompt: str) -> str:
    return hashlib.sha256((system + "\n\n" + prompt).encode()).hexdigest()


class Recorder:
    """Calls the model and saves the reply, or replays a saved reply with no key.

    mode is "live" (call, do not save), "record" (call and save) or "replay".
    A replay refuses a recording made from a different prompt, so a stale
    recording cannot pass for a current one.
    """

    def __init__(self, path: Path | str | None = None, mode: str = "live",
                 complete_fn: Callable[[str, str], str] = None) -> None:
        self.path, self.mode = (Path(path) if path else None), mode
        self.complete_fn = complete_fn or complete

    def __call__(self, system, prompt):
        sha = digest(system, prompt)
        if self.mode == "replay":
            if not self.path or not self.path.exists():
                raise ModelError(f"No recording at {self.path}. Make one with --record and a key.")
            try:
                saved = json.loads(self.path.read_text())
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ModelError(f"{self.path} is not a saved reply ({error}). Make one with --record and a key.") from None
            if not isinstance(saved, dict) or "reply" not in saved:
                raise ModelError(f"{self.path} is not a saved reply. Make one with --record and a key.")
            if saved.get("prompt_sha256") != sha:
                raise ModelError(
                    f"{self.path} was recorded from a different prompt (the files, the vocabulary or the "
                    "instructions changed). Record it again with --record."
                )
            return saved["reply"]
        provider, model = settings()
        reply = self.complete_fn(system, prompt, provider, model) if self.complete_fn is complete else self.complete_fn(system, prompt)
        if self.mode == "record":
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(
                {"provider": provider, "model": model, "prompt_sha256": sha, "reply": reply}, indent=2, ensure_ascii=False
            ) + "\n")
        return reply

    def model_name(self) -> str:
        if self.mode == "replay" and self.path and self.path.exists():
            saved = json.loads(self.path.read_text())
            return f"{saved.get('provider')}/{saved.get('model')} (replayed)"
        provider, model = settings()
        return f"{provider}/{model}"
