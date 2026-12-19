from __future__ import annotations

import json
from uuid import uuid4

from .artifacts import artifact_ready
from .config import validate_runtime_pair
from .constants import CHECK_MAX_RETRIES, ProviderFailure
from .context import context_pack
from .fallback import apply_fallback, call_provider
from .gitops import code_hash
from .ledger import append_author_response, needs_user
from .process import run_consumer_checks
from .run_context import Run
from .state import record_event


def code_changed_during_validation(run: Run) -> bool:
    state = run.state
    return run.unit == "validation.md" and code_hash(
        run.root, state["base_commit"]
    ) != state["accepted_code_hash"]


def author_step(run: Run) -> bool:
    """One author turn. Returns True when the run loop must stop."""
    state, unit, progress = run.state, run.unit, run.progress
    validate_runtime_pair(state)
    open_findings = state.get("findings", [])
    state.update(phase="author_in_progress", author_start_hash=run.current_hash())
    run.save()
    run.calls += 1
    prompt = context_pack(
        run.root,
        run.artifact,
        "author",
        state["review_round"],
        state.get("target_hash"),
        state.get("findings", []),
        state.get("base_commit"),
    )
    record_event(
        state, "context_ready", progress, role="author",
        chars=len(prompt), estimated_tokens=(len(prompt) + 3) // 4,
    )
    record_event(
        state, "provider_started", progress, role="author",
        provider=state["author_route"]["provider"], model=state["author_route"]["model"],
    )
    run.save()

    def author_progress(**activity):
        record_event(state, "provider_progress", progress, role="author", **activity)
        run.save()

    try:
        result = call_provider(
            run.provider,
            state["author_route"],
            prompt,
            run.root,
            state.get("author_session"),
            run.run_dir / f"{run.calls:02d}-author.json",
            author_progress if progress else None,
        )
    except ProviderFailure as error:
        record_event(state, "provider_failed", progress, role="author", category=error.category)
        if run.current_hash() != state.get("author_start_hash"):
            needs_user(
                state,
                {
                    "id": "orphan_author_changes",
                    "question": "L'autore fallito ha lasciato modifiche: ispezionale prima di riprovare",
                    "choices": ["retry author"],
                },
                "author_needed",
            )
            run.save()
            return True
        state["phase"] = "author_needed"
        state.pop("author_start_hash", None)
        if apply_fallback(state, "author", run.config, run.ledger, error.category):
            run.save()
            return False
        state["provider_error"] = {"role": "author", "category": error.category}
        needs_user(
            state,
            {
                "id": f"author_provider_{error.category}",
                "question": f"Provider autore fermato: {error.category}",
            },
        )
        run.save()
        return True
    record_event(state, "provider_finished", progress, role="author")
    state["author_session"] = result["session_id"]
    if code_changed_during_validation(run):
        needs_user(
            state,
            {"id": "e2e_code_changed", "question": "Il runner E2E ha modificato il codice"},
        )
        run.save()
        return True
    new_hash = run.current_hash()
    if not new_hash or (unit != "code" and not artifact_ready(run.artifact)):
        needs_user(
            state,
            {"id": "author_output", "question": f"{unit} non valido"},
            "author_needed",
        )
        run.save()
        return True
    if open_findings:
        append_author_response(run.ledger, open_findings)
    if unit in {"code", "validation.md"}:
        tests = result["response"].get("tests")
        if not isinstance(tests, list) or not tests or not all(
            isinstance(test, str) and test.strip() for test in tests
        ):
            needs_user(
                state,
                {"id": "author_tests", "question": "Test eseguiti non dichiarati"},
                "author_needed",
            )
            run.save()
            return True
        state["tests"] = state.get("tests", []) + tests
        if run_checks(run, open_findings):
            return state["status"] != "running"
        new_hash = run.current_hash()
    state.update(
        target_hash=new_hash,
        target_author_provider=state["author_route"]["provider"],
        target_author_model=state["author_route"]["model"],
        target_author_session=state["author_session"],
        phase="review_needed",
        findings=[],
    )
    state.pop("author_start_hash", None)
    run.save()
    return False


def run_checks(run: Run, open_findings: list) -> bool:
    """Run consumer checks after the author. Returns True when the author turn ends here."""
    state, progress = run.state, run.progress
    check_dir = run.run_dir / f"{run.calls:02d}-checks-{uuid4().hex[:12]}"
    check_dir.mkdir()
    checks = run_consumer_checks(run.root, run.unit, check_dir)
    state["verified_checks"] = state.get("verified_checks", []) + checks
    failed = [check for check in checks if check["status"] != "passed"]
    state["checks_status"] = "failed" if failed else "passed" if checks else "not_configured"
    if code_changed_during_validation(run):
        needs_user(
            state,
            {
                "id": "consumer_check_changed_code",
                "question": "Un check validation ha modificato il codice",
            },
        )
        run.save()
        return True
    if not failed:
        return False
    finding = {
        "id": "consumer_check_failed",
        "severity": "major",
        "owner": "author",
        "issue": "Check consumer falliti: " + ", ".join(check["name"] for check in failed),
        "evidence": json.dumps(failed, separators=(",", ":")),
        "required_change": "Leggi i log indicati e correggi la causa rispettando i file consentiti dal gate; non disabilitare i check.",
        "why": "I check devono passare prima della review.",
    }
    state.update(
        target_hash=run.current_hash(),
        phase="author_needed",
        findings=[item for item in open_findings if item.get("id") != finding["id"]] + [finding],
    )
    state.pop("author_start_hash", None)
    if state.get("check_retries", 0) >= CHECK_MAX_RETRIES:
        finding["question"] = f"Check ancora falliti dopo {CHECK_MAX_RETRIES} correzioni automatiche: " + finding["issue"]
        needs_user(state, finding, "author_needed")
    else:
        state["check_retries"] = state.get("check_retries", 0) + 1
        record_event(state, "consumer_check_retry", progress, attempt=state["check_retries"])
    run.save()
    return True
