from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

from .constants import CONSUMER_CONFIG, PROGRESS_INTERVAL_SECONDS
from .routing import load_consumer_config


def structured(value) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def prompt_role(prompt: str) -> str:
    try:
        return json.loads(prompt)["CONTROL"]["role"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return "reviewer"


def prompt_unit(prompt: str) -> str | None:
    try:
        return json.loads(prompt)["CONTRACT"]["unit"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def response_schema(prompt: str) -> dict:
    if prompt_role(prompt) == "author":
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {"type": "string", "const": "updated"},
                "artifact": {"type": "string"},
            },
            "required": ["status", "artifact"],
        }
        if prompt_unit(prompt) in {"code", "validation.md"}:
            schema["properties"]["tests"] = {
                "type": "array",
                "items": {"type": "string"},
            }
            schema["required"].append("tests")
        return schema
    finding = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "severity": {
                "type": "string",
                "enum": ["blocker", "critical", "major", "minor"],
            },
            "owner": {"type": "string", "enum": ["author", "reviewer", "user"]},
            "evidence": {"type": "string"},
            "issue": {"type": "string"},
            "required_change": {"type": "string"},
            "why": {"type": "string"},
        },
        "required": [
            "id",
            "severity",
            "owner",
            "evidence",
            "issue",
            "required_change",
            "why",
        ],
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "status": {
                "type": "string",
                "enum": ["accepted", "needs_changes", "needs_user"],
            },
            "reviewed_artifact": {"type": "string"},
            "reviewed_hash": {"type": "string"},
            "findings": {"type": "array", "items": finding},
        },
        "required": ["status", "reviewed_artifact", "reviewed_hash", "findings"],
    }


def normalized_process(
    provider: str,
    model: str,
    effort: str,
    process: subprocess.CompletedProcess,
    session_id: str | None,
    response: dict | None,
    stdout_path: Path,
    stderr_path: Path,
    extra_logs: dict | None = None,
    timed_out: bool = False,
) -> dict:
    logs = {"stdout": str(stdout_path), "stderr": str(stderr_path)}
    logs.update(extra_logs or {})
    ok = (
        not timed_out
        and process.returncode == 0
        and bool(session_id)
        and response is not None
    )
    result = {
        "ok": ok,
        "provider": provider,
        "model": model,
        "effort": effort,
        "session_id": session_id,
        "response": response,
        "returncode": process.returncode,
        "error": None
        if ok
        else "provider_timeout"
        if timed_out
        else "process_failed"
        if process.returncode
        else "invalid_output",
        "logs": logs,
    }
    if timed_out:
        result["error_category"] = "timeout"
    return result


def provider_activity(chunk: str) -> dict:
    """Ultima attività leggibile e thinking tokens da un delta di JSONL del provider."""
    seen = {}
    for line in chunk.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if event.get("subtype") == "thinking_tokens":
            seen["thinking_tokens"] = event.get("estimated_tokens")
        elif event.get("type") == "item.completed" and isinstance(item, dict):
            text = item.get("text") or item.get("command") or ""
            seen["activity"] = f"{item.get('type', 'item')}: {text}".strip(": ")[:200]
        elif event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    hint = next(
                        (v for v in (block.get("input") or {}).values() if isinstance(v, str)),
                        "",
                    )
                    seen["activity"] = f"{block.get('name')}({hint})"[:200]
                elif block.get("type") == "text" and block.get("text"):
                    seen["activity"] = f"text: {block['text']}"[:200]
    return seen


def run_logged_process(
    command: list[str],
    cwd: Path,
    stdout_path: Path,
    stderr_path: Path,
    timeout_seconds: int,
    progress=None,
) -> tuple[subprocess.CompletedProcess, bool]:
    timed_out = False
    offset = 0
    with stdout_path.open("w") as stdout, stderr_path.open("w") as stderr:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            text=True,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + timeout_seconds
            while process.poll() is None:
                try:
                    process.wait(
                        timeout=min(PROGRESS_INTERVAL_SECONDS, max(0, deadline - time.monotonic()))
                    )
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
                    if progress:
                        with stdout_path.open("rb") as live:
                            live.seek(offset)
                            chunk = live.read()
                        chunk = chunk[: chunk.rfind(b"\n") + 1]
                        offset += len(chunk)
                        progress(**provider_activity(chunk.decode(errors="replace")))
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            timed_out = isinstance(error, subprocess.TimeoutExpired)
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            except ProcessLookupError:
                process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
    return (
        subprocess.CompletedProcess(
            command,
            process.returncode,
            stdout_path.read_text(errors="replace"),
            stderr_path.read_text(errors="replace"),
        ),
        timed_out,
    )


def consumer_checks(root: Path, unit: str) -> list[dict]:
    if unit not in {"code", "validation.md"}:
        return []
    checks = load_consumer_config(root).get("checks", {})
    if not isinstance(checks, dict) or set(checks) - {"code", "validation"}:
        raise ValueError(f"invalid {CONSUMER_CONFIG}: checks supports code and validation")
    selected = checks.get("validation" if unit == "validation.md" else unit, [])
    if not isinstance(selected, list):
        raise ValueError(f"invalid {CONSUMER_CONFIG}: selected checks must be a list")
    names = set()
    for index, check in enumerate(selected):
        if not isinstance(check, dict) or set(check) - {"name", "command", "timeout_seconds"}:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check {index}")
        name = check.get("name")
        command = check.get("command")
        timeout = check.setdefault("timeout_seconds", 300)
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check name {index}")
        if not isinstance(command, list) or not command or not all(
            isinstance(part, str) and part for part in command
        ):
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check command {index}")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check timeout {index}")
        names.add(name)
    return selected


def run_consumer_checks(root: Path, unit: str, run_dir: Path) -> list[dict]:
    results = []
    for index, check in enumerate(consumer_checks(root, unit), 1):
        stem = re.sub(r"[^a-zA-Z0-9_.-]+", "-", check["name"]).strip("-") or "check"
        stdout = run_dir / f"check-{index:02d}-{stem}.stdout"
        stderr = run_dir / f"check-{index:02d}-{stem}.stderr"
        started = time.monotonic()
        process, timed_out = run_logged_process(
            check["command"], root, stdout, stderr, check["timeout_seconds"]
        )
        results.append(
            {
                "name": check["name"],
                "command": check["command"],
                "status": "passed" if process.returncode == 0 and not timed_out else "failed",
                "exit_code": process.returncode,
                "timed_out": timed_out,
                "duration_seconds": round(time.monotonic() - started, 3),
                "logs": {"stdout": str(stdout), "stderr": str(stderr)},
            }
        )
    return results
