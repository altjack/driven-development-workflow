from __future__ import annotations

import json
from pathlib import Path

from .config import load_config
from .process import (
    normalized_process,
    prompt_role,
    response_schema,
    run_logged_process,
    structured,
)
from .state import process_paths, write_json


def run_claude(
    model: str,
    effort: str,
    prompt: str,
    cwd: Path,
    session_id: str | None = None,
    progress=None,
) -> dict:
    stdout_path, stderr_path, _ = process_paths(cwd, "claude")
    command = [
        "claude",
        "-p",
        "--safe-mode",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model,
        "--effort",
        effort,
        "--json-schema",
        json.dumps(response_schema(prompt), separators=(",", ":")),
    ]
    role = prompt_role(prompt)
    command += ["--permission-mode", "acceptEdits" if role == "author" else "plan"]
    if session_id:
        command += ["--resume", session_id]
    command.append(prompt)
    args = (command, cwd, stdout_path, stderr_path, load_config()["limits"]["provider_timeout_seconds"])
    process, timed_out = run_logged_process(*args, progress) if progress else run_logged_process(*args)
    if timed_out:
        return normalized_process(
            "claude",
            model,
            effort,
            process,
            session_id,
            None,
            stdout_path,
            stderr_path,
            timed_out=True,
        )
    result = {}
    for line in (process.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
    response = structured(result.get("structured_output"))
    if response is None:
        response = structured(result.get("result"))
    return normalized_process(
        "claude",
        model,
        effort,
        process,
        result.get("session_id") or session_id,
        response,
        stdout_path,
        stderr_path,
    )


def run_codex(
    model: str,
    effort: str,
    prompt: str,
    cwd: Path,
    sandbox: str,
    session_id: str | None = None,
    progress=None,
) -> dict:
    if sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
        raise ValueError(f"invalid Codex sandbox: {sandbox}")
    stdout_path, stderr_path, stem = process_paths(cwd, "codex")
    run_dir = stdout_path.parent
    schema_path = run_dir / f"{prompt_role(prompt)}-schema.json"
    write_json(schema_path, response_schema(prompt))
    response_path = run_dir / f"{stem}.response"
    common = [
        "--json",
        "--ignore-user-config",
        "--ignore-rules",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-c",
        'model_reasoning_summary="detailed"',
        "--output-schema",
        str(schema_path),
        "-o",
        str(response_path),
    ]
    if session_id:
        command = [
            "codex",
            "exec",
            "resume",
            *common,
            "-c",
            f'sandbox_mode="{sandbox}"',
            session_id,
            prompt,
        ]
    else:
        command = [
            "codex",
            "exec",
            *common,
            "--color",
            "never",
            "-s",
            sandbox,
            "-C",
            str(cwd),
            prompt,
        ]
    args = (command, cwd, stdout_path, stderr_path, load_config()["limits"]["provider_timeout_seconds"])
    process, timed_out = run_logged_process(*args, progress) if progress else run_logged_process(*args)
    if timed_out:
        return normalized_process(
            "codex",
            model,
            effort,
            process,
            session_id,
            None,
            stdout_path,
            stderr_path,
            {"response": str(response_path)},
            timed_out=True,
        )
    thread_id = session_id
    for line in (process.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "thread.started" and event.get("thread_id"):
            thread_id = event["thread_id"]
    response = structured(response_path.read_text()) if response_path.is_file() else None
    return normalized_process(
        "codex",
        model,
        effort,
        process,
        thread_id,
        response,
        stdout_path,
        stderr_path,
        {"response": str(response_path)},
    )
