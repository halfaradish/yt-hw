"""Fail if obvious local-only material appears in a public checkout.

This is a guard, not a substitute for reviewing `git status` and the diff. It only
contains generic patterns; it deliberately does not embed any real identifiers.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".import_linter_cache",
    "dist",
    "build",
    "__pycache__",
}
SKIP_SUFFIXES = {
    ".pyc",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".gz",
    ".ttf",
    ".otf",
    ".whl",
}
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".toml",
    ".txt",
    ".json",
    ".yml",
    ".yaml",
    ".cfg",
    ".ini",
    ".lock",
    ".mjs",
    ".js",
    ".html",
}
BANNED_FILES = {
    "state.db",
    "state.db-wal",
    "state.db-shm",
    ".env",
    "answers.json",
    "answer-sheet.json",
    "cookies.txt",
}
BANNED_DIRS = {"chrome-profile", "playwright-report"}
PRIVATE_PATTERNS = {
    "cookie header literal": re.compile(
        r"(?im)^\s*(?:cookie|set-cookie|authorization)\s*:\s*\S{12,}"
    ),
    "session cookie assignment": re.compile(
        r"(?i)\b(?:csrftoken|sessionid|session_id|access_token)\s*=\s*['\"]?[A-Za-z0-9%._-]{16,}"
    ),
    "chat API key assignment": re.compile(r"\bYT_HW_LLM_API_KEY\s*=\s*['\"]?[A-Za-z0-9_-]{16,}"),
    "private key block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "personal Windows path": re.compile(r"(?i)[A-Z]:\\(?:Users|Desktop)\\[^\\\s`\"']+"),
}


def iter_files() -> list[Path]:
    found: list[Path] = []
    for path in ROOT.rglob("*"):
        if any(part in SKIP_DIRS or part in BANNED_DIRS for part in path.parts):
            continue
        if path.is_file():
            found.append(path)
    return sorted(found)


def main() -> int:
    problems: list[str] = []
    for path in iter_files():
        relative = path.relative_to(ROOT).as_posix()
        if path.name in BANNED_FILES:
            problems.append(f"{relative}: local-only filename")
            continue
        if path.suffix.lower() in SKIP_SUFFIXES or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            for label, pattern in PRIVATE_PATTERNS.items():
                if pattern.search(line) and not line.lstrip().startswith(("#", "//")):
                    problems.append(f"{relative}:{line_number}: {label}")
    if problems:
        print("public hygiene check failed:", file=sys.stderr)
        for problem in problems:
            print("  " + problem, file=sys.stderr)
        return 1
    print("public hygiene check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
