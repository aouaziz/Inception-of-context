"""Part 2, Step 4: talk to the local LLM (qwen2.5:3b in Ollama).

Ollama runs in its own container (``ollama`` in docker-compose.yml). The API
server reaches it over the compose network at ``http://ollama:11434``. Port
11434 is not published on the host: only containers of this project can use it.

Only the standard library is used (``urllib``): two JSON requests do not need a
client package.

Two calls:

``status()``  GET  /api/tags   is Ollama up, and is our model pulled?
``chat()``    POST /api/chat   one question in, one answer out (no streaming)

Local only: ``check_local()`` refuses any URL whose host is not the compose
service or this machine. A typo in an environment variable can never send code
to a remote API.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlparse

OLLAMA_URL = os.environ.get("IOC_OLLAMA_URL", "http://ollama:11434")
MODEL = os.environ.get("IOC_LLM_MODEL", "qwen2.5:3b")
LOCAL_HOSTS = {"ollama", "localhost", "127.0.0.1", "::1"}
TIMEOUT = 300  # seconds; a 3B model on CPU can take a while on a long prompt
OPTIONS = {
    "temperature": 0,  # same question, same answer: no creativity wanted
    "num_ctx": 8192,  # tokens the model can read: prompt + context + answer
}


class LlmUnavailable(RuntimeError):
    """Ollama cannot be reached, or the model is not pulled yet."""


def check_local(url: str) -> None:
    host = urlparse(url).hostname or ""
    if host not in LOCAL_HOSTS:
        raise LlmUnavailable(f"refusing non-local LLM host {host!r}: everything must run locally")


def _request(path: str, payload: dict | None = None, timeout: float = 5) -> dict:
    """GET (no payload) or POST JSON to Ollama; return the JSON answer."""
    url = OLLAMA_URL.rstrip("/") + path
    check_local(url)
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise LlmUnavailable(f"ollama answered {exc.code}: {exc.read().decode(errors='replace')}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LlmUnavailable(f"cannot reach ollama at {OLLAMA_URL}: {exc}") from exc


def status() -> dict:
    """Is Ollama up, and is the model pulled? Never raises."""
    try:
        tags = _request("/api/tags")
    except LlmUnavailable as exc:
        return {"url": OLLAMA_URL, "model": MODEL, "reachable": False, "model_pulled": False, "error": str(exc)}
    names = [m.get("name", "") for m in tags.get("models", [])]
    return {"url": OLLAMA_URL, "model": MODEL, "reachable": True, "model_pulled": MODEL in names}


def chat(system: str, user: str) -> str:
    """Send one system + one user message, return the model's answer text."""
    answer = _request(
        "/api/chat",
        {
            "model": MODEL,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": OPTIONS,
        },
        timeout=TIMEOUT,
    )
    return (answer.get("message") or {}).get("content", "").strip()
