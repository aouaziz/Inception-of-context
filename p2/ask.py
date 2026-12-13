"""Part 2, Step 5: answer a question about the code (RAG with guard rails).

RAG = Retrieval-Augmented Generation: first *retrieve* the chunks that match
the question, then let the LLM *generate* an answer that may only use them.

``ask()`` in five steps:

1. **Retrieve** the top ``k`` chunks (Step 2: Chroma + BM25 re-rank) and read
   the symbol table (Step 3), both under the store lock.
2. **Symbol question?** ("is there a function called X?") Answer it from the
   metadata and stop. The LLM is not called: a lookup cannot invent a name.
3. **Prompt.** Otherwise build a prompt with: the rules, the checked facts
   about every code name in the question, the numbered chunks, the question.
4. **LLM.** qwen2.5:3b in Ollama, temperature 0 (Step 4).
5. **Guard.** Look for code names in the answer that are not in the index
   (``symbols.unverified``). If there is one, the draft is refused and a safe
   message is returned instead: which names do not exist, and which similar
   names do. That also covers a wrong name the user typed ("how does
   ``save_all`` work?"): the model may not describe it as if it existed.

Steps 2 and 5 are code, not prompt wording: that is what makes "never invent a
symbol" a guarantee instead of a hope.
"""

from __future__ import annotations

import time

import llm
import retrieve
import symbols

NO_ANSWER = "I don't know from the indexed code."

SYSTEM_PROMPT = f"""You are the Architect, an assistant for ONE codebase.
Answer ONLY from the CONTEXT chunks and the FACTS in the user message.
Rules:
- If the CONTEXT does not contain the answer, reply exactly: "{NO_ANSWER}"
- Only name functions, classes, methods and files that appear in the CONTEXT or
  the FACTS. Never guess a name. Write every code name in `backticks`.
- The FACTS were checked against the index. They are always true.
- Cite the chunks you used with their number, like [1] or [2].
- Be short: at most 8 sentences."""


def build_prompt(question: str, sources: list[dict], facts: list[str]) -> str:
    """The user message: facts, then the numbered chunks, then the question."""
    parts = []
    if facts:
        parts.append("FACTS (checked against the index):\n" + "\n".join(f"- {line}" for line in facts))
    blocks = []
    for number, src in enumerate(sources, start=1):
        blocks.append(
            f"[{number}] {src['path']}:{src['start_line']}-{src['end_line']}"
            f"  {src['name']} ({src['kind']})\n```\n{src['text']}\n```"
        )
    parts.append("CONTEXT:\n" + "\n\n".join(blocks))
    parts.append(f"QUESTION: {question}")
    return "\n\n".join(parts)


def ask(store, store_lock, embedder, bm25, question: str, k: int = 5) -> dict:
    """Answer ``question`` from the index. Raises ``llm.LlmUnavailable`` if needed."""
    started = time.monotonic()

    # 1. Retrieve. The lock is held only for the reads, not for the LLM call.
    with store_lock:
        table = symbols.load_symbols(store)
        sources = retrieve.retrieve(store, embedder, bm25, question, k)

    result = {
        "question": question,
        "k": k,
        "model": llm.MODEL,
        "answer": "",
        "answered_by": "",
        "facts": [],
        "unverified": [],
        "sources": sources,
    }

    # 2. A symbol question is answered from the metadata alone.
    found = symbols.detect(question, table)
    if found is not None:
        result.update(answer=found["answer"], answered_by="symbol-facts", facts=[found["answer"]])
        return _done(result, started)

    if not sources:
        result.update(answer="The index is empty: nothing to answer from.", answered_by="empty-index")
        return _done(result, started)

    # 3. Prompt: facts about the names in the question + the chunks.
    facts = symbols.question_facts(question, table)
    result["facts"] = facts
    draft = llm.chat(SYSTEM_PROMPT, build_prompt(question, sources, facts))  # 4. LLM

    # 5. Guard: every code name in the answer must exist in the indexed code.
    with store_lock:
        vocabulary = bm25.fresh_vocabulary(store)
    bad = symbols.unverified(draft, table, vocabulary)
    if bad:
        result.update(answer=refusal(bad, table), answered_by="guard", unverified=bad)
    else:
        result.update(answer=draft, answered_by="llm")
    return _done(result, started)


def refusal(bad: list[str], table: list) -> str:
    """The safe message that replaces a draft naming things not in the index."""
    lines = ["No safe answer: the model's draft named code that is not in the index."]
    for word in bad:
        line = f"- `{word}` is not in the index."
        close = symbols.similar(table, word)
        if close:
            line += " Similar names that do exist: " + ", ".join(f"`{n}`" for n in close) + "."
        lines.append(line)
    lines.append("The ranked sources below are what the index has on this question.")
    return "\n".join(lines)


def _done(result: dict, started: float) -> dict:
    result["seconds"] = round(time.monotonic() - started, 2)
    return result
