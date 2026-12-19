from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import load_config
from .constants import CONFIG_PATH, ROLES, WORKFLOW_NAMES
from .context import run_fake
from .lifecycle import bootstrap_project, commit_pending_artifacts, start_feature
from .reopen import reopen_code, reopen_requirements
from .repo_inspect import inspect_repo
from .resolve import resolve_finding, retry_provider
from .runner import run_artifact


def run_docs(
    repo: Path,
    provider=None,
    progress: bool = False,
    commit_policy: str = "ask",
    flags: dict[str, str] | None = None,
) -> dict:
    observed = inspect_repo(repo, flags=flags)
    if observed["state"] in {"idle", "corrupt"}:
        return {"status": observed["state"], "next": observed["next"]}
    unit = Path(observed["artifact"]["path"]).name
    return run_artifact(repo, unit, provider, progress, commit_policy, flags)


def add_route_flags(command: argparse.ArgumentParser) -> None:
    for role in ROLES:
        command.add_argument(f"--{role}", metavar="PROVIDER/MODEL[/EFFORT]")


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
            add_route_flags(command)
    resolve =commands.add_parser("resolve")
    resolve.add_argument("finding")
    resolve.add_argument("--answer", required=True)
    resolve.add_argument("--repo", type=Path, default=Path("."))
    retry = commands.add_parser("retry")
    retry.add_argument("--repo", type=Path, default=Path("."))
    retry.add_argument("--primary", action="store_true")
    retry.add_argument("--reason", default="manual retry")
    add_route_flags(retry)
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
    # `is not None`: un flag vuoto deve dare errore, non essere ignorato.
    flags = {
        role: getattr(args, role)
        for role in ROLES
        if getattr(args, role, None) is not None
    }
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
            result = retry_provider(args.repo, args.primary, args.reason, flags)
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
                flags=flags,
            )
        else:
            result = inspect_repo(args.repo, flags=flags)
        if args.command == "run":
            result["dry_run"] = args.dry_run
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "error", "error": str(error)}, separators=(",", ":")))
        return 2
