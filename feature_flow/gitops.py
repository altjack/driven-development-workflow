from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from .constants import PORTABLE_STATE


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


def portable_state_path(root: Path, branch: str) -> Path:
    return root / "specs" / "features" / branch / PORTABLE_STATE
