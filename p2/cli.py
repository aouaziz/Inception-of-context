"""Part 2 from the terminal: ``make ask`` and ``make context`` call this.

It only sends one HTTP request to the running server and prints the JSON
answer in a readable way. It does not open Chroma or call Ollama itself.

Usage (inside the api container, where the server is localhost:8000)::

    python p2/cli.py ask "how are notes saved to disk?" -k 5
    python p2/cli.py context "delete a note" -k 5
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

SERVER = "http://localhost:8000"


def post(path: str, payload: dict) -> dict:
    request = urllib.request.Request(
        SERVER + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        sys.exit(f"error {exc.code}: {exc.read().decode(errors='replace')}")
    except urllib.error.URLError as exc:
        sys.exit(f"cannot reach the server at {SERVER} ({exc.reason}). Start it with: make up-p2")


def print_sources(rows: list[dict]) -> None:
    print("sources (score = 0.7 x vector + 0.3 x bm25):")
    for row in rows:
        print(
            f"  {row['rank']}. {row['score']:.3f}  (vector {row['vector_score']:.3f}, "
            f"bm25 {row['bm25_score']:.3f}, vector rank {row['vector_rank']})  "
            f"{row['path']}:{row['start_line']}-{row['end_line']}  {row['name']}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ask the Architect API from the terminal.")
    parser.add_argument("command", choices=["ask", "context"])
    parser.add_argument("text", help="the question (ask) or the intent (context)")
    parser.add_argument("-k", type=int, default=5, help="how many chunks (ask: 1-10, context: 1-20)")
    args = parser.parse_args(argv)

    if args.command == "context":
        result = post("/context", {"intent": args.text, "k": args.k})
        print_sources(result["results"])
        return 0

    result = post("/ask", {"question": args.text, "k": args.k})
    print(f"answered by: {result['answered_by']}  ({result['model']}, {result['seconds']}s)\n")
    print(result["answer"] + "\n")
    if result["unverified"]:
        print("not in the index:", ", ".join(result["unverified"]) + "\n")
    print_sources(result["sources"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
