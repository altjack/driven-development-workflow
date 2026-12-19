from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from .constants import PORTABLE_STATE_FIELDS
from .gitops import git, portable_state_path


def state_dir_for(root: Path, branch: str) -> Path:
    return (
        Path.home()
        / ".local"
        / "state"
        / "feature-flow"
        / hashlib.sha256(str(root).encode()).hexdigest()[:16]
        / quote(branch, safe="")
    )


def portable_state(state: dict) -> dict:
    snapshot = {
        key: json.loads(json.dumps(value))
        for key, value in state.items()
        if key in PORTABLE_STATE_FIELDS
    }
    if snapshot.get("phase") == "author_in_progress":
        snapshot["phase"] = "author_needed"
    pending = snapshot.get("pending_artifact_commit")
    if pending:
        snapshot["pending_artifact_commit"] = {
            key: value for key, value in pending.items() if key not in {"commit", "status"}
        }
        snapshot["pending_artifact_commit"]["status"] = "prepared"
    if snapshot.get("reopened_from"):
        snapshot["reopened_from"].pop("validation_run_id", None)
    resolution = next(
        (
            item
            for item in reversed(snapshot.get("resolutions", []))
            if item.get("id") == "commit_artifacts"
        ),
        None,
    )
    if snapshot.get("phase") == "artifact_decision" and (
        resolution or {}
    ).get("user_answer") == "commit":
        snapshot.update(status="accepted", phase="closed", findings=[])
        snapshot.pop("finding", None)
        snapshot.pop("resume_phase", None)
    return snapshot


def read_state(root: Path, branch: str, state_file: Path) -> dict:
    if state_file.is_file():
        return json.loads(state_file.read_text())
    portable = portable_state_path(root, branch)
    if not portable.is_file():
        return {}
    state = json.loads(portable.read_text())
    if (
        not isinstance(state, dict)
        or set(state) - PORTABLE_STATE_FIELDS
        or state.get("version") != 1
        or state.get("branch") != branch
        or state.get("unit") not in {"requirements.md", "plan.md", "code", "validation.md"}
        or state.get("status") not in {"running", "needs_user", "accepted"}
        or state.get("phase")
        not in {
            "author_needed",
            "review_needed",
            "stopped",
            "artifact_decision",
            "code_commit_decision",
            "closed",
        }
    ):
        raise ValueError("invalid portable workflow state")
    state.update(repo=str(root), author_session=None, reviewer_session=None)
    return state


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)
    if {"repo", "branch", "unit", "status", "phase"} <= set(value) and path == (
        state_dir_for(Path(value["repo"]), value["branch"]) / "state.json"
    ):
        portable = portable_state_path(Path(value["repo"]), value["branch"])
        portable.parent.mkdir(parents=True, exist_ok=True)
        portable_temporary = portable.with_suffix(".tmp")
        portable_temporary.write_text(json.dumps(portable_state(value), indent=2) + "\n")
        portable_temporary.replace(portable)


def record_event(state: dict, event: str, progress: bool = False, **details) -> None:
    payload = {
        "event": event,
        "at": datetime.now(timezone.utc).isoformat(),
        "unit": state.get("unit"),
        "run_id": state.get("run_id"),
        **details,
    }
    state.update(last_event=payload, updated_at=payload["at"])
    if progress:
        print(json.dumps(payload, separators=(",", ":")), file=sys.stderr, flush=True)


def active_run_dir(cwd: Path) -> Path:
    root = Path(git(cwd.resolve(), "rev-parse", "--show-toplevel")).resolve()
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    state = json.loads((state_dir_for(root, branch) / "state.json").read_text())
    if (
        state.get("repo") != str(root)
        or state.get("branch") != branch
        or state.get("status") != "running"
        or not state.get("run_id")
    ):
        raise ValueError("no active feature-flow run")
    run_dir = state_dir_for(root, branch) / "runs" / state["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def process_paths(cwd: Path, provider: str) -> tuple[Path, Path, str]:
    stem = f"raw-{uuid4().hex[:8]}-{provider}"
    run_dir = active_run_dir(cwd)
    return run_dir / f"{stem}.stdout", run_dir / f"{stem}.stderr", stem
