from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

# Never send these to a provider: secrets, credentials and bulky generated trees.
EXCLUDED_NAMES = {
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
EXCLUDED_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}


def safe_path(relative: str) -> bool:
    path = Path(relative)
    names = {part.lower() for part in path.parts}
    if any(name.startswith(".env") for name in names):
        return False
    return not (names & EXCLUDED_NAMES or path.suffix.lower() in EXCLUDED_SUFFIXES)


def git(root: Path, *args: str) -> bytes:
    process = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    if process.returncode:
        message = process.stderr.decode(errors="replace").strip()
        raise ValueError(message or f"git {' '.join(args)} failed")
    return process.stdout


def _paths(root: Path, *args: str) -> list[str]:
    return [item.decode(errors="replace") for item in git(root, *args).split(b"\0") if item]


def digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def diff_target(root: Path, base: str) -> dict:
    """Uncommitted and committed changes since `base`, untracked files included."""
    git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    changed = set(_paths(root, "diff", "--name-only", "-z", base, "--"))
    untracked = set(_paths(root, "ls-files", "--others", "--exclude-standard", "-z"))
    candidates = sorted(changed | untracked)
    paths = [path for path in candidates if safe_path(path)]
    chunks = []
    for relative in paths:
        if relative in untracked:
            file = root / relative
            if file.is_file() and not file.is_symlink():
                data = file.read_bytes()
                body = "(binary file, content omitted)" if b"\0" in data else data.decode(errors="replace")
                chunks.append(f"--- /dev/null\n+++ b/{relative}\n{body}")
        else:
            chunks.append(
                git(root, "diff", "--no-ext-diff", base, "--", relative).decode(errors="replace")
            )
    content = "\n".join(chunk for chunk in chunks if chunk)
    if not content:
        raise ValueError(f"nothing to review: no changes since {base}")
    return {
        "kind": "diff",
        "base": base,
        "paths": paths,
        "excluded": [path for path in candidates if path not in paths],
        "content": content,
        "hash": digest(content),
    }


def read_repo_file(root: Path, file: Path) -> tuple[str, str]:
    """Read a file the user named, under the same rules as the diff: inside the repo, never a secret."""
    resolved = (file if file.is_absolute() else root / file).resolve()
    try:
        relative = str(resolved.relative_to(root.resolve()))
    except ValueError:
        raise ValueError(f"refusing {file}: outside the repository") from None
    if not safe_path(relative):
        raise ValueError(f"refusing {file}: excluded as sensitive")
    if not resolved.is_file():
        raise ValueError(f"file not found: {file}")
    return relative, resolved.read_text(errors="replace")


def file_target(root: Path, files: list[Path]) -> dict:
    chunks, paths = [], []
    for file in files:
        relative, text = read_repo_file(root, file)
        paths.append(relative)
        chunks.append(f"=== {relative} ===\n{text}")
    content = "\n\n".join(chunks)
    return {"kind": "files", "paths": paths, "content": content, "hash": digest(content)}
