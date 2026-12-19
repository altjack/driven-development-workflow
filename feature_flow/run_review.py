from __future__ import annotations

from .config import review_limit, validate_runtime_pair
from .constants import ProviderFailure
from .context import context_pack
from .fallback import apply_fallback, call_provider
from .ledger import finalize_pending_review, needs_user
from .run_author import code_changed_during_validation
from .run_context import Run
from .state import record_event


def review_step(run: Run) -> bool:
    """One reviewer turn. Returns True when the run loop must stop."""
    state, unit, progress = run.state, run.unit, run.progress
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
    run.calls += 1
    prompt = context_pack(
        run.root,
        run.artifact,
        "reviewer",
        state["review_round"] + 1,
        reviewed_hash,
        state.get("findings", []) + state.get("resolutions", []),
        state.get("base_commit"),
    )
    record_event(
        state, "context_ready", progress, role="reviewer",
        chars=len(prompt), estimated_tokens=(len(prompt) + 3) // 4,
    )
    record_event(
        state, "provider_started", progress, role="reviewer",
        provider=state["reviewer_route"]["provider"], model=state["reviewer_route"]["model"],
    )
    run.save()

    def reviewer_progress(**activity):
        record_event(state, "provider_progress", progress, role="reviewer", **activity)
        run.save()

    try:
        result = call_provider(
            run.provider,
            state["reviewer_route"],
            prompt,
            run.root,
            state.get("reviewer_session"),
            run.run_dir / f"{run.calls:02d}-reviewer.json",
            reviewer_progress if progress else None,
        )
    except ProviderFailure as error:
        record_event(state, "provider_failed", progress, role="reviewer", category=error.category)
        if apply_fallback(state, "reviewer", run.config, run.ledger, error.category):
            run.save()
            return False
        state["provider_error"] = {"role": "reviewer", "category": error.category}
        needs_user(
            state,
            {
                "id": f"reviewer_provider_{error.category}",
                "question": f"Provider reviewer fermato: {error.category}",
            },
        )
        run.save()
        return True
    record_event(state, "provider_finished", progress, role="reviewer")
    state["reviewer_session"] = result["session_id"]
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
