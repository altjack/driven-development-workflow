from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .config import load_config, validate_runtime_pair
from .constants import ROLES
from .fallback import workflow_lock
from .ledger import finalize_pending_review, needs_user, public_state
from .repo_inspect import inspect_repo
from .routing import effective_workflow, set_routes
from .run_author import author_step
from .run_context import Run, initial_state
from .run_decisions import decide_artifact_commit, decide_code_commit
from .run_review import review_step
from .state import read_state, record_event


def accepted_shortcut(observed: dict, unit: str) -> dict | None:
    """Result for an artifact already accepted, or None when a run must still happen."""
    state_dir = Path(observed["state_dir"])
    state = read_state(Path(observed["repo"]), observed["branch"], state_dir / "state.json")
    pending = False
    if state:
        pending = bool(state.get("pending_review") and state.get("unit") == unit)
        if not pending and state.get("status") == "accepted" and state.get(
            "target_hash"
        ) == observed["artifact"]["hash"]:
            return public_state(state, state_dir)
    if pending:
        return None
    return {
        "status": "accepted",
        "unit": unit,
        "review_round": 0,
        "target_hash": observed["artifact"]["hash"],
        "state_dir": observed["state_dir"],
        "run_id": None,
    }


def run_artifact(
    repo: Path,
    unit: str,
    provider=None,
    progress: bool = False,
    commit_policy: str = "ask",
    flags: dict[str, str] | None = None,
) -> dict:
    observed = inspect_repo(repo, unit, flags)
    if observed["state"] in {"idle", "corrupt"}:
        return {"status": observed["state"], "next": observed["next"]}
    if observed["state"] == f"{Path(unit).stem}_accepted":
        shortcut = accepted_shortcut(observed, unit)
        if shortcut is not None:
            return shortcut

    root = Path(observed["repo"])
    branch = observed["branch"]
    state_dir = Path(observed["state_dir"])
    artifact = None if unit == "code" else root / observed["artifact"]["path"]
    ledger = root / "specs" / "features" / branch / "review-ledger.md"
    config = load_config()
    workflow, custom = effective_workflow(root, unit, config, flags)
    with workflow_lock(state_dir):
        state_file = state_dir / "state.json"
        state = read_state(root, branch, state_file)
        if (state.get("repo"), state.get("branch"), state.get("unit")) != (
            str(root),
            branch,
            unit,
        ):
            state = initial_state(observed, root, branch, unit, artifact, ledger, workflow)
            if custom:
                state["custom_routing"] = True
        state.setdefault("author_route", dict(workflow["author"]))
        state.setdefault("reviewer_route", dict(workflow["reviewer"]))
        state.setdefault("fallbacks", [])
        validate_runtime_pair(state)
        run = Run(
            state, state_file, state_dir, root, branch, unit, artifact, ledger,
            config, provider, progress, commit_policy,
        )

        if state.get("phase") == "author_in_progress":
            if run.current_hash() != state.get("author_start_hash"):
                needs_user(
                    state,
                    {
                        "id": "orphan_author_changes",
                        "question": "L'autore interrotto ha lasciato modifiche: ispezionale prima di riprovare",
                        "choices": ["retry author"],
                    },
                    "author_needed",
                )
                run.save()
                return public_state(state, state_dir)
            state["phase"] = "author_needed"
            state.pop("author_start_hash", None)
            run.save()
        recovered_review = False
        if state.get("pending_review"):
            finalize_pending_review(state, root, branch, ledger, config, run.current_hash)
            run.save()
            recovered_review = True
        # Dopo la review in sospeso: il ledger deve nominare chi l'ha fatta davvero.
        finished = state["status"] == "accepted"
        unchanged = finished and state.get("target_hash") == run.current_hash()
        if flags and not unchanged:
            set_routes(state, workflow, flags)
            state["custom_routing"] = True
            validate_runtime_pair(state)
            run.save()
        run.apply_commit_policy()
        if state["status"] == "needs_user":
            return public_state(state, state_dir)
        if state["status"] == "accepted" and state.get("target_hash") == run.current_hash():
            return public_state(state, state_dir)
        # Un gate già accettato che riparte non è "in corso": vale la configurazione
        # attuale, la stessa che status e --dry-run mostrano.
        if finished and (custom or state.get("custom_routing")):
            set_routes(state, workflow, ROLES)
            state.pop("custom_routing", None)
            if custom:
                state["custom_routing"] = True
            validate_runtime_pair(state)

        state["status"] = "running"
        if not recovered_review:
            state["run_id"] = uuid4().hex[:12]
        state["started_at"] = datetime.now(timezone.utc).isoformat()
        record_event(state, "run_started", progress)
        run.run_dir = state_dir / "runs" / state["run_id"]
        run.run_dir.mkdir(parents=True, exist_ok=recovered_review)
        run.save()

        while state["status"] == "running":
            if state["phase"] == "code_commit_decision":
                decide_code_commit(run)
                break
            if state["phase"] == "artifact_decision":
                decide_artifact_commit(run)
                break
            step = author_step if state["phase"] == "author_needed" else review_step
            if step(run):
                break

        record_event(state, "run_finished", progress, status=state["status"])
        run.save()
        return public_state(state, state_dir)
