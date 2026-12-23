"""Compare full Ruff diagnostics to a reviewed migration inventory."""

import ast
import hashlib
import json
import os
import subprocess
from collections import Counter
from pathlib import Path

ROOT = Path.cwd()
BASELINE = ROOT / "tests/governance/ruff-baseline.json"


def scopes(tree: ast.AST, prefix: str = "") -> dict[int, str]:
    result: dict[int, str] = {}
    for child in ast.iter_child_nodes(tree):
        scope = prefix
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = f"{prefix}.{child.name}" if prefix else child.name
            for line in range(child.lineno, (child.end_lineno or child.lineno) + 1):
                result[line] = scope
        result.update(scopes(child, scope))
    return result


def inventory() -> dict[str, dict[str, int]]:
    proc = subprocess.run(
        ["ruff", "check", "tests", "pkgs", "--output-format=json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr)
    by_file: dict[str, Counter[str]] = {}
    definitions: dict[str, dict[int, str]] = {}
    for item in json.loads(proc.stdout):
        path = Path(item["filename"]).relative_to(ROOT).as_posix()
        if path not in definitions:
            definitions[path] = scopes(
                ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
            )
        scope = definitions[path].get(item["location"]["row"], "<module>")
        identity = f"{item['code']} {scope} {item['message']}"
        by_file.setdefault(path, Counter())[identity] += 1
    return {path: dict(counts) for path, counts in by_file.items()}


def verify(data, digest):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Ruff inventory does not match reviewed digest")
    if inventory() != json.loads(data):
        raise ValueError(
            "Ruff diagnostics changed. Fix additions and retire resolved entries."
        )


if __name__ == "__main__":
    verify(BASELINE.read_bytes(), os.environ["BASELINE"])
