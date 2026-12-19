from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from .artifacts import roadmap_summary
from .constants import BOOTSTRAP_STATE, MAIN_BRANCHES
from .fallback import workflow_lock
from .gitops import code_hash, commit_artifacts, git, sha256
from .repo_inspect import inspect_repo
from .state import read_state, write_json


def commit_pending_artifacts(repo: Path) -> dict:
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        raise ValueError("repository has no active feature workflow")
    root = Path(observed["repo"])
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        state = read_state(root, observed["branch"], state_file)
        if not state:
            raise ValueError("workflow state not found")
        finding = state.get("finding", {})
        if (
            state.get("unit") != "validation.md"
            or state.get("status") != "needs_user"
            or finding.get("id") == "commit_artifacts"
        ):
            raise ValueError("validation is not pending user verification")
        feature_dir = root / "specs" / "features" / state["branch"]
        validation = feature_dir / "validation.md"
        validation_hash = sha256(validation) if validation.is_file() else None
        current_code_hash = code_hash(root, state["base_commit"])
        if validation_hash != state.get("target_hash"):
            raise ValueError("validation changed since the pending decision")
        if current_code_hash != state.get("accepted_code_hash"):
            raise ValueError("accepted code changed before the pending commit")

        open_items = sorted(
            item.get("id", "unknown") for item in state.get("findings", [finding])
        )
        pending = state.get("pending_artifact_commit")
        fingerprint = {
            "validation_hash": validation_hash,
            "code_hash": current_code_hash,
            "open_items": open_items,
        }
        if pending and any(pending.get(key) != value for key, value in fingerprint.items()):
            raise ValueError("pending artifact commit target changed")
        if pending and pending.get("status") == "committed":
            return {
                "status": "pending_committed",
                "commit": pending["commit"],
                "finding": finding.get("id"),
                "next": {"action": "resolve"},
            }
        if not pending:
            pending = {
                "id": uuid4().hex[:12],
                **fingerprint,
                "status": "prepared",
            }
            state["pending_artifact_commit"] = pending
            write_json(state_file, state)

        ledger = feature_dir / "review-ledger.md"
        marker = f"pending_commit_id: {pending['id']}"
        relative_ledger = str(ledger.relative_to(root))
        committed = git(
            root, "log", "-1", "--format=%H", "-S", marker, "--", relative_ledger
        )
        if committed:
            artifact_commit = committed
        else:
            if marker not in ledger.read_text(errors="replace"):
                with ledger.open("a") as output:
                    output.write(
                        f"\n## validation.md - pending artifact commit\n"
                        "artifact: validation.md\n"
                        f"pending_commit_id: {pending['id']}\n"
                        f"validation_hash: {validation_hash}\n"
                        f"code_hash: {current_code_hash}\n"
                        f"open_items: {','.join(open_items)}\n"
                        "status: pending\n"
                    )
            artifact_commit = commit_artifacts(root, state["branch"])
        pending.update(status="committed", commit=artifact_commit)
        write_json(state_file, state)
    return {
        "status": "pending_committed",
        "commit": artifact_commit,
        "finding": finding.get("id"),
        "next": {"action": "resolve"},
    }


def start_feature(repo: Path, task_id: str, branch: str) -> dict:
    root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    current_branch = git(root, "symbolic-ref", "--short", "HEAD")
    if current_branch not in MAIN_BRANCHES:
        raise ValueError("feature start requires main or master")
    if git(root, "status", "--porcelain"):
        raise ValueError("feature start requires a clean working tree")
    task_id = task_id.strip()
    branch = git(root, "check-ref-format", "--branch", branch.strip())
    if not task_id:
        raise ValueError("task id must not be empty")
    try:
        git(root, "show-ref", "--verify", f"refs/heads/{branch}")
    except ValueError:
        pass
    else:
        raise ValueError(f"branch already exists: {branch}")

    roadmap = root / "specs" / "roadmap.md"
    summary = roadmap_summary(roadmap)
    matches = [task for task in summary["tasks"] if task["id"] == task_id]
    if len(matches) != 1:
        raise ValueError(f"roadmap task must exist exactly once: {task_id}")
    task = matches[0]
    if task["status"] != "open":
        raise ValueError(f"roadmap task is not open: {task_id}")
    active = [task["id"] for task in summary["tasks"] if task["status"] == "active"]
    if active:
        raise ValueError("roadmap already has active task: " + ",".join(active))
    if task["branch"] and task["branch"] != branch:
        raise ValueError(f"roadmap task already declares branch: {task['branch']}")

    feature_dir = root / "specs" / "features" / branch
    if feature_dir.exists():
        raise ValueError(f"feature directory already exists: {feature_dir.relative_to(root)}")
    text = roadmap.read_text(errors="replace")
    headings = list(
        re.finditer(r"(?m)^##\s+Fase\s+(\S+)(?:\s+[—–-]\s*.*?)?\s*$", text)
    )
    heading_index = next(index for index, match in enumerate(headings) if match.group(1) == task_id)
    section_end = headings[heading_index + 1].start() if heading_index + 1 < len(headings) else len(text)
    status = re.search(
        r"(?mi)^>\s*\*\*Stato\*\*:\s*`?\[([ xX~])\]`?.*$",
        text[headings[heading_index].end() : section_end],
    )
    if not status:
        raise ValueError(f"roadmap task has no status line: {task_id}")
    status_start = headings[heading_index].end() + status.start()
    status_end = headings[heading_index].end() + status.end()
    updated = (
        text[:status_start]
        + f"> **Stato**: `[~]` in corso → branch `{branch}`"
        + text[status_end:]
    )

    git(root, "checkout", "-b", branch)
    feature_dir.mkdir(parents=True)
    roadmap.write_text(updated)
    return {
        "status": "started",
        "task": task_id,
        "branch": branch,
        "feature_dir": str(feature_dir.relative_to(root)),
        "next": {"action": "run"},
    }


def bootstrap_prompt(root: Path, artifact: Path) -> str:
    sources = [name for name in ("CLAUDE.md", "README.md") if (root / name).is_file()]
    return (
        f"Sei l'autore di {artifact.relative_to(root)}. Leggi prima "
        f"{', '.join(sources) if sources else 'la repository'} per ricavare solo fatti verificabili. "
        f"Crea una bozza concisa in {artifact.relative_to(root)} e non modificare altri file. "
        "Non scegliere funzionalita o task di roadmap."
    )


def bootstrap_project(repo: Path, approve: bool = False, provider=None) -> dict:
    root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    specs = root / "specs"
    specs.mkdir(exist_ok=True)
    (specs / "features").mkdir(exist_ok=True)
    roadmap = specs / "roadmap.md"
    if not roadmap.exists():
        roadmap.write_text(
            "# Roadmap\n\n<!-- Compila questo file insieme all'utente. "
            "Il tool non sceglie cosa implementare. -->\n"
        )
    state_path = root / BOOTSTRAP_STATE
    state = json.loads(state_path.read_text()) if state_path.is_file() else {}
    pending = state.get("pending")
    if approve:
        if pending not in {"mission.md", "tech-stack.md"}:
            raise ValueError("no bootstrap draft awaiting approval")
        if not (specs / pending).is_file():
            raise ValueError(f"missing draft: specs/{pending}")
        state_path.unlink()
        return {"status": "approved", "artifact": f"specs/{pending}", "next": {"action": "bootstrap"}}
    if pending:
        return {
            "status": "needs_user",
            "artifact": f"specs/{pending}",
            "question": f"Approvi la bozza di specs/{pending}?",
            "approve_command": f"feature-flow bootstrap --approve --repo {root}",
        }
    for name in ("mission.md", "tech-stack.md"):
        artifact = specs / name
        if artifact.is_file():
            continue
        prompt = bootstrap_prompt(root, artifact)
        if provider is None:
            result = subprocess.run(
                ["claude", "-p", "--safe-mode", "--permission-mode", "acceptEdits", "--model", "claude-sonnet-5", prompt],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                raise ValueError(result.stderr.strip() or "Claude bootstrap failed")
        else:
            provider(artifact, prompt)
        if not artifact.is_file():
            raise ValueError(f"Claude did not create specs/{name}")
        write_json(state_path, {"pending": name})
        return {
            "status": "needs_user",
            "artifact": f"specs/{name}",
            "question": f"Approvi la bozza di specs/{name}?",
            "approve_command": f"feature-flow bootstrap --approve --repo {root}",
        }
    return {"status": "ready", "next": {"action": "start"}}
