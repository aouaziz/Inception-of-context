# Bonus: rules and steps to finish IoC

A working guide for the bonus of Inception-of-Context. It says **what to build, in which order, and how to check it**, in the same style as part1.md.

**Rule of this guide:** do not start a step until the check of the previous step passes.

---

## 1. The rules (read these first)

| Rule | What it means for you |
|---|---|
| **Mandatory must be perfect** | The bonus is not even looked at if one mandatory behavior fails. "Perfect" includes weird inputs. So Step 0 below is not optional. |
| **Bonus lives in `bonus/`** | Put bonus code in a `bonus/` folder at the repo root, next to `p1`, `p2`, `p3`. Small hooks in p2/p3 (a route, a flag) are fine, but the logic goes in `bonus/`. |
| **Never break the mandatory part** | Every bonus feature is either a new route or **off by default** (env var or request flag). With the bonus off, the system must behave exactly as before. |
| **Same hard rules still apply** | Everything local, no remote LLM, models up to 3B, one Chroma client per process, no weights or Chroma data in git. |
| **Pick, don't do all** | The subject gives "a few ideas". Three done well beat five half done. |
| **A peer must be able to test it** | Each feature gets a Makefile target or a dashboard control, and a line in the README. |

---

## 2. Recommended order

Ordered by value for effort, and so each step reuses the one before.

| # | Feature | Effort | Why this order |
|---|---|---|---|
| 0 | Harden the mandatory part | medium | Without it, no bonus is graded |
| 1 | `POST /reindex` | small | Reuses Part 1 functions, quick win |
| 2 | Dry-run mode with a diff | small | The diff is reused by Step 3 |
| 3 | Richer dashboard | medium | Shows the diff, scores and live validation |
| 4 | Git auto-commit | medium | Needs a decision on where commits go |
| 5 | Docker SDK crash watcher | large | The riskiest one, do it last or skip it |

If time is short: do 0, 1, 2, 3. Add 4 if things are calm. Treat 5 as optional.

---

## Step 0: Harden the mandatory part

**Goal:** the system survives a peer trying to break it.

Run each of these and write the result in a log (`bonus/hardening.md`):

Part 1
- An empty file, a binary file, a file with broken Python, a non-UTF-8 file.
- A very large file (several thousand lines).
- Rename a folder, delete a folder with files in it.
- Save the same file 20 times fast.
- Stop the server, change files, start again: reconcile catches up.
- Start with the network off: embeddings still load.

Part 2
- `/ask` and `/context` with an empty question, a 10,000-character question, k = 0, k = 999, emojis, SQL or HTML in the question.
- `/file` with `../`, an absolute path, a symlink pointing outside, a path that does not exist.
- "Is there a function called X" for a name that does not exist, and for one that does.
- Ollama stopped: `/ask` returns a clear error, the rest still works.

Part 3
- An intent that makes no sense ("make it better", "asdf").
- An intent that would touch 5 files, delete everything, or edit `ioc.config.yml`.
- Two patch requests at the same time.
- A validation command that hangs (timeout works, rollback happens).
- Edit a target file by hand while a patch loop runs.
- Kill the server in the middle of a loop, start again: no `*.ioc.tmp` left, files are as before.

**Check:** every case either works or fails with a clear message, and the target is never left half changed. Fix anything else before going on.

---

## Step 1: `POST /reindex`

**Goal:** an on-demand full reindex, for when the watcher misses an event.

Think about:
- Reuse Part 1's index function. Do not write a second indexer.
- Take `store_lock` for the whole run so the watcher does not write at the same time.
- "Full" can mean two things: re-check every file (incremental, cheap) or wipe and rebuild (slow). Support both with a flag, `{"full": false}` by default.
- Mark BM25 dirty after it, and publish an event so the live feed shows it.
- Refuse a second reindex while one runs (HTTP 409).

**Check:**
- Stop the watcher (or use a mode with events off), change a file, call `/reindex`: the index catches up.
- `{"full": true}` gives the same chunk count as before.
- Two calls at once: the second gets 409.
- Add `make reindex`.

---

## Step 2: Dry-run mode

**Goal:** the patch loop produces a diff and touches nothing in `target/`.

Think about:
- A flag on the patch route: `{"dry_run": true}`.
- Run generation and the 6 sanity checks as usual.
- Build a unified diff with `difflib.unified_diff` between the current file and the patch content (new file = diff against empty, delete = diff to empty).
- Validation: either skip it, or run it on a **temporary copy** of the target outside `target/` (for example under `/tmp`). Say which one you chose. Never write in `target/`.
- No reindex, no git commit in dry-run.

**Check:**
- sha256 of every target file before and after a dry run: identical.
- The watcher logs no event during a dry run.
- The diff for a "create" and a "delete" looks right.

---

## Step 3: Richer dashboard

**Goal:** a peer sees why each chunk was picked and what a patch will change, live.

Three parts:

1. **Per-chunk relevance score.** You already have `score`, `vector_score`, `bm25_score`, `vector_rank`. Show them on each source and on the chunks the patch loop used.
2. **Visual diff.** Show the Step 2 diff in the Patch Loop tab: added lines green, removed lines red, one block per file. Escape everything.
3. **Live validation status over SSE.** A new event stream for the patch loop (or new event types on `/events`): attempt started, sanity check passed or failed, applied, validating, validation passed or failed, rolled back, kept. The tab updates as they arrive instead of waiting for the whole loop.

Think about:
- Keep the page offline: no CDN, no external font.
- A browser that connects mid-loop should still see the current state.

**Check:** run a loop that fails twice then succeeds, and watch each attempt appear live with its status.

---

## Step 4: Git auto-commit of a validated patch

**Goal:** a patch that passes validation is committed with a message the LLM wrote from the patch summary.

**Decide first where the commits go.** `target/` sits inside your project repo, and the container does not see your project's `.git`. Two options:

| Option | How | Trade-off |
|---|---|---|
| **A. Separate history for the target (recommended)** | `git --git-dir=/data/target.git --work-tree=/repo`, with the git folder on the Docker volume | Never touches your project's git. Easy to show and reset. |
| B. Commit in your project repo | Mount the repo's `.git` too, commit only the touched paths | Mixes demo commits with your real history. Riskier in a defense. |

Think about:
- Commit only after validation passes, and only the touched paths.
- The message: ask the instruct model (`qwen2.5:3b`) for a one-line message from the patch summary. Keep a fallback: if Ollama fails or the message is empty, use the summary itself.
- Set a local author name and email for these commits inside the container.
- **Never push.** No remote, no network.
- Off by default (`IOC_GIT_COMMIT=1` to turn on). No commit in dry-run or on rollback.
- Should rollback of a later patch also be a git revert? Keep it simple: rollback stays file-based, git only records successes.

**Check:**
- A successful patch adds exactly one commit with only the touched files.
- A rolled-back patch adds no commit.
- `git log` shows readable LLM messages. Ollama stopped: the fallback message is used.
- Add `make git-log`.

---

## Step 5: Docker SDK crash watcher (optional)

**Goal:** when a target service crashes, its error log triggers the patch loop.

Think about:
- You need a **target service**: a container that runs the demo app (for example a small HTTP server from `target/`).
- The watcher uses the Docker SDK for Python (`docker` package) to follow that container's logs and its exit status.
- **Security:** reading Docker means mounting the Docker socket, which gives control over Docker. On rootless Docker the socket path is different (`$XDG_RUNTIME_DIR/docker.sock`). Mount it **read-only** and only in a separate `bonus` service, never in the main `api` container by default. Say this out loud in the defense.
- Crash detection: non-zero exit code, or a Python traceback in the logs.
- Build the intent from the traceback: "fix this error: <last 30 lines>".
- Guardrails: one loop at a time, a cooldown between triggers, a maximum number of auto-fixes per hour, and never trigger on its own patch's validation errors.
- After a kept patch, restart the target service and watch if it stays up.

**Check:**
- Plant a bug in the demo (a typo that crashes at start), start the target service: the watcher sees the crash, the patch loop runs, the service comes back up.
- Plant a bug the model cannot fix: 3 attempts, rollback, the watcher stops retrying after the limit.

---

## 3. Final pass

- [ ] With every bonus flag off, all Part 1, 2 and 3 checks still pass.
- [ ] `bonus/` holds the bonus logic, and README has a Bonus section: what each feature does and how to try it.
- [ ] Each feature has a Makefile target or a dashboard control.
- [ ] No remote call anywhere, no push, no weights or Chroma data in git.
- [ ] A `bonus/bonus-log.md` in the style of part2.md: what, why, functions, real test output, defense questions.

---

## 4. Defense rehearsal for the bonus

1. Show that the mandatory part is untouched with the bonus off.
2. Stop the watcher, edit a file, call `/reindex`, show the index catch up.
3. Run a dry run, show the diff, show the sha256 of the target did not change.
4. Run a real patch and watch the live status in the dashboard.
5. Show the git commit with its LLM message, and that a rollback made no commit.
6. (If built) crash the target service and watch it get fixed.
7. Explain in one sentence why each feature cannot break the mandatory part.
