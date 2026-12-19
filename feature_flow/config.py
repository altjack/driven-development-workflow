from __future__ import annotations

import json
from pathlib import Path

from .constants import (
    CODEX_SANDBOXES,
    CONFIG_PATH,
    CONFIG_VERSION,
    EFFORTS,
    PROVIDERS,
    ROLES,
    WORKFLOW_NAMES,
)


def config_error(path: str, message: str) -> ValueError:
    return ValueError(f"invalid workflow config at {path}: {message}")


def validate_keys(
    value: dict,
    required: set[str],
    optional: set[str],
    path: str,
) -> None:
    missing = required - set(value)
    if missing:
        raise config_error(path, f"missing keys: {', '.join(sorted(missing))}")
    unknown = set(value) - required - optional
    if unknown:
        raise config_error(path, f"unknown keys: {', '.join(sorted(unknown))}")


def validate_route(route: object, path: str) -> None:
    if not isinstance(route, dict):
        raise config_error(path, "must be an object")
    validate_keys(route, {"provider", "model", "effort"}, {"sandbox"}, path)
    provider = route["provider"]
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise config_error(f"{path}.provider", f"must be one of {sorted(PROVIDERS)}")
    if not isinstance(route["model"], str) or not route["model"].strip():
        raise config_error(f"{path}.model", "must be a non-empty string")
    if not isinstance(route["effort"], str) or route["effort"] not in EFFORTS:
        raise config_error(f"{path}.effort", f"must be one of {sorted(EFFORTS)}")
    if provider == "codex":
        sandbox = route.get("sandbox")
        if not isinstance(sandbox, str) or sandbox not in CODEX_SANDBOXES:
            raise config_error(
                f"{path}.sandbox",
                f"is required for Codex and must be one of {sorted(CODEX_SANDBOXES)}",
            )
    elif "sandbox" in route:
        raise config_error(f"{path}.sandbox", "is only supported by Codex")


def route_identity(route: dict) -> tuple[str, str]:
    return route["provider"], route["model"]


def validate_pair(author: dict, reviewer: dict, path: str) -> None:
    if author["model"] == reviewer["model"]:
        raise config_error(path, "author and reviewer must use different models")


def validate_runtime_pair(state: dict) -> None:
    for role in ROLES:
        validate_route(state[f"{role}_route"], f"runtime routing.{role}")
    validate_pair(state["author_route"], state["reviewer_route"], "runtime routing")
    if state.get("author_session") and state["author_session"] == state.get(
        "reviewer_session"
    ):
        raise ValueError("author and reviewer sessions must be separate")


def validate_workflow(workflow: object, path: str) -> None:
    if not isinstance(workflow, dict):
        raise config_error(path, "must be an object")
    validate_keys(workflow, {"author", "reviewer", "fallbacks"}, set(), path)
    for role in ROLES:
        validate_route(workflow[role], f"{path}.{role}")
    validate_pair(workflow["author"], workflow["reviewer"], path)
    if not isinstance(workflow["fallbacks"], list):
        raise config_error(f"{path}.fallbacks", "must be an array")

    transitions = {}
    for index, transition in enumerate(workflow["fallbacks"]):
        transition_path = f"{path}.fallbacks[{index}]"
        if not isinstance(transition, dict):
            raise config_error(transition_path, "must be an object")
        validate_keys(transition, {"on", "to"}, set(), transition_path)
        trigger = transition["on"]
        if not isinstance(trigger, dict):
            raise config_error(f"{transition_path}.on", "must be an object")
        validate_keys(
            trigger,
            {"role", "provider", "model"},
            set(),
            f"{transition_path}.on",
        )
        if not isinstance(trigger["role"], str) or trigger["role"] not in ROLES:
            raise config_error(
                f"{transition_path}.on.role", f"must be one of {list(ROLES)}"
            )
        if (
            not isinstance(trigger["provider"], str)
            or trigger["provider"] not in PROVIDERS
        ):
            raise config_error(
                f"{transition_path}.on.provider",
                f"must be one of {sorted(PROVIDERS)}",
            )
        if not isinstance(trigger["model"], str) or not trigger["model"].strip():
            raise config_error(
                f"{transition_path}.on.model", "must be a non-empty string"
            )
        trigger_key = (
            trigger["role"],
            trigger["provider"],
            trigger["model"],
        )
        if trigger_key in transitions:
            raise config_error(transition_path, f"duplicate fallback trigger: {trigger_key}")
        transitions[trigger_key] = transition

        target = transition["to"]
        if not isinstance(target, dict):
            raise config_error(f"{transition_path}.to", "must be an object")
        validate_keys(target, set(ROLES), set(), f"{transition_path}.to")
        for role in ROLES:
            validate_route(target[role], f"{transition_path}.to.{role}")
        validate_pair(target["author"], target["reviewer"], f"{transition_path}.to")
        if route_identity(target[trigger["role"]]) == (
            trigger["provider"],
            trigger["model"],
        ):
            raise config_error(
                f"{transition_path}.to.{trigger['role']}",
                "must change the failed provider or model",
            )

    # Un trigger irraggiungibile e' quasi sempre un refuso nel nome del modello.
    pending = [(workflow["author"], workflow["reviewer"])]
    reachable_states = set()
    reachable_triggers = set()
    while pending:
        author, reviewer = pending.pop()
        state_key = (route_identity(author), route_identity(reviewer))
        if state_key in reachable_states:
            continue
        reachable_states.add(state_key)
        for role, route in zip(ROLES, (author, reviewer)):
            trigger_key = (role, *route_identity(route))
            transition = transitions.get(trigger_key)
            if transition:
                reachable_triggers.add(trigger_key)
                pending.append(
                    (transition["to"]["author"], transition["to"]["reviewer"])
                )

    unreachable = set(transitions) - reachable_triggers
    if unreachable:
        trigger = sorted(unreachable)[0]
        raise config_error(
            f"{path}.fallbacks",
            f"unreachable fallback trigger: {trigger}",
        )


def validate_config(config: object) -> dict:
    if not isinstance(config, dict):
        raise config_error("$", "must be an object")
    validate_keys(
        config,
        {"version", *WORKFLOW_NAMES, "limits"},
        set(),
        "$",
    )
    if isinstance(config["version"], bool) or config["version"] != CONFIG_VERSION:
        raise config_error(
            "$.version", f"must be the supported version {CONFIG_VERSION}"
        )
    for name in WORKFLOW_NAMES:
        validate_workflow(config[name], f"$.{name}")
    limits = config["limits"]
    if not isinstance(limits, dict):
        raise config_error("$.limits", "must be an object")
    validate_keys(
        limits,
        {"max_reviews"},
        {
            "provider_timeout_seconds",
            "code_max_reviews",
            "context_file_max_chars",
            "accepted_code_max_chars",
            "context_max_chars",
        },
        "$.limits",
    )
    max_reviews = limits["max_reviews"]
    if isinstance(max_reviews, bool) or not isinstance(max_reviews, int):
        raise config_error("$.limits.max_reviews", "must be an integer")
    if not 1 <= max_reviews <= 3:
        raise config_error("$.limits.max_reviews", "must be between 1 and 3")
    code_max_reviews = limits.setdefault("code_max_reviews", max_reviews)
    if isinstance(code_max_reviews, bool) or not isinstance(code_max_reviews, int):
        raise config_error("$.limits.code_max_reviews", "must be an integer")
    if not 1 <= code_max_reviews <= 5:
        raise config_error("$.limits.code_max_reviews", "must be between 1 and 5")
    timeout = limits.setdefault("provider_timeout_seconds", 600)
    if isinstance(timeout, bool) or not isinstance(timeout, int):
        raise config_error("$.limits.provider_timeout_seconds", "must be an integer")
    if not 1 <= timeout <= 3600:
        raise config_error(
            "$.limits.provider_timeout_seconds", "must be between 1 and 3600"
        )
    file_budget = limits.setdefault("context_file_max_chars", 100000)
    accepted_code_budget = limits.setdefault("accepted_code_max_chars", 200000)
    total_budget = limits.setdefault("context_max_chars", 250000)
    for key, value in (
        ("context_file_max_chars", file_budget),
        ("accepted_code_max_chars", accepted_code_budget),
        ("context_max_chars", total_budget),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1000:
            raise config_error(f"$.limits.{key}", "must be an integer of at least 1000")
    if file_budget > total_budget or accepted_code_budget > total_budget:
        raise config_error(
            "$.limits", "per-evidence budgets must not exceed context_max_chars"
        )
    return config


def load_config(path: Path | None = None) -> dict:
    config_path = path or CONFIG_PATH
    return validate_config(json.loads(config_path.read_text()))


def workflow_name(unit: str) -> str:
    if unit == "validation.md":
        return "e2e"
    return "docs" if unit.endswith(".md") else unit


def workflow_config(config: dict, unit: str) -> dict:
    return config[workflow_name(unit)]


def review_limit(config: dict, unit: str) -> int:
    return (
        config["limits"]["code_max_reviews"]
        if unit == "code"
        else config["limits"]["max_reviews"]
    )
