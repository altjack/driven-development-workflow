from __future__ import annotations

import re
import time
from pathlib import Path

from .process import run_logged


def run_checks(root: Path, checks: list[dict], run_dir: Path) -> list[dict]:
    """Run every configured check; a failure does not stop the others."""
    results = []
    for index, check in enumerate(checks, 1):
        stem = re.sub(r"[^a-zA-Z0-9_.-]+", "-", check["name"]).strip("-") or "check"
        stdout = run_dir / f"check-{index:02d}-{stem}.stdout"
        stderr = run_dir / f"check-{index:02d}-{stem}.stderr"
        started = time.monotonic()
        try:
            code, timed_out = run_logged(check["command"], root, stdout, stderr, check["timeout_seconds"])
        except FileNotFoundError as error:
            stderr.write_text(str(error))
            code, timed_out = 127, False
        results.append(
            {
                "name": check["name"],
                "command": check["command"],
                "status": "passed" if code == 0 and not timed_out else "failed",
                "exit_code": code,
                "timed_out": timed_out,
                "duration_seconds": round(time.monotonic() - started, 3),
                "logs": {"stdout": str(stdout), "stderr": str(stderr)},
            }
        )
    return results
