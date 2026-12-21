from __future__ import annotations

from .gitops import commit_artifacts, commit_code
from .ledger import needs_user
from .run_context import Run

ANSWER_QUESTION = "Rispondi con commit oppure leave uncommitted"
CHOICES = ["commit", "leave uncommitted"]


def latest_answer(state: dict, finding_id: str) -> str:
    resolution = next(
        (
            item
            for item in reversed(state.get("resolutions", []))
            if item.get("id") == finding_id
        ),
        None,
    )
    return (resolution or {}).get("user_answer", "").strip().lower()


def _commit_code(run: Run) -> str:
    state = run.state
    state["result_commit"] = commit_code(run.root, run.branch, state["base_commit"])
    return state["result_commit"]


def _commit_artifacts(run: Run) -> str:
    return commit_artifacts(run.root, run.branch)


# resume phase -> (finding id, commit function, state key, failure question)
COMMIT_DECISIONS = {
    "code_commit_decision": (
        "code_commit", _commit_code, "code_commit", "Commit del codice fallito",
    ),
    "artifact_decision": (
        "commit_artifacts", _commit_artifacts, "artifact_commit", "Commit degli artifact fallito",
    ),
}


def decide_commit(run: Run, phase: str) -> None:
    """Apply the user's answer to a commit question; the run loop stops after it."""
    finding_id, commit, state_key, error_question = COMMIT_DECISIONS[phase]
    state = run.state
    answer = latest_answer(state, finding_id)
    question = ANSWER_QUESTION
    if answer == "commit":
        try:
            state[state_key] = {"status": "committed", "commit": commit(run)}
        except ValueError:
            question = error_question
    elif answer == "leave uncommitted":
        state[state_key] = {"status": "skipped"}
    if answer in CHOICES and question == ANSWER_QUESTION:
        state.update(status="accepted", phase="closed", findings=[])
    else:
        needs_user(state, {"id": finding_id, "question": question, "choices": CHOICES}, phase)
    run.save()
