"""Part 2, Step 4: talk to the local LLM (qwen2.5:3b in Ollama).

Ollama runs in its own container (``ollama`` in docker-compose.yml). The API
server reaches it over the compose network at ``http://ollama:11434``. Port
11434 is not published on the host: only containers of this project can use it.

Only the standard library is used (``urllib``): two JSON requests do not need a
client package.

Two calls:

``status()``  GET  /api/tags   is Ollama up, and are our models pulled?
``chat()``    POST /api/chat   one question in, one answer out (no streaming)

Two models (Part 3 added the second one):

``MODEL``        qwen2.5:3b, the instruct model, for /ask (Part 2)
``CODER_MODEL``  qwen2.5-coder:3b, the coder model, for the patch loop (Part 3)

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
CODER_MODEL = os.environ.get("IOC_CODER_MODEL", "qwen2.5-coder:3b")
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
    """Is Ollama up, and are both models pulled? Never raises."""
    result = {"url": OLLAMA_URL, "model": MODEL, "coder_model": CODER_MODEL}
    try:
        tags = _request("/api/tags")
    except LlmUnavailable as exc:
        return {**result, "reachable": False, "model_pulled": False, "coder_model_pulled": False, "error": str(exc)}
    names = [m.get("name", "") for m in tags.get("models", [])]
    return {**result, "reachable": True, "model_pulled": MODEL in names, "coder_model_pulled": CODER_MODEL in names}


def chat(system: str, user: str, model: str | None = None, json_schema: dict | None = None) -> str:
    """Send one system + one user message, return the model's answer text.

    ``model``        default ``MODEL``; Part 3 passes ``CODER_MODEL``.
    ``json_schema``  Ollama's JSON output mode (Part 3): the model can only
                     produce JSON of this shape. The caller still checks it.
    """
    payload = {
        "model": model or MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "options": OPTIONS,
    }
    if json_schema is not None:
        payload["format"] = json_schema
    answer = _request("/api/chat", payload, timeout=TIMEOUT)
    return (answer.get("message") or {}).get("content", "").strip()
