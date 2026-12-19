from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path

from .config import workflow_config
from .constants import ProviderFailure
from .providers import run_claude, run_codex
from .state import write_json


@contextmanager
def workflow_lock(state_dir: Path):
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("workflow already running for this repository and branch") from error
        yield


def call_provider(
    provider, route: dict, prompt: str, root: Path, session_id: str | None, log: Path, progress=None
):
    try:
        if provider is not None:
            result = provider(route["model"], route["effort"], prompt, root, session_id)
        elif route["provider"] == "claude":
            args = (route["model"], route["effort"], prompt, root, session_id)
            result = run_claude(*args, progress) if progress else run_claude(*args)
        elif route["provider"] == "codex":
            args = (
                route["model"], route["effort"], prompt, root, route["sandbox"], session_id
            )
            result = run_codex(*args, progress) if progress else run_codex(*args)
        else:
            raise ValueError(f"unsupported provider: {route['provider']}")
    except (OSError, ValueError) as error:
        category = (
            "network"
            if isinstance(error, OSError)
            and any(
                marker in str(error).lower()
                for marker in ("network", "connection", "dns", "name resolution")
            )
            else "invalid_output" if isinstance(error, ValueError) else "provider_internal"
        )
        write_json(
            log,
            {
                "ok": False,
                "provider": route["provider"],
                "model": route["model"],
                "session_id": session_id,
                "response": None,
                "error": "provider_exception",
                "error_category": category,
            },
        )
        raise ProviderFailure(
            f"{route['provider']} failed; see local run logs", category
        ) from error
    write_json(log, result)
    if not isinstance(result, dict):
        raise ProviderFailure("provider returned an invalid result", "invalid_output")
    if result.get("ok") is False:
        category = classify_provider_failure(result)
        raise ProviderFailure(
            f"{result.get('provider', 'provider')} failed; see local run logs",
            category,
        )
    if not result.get("session_id") or not isinstance(result.get("response"), dict):
        raise ProviderFailure("provider returned an invalid result", "invalid_output")
    return result


def classify_provider_failure(result: dict) -> str:
    category = result.get("error_category")
    if category:
        return category
    details = [str(result.get("error", ""))]
    for path in (result.get("logs") or {}).values():
        candidate = Path(path)
        if candidate.is_file():
            details.append(candidate.read_text(errors="replace")[-16384:])
    message = "\n".join(details).lower()
    patterns = (
        ("authentication", ("unauthorized", "forbidden", "authentication", "api key", "401", "403")),
        ("rate_limit", ("rate limit", "too many requests", "429", "capacity")),
        ("model_unavailable", ("model not found", "unknown model", "model unavailable", "access to model")),
        ("network", ("enotfound", "dns", "name resolution", "connection reset", "connection refused")),
    )
    for name, markers in patterns:
        if any(marker in message for marker in markers):
            return name
    return "invalid_output" if result.get("error") == "invalid_output" else "provider_internal"


def append_fallback(
    ledger: Path,
    role: str,
    failed: dict,
    state: dict,
    stopped: bool,
    category: str,
) -> None:
    number = len(state.get("fallbacks", []))
    unit = state["unit"]
    lines = [
        f"## {unit} - fallback {number}",
        f"artifact: {unit}",
        f"role: {role}",
        f"failed_model: {failed['model']}",
        f"error_category: {category}",
        f"status: {'needs_user' if stopped else 'fallback'}",
    ]
    if not stopped:
        lines += [
            f"author_model: {state['author_route']['model']}",
            f"reviewer_model: {state['reviewer_route']['model']}",
        ]
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a") as output:
        if ledger.stat().st_size:
            output.write("\n")
        output.write("\n".join(lines) + "\n")


def apply_fallback(
    state: dict, role: str, config: dict, ledger: Path, category: str
) -> bool:
    failed = state[f"{role}_route"]
    history = state.setdefault("fallbacks", [])
    target = None
    # Un fallback riscrive entrambi i ruoli: cancellerebbe l'override dell'utente.
    if not state.get("custom_routing") and category in {
        "model_unavailable", "rate_limit", "provider_internal"
    }:
        trigger = {"role": role, "provider": failed["provider"], "model": failed["model"]}
        transitions = workflow_config(config, state["unit"]).get("fallbacks", [])
        target = next((item["to"] for item in transitions if item["on"] == trigger), None)
    if target is None:
        history.append(
            {"role": role, "failed": failed, "status": "needs_user", "category": category}
        )
        append_fallback(ledger, role, failed, state, True, category)
        return False
    author = dict(target["author"])
    reviewer = dict(target["reviewer"])
    if author["model"] == reviewer["model"] or target[role]["model"] == failed["model"]:
        raise ValueError("fallback would cause auto-review or retry the failed model")
    state.update(
        author_route=author,
        reviewer_route=reviewer,
        author_model=author["model"],
        reviewer_model=reviewer["model"],
        author_session=None,
        reviewer_session=None,
    )
    history.append(
        {
            "role": role,
            "failed": failed,
            "author": author,
            "reviewer": reviewer,
            "status": "fallback",
            "category": category,
        }
    )
    append_fallback(ledger, role, failed, state, False, category)
    return True
