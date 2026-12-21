from __future__ import annotations

from .config import review_limit, validate_runtime_pair
from .constants import ProviderFailure
from .context import context_pack
from .ledger import finalize_pending_review, needs_user
from .run_author import code_changed_during_validation
from .run_context import Run, call_role, stop_unless_fallback


def review_step(run: Run) -> bool:
    """One reviewer turn. Returns True when the run loop must stop."""
    state, unit = run.state, run.unit
    limit = review_limit(run.config, unit)
    if state["review_round"] >= limit:
        needs_user(
            state,
            {
                "id": "review_limit",
                "question": f"Limite di {limit} review raggiunto senza accettazione",
                "choices": ["modifica manuale", "ferma workflow"],
            },
        )
        run.save()
        return True

    validate_runtime_pair(state)
    reviewed_hash = run.current_hash()
    state["target_hash"] = reviewed_hash
    prompt = context_pack(
        run.root,
        run.artifact,
        "reviewer",
        state["review_round"] + 1,
        reviewed_hash,
        state.get("findings", []) + state.get("resolutions", []),
        state.get("base_commit"),
    )
    try:
        result = call_role(run, "reviewer", prompt)
    except ProviderFailure as error:
        return stop_unless_fallback(run, "reviewer", error.category)
    validate_runtime_pair(state)
    if code_changed_during_validation(run):
        needs_user(
            state,
            {"id": "e2e_code_changed", "question": "Il codice e cambiato durante E2E"},
        )
        run.save()
        return True
    if run.current_hash() != reviewed_hash:
        run.stale_changes += 1
        limit = review_limit(run.config, unit)
        if run.stale_changes >= limit:
            needs_user(
                state,
                {"id": "stale_hash", "question": f"Artifact cambiato durante {limit} review"},
            )
            run.save()
            return True
        state["target_hash"] = run.current_hash()
        run.save()
        return False

    review = result["response"]
    if review.get("status") not in {"accepted", "needs_changes", "needs_user"}:
        raise ValueError("reviewer returned an invalid status")
    if review.get("reviewed_hash") != reviewed_hash:
        raise ValueError("reviewer returned the wrong hash")
    findings = review.get("findings", [])
    if not isinstance(findings, list) or (
        review["status"] == "needs_changes" and not findings
    ):
        needs_user(
            state,
            {
                "id": "reviewer_output",
                "question": "Review non conforme: findings incoerenti con status",
            },
            "review_needed",
        )
        run.save()
        return True
    if review["status"] == "needs_changes" and all(
        finding.get("severity") == "minor" for finding in findings
    ):
        # ponytail: i minor restano nel ledger ma non costano un round di riscrittura
        review = {**review, "status": "accepted"}

    round_number = state["review_round"] + 1
    state["pending_review"] = {
        "id": f"{state['run_id']}:{round_number}",
        "round": round_number,
        "reviewed_hash": reviewed_hash,
        "review": review,
    }
    run.save()
    finalize_pending_review(state, run.root, run.branch, run.ledger, run.config, run.current_hash)
    run.apply_commit_policy()
    run.save()
    return state["status"] != "running"
