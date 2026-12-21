from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config, parse_route, route_label
from .providers import run_reviewer
from .review import review
from .target import diff_target, file_target, git, read_repo_file

EXIT_CODES = {"accepted": 0, "dry_run": 0, "needs_changes": 1, "checks_failed": 1}


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="xreview",
        description="Deterministic checks, then an independent review by a model from another provider.",
    )
    cli.add_argument("--repo", type=Path, default=Path("."), help="Git repository (default: cwd)")
    target = cli.add_mutually_exclusive_group()
    target.add_argument("--base", default="HEAD", help="review the diff since this ref (default: HEAD)")
    target.add_argument("--file", action="append", type=Path, help="review these documents instead of a diff (relative to repo root)")
    cli.add_argument(
        "--context", action="append", type=Path, default=[], help="reference document for the reviewer (relative to repo root)"
    )
    cli.add_argument("--reviewer", metavar="PROVIDER/MODEL[/EFFORT]", help="override the configured reviewer")
    cli.add_argument("--dry-run", action="store_true", help="build the target and prompt without checks or provider")
    return cli


def run(argv: list[str] | None = None, reviewer=run_reviewer) -> tuple[dict, int]:
    args = parser().parse_args(argv)
    try:
        root = Path(git(args.repo, "rev-parse", "--show-toplevel").decode().strip())
        config = load_config(root)
        route = parse_route(args.reviewer) if args.reviewer else config["reviewer"]
        target = file_target(root, args.file) if args.file else diff_target(root, args.base)
        context = [read_repo_file(root, path) for path in args.context]
        if not args.dry_run:
            print(f"xreview: reviewing {target['kind']} with {route_label(route)}", file=sys.stderr)
        result = review(root, target, context, config, route, args.dry_run, reviewer)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        result = {"status": "error", "error": str(error)}
    return result, EXIT_CODES.get(result["status"], 2)


def main(argv: list[str] | None = None) -> int:
    result, code = run(argv)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return code
