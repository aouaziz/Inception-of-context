"""Part 3, step 4: run the target's validation command on the patched files.

The command comes from ``ioc.config.yml`` at the root of the target:

    index:
      validate_command: "python -m py_compile {files}"

``{files}`` is replaced by the .py files the patch wrote. Without a config
file, the default is that same py_compile command.

It can also be a list: the commands run in order, the first failure stops
(the same as ``a && b`` in a shell, without a shell):

    index:
      validate_command:
        - "python -m py_compile {files}"
        - "python -m unittest discover -s tests"

How it runs (``run()``):

- ``subprocess.run`` with an **argument list**, never a shell: a file name
  cannot inject a command (``shlex.split`` cuts the config string once).
- ``cwd`` = the target folder, so relative paths and imports work.
- a timeout (``TIMEOUT``), so a hanging test cannot block the loop forever.
- stdout and stderr captured: on failure they are the "error log" the model
  sees on the next attempt.
- ``PYTHONPYCACHEPREFIX`` points to a temp folder: Python would otherwise
  write ``__pycache__/*.pyc`` into the target, and a rollback would no longer
  give back the exact tree.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import time

import yaml

CONFIG_NAME = "ioc.config.yml"
DEFAULT_COMMAND = "python -m py_compile {files}"
TIMEOUT = 60  # seconds
MAX_LOG = 4000  # characters of output kept (and sent back to the model)


def load_commands(target_dir: str) -> list[str]:
    """``index.validate_command`` from ioc.config.yml (one string or a list), or the default."""
    try:
        with open(os.path.join(target_dir, CONFIG_NAME), encoding="utf-8") as handle:
            config = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError):
        return [DEFAULT_COMMAND]
    command = (config.get("index") or {}).get("validate_command")
    commands = [command] if isinstance(command, str) else command
    if isinstance(commands, list) and commands and all(isinstance(c, str) and c.strip() for c in commands):
        return commands
    return [DEFAULT_COMMAND]


def build_argv(command: str, files: list[str]) -> list[str] | None:
    """The argument list; None if the command needs {files} and there are none."""
    argv = []
    for part in shlex.split(command):
        if part == "{files}":
            if not files:
                return None
            argv.extend(files)
        else:
            argv.append(part)
    return argv


def run(target_dir: str, files: list[str]) -> dict:
    """Run every validation command in order; stop at the first failure.

    ``ok`` is True only if every command exits with 0. ``command`` and
    ``output`` describe what ran (the failing command last).
    """
    started = time.monotonic()
    ran, outputs, returncode = [], [], 0
    for command in load_commands(target_dir):
        argv = build_argv(command, files)
        if argv is None:  # needs {files}, and the patch wrote no .py file
            outputs.append(f"$ {command}\nskipped: no .py file in the patch")
            continue
        result = run_one(target_dir, argv)
        ran.append(result["command"])
        outputs.append(f"$ {result['command']}\n{result['output']}")
        returncode = result["returncode"]
        if returncode != 0:
            break
    return {
        "ok": returncode == 0,
        "command": " && ".join(ran) or "(nothing to run)",
        "returncode": returncode,
        "seconds": round(time.monotonic() - started, 2),
        "output": "\n\n".join(outputs)[-MAX_LOG:],
    }


def run_one(target_dir: str, argv: list[str]) -> dict:
    """Run one command: argument list, no shell, cwd = target, timeout, output captured."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as pycache:
        env = {**os.environ, "PYTHONPYCACHEPREFIX": pycache}
        try:
            done = subprocess.run(
                argv, cwd=target_dir, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=TIMEOUT,
            )
            returncode, output = done.returncode, (done.stdout + done.stderr).strip()
        except subprocess.TimeoutExpired:
            returncode, output = -1, f"timed out after {TIMEOUT} s"
        except OSError as exc:  # command not found, not executable, ...
            returncode, output = -1, f"cannot run {argv[0]!r}: {exc}"
    return {
        "ok": returncode == 0,
        "command": " ".join(shlex.quote(part) for part in argv),
        "returncode": returncode,
        "seconds": round(time.monotonic() - started, 2),
        "output": output[-MAX_LOG:] or "(no output)",
    }
