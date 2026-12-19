from __future__ import annotations

from pathlib import Path

from .artifacts import (
    artifact_ready,
    gate_accepted,
    has_real_plan,
    has_real_requirements,
    ledger_field,
    roadmap_summary,
)
from .config import load_config
from .constants import MAIN_BRANCHES, ROLES
from .gitops import code_hash, git, sha256
from .routing import effective_workflow
from .state import read_state, state_dir_for


def inspect_repo(
    repo: Path, unit: str | None = None, flags: dict[str, str] | None = None
) -> dict:
    root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    if not branch:
        raise ValueError("detached HEAD is not supported")

    config = load_config()
    # Before the early returns: an invalid requested model is an error even where
    # no gate runs (main branch, missing feature directory). Any unit validates all.
    effective_workflow(root, "requirements.md", config, flags)
    feature_dir = root / "specs" / "features" / branch
    ledger = feature_dir / "review-ledger.md"
    roadmap = root / "specs" / "roadmap.md"
    state_dir = state_dir_for(root, branch)

    roadmap_state = roadmap_summary(roadmap)
    result = {
        "repo": str(root),
        "branch": branch,
        "state_dir": str(state_dir),
        "roadmap": {key: value for key, value in roadmap_state.items() if key != "tasks"},
    }
    if branch in MAIN_BRANCHES:
        result.update(state="idle", next={"action": "select_roadmap_task"})
        return result
    if not feature_dir.is_dir():
        result.update(
            state="corrupt",
            next={"action": "stop", "reason": f"missing {feature_dir.relative_to(root)}"},
        )
        return result

    if unit not in {None, "requirements.md", "plan.md", "code", "validation.md"}:
        raise ValueError(f"unsupported workflow unit: {unit}")
    state_file = state_dir / "state.json"
    operational = read_state(root, branch, state_file)
    requirements = feature_dir / "requirements.md"
    requirements_hash = sha256(requirements) if requirements.is_file() else None
    requirements_accepted = bool(
        requirements_hash
        and has_real_requirements(requirements)
        and gate_accepted(ledger, requirements, requirements_hash)
    )
    plan = feature_dir / "plan.md"
    plan_hash = sha256(plan) if plan.is_file() else None
    plan_accepted = bool(
        requirements_accepted
        and plan_hash
        and has_real_plan(plan)
        and gate_accepted(ledger, plan, plan_hash)
    )
    code_base = (
        operational.get("base_commit")
        if operational.get("unit") == "code"
        else ledger_field(ledger, Path("code"), "base_commit")
    )
    code_target_hash = code_hash(root, code_base) if code_base else None
    code_accepted = bool(
        plan_accepted
        and code_target_hash
        and gate_accepted(ledger, Path("code"), code_target_hash)
    )
    if unit == "plan.md" and not requirements_accepted:
        raise ValueError("plan.md requires accepted requirements.md")
    if unit == "code" and not plan_accepted:
        raise ValueError("code requires accepted plan.md")
    if unit == "validation.md" and not code_accepted:
        raise ValueError("validation.md requires accepted code")
    if unit is None and (
        (operational.get("repo"), operational.get("branch")) == (str(root), branch)
        and operational.get("status") in {"running", "needs_user"}
        and operational.get("phase") != "closed"
    ):
        unit = operational.get("unit")
    unit = unit or (
        "validation.md"
        if code_accepted
        else "code"
        if plan_accepted
        else "plan.md"
        if requirements_accepted
        else "requirements.md"
    )
    workflow, _ = effective_workflow(root, unit, config, flags)
    result["routing"] = {"author": workflow["author"], "reviewer": workflow["reviewer"]}
    if unit == "code":
        base_commit = (
            operational.get("base_commit")
            if operational.get("unit") == "code"
            else code_base or git(root, "rev-parse", "HEAD")
        )
        target_hash = code_hash(root, base_commit)
        real = target_hash is not None
        artifact = Path("code")
        result["base_commit"] = base_commit
    else:
        artifact = feature_dir / unit
        target_hash = sha256(artifact) if artifact.is_file() else None
        real = artifact_ready(artifact)
        if unit == "validation.md":
            if ledger_field(ledger, artifact, "status") == "invalidated":
                real = False
            result["base_commit"] = code_base
            result["code_hash"] = code_target_hash
    accepted = bool(target_hash and real and gate_accepted(ledger, artifact, target_hash))
    result["artifact"] = {
        "path": unit if unit == "code" else str(artifact.relative_to(root)),
        "exists": real if unit == "code" else artifact.is_file(),
        "hash": target_hash,
        "accepted": accepted,
    }
    operational_finalization = bool(
        (
            operational.get("repo"),
            operational.get("branch"),
            operational.get("unit"),
        )
        == (str(root), branch, unit)
        and operational.get("status") in {"running", "needs_user"}
        and (
            operational.get("phase") == "artifact_decision"
            or operational.get("resume_phase") == "artifact_decision"
        )
    )
    operational_active = bool(
        (operational.get("repo"), operational.get("branch"), operational.get("unit"))
        == (str(root), branch, unit)
        and operational.get("status") in {"running", "needs_user"}
        and operational.get("phase") != "closed"
    )
    if accepted and not operational_finalization and not operational_active:
        result.update(
            state="completed" if unit == "validation.md" else f"{artifact.stem}_accepted",
            next={"action": "none"}
            if unit == "validation.md"
            else {"action": "stop", "reason": "launcher slice not implemented"},
        )
        return result

    if (operational.get("repo"), operational.get("branch"), operational.get("unit")) == (
        str(root),
        branch,
        unit,
    ) and operational.get("status") in {"running", "needs_user"}:
        result["routing"] = {
            role: workflow[role]
            if role in (flags or {})
            else operational.get(f"{role}_route", workflow[role])
            for role in ROLES
        }
        result["operational"] = {
            key: operational.get(key)
            for key in (
                "status",
                "phase",
                "run_id",
                "review_round",
                "target_hash",
                "started_at",
                "updated_at",
                "last_event",
            )
            if operational.get(key) is not None
        }
        if operational.get("run_id"):
            result["operational"]["run_dir"] = str(
                state_dir / "runs" / operational["run_id"]
            )
        if operational.get("finding"):
            result["operational"]["finding"] = operational["finding"].get("id", "unknown")
        if operational["status"] == "needs_user":
            result.update(state="needs_user", next={"action": "stop", "reason": "needs_user"})
            return result
        if operational.get("phase") == "artifact_decision":
            result.update(
                state="validation_finalizing",
                next={"unit": unit, "action": "commit_artifacts"},
            )
            return result
        role = (
            "author"
            if operational.get("phase") in {"author_needed", "author_in_progress"}
            else "reviewer"
        )
    else:
        role = "reviewer" if real else "author"
    result.update(
        state=f"{artifact.stem}_review" if role == "reviewer" else f"{artifact.stem}_authoring",
        next={"unit": unit, "action": role, **result["routing"][role]},
    )
    return result
