"""Effective model routes: CLI flags, then the consumer project, then the package."""

from __future__ import annotations

import json
from pathlib import Path

from .config import (
    config_error,
    route_identity,
    validate_route,
    workflow_config,
    workflow_name,
)
from .constants import CONSUMER_CONFIG, ROLES, WORKFLOW_NAMES


def load_consumer_config(root: Path) -> dict:
    path = root / CONSUMER_CONFIG
    if not path.is_file():
        return {}
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or set(config) - {"checks", "models"}:
        raise ValueError(f"invalid {CONSUMER_CONFIG}: expected only checks and models")
    return config


def parse_route(value: object, role: str, default_effort: str, source: str) -> dict:
    parts = value.split("/") if isinstance(value, str) else []
    if len(parts) not in {2, 3}:
        raise config_error(source, "must be provider/model[/effort]")
    route = {
        "provider": parts[0],
        "model": parts[1],
        "effort": parts[2] if len(parts) == 3 else default_effort,
    }
    if route["provider"] == "codex":
        route["sandbox"] = "workspace-write" if role == "author" else "read-only"
    validate_route(route, source)
    return route


def project_routes(root: Path, config: dict) -> dict[tuple[str, str], dict]:
    """Every `models` entry, validated even for gates that are not running."""
    models = load_consumer_config(root).get("models", {})
    if not isinstance(models, dict):
        raise ValueError(f"invalid {CONSUMER_CONFIG}: models must be an object")
    routes = {}
    for key, value in models.items():
        gate, _, role = key.partition(".")
        if gate not in WORKFLOW_NAMES or role not in ROLES:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: unknown models key {key}")
        routes[gate, role] = parse_route(
            value, role, config[gate][role]["effort"], f"{CONSUMER_CONFIG} models.{key}"
        )
    return routes


def effective_workflow(
    root: Path, unit: str, config: dict, flags: dict[str, str] | None = None
) -> tuple[dict, bool]:
    """Workflow of the unit's gate, plus whether any of its roles is overridden.

    The author/reviewer pair is validated by validate_runtime_pair, not here.
    """
    gate = workflow_name(unit)
    workflow = dict(workflow_config(config, unit))
    overrides = {
        role: route
        for (name, role), route in project_routes(root, config).items()
        if name == gate
    }
    for role, value in (flags or {}).items():
        overrides[role] = parse_route(
            value, role, config[gate][role]["effort"], f"--{role}"
        )
    workflow.update(overrides)
    return workflow, bool(overrides)


def set_routes(state: dict, workflow: dict, roles) -> None:
    for role in roles:
        route = dict(workflow[role])
        if route_identity(route) != route_identity(state[f"{role}_route"]):
            state[f"{role}_session"] = None
        state[f"{role}_route"] = route
        state[f"{role}_model"] = route["model"]
