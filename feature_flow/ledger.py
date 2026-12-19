from __future__ import annotations

import json
import re
from pathlib import Path

from .config import review_limit


def append_review(
    ledger: Path,
    round_number: int,
    target_hash: str,
    state: dict,
    review: dict,
    review_id: str,
) -> None:
    if ledger.is_file() and re.search(
        rf"(?m)^review_id:\s*{re.escape(review_id)}\s*$",
        ledger.read_text(errors="replace"),
    ):
        return
    findings = review.get("findings", [])
    unit = state["unit"]
    lines = [
        f"## {unit} - round {round_number}",
        f"artifact: {unit}",
        f"review_id: {review_id}",
        f"target_hash: {target_hash}",
        f"author_provider: {state.get('target_author_provider') or 'external'}",
        f"author_model: {state.get('target_author_model') or 'external'}",
        f"author_session: {state.get('target_author_session') or 'none'}",
        f"reviewer_provider: {state['reviewer_route']['provider']}",
        f"reviewer_model: {state['reviewer_model']}",
        f"reviewer_session: {state['reviewer_session']}",
        "",
        "### Review",
        f"status: {review['status']}",
        f"reviewed_hash: {review['reviewed_hash']}",
    ]
    if unit == "code":
        lines += [
            f"base_commit: {state['base_commit']}",
            f"diff_hash: {target_hash}",
            "declared_tests: "
            + json.dumps(state.get("tests", []), separators=(",", ":")),
            "verified_checks: "
            + json.dumps(state.get("verified_checks", []), separators=(",", ":")),
        ]
    elif unit == "validation.md":
        lines += [
            "declared_tests: "
            + json.dumps(state.get("tests", []), separators=(",", ":")),
            "verified_checks: "
            + json.dumps(state.get("verified_checks", []), separators=(",", ":")),
        ]
    if unit in {"code", "validation.md"}:
        lines.append(f"checks_status: {state.get('checks_status', 'not_run')}")
    lines.extend(
        f"- {finding.get('id', 'unknown')} {finding.get('severity', 'major')}: "
        f"{finding.get('issue', 'change required')}"
        for finding in findings
    )
    if review["status"] == "accepted":
        lines += [
            "",
            "### Decision",
            "status: accepted",
            f"accepted_hash: {target_hash}",
            "open_items: none",
        ]
    elif review["status"] == "needs_user":
        lines += [
            "",
            "### Decision",
            "status: needs_user",
            "open_items: " + ",".join(item.get("id", "unknown") for item in findings),
        ]
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a") as output:
        if ledger.stat().st_size:
            output.write("\n")
        output.write("\n".join(lines) + "\n")


def append_author_response(ledger: Path, findings: list) -> None:
    with ledger.open("a") as output:
        output.write("\n### Author response\n")
        for finding in findings:
            output.write(f"- {finding.get('id', 'unknown')} accepted: artifact updated\n")


def append_needs_user(ledger: Path, finding_id: str, review_id: str) -> None:
    decision_id = f"{review_id}:needs_user"
    if re.search(
        rf"(?m)^decision_id:\s*{re.escape(decision_id)}\s*$",
        ledger.read_text(errors="replace"),
    ):
        return
    with ledger.open("a") as output:
        output.write(
            "\n### Decision\nstatus: needs_user\n"
            f"decision_id: {decision_id}\n"
            f"open_items: {finding_id}\n"
        )


def authorize_commit(state: dict, ledger: Path, finding: dict) -> None:
    resolved = dict(finding, user_answer="commit", status="resolved", source="run --commit auto")
    state.setdefault("resolutions", []).append(resolved)
    state["findings"] = [resolved]
    finding_id = finding["id"]
    ledger_artifact = (
        "workflow-artifacts" if finding_id == "commit_artifacts" else "workflow-code-commit"
    )
    with ledger.open("a") as output:
        if ledger.stat().st_size:
            output.write("\n")
        output.write(
            f"## {state['unit']} - resolution {finding_id}\n"
            f"artifact: {ledger_artifact}\n"
            f"finding: {finding_id}\n"
            "answer: commit\n"
            "source: run --commit auto\n"
            "status: resolved\n"
        )


def needs_user(state: dict, finding: dict, resume_phase: str | None = None) -> dict:
    if "question" not in finding:
        finding["question"] = finding.get("issue", "Decisione utente richiesta")
    state.update(
        status="needs_user",
        finding=finding,
        phase="stopped",
        resume_phase=resume_phase,
    )
    return state


def finalize_pending_review(
    state: dict,
    root: Path,
    branch: str,
    ledger: Path,
    config: dict,
    current_hash,
) -> None:
    pending = state["pending_review"]
    review = pending["review"]
    reviewed_hash = pending["reviewed_hash"]
    if current_hash() != reviewed_hash:
        state.pop("pending_review")
        needs_user(
            state,
            {
                "id": "review_recovery_hash_changed",
                "question": "Il target è cambiato dopo la review persistita",
            },
            "review_needed",
        )
        return
    round_number = pending["round"]
    limit = review_limit(config, state["unit"])
    append_review(
        ledger,
        round_number,
        reviewed_hash,
        state,
        review,
        pending["id"],
    )
    state["review_round"] = round_number
    findings = review.get("findings", [])
    if review["status"] == "accepted":
        if state["unit"] == "code":
            needs_user(
                state,
                {
                    "id": "code_commit",
                    "question": "Vuoi committare il codice accettato?",
                    "choices": ["commit", "leave uncommitted"],
                },
                "code_commit_decision",
            )
        elif state["unit"] == "validation.md":
            needs_user(
                state,
                {
                    "id": "commit_artifacts",
                    "question": "Vuoi committare gli artifact del workflow?",
                    "choices": ["commit", "leave uncommitted"],
                },
                "artifact_decision",
            )
        else:
            state.update(status="accepted", phase="closed", findings=[])
    elif review["status"] == "needs_user":
        decision = findings[0] if findings else {"id": "reviewer_decision"}
        state["findings"] = findings or [decision]
        needs_user(state, decision, "author_needed")
    elif round_number >= limit:
        finding_id = findings[0].get("id", "review_limit")
        append_needs_user(ledger, finding_id, pending["id"])
        needs_user(
            state,
            {
                "id": finding_id,
                "question": f"Limite di {limit} review raggiunto senza accettazione",
                "choices": ["modifica manuale", "ferma workflow"],
            },
        )
    else:
        state.update(phase="author_needed", findings=findings)
    state.pop("pending_review", None)


def public_state(state: dict, state_dir: Path) -> dict:
    result = {
        "status": state["status"],
        "unit": state["unit"],
        "review_round": state["review_round"],
        "target_hash": state.get("target_hash"),
        "state_dir": str(state_dir),
        "run_id": state.get("run_id"),
    }
    if state["unit"] == "code":
        result.update(
            base_commit=state.get("base_commit"),
            diff_hash=state.get("target_hash"),
            tests_run=len(state.get("tests", [])),
            verified_checks=len(state.get("verified_checks", [])),
            result_commit=state.get("result_commit"),
            code_commit=state.get("code_commit"),
        )
    elif state["unit"] == "validation.md":
        result["tests_run"] = len(state.get("tests", []))
        result["verified_checks"] = len(state.get("verified_checks", []))
        if state.get("artifact_commit"):
            result["artifact_commit"] = state["artifact_commit"]
    if state["unit"] in {"code", "validation.md"}:
        result["checks_status"] = state.get("checks_status", "not_run")
    if state.get("finding"):
        finding = state["finding"]
        result.update(
            finding=finding.get("id", "unknown"),
            question=finding.get("question"),
            choices=finding.get("choices", []),
        )
        if state.get("resume_phase"):
            result["resume_command"] = (
                f"feature-flow resolve {result['finding']} --answer <answer> "
                f"--repo {state['repo']}"
            )
    if state.get("provider_error"):
        result["provider_error"] = state["provider_error"]
    return result
