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


def decide_code_commit(run: Run) -> None:
    """Apply the user's answer to the code_commit question; the run loop stops after it."""
    state = run.state
    answer = latest_answer(state, "code_commit")
    if answer == "commit":
        try:
            state["result_commit"] = commit_code(run.root, run.branch, state["base_commit"])
        except ValueError:
            needs_user(
                state,
                {"id": "code_commit", "question": "Commit del codice fallito", "choices": CHOICES},
                "code_commit_decision",
            )
            run.save()
            return
        state["code_commit"] = {"status": "committed", "commit": state["result_commit"]}
    elif answer == "leave uncommitted":
        state["code_commit"] = {"status": "skipped"}
    else:
        needs_user(
            state,
            {"id": "code_commit", "question": ANSWER_QUESTION, "choices": CHOICES},
            "code_commit_decision",
        )
        run.save()
        return
    state.update(status="accepted", phase="closed", findings=[])
    run.save()


def decide_artifact_commit(run: Run) -> None:
    """Apply the user's answer to the commit_artifacts question; the run loop stops after it."""
    state = run.state
    answer = latest_answer(state, "commit_artifacts")
    if answer == "commit":
        try:
            artifact_commit = commit_artifacts(run.root, run.branch)
        except ValueError:
            needs_user(
                state,
                {"id": "artifact_commit_failed", "question": "Commit degli artifact fallito"},
            )
            run.save()
            return
        state["artifact_commit"] = {"status": "committed", "commit": artifact_commit}
    elif answer == "leave uncommitted":
        state["artifact_commit"] = {"status": "skipped"}
    else:
        needs_user(
            state,
            {"id": "commit_artifacts", "question": ANSWER_QUESTION, "choices": CHOICES},
            "artifact_decision",
        )
        run.save()
        return
    state.update(status="accepted", phase="closed", findings=[])
    run.save()
