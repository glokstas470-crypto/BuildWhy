"""Offline static checks: syntax + whitespace, indentation, Python 3.10 grammar and links."""
from __future__ import annotations

import ast
from pathlib import Path
import re
import tabnanny
import tokenize

ROOT = Path(__file__).resolve().parents[1]
PY_DIRS = ("buildwhy", "tests", "examples", "scripts", ".github/actions")
MARKDOWN = ("README.md", "README.ru.md", "CONTRIBUTING.md", "docs")


def main() -> int:
    failures = []
    files = sorted(p for d in PY_DIRS for p in (ROOT / d).rglob("*.py"))
    for path in files:
        name = path.relative_to(ROOT)
        text = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text, filename=str(name), feature_version=(3, 10))
            compile(tree, str(name), "exec")
            with tokenize.open(path) as src:
                tabnanny.process_tokens(tokenize.generate_tokens(src.readline))
        except (SyntaxError, tabnanny.NannyNag, tokenize.TokenError) as exc:
            failures.append(f"{name}: {exc}")
        if not text.endswith("\n"):
            failures.append(f"{name}: missing final newline")
        for no, line in enumerate(text.splitlines(), 1):
            if line.rstrip() != line:
                failures.append(f"{name}:{no}: trailing whitespace")
    docs = []
    for item in MARKDOWN:
        p = ROOT / item
        docs.extend(sorted(p.rglob("*.md")) if p.is_dir() else [p])
    for doc in docs:
        for target in re.findall(r"\[[^\]]+\]\(([^\s)]+)\)", doc.read_text(encoding="utf-8")):
            if target.startswith(("#", "https:", "http:", "mailto:")):
                continue
            if not (doc.parent / target.split("#")[0]).is_file():
                failures.append(f"{doc.name}: broken local link {target}")
    for message in failures:
        print(message)
    if not failures:
        print(f"OK: {len(files)} Python files; {len(docs)} Markdown files")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
