"""Workspace paths and code fingerprints, independent of database connections."""

import hashlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]


def code_sha() -> str:
    digest = hashlib.sha256()
    paths = [
        p
        for directory in ("packages", "apps", "migrations")
        for p in (PROJECT_ROOT / directory).rglob("*")
        if p.suffix in {".py", ".sql", ".toml"}
    ]
    paths += [PROJECT_ROOT / "pyproject.toml", PROJECT_ROOT / "uv.lock"]
    for path in sorted(paths):
        digest.update(path.relative_to(PROJECT_ROOT).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()
