"""CI check ensuring no datasets, secrets, databases, archives, or bytecode are Git-tracked."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_FORBIDDEN_SUFFIXES = (
    ".key",
    ".pem",
    ".duckdb",
    ".duckdb.wal",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".csv",
    ".zip",
    ".tar.gz",
    ".tgz",
    ".7z",
    ".pyc",
    ".pyo",
    ".log",
)
_FORBIDDEN_PREFIXES = ("out/", "state/", "data/", ".venv/", "venv/", "__pycache__/")
_FORBIDDEN_BASENAMES = frozenset(
    {
        "patients.csv",
        "conditions.csv",
        "medications.csv",
        "observations.csv",
        "problem.pdf",
    }
)
_SECRET_LINE_RE = re.compile(
    r"(?:BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{36})"
)


def main() -> int:
    proc = subprocess.run(
        ["git", "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    errors: list[str] = []

    for rel in tracked:
        posix = rel.replace("\\", "/")
        name = Path(posix).name
        if posix.startswith(_FORBIDDEN_PREFIXES):
            errors.append(f"Forbidden directory tracked: {posix}")
        if name in _FORBIDDEN_BASENAMES:
            errors.append(f"Forbidden file tracked: {posix}")
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            errors.append(f"Forbidden env file tracked: {posix}")
        if posix.startswith("docs/") and posix.endswith(".pdf"):
            errors.append(f"Forbidden PDF tracked in docs/: {posix}")
        if posix.endswith(_FORBIDDEN_SUFFIXES):
            errors.append(f"Forbidden extension tracked: {posix}")

        fp = Path(rel)
        if fp.is_file() and fp.suffix.lower() in (".py", ".md", ".yml", ".yaml", ".toml", ".txt"):
            try:
                text = fp.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if _SECRET_LINE_RE.search(text):
                errors.append(f"Potential secret pattern detected in: {posix}")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(f"CLEAN: {len(tracked)} tracked files verified free of forbidden artifacts/secrets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
