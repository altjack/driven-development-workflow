from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from .config import load_config, validate_runtime_pair
from .constants import ROLES
from .fallback import workflow_lock
from .gitops import code_hash, sha256
from .repo_inspect import inspect_repo
from .routing import effective_workflow, set_routes
from .state import read_state, write_json


def resolve_finding(repo: Path, finding_id: str, answer: str) -> dict:
    answer = " ".join(answer.split())
    if not answer:
        raise ValueError("answer must not be empty")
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
        if state.get("status") != "needs_user" or finding.get("id") != finding_id:
            raise ValueError(f"open finding not found: {finding_id}")
        is_manual_code_resolution = (
            not state.get("resume_phase")
            and state.get("unit") == "code"
            and answer == "modifica manuale"
        )
        if not state.get("resume_phase") and not is_manual_code_resolution:
            raise ValueError(f"finding cannot be resumed automatically: {finding_id}")
        if finding.get("choices") and answer not in finding["choices"]:
            raise ValueError(
                f"invalid answer for {finding_id}: choose one of {finding['choices']}"
            )
        resolved = dict(finding, user_answer=answer, status="resolved")
        if is_manual_code_resolution:
            previous_hash = state.get("target_hash")
            current_hash = code_hash(root, state["base_commit"])
            if current_hash == previous_hash:
                raise ValueError("manual resolution requires a changed code target")
            state.setdefault("resolutions", []).append(resolved)
            state.update(
                status="running",
                phase="review_needed",
                review_round=0,
                target_hash=current_hash,
                findings=[resolved],
            )
            state.pop("finding", None)
            write_json(state_file, state)

            ledger = root / "specs" / "features" / state["branch"] / "review-ledger.md"
            with ledger.open("a") as output:
                if ledger.stat().st_size:
                    output.write("\n")
                output.write(
                    "## code - manual resolution\n"
                    "artifact: code\n"
                    f"finding: {finding_id}\n"
                    f"answer: {answer}\n"
                    f"previous_hash: {previous_hash}\n"
                    f"target_hash: {current_hash}\n"
                    "status: review_reset\n"
                )
            return {
                "status": "resolved",
                "finding": finding_id,
                "next": {"action": "run"},
                "resume_command": f"feature-flow run --repo {root}",
            }
        state.setdefault("resolutions", []).append(resolved)
        state.update(
            status="running",
            phase=state.pop("resume_phase"),
            findings=[resolved],
        )
        state.pop("finding", None)
        write_json(state_file, state)

        ledger = root / "specs" / "features" / state["branch"] / "review-ledger.md"
        with ledger.open("a") as output:
            if ledger.stat().st_size:
                output.write("\n")
            unit = state["unit"]
            ledger_artifact = (
                "workflow-artifacts"
                if finding_id == "commit_artifacts"
                else "workflow-code-commit"
                if finding_id == "code_commit"
                else unit
            )
            output.write(
                f"## {unit} - resolution {finding_id}\n"
                f"artifact: {ledger_artifact}\n"
                f"finding: {finding_id}\n"
                f"answer: {answer}\n"
                "status: resolved\n"
            )
    return {
        "status": "resolved",
        "finding": finding_id,
        "next": {"action": "run"},
        "resume_command": f"feature-flow run --repo {root}",
    }


def retry_provider(
    repo: Path,
    primary: bool = False,
    reason: str = "manual retry",
    flags: dict[str, str] | None = None,
) -> dict:
    reason = " ".join(reason.split())
    if not reason:
        raise ValueError("retry reason must not be empty")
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
        error = state.get("provider_error")
        if state.get("status") != "needs_user" or not error:
            raise ValueError("workflow is not waiting for a provider retry")
        unit = state["unit"]
        feature_dir = root / "specs" / "features" / state["branch"]
        current_hash = (
            code_hash(root, state["base_commit"])
            if unit == "code"
            else sha256(feature_dir / unit) if (feature_dir / unit).is_file() else None
        )
        if current_hash != state.get("target_hash"):
            raise ValueError("target changed since provider failure")

        if primary or flags:
            workflow, custom = effective_workflow(root, unit, load_config(), flags)
        retry_id = uuid4().hex[:12]
        backup_dir = state_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        write_json(backup_dir / f"retry-{retry_id}.json", state)

        if primary:
            set_routes(state, workflow, ROLES)
            state.pop("custom_routing", None)
            if custom:
                state["custom_routing"] = True
        elif flags:
            set_routes(state, workflow, flags)
            state["custom_routing"] = True
        validate_runtime_pair(state)
        role = error["role"]
        retry = {
            "id": retry_id,
            "role": role,
            "category": error["category"],
            "provider": state[f"{role}_route"]["provider"],
            "model": state[f"{role}_route"]["model"],
            "routing": "override" if flags else "primary" if primary else "current",
            "reason": reason,
        }
        state.setdefault("retries", []).append(retry)
        state.update(status="running", phase=f"{role}_needed")
        state.pop("finding", None)
        state.pop("resume_phase", None)
        state.pop("provider_error", None)
        write_json(state_file, state)

        ledger = feature_dir / "review-ledger.md"
        with ledger.open("a") as output:
            if ledger.stat().st_size:
                output.write("\n")
            output.write(
                f"## {unit} - retry {len(state['retries'])}\n"
                f"artifact: {unit}\n"
                f"retry_id: {retry_id}\n"
                f"role: {role}\n"
                f"error_category: {retry['category']}\n"
                f"provider: {retry['provider']}\n"
                f"model: {retry['model']}\n"
                f"routing: {retry['routing']}\n"
                f"reason: {reason}\n"
                "status: retry\n"
            )
    return {
        "status": "retry_ready",
        "unit": unit,
        "role": role,
        "target_hash": current_hash,
        "backup": str(backup_dir / f"retry-{retry_id}.json"),
        "next": {"action": "run"},
    }
