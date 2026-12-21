from __future__ import annotations

import json
from pathlib import Path

CONFIG_FILE = ".xreview.json"
DEFAULT_REVIEWER = "codex/gpt-5.6-luna/high"
DEFAULT_TIMEOUT_SECONDS = 1500
DEFAULT_MAX_CHARS = 250_000
PROVIDERS = {"claude", "codex"}
EFFORTS = {"low", "medium", "high", "xhigh", "max"}


def parse_route(value: str) -> dict:
    """Parse `provider/model[/effort]`; effort defaults to high."""
    parts = value.split("/")
    if len(parts) not in (2, 3) or not all(parts):
        raise ValueError(f"invalid reviewer {value!r}: expected provider/model[/effort]")
    provider, model, effort = (parts + ["high"])[:3]
    if provider not in PROVIDERS:
        raise ValueError(f"invalid reviewer provider {provider!r}: expected one of {sorted(PROVIDERS)}")
    if effort not in EFFORTS:
        raise ValueError(f"invalid reviewer effort {effort!r}: expected one of {sorted(EFFORTS)}")
    return {"provider": provider, "model": model, "effort": effort}


def route_label(route: dict) -> str:
    return f"{route['provider']}/{route['model']}/{route['effort']}"


def _positive_int(value, name: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"invalid {CONFIG_FILE}: {name} must be an integer in 1..{maximum}")
    return value


def _checks(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError(f"invalid {CONFIG_FILE}: checks must be a list")
    names, checks = set(), []
    for index, check in enumerate(raw):
        if not isinstance(check, dict) or set(check) - {"name", "command", "timeout_seconds"}:
            raise ValueError(f"invalid {CONFIG_FILE}: check {index}")
        name, command = check.get("name"), check.get("command")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError(f"invalid {CONFIG_FILE}: check {index} needs a unique name")
        if not isinstance(command, list) or not command or not all(
            isinstance(part, str) and part for part in command
        ):
            raise ValueError(f"invalid {CONFIG_FILE}: check {name!r} command must be a non-empty argv list")
        timeout = _positive_int(check.get("timeout_seconds", 300), f"check {name!r} timeout_seconds", 3600)
        names.add(name)
        checks.append({"name": name, "command": command, "timeout_seconds": timeout})
    return checks


def load_config(root: Path) -> dict:
    path = root / CONFIG_FILE
    raw = json.loads(path.read_text()) if path.is_file() else {}
    if not isinstance(raw, dict):
        raise ValueError(f"invalid {CONFIG_FILE}: expected an object")
    unknown = set(raw) - {"reviewer", "checks", "timeout_seconds", "max_chars"}
    if unknown:
        raise ValueError(f"invalid {CONFIG_FILE}: unknown keys {sorted(unknown)}")
    reviewer = raw.get("reviewer", DEFAULT_REVIEWER)
    if not isinstance(reviewer, str):
        raise ValueError(f"invalid {CONFIG_FILE}: reviewer must be provider/model[/effort]")
    return {
        "reviewer": parse_route(reviewer),
        "checks": _checks(raw.get("checks", [])),
        "timeout_seconds": _positive_int(
            raw.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS), "timeout_seconds", 7200
        ),
        "max_chars": _positive_int(raw.get("max_chars", DEFAULT_MAX_CHARS), "max_chars", 2_000_000),
    }
