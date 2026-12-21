from __future__ import annotations

import json
from pathlib import Path

from .process import run_logged


def _structured(value) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _claude(route: dict, prompt: str, schema: dict, cwd: Path, run_dir: Path, timeout: int) -> dict:
    stdout, stderr = run_dir / "claude.stdout", run_dir / "claude.stderr"
    command = [
        "claude", "-p", "--safe-mode",
        "--output-format", "stream-json", "--verbose",
        "--model", route["model"], "--effort", route["effort"],
        "--permission-mode", "plan",
        "--json-schema", json.dumps(schema, separators=(",", ":")),
        prompt,
    ]
    code, timed_out = run_logged(command, cwd, stdout, stderr, timeout)
    response = None
    for line in stdout.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            response = _structured(event.get("structured_output")) or _structured(event.get("result"))
    return _outcome(code, timed_out, response, {"stdout": str(stdout), "stderr": str(stderr)})


def _codex(route: dict, prompt: str, schema: dict, cwd: Path, run_dir: Path, timeout: int) -> dict:
    stdout, stderr = run_dir / "codex.stdout", run_dir / "codex.stderr"
    schema_path, response_path = run_dir / "schema.json", run_dir / "codex.response"
    schema_path.write_text(json.dumps(schema))
    command = [
        "codex", "exec", "--json", "--ignore-user-config", "--ignore-rules", "--color", "never",
        "-m", route["model"],
        "-c", f'model_reasoning_effort="{route["effort"]}"',
        # Non-interactive: an approval request would be rejected and fail the turn.
        "-c", 'approval_policy="never"',
        "-s", "read-only", "-C", str(cwd),
        "--output-schema", str(schema_path), "-o", str(response_path),
        prompt,
    ]
    code, timed_out = run_logged(command, cwd, stdout, stderr, timeout)
    response = _structured(response_path.read_text()) if response_path.is_file() else None
    logs = {"stdout": str(stdout), "stderr": str(stderr), "response": str(response_path)}
    return _outcome(code, timed_out, response, logs)


def _outcome(code: int | None, timed_out: bool, response: dict | None, logs: dict) -> dict:
    if timed_out:
        error = "provider_timeout"
    elif code:
        error = f"provider_exit_{code}"
    elif response is None:
        error = "invalid_provider_output"
    else:
        error = None
    return {"ok": error is None, "error": error, "response": response, "logs": logs}


def run_reviewer(route: dict, prompt: str, schema: dict, cwd: Path, run_dir: Path, timeout: int) -> dict:
    """Run the reviewer CLI read-only. Returns {ok, error, response, logs}."""
    runner = _claude if route["provider"] == "claude" else _codex
    return runner(route, prompt, schema, cwd, run_dir, timeout)
