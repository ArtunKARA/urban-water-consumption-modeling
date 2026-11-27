"""JSON, pointers and integrity checks for forecast files."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from urban_water.files import file_sha


def write_bytes(path: Path, content: bytes, *, immutable: bool = False) -> None:
    if immutable and path.exists():
        if path.read_bytes() != content:
            raise ValueError(f"cannot change frozen artifact: {path}")
        return
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json(path: Path, value, *, immutable: bool = False) -> None:
    content = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False, default=str) + "\n"
    write_bytes(path, content.replace("\n", os.linesep).encode("utf-8"), immutable=immutable)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_pointer(path: Path) -> tuple[Path, str]:
    """Open a hash-pinned directory pointer without rewriting it."""
    pointer = read_json(path)
    directory = Path(pointer["directory"]).resolve()
    digest = pointer["manifest_sha256"]
    if file_sha(directory / "manifest.json") != digest:
        raise ValueError(f"manifest checksum differs from pointer: {path}")
    return directory, digest


def verify_artifact(directory: Path, name: str, digest: str, *, size: int | None = None):
    """Validate containment before touching an artifact."""
    path = (directory / name).resolve()
    if not path.is_relative_to(directory.resolve()) or not path.is_file():
        raise ValueError("experiment artifact checksum/path mismatch")
    if file_sha(path) != digest:
        raise ValueError("experiment artifact checksum/path mismatch")
    if size is not None and path.stat().st_size != size:
        raise ValueError("experiment artifact byte-size mismatch")
