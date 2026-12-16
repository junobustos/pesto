"""Pin the memory eval's Ollama context window.

Mem0 2.0.1's extraction prompt is about 8,000 tokens. Ollama's default
window on this runner is 4096, so every ``add()`` is truncated and stores
nothing. Pesto, Mem0, and the wiki send ``num_ctx`` 16384, and a server
this process starts uses the same ``OLLAMA_CONTEXT_LENGTH``. That covers
``qwen2.5:3b`` and ``qwen2.5:7b``.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request

from evals.systems.base import SystemUnavailableError

CONTEXT_LENGTH = 16384

_MARKERS = (
    "exceeds the available context",
    "context size",
    "context length",
    "context window",
    "num_ctx",
    "input length exceeds",
    "prompt is too long",
    "prompt too long",
    "too many tokens",
    "truncat",
)


class Mem0ContextError(SystemUnavailableError):
    """Mem0 did not write because the prompt exceeded the context window."""


def pin_server_context() -> None:
    """Set the default window for an Ollama server this process starts."""
    os.environ["OLLAMA_CONTEXT_LENGTH"] = str(CONTEXT_LENGTH)


def run_settings(observed: int | None = None) -> dict:
    settings = {"ollama_context_length": CONTEXT_LENGTH}
    if observed is not None:
        settings["ollama_context_length_observed"] = observed
    return settings


def abort_if_invalid(systems: dict) -> None:
    rows = [
        f"{name}: {payload.get('unavailable')}"
        for name, payload in systems.items()
        if payload.get("invalid")
    ]
    if not rows:
        return
    print("INVALID RUN:", flush=True)
    for row in rows:
        print(f"  {row}", flush=True)
    raise SystemExit(1)


def is_context_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        text = f"{type(current).__name__}: {current}".casefold()
        if any(marker in text for marker in _MARKERS):
            return True
        current = current.__cause__ or current.__context__
    return False


def text_was_truncated(message_chars: int, prompt_eval_count: int | None) -> bool:
    """True when the text is far longer than the tokens Ollama evaluated."""
    if not message_chars or prompt_eval_count is None:
        return False
    return message_chars > (prompt_eval_count + 256) * 4


def overflow_reason(
    *,
    error: BaseException | None,
    stored: int,
    prompt_eval_count: int | None,
    observed_context: int | None,
    message_chars: int,
) -> str | None:
    """Why this Mem0 write must not be scored, or None when it may be."""
    if error is not None and is_context_error(error):
        return (
            "Mem0 add() failed because the prompt exceeded the Ollama "
            f"context window (locked at {CONTEXT_LENGTH} tokens): "
            f"{type(error).__name__}: {error}. The run is invalid and was "
            "not scored."
        )
    if observed_context is not None and observed_context < CONTEXT_LENGTH:
        return (
            f"Mem0 add() ran with Ollama context {observed_context}, not "
            f"{CONTEXT_LENGTH}. The extraction prompt is about 8000 tokens "
            "and does not fit, so this run is invalid and was not scored."
        )
    if (
        prompt_eval_count is not None
        and observed_context is not None
        and prompt_eval_count >= observed_context - 64
    ):
        return (
            "Mem0 add() was truncated to the Ollama context window "
            f"(prompt_eval_count={prompt_eval_count}, "
            f"num_ctx={observed_context}). The run is invalid and was not "
            "scored."
        )
    if (
        stored == 0
        and observed_context is None
        and text_was_truncated(message_chars, prompt_eval_count)
    ):
        return (
            "Mem0 add() stored nothing because the extraction prompt was "
            f"truncated (prompt_eval_count={prompt_eval_count}, "
            f"message_chars={message_chars}, locked num_ctx={CONTEXT_LENGTH}). "
            "The run is invalid and was not scored."
        )
    return None


def _same_model(loaded: str, wanted: str) -> bool:
    if not loaded or not wanted:
        return False
    if loaded == wanted:
        return True
    return loaded.startswith(wanted + ":") or wanted.startswith(loaded + ":")


def context_from_ps(payload: dict, model: str) -> int | None:
    for row in payload.get("models") or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("model") or "")
        if not _same_model(name, model):
            continue
        for key in ("context_length", "context"):
            value = row.get(key)
            if not value:
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    return None


def loaded_context(model: str) -> int | None:
    """Context length of a model Ollama has loaded, if ``/api/ps`` says."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=2) as resp:
            payload = json.loads(resp.read().decode())
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return context_from_ps(payload, model)


def _prompt_eval_count(response) -> int | None:
    if isinstance(response, dict):
        value = response.get("prompt_eval_count")
    else:
        value = getattr(response, "prompt_eval_count", None)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _message_chars(messages) -> int:
    total = 0
    for message in messages or []:
        if isinstance(message, dict):
            content = message.get("content")
        else:
            content = getattr(message, "content", "")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    total += len(part["text"])
    return total


class ThreadObservation:
    """Per-thread record of the Ollama chats inside one Mem0 ``add()``."""

    def __init__(self) -> None:
        self._local = threading.local()

    def reset(self) -> None:
        self._local.prompt_eval_count = None
        self._local.observed_context = None
        self._local.message_chars = 0
        self._local.truncated = False
        self._local.error = None

    def note_error(self, exc: BaseException) -> None:
        self._local.error = exc

    def note_chat(self, *, messages, response, observed: int | None) -> None:
        count = _prompt_eval_count(response)
        chars = _message_chars(messages)
        self._local.prompt_eval_count = count
        self._local.message_chars = int(getattr(self._local, "message_chars", 0) or 0)
        self._local.message_chars += chars
        if observed is not None:
            self._local.observed_context = observed
        truncated = bool(getattr(self._local, "truncated", False))
        if observed is not None and observed < CONTEXT_LENGTH:
            truncated = True
        if count is not None and observed is not None and count >= observed - 64:
            truncated = True
        if text_was_truncated(chars, count):
            truncated = True
        self._local.truncated = truncated

    @property
    def prompt_eval_count(self) -> int | None:
        return getattr(self._local, "prompt_eval_count", None)

    @property
    def observed_context(self) -> int | None:
        return getattr(self._local, "observed_context", None)

    @property
    def message_chars(self) -> int:
        return int(getattr(self._local, "message_chars", 0) or 0)

    @property
    def truncated(self) -> bool:
        return bool(getattr(self._local, "truncated", False))

    @property
    def error(self) -> BaseException | None:
        return getattr(self._local, "error", None)


def install_ollama_context(client, observation: ThreadObservation) -> None:
    """Send ``num_ctx`` on every chat and record whether the prompt fit."""
    original = client.chat

    def chat(*args, **kwargs):
        options = dict(kwargs.get("options") or {})
        options["num_ctx"] = CONTEXT_LENGTH
        kwargs["options"] = options
        try:
            response = original(*args, **kwargs)
        except Exception as exc:
            observation.note_error(exc)
            raise
        observation.note_chat(
            messages=kwargs.get("messages"),
            response=response,
            observed=loaded_context(str(kwargs.get("model") or "")),
        )
        return response

    client.chat = chat


def bind_memory_client(memory, observation: ThreadObservation) -> None:
    llm = getattr(memory, "llm", None)
    client = getattr(llm, "client", None)
    if client is None or not callable(getattr(client, "chat", None)):
        raise Mem0ContextError(
            "Mem0's Ollama client has no chat method to pin "
            f"num_ctx={CONTEXT_LENGTH}. The run is invalid and was not scored."
        )
    install_ollama_context(client, observation)


def raise_if_overflow(
    observation: ThreadObservation, *, error: BaseException | None, stored: int
) -> None:
    reason = overflow_reason(
        error=error if error is not None else observation.error,
        stored=stored,
        prompt_eval_count=observation.prompt_eval_count,
        observed_context=observation.observed_context,
        message_chars=observation.message_chars,
    )
    if not reason:
        return
    if isinstance(error, BaseException):
        raise Mem0ContextError(reason) from error
    raise Mem0ContextError(reason)
