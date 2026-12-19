from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .config import load_config, review_limit
from .constants import PROMPTS_DIR, TEMPLATES_DIR
from .gitops import code_snapshot, git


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
    accepted_code_budget = config["limits"]["accepted_code_max_chars"]
    evidence = {}

    def add_evidence(relative: str, content: str, max_chars: int = file_budget) -> None:
        if len(content) > max_chars:
            raise ValueError(
                f"context file budget exceeded: {relative} has {len(content)} chars, "
                f"limit {max_chars}"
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
            add_evidence(
                "accepted-code.diff",
                code_snapshot(root, base_commit),
                accepted_code_budget,
            )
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
