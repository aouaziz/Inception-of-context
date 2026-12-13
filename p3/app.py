"""Part 3: the patch loop, in the same process as Parts 1 and 2.

Same idea as Part 2 (see p2/server.py): one Chroma client per process, shared
with the watcher. So this file imports the Part 2 server module, which already
imported Part 1's ``serve``:

    serve.store, serve.store_lock, serve.embedder   the one client, its lock, the model
    server.bm25         Part 2's BM25 table (the loop marks it dirty after a patch)
    server.lifespan     Part 1 watcher + reconcile threads + Part 2 BM25 listener
    server.app.router   every Part 1 + Part 2 route (and the dashboard at /)

and adds POST /patch next to them. Parts 1 and 2 keep working as before.

Run: uvicorn app:app --app-dir p3   (with PYTHONPATH=p1:p2)
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

import llm  # Part 2
import serve  # Part 1: the store, its lock, the embedder, the target folder
import server  # Part 2: BM25, the lifespan, every route

import loop

app = FastAPI(title="Inception-of-Context · Patch Loop", lifespan=server.lifespan)


class PatchRequest(BaseModel):
    intent: str = Field(..., min_length=1, description='what to change, e.g. "add a healthcheck function"')
    k: int = Field(5, ge=1, le=10, description="how many chunks go into the prompt")
    max_attempts: int = Field(loop.MAX_ATTEMPTS, ge=1, le=5)


@app.post("/patch")
def post_patch(body: PatchRequest):
    """Run the patch loop: every attempt, the final patch, and kept or rolled_back."""
    try:
        return loop.run_loop(
            serve.store, serve.store_lock, serve.embedder, server.bm25,
            serve.TARGET_DIR, serve.DATA_DIR, body.intent, body.k, body.max_attempts,
        )
    except loop.LoopBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except llm.LlmUnavailable as exc:
        raise HTTPException(503, f"{exc}. The files were rolled back. Start it with: make model") from exc


# Parts 1 and 2 last: a Part 3 route with the same path would win.
app.include_router(server.app.router)
