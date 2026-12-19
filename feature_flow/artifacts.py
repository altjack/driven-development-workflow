from __future__ import annotations

import re
from pathlib import Path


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
