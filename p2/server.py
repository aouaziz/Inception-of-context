"""Part 2: the Architect API, in the same process as the Part 1 server.

Why not a second server? The rule is one Chroma client per process, shared
with the watcher. So this file imports Part 1's ``serve`` module and reuses
what it already built:

    serve.store       the one ChromaStore (the one Chroma client)
    serve.store_lock  the lock the watcher holds while it writes
    serve.lifespan    startup reconcile + watcher + safety loop
    serve.app.router  every Part 1 route (/status, /files, /events, /)

and adds the Part 2 routes next to them. Part 1's code is not changed.

Run: uvicorn server:app --app-dir p2   (with PYTHONPATH=p1 so ``serve`` imports)
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

import serve  # Part 1: creates the store, the embedder and the routes
import ask
import explore
import llm
import retrieve
import symbols

bm25 = retrieve.Bm25Index()  # in memory, rebuilt from Chroma when dirty


async def forward_index_events() -> None:
    """Listen to Part 1's activity feed; every index change makes BM25 dirty.

    The watcher calls ``serve.publish_event`` after each write. That pushes the
    event into every queue in ``serve.subscribers`` (the Overview page's live
    feed uses the same list). We add one queue of our own.
    """
    queue: asyncio.Queue = asyncio.Queue()
    serve.subscribers.append(queue)
    try:
        while True:
            await queue.get()
            bm25.mark_dirty()
    finally:
        serve.subscribers.remove(queue)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Part 1 starts the watcher and the reconcile threads here.
    async with serve.lifespan(app):
        listener = asyncio.create_task(forward_index_events())
        yield
        listener.cancel()


app = FastAPI(title="Inception-of-Context · Architect API", lifespan=lifespan)


# -- Step 1: read the index back -------------------------------------------


@app.get("/file")
def get_file(path: str = Query(..., description="path relative to the target")):
    """The file content from disk, plus the line range of each of its chunks."""
    with serve.store_lock:
        view = explore.file_view(serve.store, serve.TARGET_DIR, path)
    if view is None:
        raise HTTPException(404, f"no such file in the target: {path}")
    return view


@app.get("/chunks")
def get_chunks(
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=explore.MAX_PAGE),
):
    """Every row of the collection, one page at a time."""
    with serve.store_lock:
        return explore.list_chunks(serve.store, offset=offset, limit=limit)


# -- Step 2: retrieval (vectors + BM25 re-rank) --------------------------------


class ContextRequest(BaseModel):
    intent: str = Field(..., min_length=1, description="what the code should do or answer")
    k: int = Field(5, ge=1, le=20, description="how many chunks to return")


@app.post("/context")
def post_context(body: ContextRequest):
    """Top-k chunks for an intent: Chroma similarity, re-ranked with BM25."""
    with serve.store_lock:
        results = retrieve.retrieve(serve.store, serve.embedder, bm25, body.intent, body.k)
    return {"intent": body.intent, "k": body.k, "bm25_rows": len(bm25.ids), "results": results}


# -- Step 3: symbol facts (metadata only, no LLM) ------------------------------


class FactsRequest(BaseModel):
    question: str = Field(..., min_length=1)


@app.post("/facts")
def post_facts(body: FactsRequest):
    """What /ask knows from the metadata alone, before any LLM call.

    ``answer`` is set when the question is a symbol question; ``question_facts``
    are the checked lines about the code names the question mentions.
    """
    with serve.store_lock:
        table = symbols.load_symbols(serve.store)
    return {
        "question": body.question,
        "symbols_in_index": len(table),
        "answer": symbols.detect(body.question, table),
        "question_facts": symbols.question_facts(body.question, table),
    }


# -- Step 4: the local LLM ----------------------------------------------------


@app.get("/llm")
def get_llm():
    """Is Ollama reachable over the compose network, and is the model pulled?"""
    return llm.status()


# -- Step 5: ask (retrieval + symbol facts + LLM + guard) ---------------------


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1)
    k: int = Field(5, ge=1, le=10, description="how many chunks go into the prompt")


@app.post("/ask")
def post_ask(body: AskRequest):
    """Answer a question from the index only, with the ranked sources and scores."""
    try:
        return ask.ask(serve.store, serve.store_lock, serve.embedder, bm25, body.question, body.k)
    except llm.LlmUnavailable as exc:
        raise HTTPException(503, f"{exc}. Start it with: make model") from exc


# -- Step 6: the dashboard ------------------------------------------------------

DASHBOARD = Path(__file__).with_name("dashboard.html")


@app.get("/", response_class=HTMLResponse)
def dashboard():
    """The Part 2 dashboard. It is registered before the Part 1 routes, so it
    wins over Part 1's Overview page at "/"; the Overview is its first tab."""
    return DASHBOARD.read_text(encoding="utf-8")


# Part 1 routes last: a Part 2 route with the same path wins.
app.include_router(serve.app.router)
