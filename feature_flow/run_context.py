from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .artifacts import artifact_ready, ledger_field
from .constants import ProviderFailure
from .fallback import apply_fallback, call_provider
from .gitops import code_hash, sha256
from .ledger import authorize_commit, needs_user
from .state import record_event, write_json


@dataclass
class Run:
    """Everything one run_artifact invocation shares across its loop steps."""

    state: dict
    state_file: Path
    state_dir: Path
    root: Path
    branch: str
    unit: str
    artifact: Path | None
    ledger: Path
    config: dict
    provider: object
    progress: bool
    commit_policy: str
    run_dir: Path | None = None
    calls: int = 0
    stale_changes: int = 0

    def current_hash(self) -> str | None:
        if self.unit == "code":
            return code_hash(self.root, self.state["base_commit"])
        return sha256(self.artifact) if self.artifact.is_file() else None

    def save(self) -> None:
        write_json(self.state_file, self.state)

    def apply_commit_policy(self) -> None:
        state = self.state
        if (
            self.commit_policy != "auto"
            or state.get("status") != "needs_user"
            or state.get("finding", {}).get("id")
            not in {"code_commit", "commit_artifacts"}
            or state.get("resume_phase")
            not in {"code_commit_decision", "artifact_decision"}
        ):
            return
        authorize_commit(state, self.ledger, state["finding"])
        state.update(status="running", phase=state.pop("resume_phase"))
        state.pop("finding", None)
        self.save()


def fresh_state(root: Path, branch: str, unit: str, workflow: dict, **fields) -> dict:
    """State of a unit that has not had any turn yet; `fields` override the defaults."""
    state = {
        "version": 1,
        "repo": str(root),
        "branch": branch,
        "unit": unit,
        "status": "running",
        "phase": "author_needed",
        "review_round": 0,
        "author_model": workflow["author"]["model"],
        "reviewer_model": workflow["reviewer"]["model"],
        "author_route": dict(workflow["author"]),
        "reviewer_route": dict(workflow["reviewer"]),
        "author_session": None,
        "reviewer_session": None,
        "findings": [],
        "fallbacks": [],
    }
    state.update(fields)
    return state


def initial_state(
    observed: dict, root: Path, branch: str, unit: str, artifact, ledger: Path, workflow: dict
) -> dict:
    base_commit = observed.get("base_commit")
    initial_hash = (
        code_hash(root, base_commit)
        if unit == "code"
        else sha256(artifact) if artifact.is_file() else None
    )
    initial_ready = bool(initial_hash) if unit == "code" else artifact_ready(artifact)
    if unit == "validation.md" and ledger_field(
        ledger, artifact, "status"
    ) == "invalidated":
        initial_ready = False
    state = fresh_state(
        root,
        branch,
        unit,
        workflow,
        phase="review_needed" if unit != "code" and initial_ready else "author_needed",
        target_hash=initial_hash,
    )
    if unit in {"code", "validation.md"}:
        state.update(base_commit=base_commit, tests=[], verified_checks=[])
    if unit == "validation.md":
        state["accepted_code_hash"] = observed["code_hash"]
    return state
