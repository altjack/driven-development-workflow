"""Deterministic feature workflow runner."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4


CONFIG_PATH = Path(__file__).with_name("workflow.json")
CONFIG_SCHEMA_PATH = Path(__file__).with_name("workflow.schema.json")
PROMPTS_DIR = Path(__file__).with_name("prompts")
TEMPLATES_DIR = Path(__file__).with_name("templates")
MAIN_BRANCHES = {"main", "master"}
CONFIG_VERSION = 1
WORKFLOW_NAMES = ("docs", "code", "e2e")
ROLES = ("author", "reviewer")
PROVIDERS = {"claude", "codex"}
EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}
CODEX_SANDBOXES = {"read-only", "workspace-write", "danger-full-access"}
CONSUMER_CONFIG = ".feature-flow.json"
PORTABLE_STATE = Path(".feature-flow/state.json")
PROGRESS_INTERVAL_SECONDS = 10
BOOTSTRAP_STATE = Path("specs/.feature-flow-bootstrap.json")
PORTABLE_STATE_FIELDS = {
    "version",
    "branch",
    "unit",
    "status",
    "phase",
    "resume_phase",
    "review_round",
    "target_hash",
    "base_commit",
    "accepted_code_hash",
    "author_model",
    "reviewer_model",
    "author_route",
    "reviewer_route",
    "target_author_provider",
    "target_author_model",
    "findings",
    "finding",
    "resolutions",
    "fallbacks",
    "retries",
    "tests",
    "pending_review",
    "pending_artifact_commit",
    "reopened_from",
    "result_commit",
    "code_commit",
}


class ProviderFailure(ValueError):
    def __init__(self, message: str, category: str = "provider_internal"):
        super().__init__(message)
        self.category = category


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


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
        validate_keys(transition, {"on"}, {"to", "stop"}, transition_path)
        if ("to" in transition) == ("stop" in transition):
            raise config_error(transition_path, "must define exactly one of to or stop")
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

        if "to" in transition:
            target = transition["to"]
            if not isinstance(target, dict):
                raise config_error(f"{transition_path}.to", "must be an object")
            validate_keys(target, set(ROLES), set(), f"{transition_path}.to")
            for role in ROLES:
                validate_route(target[role], f"{transition_path}.to.{role}")
            validate_pair(
                target["author"],
                target["reviewer"],
                f"{transition_path}.to",
            )
            failed_target = target[trigger["role"]]
            if route_identity(failed_target) == (
                trigger["provider"],
                trigger["model"],
            ):
                raise config_error(
                    f"{transition_path}.to.{trigger['role']}",
                    "must change the failed provider or model",
                )
        elif transition["stop"] != "needs_user":
            raise config_error(
                f"{transition_path}.stop", "must be exactly needs_user"
            )

    initial = (workflow["author"], workflow["reviewer"])
    pending = [initial]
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
            if transition is None:
                raise config_error(
                    f"{path}.fallbacks",
                    f"missing terminal or fallback for reachable {role} route "
                    f"{route['provider']}/{route['model']}",
                )
            reachable_triggers.add(trigger_key)
            if "to" in transition:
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
    total_budget = limits.setdefault("context_max_chars", 250000)
    for key, value in (
        ("context_file_max_chars", file_budget),
        ("context_max_chars", total_budget),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1000:
            raise config_error(f"$.limits.{key}", "must be an integer of at least 1000")
    if file_budget > total_budget:
        raise config_error(
            "$.limits.context_file_max_chars", "must not exceed context_max_chars"
        )
    return config


def load_config(path: Path | None = None) -> dict:
    config_path = path or CONFIG_PATH
    return validate_config(json.loads(config_path.read_text()))


def consumer_checks(root: Path, unit: str) -> list[dict]:
    path = root / CONSUMER_CONFIG
    if not path.is_file() or unit not in {"code", "validation.md"}:
        return []
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or set(config) != {"checks"}:
        raise ValueError(f"invalid {CONSUMER_CONFIG}: expected only checks")
    checks = config["checks"]
    if not isinstance(checks, dict) or set(checks) - {"code", "validation"}:
        raise ValueError(f"invalid {CONSUMER_CONFIG}: checks supports code and validation")
    selected = checks.get("validation" if unit == "validation.md" else unit, [])
    if not isinstance(selected, list):
        raise ValueError(f"invalid {CONSUMER_CONFIG}: selected checks must be a list")
    names = set()
    for index, check in enumerate(selected):
        if not isinstance(check, dict) or set(check) - {"name", "command", "timeout_seconds"}:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check {index}")
        name = check.get("name")
        command = check.get("command")
        timeout = check.setdefault("timeout_seconds", 300)
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check name {index}")
        if not isinstance(command, list) or not command or not all(
            isinstance(part, str) and part for part in command
        ):
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check command {index}")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise ValueError(f"invalid {CONSUMER_CONFIG}: check timeout {index}")
        names.add(name)
    return selected


def workflow_config(config: dict, unit: str) -> dict:
    if unit == "validation.md":
        return config["e2e"]
    return config["docs" if unit.endswith(".md") else unit]


def review_limit(config: dict, unit: str) -> int:
    return (
        config["limits"]["code_max_reviews"]
        if unit == "code"
        else config["limits"]["max_reviews"]
    )


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def safe_code_path(relative: str) -> bool:
    path = Path(relative)
    if relative.startswith("specs/"):
        return False
    names = {part.lower() for part in path.parts}
    if any(name.startswith(".env") for name in names):
        return False
    return not (
        names
        & {
            "credentials.json",
            "secrets.json",
            ".git",
            ".netrc",
            ".npmrc",
            ".pypirc",
            "id_rsa",
            "id_ed25519",
            "node_modules",
            ".next",
            ".cursor",
            "graphify-out",
        }
        or path.suffix.lower() in {".key", ".pem", ".p12", ".pfx"}
    )


def git_paths(root: Path, *args: str) -> list[str]:
    process = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=False
    )
    if process.returncode:
        raise ValueError(process.stderr.decode(errors="replace").strip() or "git failed")
    return [item.decode(errors="replace") for item in process.stdout.split(b"\0") if item]


def code_paths(root: Path, base_commit: str) -> tuple[list[str], set[str]]:
    changed = git_paths(root, "diff", "--name-only", "-z", base_commit, "--")
    untracked = set(git_paths(root, "ls-files", "--others", "--exclude-standard", "-z"))
    return sorted(path for path in set(changed) | untracked if safe_code_path(path)), untracked


def code_snapshot(root: Path, base_commit: str) -> str:
    paths, untracked = code_paths(root, base_commit)
    chunks = []
    for relative in paths:
        path = root / relative
        if relative in untracked:
            if not path.is_file() or path.is_symlink():
                continue
            content = path.read_text(errors="replace")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            chunks.append(f"--- /dev/null\n+++ b/{relative}\nsha256:{digest}\n{content}")
        else:
            chunks.append(git(root, "diff", "--binary", "--no-ext-diff", base_commit, "--", relative))
    return "\n".join(chunk for chunk in chunks if chunk)


def code_hash(root: Path, base_commit: str) -> str | None:
    paths, _ = code_paths(root, base_commit)
    if not paths:
        return None
    digest = hashlib.sha256()
    for relative in paths:
        path = root / relative
        name = relative.encode()
        if path.is_symlink():
            kind, content = b"link", str(path.readlink()).encode()
        elif path.is_file():
            kind = b"executable" if path.stat().st_mode & 0o111 else b"file"
            content = path.read_bytes()
        else:
            kind, content = b"deleted", b""
        for value in (name, kind, content):
            digest.update(len(value).to_bytes(8, "big") + value)
    return "sha256:" + digest.hexdigest()


def commit_code(root: Path, branch: str, base_commit: str) -> str:
    paths, _ = code_paths(root, base_commit)
    if not paths:
        raise ValueError("code diff is empty")
    status = git(root, "status", "--porcelain", "--", *paths)
    if status:
        git(root, "add", "--", *paths)
        git(root, "commit", "-m", f"feature-flow: {branch}", "--", *paths)
    result = git(root, "rev-parse", "HEAD")
    if result == base_commit:
        raise ValueError("accepted code was not committed")
    return result


def commit_artifacts(root: Path, branch: str) -> str:
    feature_dir = root / "specs" / "features" / branch
    required = [
        str((feature_dir / name).relative_to(root))
        for name in ("requirements.md", "plan.md", "validation.md", "review-ledger.md")
        if (feature_dir / name).is_file()
    ]
    if len(required) != 4:
        raise ValueError("cannot commit incomplete workflow artifacts")
    portable = portable_state_path(root, branch)
    paths = required + ([str(portable.relative_to(root))] if portable.is_file() else [])
    git(root, "add", "--", *paths)
    if not git(root, "status", "--porcelain", "--", *paths):
        raise ValueError("workflow artifacts have no changes to commit")
    git(root, "commit", "-m", f"feature-flow: {branch} artifacts", "--", *paths)
    return git(root, "rev-parse", "HEAD")


def has_real_requirements(path: Path) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(errors="replace")
    if len([line for line in text.splitlines() if line.strip()]) <= 20:
        return False
    for heading in ("Problema", "Scope", "Decisioni di design"):
        section = re.search(
            rf"(?ms)^##\s+{re.escape(heading)}\s*$\n(.*?)(?=^##\s|\Z)", text
        )
        if section and "TODO" in section.group(1).upper():
            return False
    return True


def has_real_plan(path: Path) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(errors="replace")
    return not re.search(r"(?i)\bTODO\b", text) and bool(
        re.search(r"(?m)^\s*-\s+\[[ xX]\]\s+", text)
    )


def has_real_validation(path: Path) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(errors="replace")
    return bool(
        "TODO" not in text.upper()
        and re.search(r"(?m)^##\s+Test eseguiti\s*$", text)
        and re.search(r"(?m)^\s*-\s+\[[ xX]\]\s+", text)
        and re.search(r"(?i)\b(passed|failed|blocked)\b", text)
    )


def artifact_ready(path: Path) -> bool:
    if path.name == "requirements.md":
        return has_real_requirements(path)
    if path.name == "plan.md":
        return has_real_plan(path)
    if path.name == "validation.md":
        return has_real_validation(path)
        raise ValueError(f"unsupported docs artifact: {path.name}")


def latest_ledger_block(ledger: Path, artifact: Path) -> str | None:
    if not ledger.is_file():
        return None
    blocks = re.split(r"(?m)^##\s+", ledger.read_text(errors="replace"))[1:]
    for block in reversed(blocks):
        artifact_fields = re.findall(r"(?m)^artifact:\s*(.+?)\s*$", block)
        if artifact_fields and Path(artifact_fields[-1]).name == artifact.name:
            return block
    return None


def ledger_field(ledger: Path, artifact: Path, field: str) -> str | None:
    block = latest_ledger_block(ledger, artifact)
    values = re.findall(rf"(?m)^{re.escape(field)}:\s*(.+?)\s*$", block or "")
    return values[-1] if values else None


def gate_accepted(ledger: Path, artifact: Path, current_hash: str) -> bool:
    return (
        ledger_field(ledger, artifact, "status") == "accepted"
        and ledger_field(ledger, artifact, "accepted_hash") == current_hash
        and ledger_field(ledger, artifact, "open_items") == "none"
    )


def roadmap_summary(path: Path) -> dict:
    if not path.is_file():
        return {
            "exists": False,
            "valid": False,
            "open": 0,
            "active": 0,
            "completed": 0,
            "unknown": 0,
            "ambiguous": False,
            "tasks": [],
            "issues": ["missing_roadmap"],
        }
    tasks = []
    issues = []
    seen = set()
    for section in re.split(r"(?m)(?=^##\s+)", path.read_text(errors="replace")):
        lines = section.splitlines()
        if not lines:
            continue
        heading = re.match(
            r"^##\s+Fase\s+(\S+)(?:\s+[—–-]\s*(.*?))?\s*$", lines[0]
        )
        if not heading:
            continue
        task_id, title = heading.groups()
        status = re.search(
            r"(?mi)^>\s*\*\*Stato\*\*:\s*`?\[([ xX~])\]`?(.*)$", section
        )
        marker = status.group(1).lower() if status else None
        branch = re.search(r"(?i)\bbranch\s+`([^`]+)`", status.group(2)) if status else None
        if task_id in seen:
            issues.append(f"duplicate_id:{task_id}")
        if marker is None:
            issues.append(f"missing_status:{task_id}")
        seen.add(task_id)
        tasks.append(
            {
                "id": task_id,
                "title": title or "",
                "status": {" ": "open", "~": "active", "x": "completed"}.get(
                    marker, "unknown"
                ),
                "branch": branch.group(1) if branch else None,
            }
        )
    if not tasks:
        issues.append("no_phases")
    active = sum(task["status"] == "active" for task in tasks)
    if active > 1:
        issues.append(
            "multiple_active:"
            + ",".join(task["id"] for task in tasks if task["status"] == "active")
        )
    return {
        "exists": True,
        "valid": not issues,
        "open": sum(task["status"] == "open" for task in tasks),
        "active": active,
        "completed": sum(task["status"] == "completed" for task in tasks),
        "unknown": sum(task["status"] == "unknown" for task in tasks),
        "ambiguous": active > 1,
        "tasks": tasks,
        "issues": issues,
    }


def state_dir_for(root: Path, branch: str) -> Path:
    return (
        Path.home()
        / ".local"
        / "state"
        / "feature-flow"
        / hashlib.sha256(str(root).encode()).hexdigest()[:16]
        / quote(branch, safe="")
    )


def inspect_repo(repo: Path, unit: str | None = None) -> dict:
    root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    if not branch:
        raise ValueError("detached HEAD is not supported")

    config = load_config()
    feature_dir = root / "specs" / "features" / branch
    ledger = feature_dir / "review-ledger.md"
    roadmap = root / "specs" / "roadmap.md"
    state_dir = state_dir_for(root, branch)

    roadmap_state = roadmap_summary(roadmap)
    result = {
        "repo": str(root),
        "branch": branch,
        "state_dir": str(state_dir),
        "roadmap": {key: value for key, value in roadmap_state.items() if key != "tasks"},
    }
    if branch in MAIN_BRANCHES:
        result.update(state="idle", next={"action": "select_roadmap_task"})
        return result
    if not feature_dir.is_dir():
        result.update(
            state="corrupt",
            next={"action": "stop", "reason": f"missing {feature_dir.relative_to(root)}"},
        )
        return result

    if unit not in {None, "requirements.md", "plan.md", "code", "validation.md"}:
        raise ValueError(f"unsupported workflow unit: {unit}")
    state_file = state_dir / "state.json"
    operational = read_state(root, branch, state_file)
    requirements = feature_dir / "requirements.md"
    requirements_hash = sha256(requirements) if requirements.is_file() else None
    requirements_accepted = bool(
        requirements_hash
        and has_real_requirements(requirements)
        and gate_accepted(ledger, requirements, requirements_hash)
    )
    plan = feature_dir / "plan.md"
    plan_hash = sha256(plan) if plan.is_file() else None
    plan_accepted = bool(
        requirements_accepted
        and plan_hash
        and has_real_plan(plan)
        and gate_accepted(ledger, plan, plan_hash)
    )
    code_base = (
        operational.get("base_commit")
        if operational.get("unit") == "code"
        else ledger_field(ledger, Path("code"), "base_commit")
    )
    code_target_hash = code_hash(root, code_base) if code_base else None
    code_accepted = bool(
        plan_accepted
        and code_target_hash
        and gate_accepted(ledger, Path("code"), code_target_hash)
    )
    if unit == "plan.md" and not requirements_accepted:
        raise ValueError("plan.md requires accepted requirements.md")
    if unit == "code" and not plan_accepted:
        raise ValueError("code requires accepted plan.md")
    if unit == "validation.md" and not code_accepted:
        raise ValueError("validation.md requires accepted code")
    if unit is None and (
        (operational.get("repo"), operational.get("branch")) == (str(root), branch)
        and operational.get("status") in {"running", "needs_user"}
        and operational.get("phase") != "closed"
    ):
        unit = operational.get("unit")
    unit = unit or (
        "validation.md"
        if code_accepted
        else "code"
        if plan_accepted
        else "plan.md"
        if requirements_accepted
        else "requirements.md"
    )
    workflow = workflow_config(config, unit)
    result["routing"] = {"author": workflow["author"], "reviewer": workflow["reviewer"]}
    if unit == "code":
        base_commit = (
            operational.get("base_commit")
            if operational.get("unit") == "code"
            else code_base or git(root, "rev-parse", "HEAD")
        )
        target_hash = code_hash(root, base_commit)
        real = target_hash is not None
        artifact = Path("code")
        result["base_commit"] = base_commit
    else:
        artifact = feature_dir / unit
        target_hash = sha256(artifact) if artifact.is_file() else None
        real = artifact_ready(artifact)
        if unit == "validation.md":
            if ledger_field(ledger, artifact, "status") == "invalidated":
                real = False
            result["base_commit"] = code_base
            result["code_hash"] = code_target_hash
    accepted = bool(target_hash and real and gate_accepted(ledger, artifact, target_hash))
    result["artifact"] = {
        "path": unit if unit == "code" else str(artifact.relative_to(root)),
        "exists": real if unit == "code" else artifact.is_file(),
        "hash": target_hash,
        "accepted": accepted,
    }
    operational_finalization = bool(
        (
            operational.get("repo"),
            operational.get("branch"),
            operational.get("unit"),
        )
        == (str(root), branch, unit)
        and operational.get("status") in {"running", "needs_user"}
        and (
            operational.get("phase") == "artifact_decision"
            or operational.get("resume_phase") == "artifact_decision"
        )
    )
    operational_active = bool(
        (operational.get("repo"), operational.get("branch"), operational.get("unit"))
        == (str(root), branch, unit)
        and operational.get("status") in {"running", "needs_user"}
        and operational.get("phase") != "closed"
    )
    if accepted and not operational_finalization and not operational_active:
        result.update(
            state="completed" if unit == "validation.md" else f"{artifact.stem}_accepted",
            next={"action": "none"}
            if unit == "validation.md"
            else {"action": "stop", "reason": "launcher slice not implemented"},
        )
        return result

    if (operational.get("repo"), operational.get("branch"), operational.get("unit")) == (
        str(root),
        branch,
        unit,
    ) and operational.get("status") in {"running", "needs_user"}:
        result["routing"] = {
            "author": operational.get("author_route", workflow["author"]),
            "reviewer": operational.get("reviewer_route", workflow["reviewer"]),
        }
        result["operational"] = {
            key: operational.get(key)
            for key in (
                "status",
                "phase",
                "run_id",
                "review_round",
                "target_hash",
                "started_at",
                "updated_at",
                "last_event",
            )
            if operational.get(key) is not None
        }
        if operational.get("run_id"):
            result["operational"]["run_dir"] = str(
                state_dir / "runs" / operational["run_id"]
            )
        if operational.get("finding"):
            result["operational"]["finding"] = operational["finding"].get("id", "unknown")
        if operational["status"] == "needs_user":
            result.update(state="needs_user", next={"action": "stop", "reason": "needs_user"})
            return result
        if operational.get("phase") == "artifact_decision":
            result.update(
                state="validation_finalizing",
                next={"unit": unit, "action": "commit_artifacts"},
            )
            return result
        role = (
            "author"
            if operational.get("phase") in {"author_needed", "author_in_progress"}
            else "reviewer"
        )
    else:
        role = "reviewer" if real else "author"
    result.update(
        state=f"{artifact.stem}_review" if role == "reviewer" else f"{artifact.stem}_authoring",
        next={"unit": unit, "action": role, **result["routing"][role]},
    )
    return result


def run_fake(model: str, effort: str, prompt: str, cwd: Path, session_id: str | None = None) -> dict:
    """Mimic an author or reviewer without executing a model."""
    request = json.loads(prompt)
    role = request["CONTROL"]["role"]
    target = request["TARGET"]
    unit = request.get("CONTRACT", {}).get("unit", Path(target["path"]).name)
    artifact = cwd / target["path"]
    new_id = "fake-" + hashlib.sha256(f"{model}\0{prompt}\0{cwd}".encode()).hexdigest()[:12]
    if role == "author":
        if unit == "code":
            fake_change = cwd / "feature-flow-fake-change.txt"
            fake_change.write_text(fake_change.read_text() + "updated\n" if fake_change.is_file() else "updated\n")
            response = {
                "status": "updated",
                "artifact": "code",
                "tests": ["python3 -m unittest: passed"],
            }
        elif unit == "validation.md":
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text(
                artifact.read_text() + "\nRevision: validation updated.\n"
                if artifact.is_file()
                else "# Validation\n\nStatus: passed\n\n## Test eseguiti\n\n"
                "- [x] `python3 -m unittest` - passed\n\n"
                "## Criteri di accettazione\n\n- [x] Workflow verificato end-to-end.\n\n"
                "## Evidenze\n\n- Output completi nei log locali.\n\n"
                "## Verifiche residue\n\n- none\n"
            )
            response = {
                "status": "updated",
                "artifact": target["path"],
                "tests": ["python3 -m unittest: passed"],
            }
        elif artifact.is_file():
            artifact.write_text(
                artifact.read_text() + f"\nRevision {request['CONTROL']['round']}: findings addressed.\n"
            )
        else:
            artifact.parent.mkdir(parents=True, exist_ok=True)
            if artifact.name == "requirements.md":
                artifact.write_text(
                    "# Requirements\n\n## Problema\n\nProblema verificabile.\n\n"
                    "## Scope\n\n- Comportamento richiesto.\n- Stato persistente.\n- Review con hash.\n\n"
                    "## Fuori scope\n\n- Provider reali.\n- Plan e codice.\n\n"
                    "## Decisioni di design\n\n- Standard library.\n- Un solo writer.\n"
                    "- Massimo tre review.\n\n## Criteri di accettazione\n\n"
                    "- Artifact creato.\n- Hash verificato.\n- Ledger aggiornato.\n"
                    "- Sessioni separate.\n- Output compatto.\n- Log locali.\n"
                    "- Dry-run read-only.\n- Stato riprendibile.\n"
                )
            else:
                artifact.write_text(
                    "# Piano di implementazione\n\n## Obiettivo\n\n"
                    "Estendere il workflow rispettando i requirements accettati.\n\n"
                    "## Vincoli\n\n- Standard library.\n- Un solo writer.\n- Review read-only.\n\n"
                    "## Sequenza\n\n### Task 1: implementazione\n\n"
                    "- [ ] Complete implementation slice\n"
                    "- File: `feature_flow.py`\n- Simboli: state machine documentale\n"
                    "- Dipendenze: requirements accettati\n- Verifica: test unitari mirati\n\n"
                    "### Task 2: test\n\n- [ ] Complete regression coverage\n"
                    "- File: `tests/test_feature_flow.py`\n- Verifica: suite completa\n\n"
                    "## Rischi\n\n- Separazione sessioni tra artifact.\n"
                    "- Hash del target controllato prima dell'accettazione.\n"
                )
        if unit not in {"code", "validation.md"}:
            response = {"status": "updated", "artifact": target["path"]}
    else:
        response = {
            "status": "accepted",
            "reviewed_artifact": target["path"],
            "reviewed_hash": target["hash"],
            "findings": [],
        }
    return {
        "provider": "fake",
        "model": model,
        "effort": effort,
        "session_id": session_id or new_id,
        "response": response,
        "returncode": 0,
    }


def roadmap_excerpt(text: str, branch: str) -> str:
    chunks = re.split(r"(?m)(?=^#{1,3}\s+)", text)
    needles = {branch.lower(), branch.rsplit("/", 1)[-1].lower()}
    selected = [
        chunk
        for chunk in chunks
        if any(needle in chunk.lower() for needle in needles) or "[~]" in chunk
    ]
    return "\n".join(selected) if selected else text


def context_pack(
    root: Path,
    artifact: Path | None,
    role: str,
    round_number: int,
    target_hash: str | None,
    findings: list,
    base_commit: str | None = None,
) -> str:
    unit = artifact.name if artifact else "code"
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    config = load_config()
    file_budget = config["limits"]["context_file_max_chars"]
    evidence = {}

    def add_evidence(relative: str, content: str) -> None:
        if len(content) > file_budget:
            raise ValueError(
                f"context file budget exceeded: {relative} has {len(content)} chars, "
                f"limit {file_budget}"
            )
        evidence[relative] = content

    for relative in (
        "CLAUDE.md",
        "AGENTS.md",
        "specs/mission.md",
        "specs/tech-stack.md",
        "specs/roadmap.md",
    ):
        path = root / relative
        if path.is_file():
            content = path.read_text(errors="replace")
            add_evidence(
                relative,
                roadmap_excerpt(content, branch)
                if relative == "specs/roadmap.md"
                else content,
            )
    if unit == "plan.md":
        requirements = artifact.with_name("requirements.md")
        add_evidence(
            str(requirements.relative_to(root)), requirements.read_text(errors="replace")
        )
    if unit in {"code", "validation.md"}:
        feature_dir = root / "specs" / "features" / branch
        for name in ("requirements.md", "plan.md"):
            path = feature_dir / name
            add_evidence(str(path.relative_to(root)), path.read_text(errors="replace"))
    if unit == "code":
        target_path = "code"
        target_content = code_snapshot(root, base_commit)
    else:
        target_path = str(artifact.relative_to(root))
        target_content = artifact.read_text(errors="replace") if artifact.is_file() else None
        if unit == "validation.md":
            add_evidence("accepted-code.diff", code_snapshot(root, base_commit))
    if role == "author":
        output_schema = {"status": "updated", "artifact": target_path}
        if unit in {"code", "validation.md"}:
            output_schema["tests"] = ["command: result"]
    else:
        output_schema = {
            "status": "accepted | needs_changes | needs_user",
            "reviewed_artifact": target_path,
            "reviewed_hash": "sha256:<hash>",
            "findings": [],
        }
    payload = {
            "INSTRUCTIONS": (PROMPTS_DIR / f"{Path(unit).stem}-{role}.txt").read_text(),
            "CONTROL": {"role": role, "round": round_number},
            "CONTRACT": {
                "unit": unit,
                "max_reviews": review_limit(config, unit),
                "author_may_write": role == "author",
                "base_commit": base_commit,
            },
            "TARGET": {
                "path": target_path,
                "hash": target_hash,
                "content": target_content,
            },
            "EVIDENCE": evidence,
            "OPEN FINDINGS": findings,
            "OUTPUT SCHEMA": output_schema,
    }
    if artifact:
        payload["TEMPLATE"] = (TEMPLATES_DIR / artifact.name).read_text()
    packed = json.dumps(payload, separators=(",", ":"))
    total_budget = config["limits"]["context_max_chars"]
    if len(packed) > total_budget:
        raise ValueError(
            f"context budget exceeded: {len(packed)} chars, limit {total_budget}"
        )
    return packed


def portable_state_path(root: Path, branch: str) -> Path:
    return root / "specs" / "features" / branch / PORTABLE_STATE


def portable_state(state: dict) -> dict:
    snapshot = {
        key: json.loads(json.dumps(value))
        for key, value in state.items()
        if key in PORTABLE_STATE_FIELDS
    }
    if snapshot.get("phase") == "author_in_progress":
        snapshot["phase"] = "author_needed"
    pending = snapshot.get("pending_artifact_commit")
    if pending:
        snapshot["pending_artifact_commit"] = {
            key: value for key, value in pending.items() if key not in {"commit", "status"}
        }
        snapshot["pending_artifact_commit"]["status"] = "prepared"
    if snapshot.get("reopened_from"):
        snapshot["reopened_from"].pop("validation_run_id", None)
    resolution = next(
        (
            item
            for item in reversed(snapshot.get("resolutions", []))
            if item.get("id") == "commit_artifacts"
        ),
        None,
    )
    if snapshot.get("phase") == "artifact_decision" and (
        resolution or {}
    ).get("user_answer") == "commit":
        snapshot.update(status="accepted", phase="closed", findings=[])
        snapshot.pop("finding", None)
        snapshot.pop("resume_phase", None)
    return snapshot


def read_state(root: Path, branch: str, state_file: Path) -> dict:
    if state_file.is_file():
        return json.loads(state_file.read_text())
    portable = portable_state_path(root, branch)
    if not portable.is_file():
        return {}
    state = json.loads(portable.read_text())
    if (
        not isinstance(state, dict)
        or set(state) - PORTABLE_STATE_FIELDS
        or state.get("version") != 1
        or state.get("branch") != branch
        or state.get("unit") not in {"requirements.md", "plan.md", "code", "validation.md"}
        or state.get("status") not in {"running", "needs_user", "accepted"}
        or state.get("phase")
        not in {
            "author_needed",
            "review_needed",
            "stopped",
            "artifact_decision",
            "code_commit_decision",
            "closed",
        }
    ):
        raise ValueError("invalid portable workflow state")
    state.update(repo=str(root), author_session=None, reviewer_session=None)
    return state


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)
    if {"repo", "branch", "unit", "status", "phase"} <= set(value) and path == (
        state_dir_for(Path(value["repo"]), value["branch"]) / "state.json"
    ):
        portable = portable_state_path(Path(value["repo"]), value["branch"])
        portable.parent.mkdir(parents=True, exist_ok=True)
        portable_temporary = portable.with_suffix(".tmp")
        portable_temporary.write_text(json.dumps(portable_state(value), indent=2) + "\n")
        portable_temporary.replace(portable)


def record_event(state: dict, event: str, progress: bool = False, **details) -> None:
    payload = {
        "event": event,
        "at": datetime.now(timezone.utc).isoformat(),
        "unit": state.get("unit"),
        "run_id": state.get("run_id"),
        **details,
    }
    state.update(last_event=payload, updated_at=payload["at"])
    if progress:
        print(json.dumps(payload, separators=(",", ":")), file=sys.stderr, flush=True)


def active_run_dir(cwd: Path) -> Path:
    root = Path(git(cwd.resolve(), "rev-parse", "--show-toplevel")).resolve()
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    state = json.loads((state_dir_for(root, branch) / "state.json").read_text())
    if (
        state.get("repo") != str(root)
        or state.get("branch") != branch
        or state.get("status") != "running"
        or not state.get("run_id")
    ):
        raise ValueError("no active feature-flow run")
    run_dir = state_dir_for(root, branch) / "runs" / state["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def process_paths(cwd: Path, provider: str) -> tuple[Path, Path, str]:
    stem = f"raw-{uuid4().hex[:8]}-{provider}"
    run_dir = active_run_dir(cwd)
    return run_dir / f"{stem}.stdout", run_dir / f"{stem}.stderr", stem


def structured(value) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def prompt_role(prompt: str) -> str:
    try:
        return json.loads(prompt)["CONTROL"]["role"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return "reviewer"


def prompt_unit(prompt: str) -> str | None:
    try:
        return json.loads(prompt)["CONTRACT"]["unit"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def response_schema(prompt: str) -> dict:
    if prompt_role(prompt) == "author":
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {"type": "string", "const": "updated"},
                "artifact": {"type": "string"},
            },
            "required": ["status", "artifact"],
        }
        if prompt_unit(prompt) in {"code", "validation.md"}:
            schema["properties"]["tests"] = {
                "type": "array",
                "items": {"type": "string"},
            }
            schema["required"].append("tests")
        return schema
    finding = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "severity": {
                "type": "string",
                "enum": ["blocker", "critical", "major", "minor"],
            },
            "owner": {"type": "string", "enum": ["author", "reviewer", "user"]},
            "evidence": {"type": "string"},
            "issue": {"type": "string"},
            "required_change": {"type": "string"},
            "why": {"type": "string"},
        },
        "required": [
            "id",
            "severity",
            "owner",
            "evidence",
            "issue",
            "required_change",
            "why",
        ],
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "status": {
                "type": "string",
                "enum": ["accepted", "needs_changes", "needs_user"],
            },
            "reviewed_artifact": {"type": "string"},
            "reviewed_hash": {"type": "string"},
            "findings": {"type": "array", "items": finding},
        },
        "required": ["status", "reviewed_artifact", "reviewed_hash", "findings"],
    }


def normalized_process(
    provider: str,
    model: str,
    effort: str,
    process: subprocess.CompletedProcess,
    session_id: str | None,
    response: dict | None,
    stdout_path: Path,
    stderr_path: Path,
    extra_logs: dict | None = None,
) -> dict:
    logs = {"stdout": str(stdout_path), "stderr": str(stderr_path)}
    logs.update(extra_logs or {})
    ok = process.returncode == 0 and bool(session_id) and response is not None
    return {
        "ok": ok,
        "provider": provider,
        "model": model,
        "effort": effort,
        "session_id": session_id,
        "response": response,
        "returncode": process.returncode,
        "error": None if ok else ("process_failed" if process.returncode else "invalid_output"),
        "logs": logs,
    }


def provider_activity(chunk: str) -> dict:
    """Ultima attività leggibile e thinking tokens da un delta di JSONL del provider."""
    seen = {}
    for line in chunk.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if event.get("subtype") == "thinking_tokens":
            seen["thinking_tokens"] = event.get("estimated_tokens")
        elif event.get("type") == "item.completed" and isinstance(item, dict):
            text = item.get("text") or item.get("command") or ""
            seen["activity"] = f"{item.get('type', 'item')}: {text}".strip(": ")[:200]
        elif event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    hint = next(
                        (v for v in (block.get("input") or {}).values() if isinstance(v, str)),
                        "",
                    )
                    seen["activity"] = f"{block.get('name')}({hint})"[:200]
                elif block.get("type") == "text" and block.get("text"):
                    seen["activity"] = f"text: {block['text']}"[:200]
    return seen


def run_logged_process(
    command: list[str],
    cwd: Path,
    stdout_path: Path,
    stderr_path: Path,
    timeout_seconds: int,
    progress=None,
) -> tuple[subprocess.CompletedProcess, bool]:
    timed_out = False
    offset = 0
    with stdout_path.open("w") as stdout, stderr_path.open("w") as stderr:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            text=True,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + timeout_seconds
            while process.poll() is None:
                try:
                    process.wait(
                        timeout=min(PROGRESS_INTERVAL_SECONDS, max(0, deadline - time.monotonic()))
                    )
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
                    if progress:
                        with stdout_path.open("rb") as live:
                            live.seek(offset)
                            chunk = live.read()
                        chunk = chunk[: chunk.rfind(b"\n") + 1]
                        offset += len(chunk)
                        progress(**provider_activity(chunk.decode(errors="replace")))
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            timed_out = isinstance(error, subprocess.TimeoutExpired)
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            except ProcessLookupError:
                process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
    return (
        subprocess.CompletedProcess(
            command,
            process.returncode,
            stdout_path.read_text(errors="replace"),
            stderr_path.read_text(errors="replace"),
        ),
        timed_out,
    )


def run_consumer_checks(root: Path, unit: str, run_dir: Path) -> list[dict]:
    results = []
    for index, check in enumerate(consumer_checks(root, unit), 1):
        stem = re.sub(r"[^a-zA-Z0-9_.-]+", "-", check["name"]).strip("-") or "check"
        stdout = run_dir / f"check-{index:02d}-{stem}.stdout"
        stderr = run_dir / f"check-{index:02d}-{stem}.stderr"
        started = time.monotonic()
        process, timed_out = run_logged_process(
            check["command"], root, stdout, stderr, check["timeout_seconds"]
        )
        results.append(
            {
                "name": check["name"],
                "command": check["command"],
                "status": "passed" if process.returncode == 0 and not timed_out else "failed",
                "exit_code": process.returncode,
                "timed_out": timed_out,
                "duration_seconds": round(time.monotonic() - started, 3),
                "logs": {"stdout": str(stdout), "stderr": str(stderr)},
            }
        )
    return results


def timeout_process(
    provider: str,
    model: str,
    effort: str,
    process: subprocess.CompletedProcess,
    session_id: str | None,
    stdout_path: Path,
    stderr_path: Path,
    extra_logs: dict | None = None,
) -> dict:
    logs = {"stdout": str(stdout_path), "stderr": str(stderr_path)}
    logs.update(extra_logs or {})
    return {
        "ok": False,
        "provider": provider,
        "model": model,
        "effort": effort,
        "session_id": session_id,
        "response": None,
        "returncode": process.returncode,
        "error": "provider_timeout",
        "error_category": "timeout",
        "logs": logs,
    }


def run_claude(
    model: str,
    effort: str,
    prompt: str,
    cwd: Path,
    session_id: str | None = None,
    progress=None,
) -> dict:
    stdout_path, stderr_path, _ = process_paths(cwd, "claude")
    command = [
        "claude",
        "-p",
        "--safe-mode",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model,
        "--effort",
        effort,
        "--json-schema",
        json.dumps(response_schema(prompt), separators=(",", ":")),
    ]
    role = prompt_role(prompt)
    command += ["--permission-mode", "acceptEdits" if role == "author" else "plan"]
    if session_id:
        command += ["--resume", session_id]
    command.append(prompt)
    args = (command, cwd, stdout_path, stderr_path, load_config()["limits"]["provider_timeout_seconds"])
    process, timed_out = run_logged_process(*args, progress) if progress else run_logged_process(*args)
    if timed_out:
        return timeout_process(
            "claude", model, effort, process, session_id, stdout_path, stderr_path
        )
    result = {}
    for line in (process.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
    response = structured(result.get("structured_output"))
    if response is None:
        response = structured(result.get("result"))
    return normalized_process(
        "claude",
        model,
        effort,
        process,
        result.get("session_id") or session_id,
        response,
        stdout_path,
        stderr_path,
    )


def run_codex(
    model: str,
    effort: str,
    prompt: str,
    cwd: Path,
    sandbox: str,
    session_id: str | None = None,
    progress=None,
) -> dict:
    if sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
        raise ValueError(f"invalid Codex sandbox: {sandbox}")
    stdout_path, stderr_path, stem = process_paths(cwd, "codex")
    run_dir = stdout_path.parent
    schema_path = run_dir / f"{prompt_role(prompt)}-schema.json"
    write_json(schema_path, response_schema(prompt))
    response_path = run_dir / f"{stem}.response"
    common = [
        "--json",
        "--ignore-user-config",
        "--ignore-rules",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-c",
        'model_reasoning_summary="detailed"',
        "--output-schema",
        str(schema_path),
        "-o",
        str(response_path),
    ]
    if session_id:
        command = [
            "codex",
            "exec",
            "resume",
            *common,
            "-c",
            f'sandbox_mode="{sandbox}"',
            session_id,
            prompt,
        ]
    else:
        command = [
            "codex",
            "exec",
            *common,
            "--color",
            "never",
            "-s",
            sandbox,
            "-C",
            str(cwd),
            prompt,
        ]
    args = (command, cwd, stdout_path, stderr_path, load_config()["limits"]["provider_timeout_seconds"])
    process, timed_out = run_logged_process(*args, progress) if progress else run_logged_process(*args)
    if timed_out:
        return timeout_process(
            "codex",
            model,
            effort,
            process,
            session_id,
            stdout_path,
            stderr_path,
            {"response": str(response_path)},
        )
    thread_id = session_id
    for line in (process.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "thread.started" and event.get("thread_id"):
            thread_id = event["thread_id"]
    response = structured(response_path.read_text()) if response_path.is_file() else None
    return normalized_process(
        "codex",
        model,
        effort,
        process,
        thread_id,
        response,
        stdout_path,
        stderr_path,
        {"response": str(response_path)},
    )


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
    if category not in {"model_unavailable", "rate_limit", "provider_internal"}:
        history.append(
            {"role": role, "failed": failed, "status": "needs_user", "category": category}
        )
        append_fallback(ledger, role, failed, state, True, category)
        return False
    for transition in workflow_config(config, state["unit"]).get("fallbacks", []):
        trigger = transition["on"]
        if (
            trigger["role"],
            trigger["provider"],
            trigger["model"],
        ) != (role, failed["provider"], failed["model"]):
            continue
        if "to" not in transition:
            history.append(
                {"role": role, "failed": failed, "status": "needs_user", "category": category}
            )
            append_fallback(ledger, role, failed, state, True, category)
            return False
        author = dict(transition["to"]["author"])
        reviewer = dict(transition["to"]["reviewer"])
        if author["model"] == reviewer["model"] or transition["to"][role]["model"] == failed[
            "model"
        ]:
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
    return False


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


def resolve_finding(repo: Path, finding_id: str, answer: str) -> dict:
    answer = " ".join(answer.split())
    if not answer:
        raise ValueError("answer must not be empty")
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        raise ValueError("repository has no active feature workflow")
    root = Path(observed["repo"])
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        state = read_state(root, observed["branch"], state_file)
        if not state:
            raise ValueError("workflow state not found")
        finding = state.get("finding", {})
        if state.get("status") != "needs_user" or finding.get("id") != finding_id:
            raise ValueError(f"open finding not found: {finding_id}")
        is_manual_code_resolution = (
            not state.get("resume_phase")
            and state.get("unit") == "code"
            and answer == "modifica manuale"
        )
        if not state.get("resume_phase") and not is_manual_code_resolution:
            raise ValueError(f"finding cannot be resumed automatically: {finding_id}")
        if finding.get("choices") and answer not in finding["choices"]:
            raise ValueError(
                f"invalid answer for {finding_id}: choose one of {finding['choices']}"
            )
        resolved = dict(finding, user_answer=answer, status="resolved")
        if is_manual_code_resolution:
            previous_hash = state.get("target_hash")
            current_hash = code_hash(root, state["base_commit"])
            if current_hash == previous_hash:
                raise ValueError("manual resolution requires a changed code target")
            state.setdefault("resolutions", []).append(resolved)
            state.update(
                status="running",
                phase="review_needed",
                review_round=0,
                target_hash=current_hash,
                findings=[resolved],
            )
            state.pop("finding", None)
            write_json(state_file, state)

            ledger = root / "specs" / "features" / state["branch"] / "review-ledger.md"
            with ledger.open("a") as output:
                if ledger.stat().st_size:
                    output.write("\n")
                output.write(
                    "## code - manual resolution\n"
                    "artifact: code\n"
                    f"finding: {finding_id}\n"
                    f"answer: {answer}\n"
                    f"previous_hash: {previous_hash}\n"
                    f"target_hash: {current_hash}\n"
                    "status: review_reset\n"
                )
            return {
                "status": "resolved",
                "finding": finding_id,
                "next": {"action": "run"},
                "resume_command": f"feature-flow run --repo {root}",
            }
        state.setdefault("resolutions", []).append(resolved)
        state.update(
            status="running",
            phase=state.pop("resume_phase"),
            findings=[resolved],
        )
        state.pop("finding", None)
        write_json(state_file, state)

        ledger = root / "specs" / "features" / state["branch"] / "review-ledger.md"
        with ledger.open("a") as output:
            if ledger.stat().st_size:
                output.write("\n")
            unit = state["unit"]
            ledger_artifact = (
                "workflow-artifacts"
                if finding_id == "commit_artifacts"
                else "workflow-code-commit"
                if finding_id == "code_commit"
                else unit
            )
            output.write(
                f"## {unit} - resolution {finding_id}\n"
                f"artifact: {ledger_artifact}\n"
                f"finding: {finding_id}\n"
                f"answer: {answer}\n"
                "status: resolved\n"
            )
    return {
        "status": "resolved",
        "finding": finding_id,
        "next": {"action": "run"},
        "resume_command": f"feature-flow run --repo {root}",
    }


def retry_provider(repo: Path, primary: bool = False, reason: str = "manual retry") -> dict:
    reason = " ".join(reason.split())
    if not reason:
        raise ValueError("retry reason must not be empty")
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        raise ValueError("repository has no active feature workflow")
    root = Path(observed["repo"])
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        state = read_state(root, observed["branch"], state_file)
        if not state:
            raise ValueError("workflow state not found")
        error = state.get("provider_error")
        if state.get("status") != "needs_user" or not error:
            raise ValueError("workflow is not waiting for a provider retry")
        unit = state["unit"]
        feature_dir = root / "specs" / "features" / state["branch"]
        current_hash = (
            code_hash(root, state["base_commit"])
            if unit == "code"
            else sha256(feature_dir / unit) if (feature_dir / unit).is_file() else None
        )
        if current_hash != state.get("target_hash"):
            raise ValueError("target changed since provider failure")

        retry_id = uuid4().hex[:12]
        backup_dir = state_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        write_json(backup_dir / f"retry-{retry_id}.json", state)

        if primary:
            workflow = workflow_config(load_config(), unit)
            for role in ROLES:
                route = dict(workflow[role])
                if route_identity(route) != route_identity(state[f"{role}_route"]):
                    state[f"{role}_session"] = None
                state[f"{role}_route"] = route
                state[f"{role}_model"] = route["model"]
        validate_runtime_pair(state)
        role = error["role"]
        retry = {
            "id": retry_id,
            "role": role,
            "category": error["category"],
            "provider": state[f"{role}_route"]["provider"],
            "model": state[f"{role}_route"]["model"],
            "routing": "primary" if primary else "current",
            "reason": reason,
        }
        state.setdefault("retries", []).append(retry)
        state.update(status="running", phase=f"{role}_needed")
        state.pop("finding", None)
        state.pop("resume_phase", None)
        state.pop("provider_error", None)
        write_json(state_file, state)

        ledger = feature_dir / "review-ledger.md"
        with ledger.open("a") as output:
            if ledger.stat().st_size:
                output.write("\n")
            output.write(
                f"## {unit} - retry {len(state['retries'])}\n"
                f"artifact: {unit}\n"
                f"retry_id: {retry_id}\n"
                f"role: {role}\n"
                f"error_category: {retry['category']}\n"
                f"provider: {retry['provider']}\n"
                f"model: {retry['model']}\n"
                f"routing: {retry['routing']}\n"
                f"reason: {reason}\n"
                "status: retry\n"
            )
    return {
        "status": "retry_ready",
        "unit": unit,
        "role": role,
        "target_hash": current_hash,
        "backup": str(backup_dir / f"retry-{retry_id}.json"),
        "next": {"action": "run"},
    }


def commit_pending_artifacts(repo: Path) -> dict:
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        raise ValueError("repository has no active feature workflow")
    root = Path(observed["repo"])
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        state = read_state(root, observed["branch"], state_file)
        if not state:
            raise ValueError("workflow state not found")
        finding = state.get("finding", {})
        if (
            state.get("unit") != "validation.md"
            or state.get("status") != "needs_user"
            or finding.get("id") == "commit_artifacts"
        ):
            raise ValueError("validation is not pending user verification")
        feature_dir = root / "specs" / "features" / state["branch"]
        validation = feature_dir / "validation.md"
        validation_hash = sha256(validation) if validation.is_file() else None
        current_code_hash = code_hash(root, state["base_commit"])
        if validation_hash != state.get("target_hash"):
            raise ValueError("validation changed since the pending decision")
        if current_code_hash != state.get("accepted_code_hash"):
            raise ValueError("accepted code changed before the pending commit")

        open_items = sorted(
            item.get("id", "unknown") for item in state.get("findings", [finding])
        )
        pending = state.get("pending_artifact_commit")
        fingerprint = {
            "validation_hash": validation_hash,
            "code_hash": current_code_hash,
            "open_items": open_items,
        }
        if pending and any(pending.get(key) != value for key, value in fingerprint.items()):
            raise ValueError("pending artifact commit target changed")
        if pending and pending.get("status") == "committed":
            return {
                "status": "pending_committed",
                "commit": pending["commit"],
                "finding": finding.get("id"),
                "next": {"action": "resolve"},
            }
        if not pending:
            pending = {
                "id": uuid4().hex[:12],
                **fingerprint,
                "status": "prepared",
            }
            state["pending_artifact_commit"] = pending
            write_json(state_file, state)

        ledger = feature_dir / "review-ledger.md"
        marker = f"pending_commit_id: {pending['id']}"
        relative_ledger = str(ledger.relative_to(root))
        committed = git(
            root, "log", "-1", "--format=%H", "-S", marker, "--", relative_ledger
        )
        if committed:
            artifact_commit = committed
        else:
            if marker not in ledger.read_text(errors="replace"):
                with ledger.open("a") as output:
                    output.write(
                        f"\n## validation.md - pending artifact commit\n"
                        "artifact: validation.md\n"
                        f"pending_commit_id: {pending['id']}\n"
                        f"validation_hash: {validation_hash}\n"
                        f"code_hash: {current_code_hash}\n"
                        f"open_items: {','.join(open_items)}\n"
                        "status: pending\n"
                    )
            artifact_commit = commit_artifacts(root, state["branch"])
        pending.update(status="committed", commit=artifact_commit)
        write_json(state_file, state)
    return {
        "status": "pending_committed",
        "commit": artifact_commit,
        "finding": finding.get("id"),
        "next": {"action": "resolve"},
    }


def reopen_code(repo: Path, finding_id: str) -> dict:
    observed = inspect_repo(repo)
    if observed["state"] != "needs_user":
        raise ValueError("validation is not waiting for a user decision")
    root = Path(observed["repo"])
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        previous = read_state(root, observed["branch"], state_file)
        if not previous:
            raise ValueError("workflow state not found")
        if previous.get("unit") != "validation.md":
            raise ValueError("only validation findings can reopen code")
        findings = previous.get("findings", [])
        finding = next((item for item in findings if item.get("id") == finding_id), None)
        if finding is None:
            raise ValueError(f"validation finding not found: {finding_id}")
        base_commit = previous["base_commit"]
        target_hash = code_hash(root, base_commit)
        if target_hash != previous.get("accepted_code_hash"):
            raise ValueError("accepted code changed before reopen")

        reopen_id = uuid4().hex[:12]
        backup_dir = state_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        write_json(backup_dir / f"reopen-{reopen_id}.json", previous)
        workflow = workflow_config(load_config(), "code")
        reopened_finding = {
            **finding,
            "owner": "author",
            "origin": "validation.md",
            "original_owner": finding.get("owner"),
        }
        state = {
            "version": 1,
            "repo": str(root),
            "branch": previous["branch"],
            "unit": "code",
            "status": "running",
            "phase": "author_needed",
            "review_round": 0,
            "target_hash": target_hash,
            "author_model": workflow["author"]["model"],
            "reviewer_model": workflow["reviewer"]["model"],
            "author_route": dict(workflow["author"]),
            "reviewer_route": dict(workflow["reviewer"]),
            "author_session": None,
            "reviewer_session": None,
            "findings": [reopened_finding],
            "fallbacks": [],
            "base_commit": base_commit,
            "tests": [],
            "verified_checks": [],
            "reopened_from": {
                "id": reopen_id,
                "unit": "validation.md",
                "finding": finding_id,
                "validation_run_id": previous.get("run_id"),
            },
        }
        write_json(state_file, state)
        ledger = root / "specs" / "features" / state["branch"] / "review-ledger.md"
        with ledger.open("a") as output:
            output.write(
                f"\n## validation.md - reopen {finding_id}\n"
                "artifact: validation.md\n"
                f"reopen_id: {reopen_id}\n"
                f"finding: {finding_id}\n"
                f"code_hash: {target_hash}\n"
                "reopened_unit: code\n"
                "status: invalidated\n"
            )
    return {
        "status": "reopened",
        "unit": "code",
        "finding": finding_id,
        "target_hash": target_hash,
        "backup": str(backup_dir / f"reopen-{reopen_id}.json"),
        "next": {"action": "run"},
    }


def reopen_requirements(repo: Path, reason: str) -> dict:
    reason = " ".join(reason.split())
    if not reason:
        raise ValueError("reopen requirements requires a reason")
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        raise ValueError("repository has no active feature workflow")
    root = Path(observed["repo"])
    branch = observed["branch"]
    feature_dir = root / "specs" / "features" / branch
    ledger = feature_dir / "review-ledger.md"
    requirements = feature_dir / "requirements.md"
    requirements_hash = sha256(requirements) if requirements.is_file() else None
    if not requirements_hash or not (
        ledger_field(ledger, requirements, "status") == "accepted"
        and ledger_field(ledger, requirements, "open_items") == "none"
    ):
        raise ValueError("requirements are not accepted")
    state_dir = Path(observed["state_dir"])
    state_file = state_dir / "state.json"
    with workflow_lock(state_dir):
        previous = read_state(root, branch, state_file)
        reopen_id = uuid4().hex[:12]
        backup_dir = state_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        write_json(backup_dir / f"reopen-{reopen_id}.json", previous)
        workflow = workflow_config(load_config(), "requirements.md")
        state = {
            "version": 1,
            "repo": str(root),
            "branch": branch,
            "unit": "requirements.md",
            "status": "running",
            "phase": "author_needed",
            "review_round": 0,
            "target_hash": requirements_hash,
            "author_model": workflow["author"]["model"],
            "reviewer_model": workflow["reviewer"]["model"],
            "author_route": dict(workflow["author"]),
            "reviewer_route": dict(workflow["reviewer"]),
            "author_session": None,
            "reviewer_session": None,
            "findings": [
                {
                    "id": "requirements_reopen",
                    "owner": "author",
                    "issue": reason,
                    "origin": "requirements.md",
                }
            ],
            "fallbacks": [],
            "reopened_from": {"id": reopen_id, "unit": "requirements.md", "reason": reason},
        }
        write_json(state_file, state)
        with ledger.open("a") as output:
            for artifact in ("requirements.md", "plan.md", "code"):
                output.write(
                    f"\n## {artifact} - reopen requirements\n"
                    f"artifact: {artifact}\n"
                    f"reopen_id: {reopen_id}\n"
                    f"reason: {reason}\n"
                    "status: invalidated\n"
                )
    return {
        "status": "reopened",
        "unit": "requirements.md",
        "reason": reason,
        "backup": str(backup_dir / f"reopen-{reopen_id}.json"),
        "next": {"action": "run"},
    }


def start_feature(repo: Path, task_id: str, branch: str) -> dict:
    root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    current_branch = git(root, "symbolic-ref", "--short", "HEAD")
    if current_branch not in MAIN_BRANCHES:
        raise ValueError("feature start requires main or master")
    if git(root, "status", "--porcelain"):
        raise ValueError("feature start requires a clean working tree")
    task_id = task_id.strip()
    branch = git(root, "check-ref-format", "--branch", branch.strip())
    if not task_id:
        raise ValueError("task id must not be empty")
    try:
        git(root, "show-ref", "--verify", f"refs/heads/{branch}")
    except ValueError:
        pass
    else:
        raise ValueError(f"branch already exists: {branch}")

    roadmap = root / "specs" / "roadmap.md"
    summary = roadmap_summary(roadmap)
    matches = [task for task in summary["tasks"] if task["id"] == task_id]
    if len(matches) != 1:
        raise ValueError(f"roadmap task must exist exactly once: {task_id}")
    task = matches[0]
    if task["status"] != "open":
        raise ValueError(f"roadmap task is not open: {task_id}")
    active = [task["id"] for task in summary["tasks"] if task["status"] == "active"]
    if active:
        raise ValueError("roadmap already has active task: " + ",".join(active))
    if task["branch"] and task["branch"] != branch:
        raise ValueError(f"roadmap task already declares branch: {task['branch']}")

    feature_dir = root / "specs" / "features" / branch
    if feature_dir.exists():
        raise ValueError(f"feature directory already exists: {feature_dir.relative_to(root)}")
    text = roadmap.read_text(errors="replace")
    headings = list(
        re.finditer(r"(?m)^##\s+Fase\s+(\S+)(?:\s+[—–-]\s*.*?)?\s*$", text)
    )
    heading_index = next(index for index, match in enumerate(headings) if match.group(1) == task_id)
    section_end = headings[heading_index + 1].start() if heading_index + 1 < len(headings) else len(text)
    status = re.search(
        r"(?mi)^>\s*\*\*Stato\*\*:\s*`?\[([ xX~])\]`?.*$",
        text[headings[heading_index].end() : section_end],
    )
    if not status:
        raise ValueError(f"roadmap task has no status line: {task_id}")
    status_start = headings[heading_index].end() + status.start()
    status_end = headings[heading_index].end() + status.end()
    updated = (
        text[:status_start]
        + f"> **Stato**: `[~]` in corso → branch `{branch}`"
        + text[status_end:]
    )

    git(root, "checkout", "-b", branch)
    feature_dir.mkdir(parents=True)
    roadmap.write_text(updated)
    return {
        "status": "started",
        "task": task_id,
        "branch": branch,
        "feature_dir": str(feature_dir.relative_to(root)),
        "next": {"action": "run"},
    }


def bootstrap_prompt(root: Path, artifact: Path) -> str:
    sources = [name for name in ("CLAUDE.md", "README.md") if (root / name).is_file()]
    return (
        f"Sei l'autore di {artifact.relative_to(root)}. Leggi prima "
        f"{', '.join(sources) if sources else 'la repository'} per ricavare solo fatti verificabili. "
        f"Crea una bozza concisa in {artifact.relative_to(root)} e non modificare altri file. "
        "Non scegliere funzionalita o task di roadmap."
    )


def bootstrap_project(repo: Path, approve: bool = False, provider=None) -> dict:
    root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel")).resolve()
    specs = root / "specs"
    specs.mkdir(exist_ok=True)
    (specs / "features").mkdir(exist_ok=True)
    roadmap = specs / "roadmap.md"
    if not roadmap.exists():
        roadmap.write_text(
            "# Roadmap\n\n<!-- Compila questo file insieme all'utente. "
            "Il tool non sceglie cosa implementare. -->\n"
        )
    state_path = root / BOOTSTRAP_STATE
    state = json.loads(state_path.read_text()) if state_path.is_file() else {}
    pending = state.get("pending")
    if approve:
        if pending not in {"mission.md", "tech-stack.md"}:
            raise ValueError("no bootstrap draft awaiting approval")
        if not (specs / pending).is_file():
            raise ValueError(f"missing draft: specs/{pending}")
        state_path.unlink()
        return {"status": "approved", "artifact": f"specs/{pending}", "next": {"action": "bootstrap"}}
    if pending:
        return {
            "status": "needs_user",
            "artifact": f"specs/{pending}",
            "question": f"Approvi la bozza di specs/{pending}?",
            "approve_command": f"feature-flow bootstrap --approve --repo {root}",
        }
    for name in ("mission.md", "tech-stack.md"):
        artifact = specs / name
        if artifact.is_file():
            continue
        prompt = bootstrap_prompt(root, artifact)
        if provider is None:
            result = subprocess.run(
                ["claude", "-p", "--safe-mode", "--permission-mode", "acceptEdits", "--model", "claude-sonnet-5", prompt],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                raise ValueError(result.stderr.strip() or "Claude bootstrap failed")
        else:
            provider(artifact, prompt)
        if not artifact.is_file():
            raise ValueError(f"Claude did not create specs/{name}")
        write_json(state_path, {"pending": name})
        return {
            "status": "needs_user",
            "artifact": f"specs/{name}",
            "question": f"Approvi la bozza di specs/{name}?",
            "approve_command": f"feature-flow bootstrap --approve --repo {root}",
        }
    return {"status": "ready", "next": {"action": "start"}}


def run_artifact(
    repo: Path,
    unit: str,
    provider=None,
    progress: bool = False,
    commit_policy: str = "ask",
) -> dict:
    observed = inspect_repo(repo, unit)
    if observed["state"] in {"idle", "corrupt"}:
        return {"status": observed["state"], "next": observed["next"]}
    if observed["state"] == f"{Path(unit).stem}_accepted":
        state_dir = Path(observed["state_dir"])
        state_file = state_dir / "state.json"
        pending = False
        state = read_state(Path(observed["repo"]), observed["branch"], state_file)
        if state:
            pending = bool(state.get("pending_review") and state.get("unit") == unit)
            if not pending and state.get("status") == "accepted" and state.get(
                "target_hash"
            ) == observed["artifact"]["hash"]:
                return public_state(state, state_dir)
        if not pending:
            return {
                "status": "accepted",
                "unit": unit,
                "review_round": 0,
                "target_hash": observed["artifact"]["hash"],
                "state_dir": observed["state_dir"],
                "run_id": None,
            }

    root = Path(observed["repo"])
    branch = observed["branch"]
    state_dir = Path(observed["state_dir"])
    artifact = None if unit == "code" else root / observed["artifact"]["path"]
    ledger = root / "specs" / "features" / branch / "review-ledger.md"
    config = load_config()
    workflow = workflow_config(config, unit)
    with workflow_lock(state_dir):
        state_file = state_dir / "state.json"
        state = read_state(root, branch, state_file)
        if (state.get("repo"), state.get("branch"), state.get("unit")) != (
            str(root),
            branch,
            unit,
        ):
            base_commit = observed.get("base_commit")
            initial_hash = (
                code_hash(root, base_commit)
                if unit == "code"
                else sha256(artifact) if artifact.is_file() else None
            )
            initial_ready = bool(initial_hash) if unit == "code" else artifact_ready(artifact)
            if unit == "validation.md" and ledger_field(
                ledger, artifact, "status"
            ) == "invalidated":
                initial_ready = False
            state = {
                "version": 1,
                "repo": str(root),
                "branch": branch,
                "unit": unit,
                "status": "running",
                "phase": (
                    "author_needed"
                    if unit == "code"
                    else "review_needed" if initial_ready else "author_needed"
                ),
                "review_round": 0,
                "target_hash": initial_hash,
                "author_model": workflow["author"]["model"],
                "reviewer_model": workflow["reviewer"]["model"],
                "author_route": dict(workflow["author"]),
                "reviewer_route": dict(workflow["reviewer"]),
                "author_session": None,
                "reviewer_session": None,
                "findings": [],
                "fallbacks": [],
            }
            if unit in {"code", "validation.md"}:
                state.update(base_commit=base_commit, tests=[], verified_checks=[])
            if unit == "validation.md":
                state["accepted_code_hash"] = observed["code_hash"]
        state.setdefault("author_route", dict(workflow["author"]))
        state.setdefault("reviewer_route", dict(workflow["reviewer"]))
        state.setdefault("fallbacks", [])
        validate_runtime_pair(state)
        current_hash = lambda: (
            code_hash(root, state["base_commit"])
            if unit == "code"
            else sha256(artifact) if artifact.is_file() else None
        )

        def apply_commit_policy() -> None:
            if (
                commit_policy != "auto"
                or state.get("status") != "needs_user"
                or state.get("finding", {}).get("id")
                not in {"code_commit", "commit_artifacts"}
                or state.get("resume_phase")
                not in {"code_commit_decision", "artifact_decision"}
            ):
                return
            authorize_commit(state, ledger, state["finding"])
            state.update(status="running", phase=state.pop("resume_phase"))
            state.pop("finding", None)
            write_json(state_file, state)

        if state.get("phase") == "author_in_progress":
            if current_hash() != state.get("author_start_hash"):
                needs_user(
                    state,
                    {
                        "id": "orphan_author_changes",
                        "question": "L'autore interrotto ha lasciato modifiche: ispezionale prima di riprovare",
                        "choices": ["retry author"],
                    },
                    "author_needed",
                )
                write_json(state_file, state)
                return public_state(state, state_dir)
            state["phase"] = "author_needed"
            state.pop("author_start_hash", None)
            write_json(state_file, state)
        recovered_review = False
        if state.get("pending_review"):
            finalize_pending_review(
                state, root, branch, ledger, config, current_hash
            )
            write_json(state_file, state)
            recovered_review = True
        apply_commit_policy()
        if state["status"] == "needs_user":
            return public_state(state, state_dir)
        if state["status"] == "accepted" and state.get("target_hash") == current_hash():
            return public_state(state, state_dir)

        state["status"] = "running"
        if not recovered_review:
            state["run_id"] = uuid4().hex[:12]
        state["started_at"] = datetime.now(timezone.utc).isoformat()
        record_event(state, "run_started", progress)
        run_dir = state_dir / "runs" / state["run_id"]
        run_dir.mkdir(parents=True, exist_ok=recovered_review)
        write_json(state_file, state)
        calls = 0
        stale_changes = 0

        while state["status"] == "running":
            if state["phase"] == "code_commit_decision":
                resolution = next(
                    (
                        item
                        for item in reversed(state.get("resolutions", []))
                        if item.get("id") == "code_commit"
                    ),
                    None,
                )
                answer = (resolution or {}).get("user_answer", "").strip().lower()
                if answer == "commit":
                    try:
                        state["result_commit"] = commit_code(root, branch, state["base_commit"])
                    except ValueError:
                        needs_user(
                            state,
                            {
                                "id": "code_commit",
                                "question": "Commit del codice fallito",
                                "choices": ["commit", "leave uncommitted"],
                            },
                            "code_commit_decision",
                        )
                        write_json(state_file, state)
                        break
                    state["code_commit"] = {"status": "committed", "commit": state["result_commit"]}
                elif answer == "leave uncommitted":
                    state["code_commit"] = {"status": "skipped"}
                else:
                    needs_user(
                        state,
                        {
                            "id": "code_commit",
                            "question": "Rispondi con commit oppure leave uncommitted",
                            "choices": ["commit", "leave uncommitted"],
                        },
                        "code_commit_decision",
                    )
                    write_json(state_file, state)
                    break
                state.update(status="accepted", phase="closed", findings=[])
                write_json(state_file, state)
                break

            if state["phase"] == "artifact_decision":
                resolution = next(
                    (
                        item
                        for item in reversed(state.get("resolutions", []))
                        if item.get("id") == "commit_artifacts"
                    ),
                    None,
                )
                answer = (resolution or {}).get("user_answer", "").strip().lower()
                if answer == "commit":
                    try:
                        artifact_commit = commit_artifacts(root, branch)
                    except ValueError:
                        needs_user(
                            state,
                            {
                                "id": "artifact_commit_failed",
                                "question": "Commit degli artifact fallito",
                            },
                        )
                        write_json(state_file, state)
                        break
                    state["artifact_commit"] = {
                        "status": "committed",
                        "commit": artifact_commit,
                    }
                elif answer == "leave uncommitted":
                    state["artifact_commit"] = {"status": "skipped"}
                else:
                    needs_user(
                        state,
                        {
                            "id": "commit_artifacts",
                            "question": "Rispondi con commit oppure leave uncommitted",
                            "choices": ["commit", "leave uncommitted"],
                        },
                        "artifact_decision",
                    )
                    write_json(state_file, state)
                    break
                state.update(status="accepted", phase="closed", findings=[])
                write_json(state_file, state)
                break

            if state["phase"] == "author_needed":
                validate_runtime_pair(state)
                open_findings = state.get("findings", [])
                state.update(
                    phase="author_in_progress",
                    author_start_hash=current_hash(),
                )
                write_json(state_file, state)
                calls += 1
                prompt = context_pack(
                    root,
                    artifact,
                    "author",
                    state["review_round"],
                    state.get("target_hash"),
                    state.get("findings", []),
                    state.get("base_commit"),
                )
                record_event(
                    state,
                    "context_ready",
                    progress,
                    role="author",
                    chars=len(prompt),
                    estimated_tokens=(len(prompt) + 3) // 4,
                )
                record_event(
                    state,
                    "provider_started",
                    progress,
                    role="author",
                    provider=state["author_route"]["provider"],
                    model=state["author_route"]["model"],
                )
                write_json(state_file, state)

                def author_progress(**activity):
                    record_event(state, "provider_progress", progress, role="author", **activity)
                    write_json(state_file, state)

                try:
                    result = call_provider(
                        provider,
                        state["author_route"],
                        prompt,
                        root,
                        state.get("author_session"),
                        run_dir / f"{calls:02d}-author.json",
                        author_progress if progress else None,
                    )
                except ProviderFailure as error:
                    record_event(
                        state,
                        "provider_failed",
                        progress,
                        role="author",
                        category=error.category,
                    )
                    if current_hash() != state.get("author_start_hash"):
                        needs_user(
                            state,
                            {
                                "id": "orphan_author_changes",
                                "question": "L'autore fallito ha lasciato modifiche: ispezionale prima di riprovare",
                                "choices": ["retry author"],
                            },
                            "author_needed",
                        )
                        write_json(state_file, state)
                        break
                    state["phase"] = "author_needed"
                    state.pop("author_start_hash", None)
                    if apply_fallback(state, "author", config, ledger, error.category):
                        write_json(state_file, state)
                        continue
                    state["provider_error"] = {
                        "role": "author",
                        "category": error.category,
                    }
                    needs_user(
                        state,
                        {
                            "id": f"author_provider_{error.category}",
                            "question": f"Provider autore fermato: {error.category}",
                        },
                    )
                    write_json(state_file, state)
                    break
                record_event(state, "provider_finished", progress, role="author")
                state["author_session"] = result["session_id"]
                if unit == "validation.md" and code_hash(
                    root, state["base_commit"]
                ) != state["accepted_code_hash"]:
                    needs_user(
                        state,
                        {"id": "e2e_code_changed", "question": "Il runner E2E ha modificato il codice"},
                    )
                    write_json(state_file, state)
                    break
                new_hash = current_hash()
                if not new_hash or (unit != "code" and not artifact_ready(artifact)):
                    needs_user(
                        state,
                        {"id": "author_output", "question": f"{unit} non valido"},
                        "author_needed",
                    )
                    write_json(state_file, state)
                    break
                if open_findings:
                    append_author_response(ledger, open_findings)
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
                        write_json(state_file, state)
                        break
                    state["tests"] = state.get("tests", []) + tests
                    checks = run_consumer_checks(root, unit, run_dir)
                    state["verified_checks"] = state.get("verified_checks", []) + checks
                    failed = [check for check in checks if check["status"] != "passed"]
                    if failed:
                        needs_user(
                            state,
                            {
                                "id": "consumer_check_failed",
                                "question": "Check consumer falliti: "
                                + ", ".join(check["name"] for check in failed),
                            },
                            "author_needed",
                        )
                        write_json(state_file, state)
                        break
                    if unit == "validation.md" and code_hash(
                        root, state["base_commit"]
                    ) != state["accepted_code_hash"]:
                        needs_user(
                            state,
                            {
                                "id": "consumer_check_changed_code",
                                "question": "Un check validation ha modificato il codice",
                            },
                        )
                        write_json(state_file, state)
                        break
                state.update(
                    target_hash=new_hash,
                    target_author_provider=state["author_route"]["provider"],
                    target_author_model=state["author_route"]["model"],
                    target_author_session=state["author_session"],
                    phase="review_needed",
                    findings=[],
                )
                state.pop("author_start_hash", None)
                write_json(state_file, state)
                continue

            limit = review_limit(config, unit)
            if state["review_round"] >= limit:
                needs_user(
                    state,
                    {
                        "id": "review_limit",
                        "question": f"Limite di {limit} review raggiunto senza accettazione",
                        "choices": ["modifica manuale", "ferma workflow"],
                    },
                )
                write_json(state_file, state)
                break

            validate_runtime_pair(state)
            reviewed_hash = current_hash()
            state["target_hash"] = reviewed_hash
            calls += 1
            prompt = context_pack(
                root,
                artifact,
                "reviewer",
                state["review_round"] + 1,
                reviewed_hash,
                state.get("findings", []) + state.get("resolutions", []),
                state.get("base_commit"),
            )
            record_event(
                state,
                "context_ready",
                progress,
                role="reviewer",
                chars=len(prompt),
                estimated_tokens=(len(prompt) + 3) // 4,
            )
            record_event(
                state,
                "provider_started",
                progress,
                role="reviewer",
                provider=state["reviewer_route"]["provider"],
                model=state["reviewer_route"]["model"],
            )
            write_json(state_file, state)

            def reviewer_progress(**activity):
                record_event(state, "provider_progress", progress, role="reviewer", **activity)
                write_json(state_file, state)

            try:
                result = call_provider(
                    provider,
                    state["reviewer_route"],
                    prompt,
                    root,
                    state.get("reviewer_session"),
                    run_dir / f"{calls:02d}-reviewer.json",
                    reviewer_progress if progress else None,
                )
            except ProviderFailure as error:
                record_event(
                    state,
                    "provider_failed",
                    progress,
                    role="reviewer",
                    category=error.category,
                )
                if apply_fallback(state, "reviewer", config, ledger, error.category):
                    write_json(state_file, state)
                    continue
                state["provider_error"] = {
                    "role": "reviewer",
                    "category": error.category,
                }
                needs_user(
                    state,
                    {
                        "id": f"reviewer_provider_{error.category}",
                        "question": f"Provider reviewer fermato: {error.category}",
                    },
                )
                write_json(state_file, state)
                break
            record_event(state, "provider_finished", progress, role="reviewer")
            state["reviewer_session"] = result["session_id"]
            validate_runtime_pair(state)
            if unit == "validation.md" and code_hash(
                root, state["base_commit"]
            ) != state["accepted_code_hash"]:
                needs_user(
                    state,
                    {"id": "e2e_code_changed", "question": "Il codice e cambiato durante E2E"},
                )
                write_json(state_file, state)
                break
            if current_hash() != reviewed_hash:
                stale_changes += 1
                limit = review_limit(config, unit)
                if stale_changes >= limit:
                    needs_user(
                        state,
                        {"id": "stale_hash", "question": f"Artifact cambiato durante {limit} review"},
                    )
                    write_json(state_file, state)
                    break
                state["target_hash"] = current_hash()
                write_json(state_file, state)
                continue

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
                write_json(state_file, state)
                break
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
            write_json(state_file, state)
            finalize_pending_review(
                state, root, branch, ledger, config, current_hash
            )
            apply_commit_policy()
            write_json(state_file, state)
            if state["status"] != "running":
                break

        record_event(state, "run_finished", progress, status=state["status"])
        write_json(state_file, state)
        return public_state(state, state_dir)


def run_requirements(repo: Path, provider=None, progress: bool = False) -> dict:
    return run_artifact(repo, "requirements.md", provider, progress)


def run_docs(
    repo: Path, provider=None, progress: bool = False, commit_policy: str = "ask"
) -> dict:
    observed = inspect_repo(repo)
    if observed["state"] in {"idle", "corrupt"}:
        return {"status": observed["state"], "next": observed["next"]}
    return run_artifact(
        repo, Path(observed["artifact"]["path"]).name, provider, progress, commit_policy
    )


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="feature-flow")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("status", "run"):
        command = commands.add_parser(name)
        command.add_argument("--repo", required=True, type=Path)
        if name == "run":
            command.add_argument("--dry-run", action="store_true")
            command.add_argument("--fake", action="store_true")
            command.add_argument("--commit", choices=("ask", "auto"), default="ask")
    resolve = commands.add_parser("resolve")
    resolve.add_argument("finding")
    resolve.add_argument("--answer", required=True)
    resolve.add_argument("--repo", type=Path, default=Path("."))
    retry = commands.add_parser("retry")
    retry.add_argument("--repo", type=Path, default=Path("."))
    retry.add_argument("--primary", action="store_true")
    retry.add_argument("--reason", default="manual retry")
    reopen = commands.add_parser("reopen")
    reopen.add_argument("unit", choices=["code", "requirements"])
    reopen.add_argument("--finding")
    reopen.add_argument("--reason")
    reopen.add_argument("--repo", type=Path, default=Path("."))
    commit = commands.add_parser("commit-artifacts")
    commit.add_argument("--pending", action="store_true", required=True)
    commit.add_argument("--repo", type=Path, default=Path("."))
    start = commands.add_parser("start")
    start.add_argument("--task", required=True)
    start.add_argument("--branch", required=True)
    start.add_argument("--repo", type=Path, default=Path("."))
    bootstrap = commands.add_parser("bootstrap")
    bootstrap.add_argument("--repo", required=True, type=Path)
    bootstrap.add_argument("--approve", action="store_true")
    validate = commands.add_parser("validate-config")
    validate.add_argument("--config", type=Path, default=CONFIG_PATH)
    return cli


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "validate-config":
            config = load_config(args.config)
            result = {
                "status": "valid",
                "config": str(args.config.resolve()),
                "version": config["version"],
                "workflows": list(WORKFLOW_NAMES),
            }
        elif args.command == "resolve":
            result = resolve_finding(args.repo, args.finding, args.answer)
        elif args.command == "retry":
            result = retry_provider(args.repo, args.primary, args.reason)
        elif args.command == "reopen":
            if args.unit == "code":
                if not args.finding:
                    raise ValueError("reopen code requires --finding")
                result = reopen_code(args.repo, args.finding)
            else:
                result = reopen_requirements(args.repo, args.reason or "")
        elif args.command == "commit-artifacts":
            result = commit_pending_artifacts(args.repo)
        elif args.command == "start":
            result = start_feature(args.repo, args.task, args.branch)
        elif args.command == "bootstrap":
            result = bootstrap_project(args.repo, args.approve)
        elif args.command == "run" and not args.dry_run:
            result = run_docs(
                args.repo,
                run_fake if args.fake else None,
                progress=True,
                commit_policy=args.commit,
            )
        else:
            result = inspect_repo(args.repo)
        if args.command == "run":
            result["dry_run"] = args.dry_run
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "error", "error": str(error)}, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    sys.exit(main())
