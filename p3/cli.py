"""Part 3 from the terminal: ``make patch`` calls this.

It sends one POST /patch to the running server and prints every attempt.
It does not open Chroma, call Ollama or write files itself: the server does.

Usage (inside the api container, where the server is localhost:8000)::

    python p3/cli.py "add a function word_count(text) to notes/service.py" -k 5 -n 3
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

SERVER = "http://localhost:8000"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the patch loop from the terminal.")
    parser.add_argument("intent", help='what to change, e.g. "add a healthcheck function to main.py"')
    parser.add_argument("-k", type=int, default=5, help="how many chunks go into the prompt (1-10)")
    parser.add_argument("-n", "--max-attempts", type=int, default=3, help="attempts before rollback (1-5)")
    args = parser.parse_args(argv)

    payload = {"intent": args.intent, "k": args.k, "max_attempts": args.max_attempts}
    request = urllib.request.Request(
        SERVER + "/patch", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=1800) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        sys.exit(f"error {exc.code}: {exc.read().decode(errors='replace')}")
    except urllib.error.URLError as exc:
        sys.exit(f"cannot reach the server at {SERVER} ({exc.reason}). Start it with: make up")

    print(f"files shown to the model: {', '.join(result['files_shown']) or '(none)'}\n")
    for attempt in result["attempts"]:
        print(f"attempt {attempt['number']}  ({attempt['generation']['seconds']} s)")
        if "patch" in attempt:
            print(f"  patch:      {attempt['patch']['summary']}")
            for change in attempt["patch"]["files"]:
                print(f"              {change['op']:6} {change['path']}")
        sanity = attempt.get("sanity")
        if sanity:
            print(f"  sanity:     {'ok' if sanity['ok'] else 'REFUSED'}")
            for reason in sanity["refusals"]:
                print(f"              - {reason}")
        validation = attempt.get("validation")
        if validation:
            print(f"  validation: {'ok' if validation['ok'] else 'FAILED'}  ({validation['command']})")
            if not validation["ok"]:
                print("              " + validation["output"].replace("\n", "\n              "))
        if "raw" in attempt:
            print(f"  error:      {attempt['error']}")
        print()

    print(f"status: {result['status'].upper()}  ({result['seconds']} s)")
    if result["status"] == "kept":
        report = result["reindex"]
        print(f"re-indexed: {report['indexed']} file(s), {report['chunks_written']} chunk(s) embedded, "
              f"{report['chunks_deleted']} removed")
    else:
        print("every file is back exactly as it was before the loop")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
