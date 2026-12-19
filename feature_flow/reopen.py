from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from .artifacts import ledger_field
from .config import load_config
from .fallback import workflow_lock
from .gitops import code_hash, sha256
from .repo_inspect import inspect_repo
from .routing import effective_workflow
from .state import read_state, write_json


def reopen_code(repo: Path, finding_id: str) -> dict:
    observed = inspect_repo(repo)
    if observed["state"] != "needs_user":
        raise ValueError("validation is not waiting for a user decision")
    root = Path(observed["repo"])
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        previous = read_state(root, observed["branch"], state_file)
        if not previous:
            raise ValueError("workflow state not found")
        if previous.get("unit") != "validation.md":
            raise ValueError("only validation findings can reopen code")
        findings = previous.get("findings", [])
        finding = next((item for item in findings if item.get("id") == finding_id), None)
        if finding is None:
            raise ValueError(f"validation finding not found: {finding_id}")
        base_commit = previous["base_commit"]
        target_hash = code_hash(root, base_commit)
        if target_hash != previous.get("accepted_code_hash"):
            raise ValueError("accepted code changed before reopen")

        reopen_id = uuid4().hex[:12]
        backup_dir = state_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        write_json(backup_dir / f"reopen-{reopen_id}.json", previous)
        workflow, custom = effective_workflow(root, "code", load_config())
        reopened_finding = {
            **finding,
            "owner": "author",
            "origin": "validation.md",
            "original_owner": finding.get("owner"),
        }
        state = {
            "version": 1,
            "repo": str(root),
            "branch": previous["branch"],
            "unit": "code",
            "status": "running",
            "phase": "author_needed",
            "review_round": 0,
            "target_hash": target_hash,
            "author_model": workflow["author"]["model"],
            "reviewer_model": workflow["reviewer"]["model"],
            "author_route": dict(workflow["author"]),
            "reviewer_route": dict(workflow["reviewer"]),
            "author_session": None,
            "reviewer_session": None,
            "findings": [reopened_finding],
            "fallbacks": [],
            "base_commit": base_commit,
            "tests": [],
            "verified_checks": [],
            "reopened_from": {
                "id": reopen_id,
                "unit": "validation.md",
                "finding": finding_id,
                "validation_run_id": previous.get("run_id"),
            },
        }
        if custom:
            state["custom_routing"] = True
        write_json(state_file, state)
        ledger = root / "specs" / "features" / state["branch"] / "review-ledger.md"
        with ledger.open("a") as output:
            output.write(
                f"\n## validation.md - reopen {finding_id}\n"
                "artifact: validation.md\n"
                f"reopen_id: {reopen_id}\n"
                f"finding: {finding_id}\n"
                f"code_hash: {target_hash}\n"
                "reopened_unit: code\n"
                "status: invalidated\n"
            )
    return {
        "status": "reopened",
        "unit": "code",
        "finding": finding_id,
        "target_hash": target_hash,
        "backup": str(backup_dir / f"reopen-{reopen_id}.json"),
        "next": {"action": "run"},
    }


def reopen_requirements(repo: Path, reason: str) -> dict:
    reason = " ".join(reason.split())
    if not reason:
        raise ValueError("reopen requirements requires a reason")
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        raise ValueError("repository has no active feature workflow")
    root = Path(observed["repo"])
    branch = observed["branch"]
    feature_dir = root / "specs" / "features" / branch
    ledger = feature_dir / "review-ledger.md"
    requirements = feature_dir / "requirements.md"
    requirements_hash = sha256(requirements) if requirements.is_file() else None
    if not requirements_hash or not (
        ledger_field(ledger, requirements, "status") == "accepted"
        and ledger_field(ledger, requirements, "open_items") == "none"
    ):
        raise ValueError("requirements are not accepted")
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        previous = read_state(root, branch, state_file)
        reopen_id = uuid4().hex[:12]
        backup_dir = state_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        write_json(backup_dir / f"reopen-{reopen_id}.json", previous)
        workflow, custom = effective_workflow(root, "requirements.md", load_config())
        state = {
            "version": 1,
            "repo": str(root),
            "branch": branch,
            "unit": "requirements.md",
            "status": "running",
            "phase": "author_needed",
            "review_round": 0,
            "target_hash": requirements_hash,
            "author_model": workflow["author"]["model"],
            "reviewer_model": workflow["reviewer"]["model"],
            "author_route": dict(workflow["author"]),
            "reviewer_route": dict(workflow["reviewer"]),
            "author_session": None,
            "reviewer_session": None,
            "findings": [
                {
                    "id": "requirements_reopen",
                    "owner": "author",
                    "issue": reason,
                    "origin": "requirements.md",
                }
            ],
            "fallbacks": [],
            "reopened_from": {"id": reopen_id, "unit": "requirements.md", "reason": reason},
        }
        if custom:
            state["custom_routing"] = True
        write_json(state_file, state)
        with ledger.open("a") as output:
            for artifact in ("requirements.md", "plan.md", "code"):
                output.write(
                    f"\n## {artifact} - reopen requirements\n"
                    f"artifact: {artifact}\n"
                    f"reopen_id: {reopen_id}\n"
                    f"reason: {reason}\n"
                    "status: invalidated\n"
                )
    return {
        "status": "reopened",
        "unit": "requirements.md",
        "reason": reason,
        "backup": str(backup_dir / f"reopen-{reopen_id}.json"),
        "next": {"action": "run"},
    }
