"""Explicit runtime configuration; real-data processing is gated in this milestone."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

_SUPPORTED_ENVIRONMENTS = {"synthetic", "public_research", "institutional"}
_DEFAULT_STUDY_CODES = {
    "synthetic": "synthetic-pilot",
    "public_research": "public-study",
    "institutional": "institutional-pilot",
}
_DEFAULT_COHORT_CODES = {
    "synthetic": "fixture",
    "public_research": "public",
    "institutional": "pilot",
}


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    storage_root: Path
    timezone: str = "Europe/Istanbul"
    study_code: str = "synthetic-pilot"
    cohort_code: str = "fixture"
    lease_seconds: int = 60
    chunk_size: int = 1000
    max_attempts: int = 3
    max_source_bytes: int = 268435456
    max_line_bytes: int = 65536
    max_records: int = 2000000
    environment: str = "synthetic"

    def __post_init__(self) -> None:
        if self.environment not in _SUPPORTED_ENVIRONMENTS:
            raise ValueError(
                "only synthetic, public_research, and institutional environments are supported"
            )
        ZoneInfo(self.timezone)
        for name in (
            "lease_seconds",
            "chunk_size",
            "max_attempts",
            "max_source_bytes",
            "max_line_bytes",
            "max_records",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Settings":
        load_dotenv(dotenv_path=env_file, override=False)
        environment = os.getenv("UW_ENV")
        if environment not in _SUPPORTED_ENVIRONMENTS:
            raise ValueError("UW_ENV must be synthetic, public_research, or institutional")
        dsn = os.environ.get("UW_DATABASE_URL")
        root = os.environ.get("UW_STORAGE_ROOT")
        if not dsn or not root:
            raise ValueError("UW_DATABASE_URL and UW_STORAGE_ROOT are required")
        return cls(
            database_url=dsn,
            storage_root=Path(root).resolve(),
            environment=environment,
            timezone=os.getenv("UW_TIMEZONE", "Europe/Istanbul"),
            study_code=os.getenv("UW_STUDY_CODE", _DEFAULT_STUDY_CODES[environment]),
            cohort_code=os.getenv("UW_COHORT_CODE", _DEFAULT_COHORT_CODES[environment]),
            **{
                name: int(os.getenv(f"UW_{name.upper()}", str(default)))
                for name, default in (
                    ("lease_seconds", 60),
                    ("chunk_size", 1000),
                    ("max_attempts", 3),
                    ("max_source_bytes", 268435456),
                    ("max_line_bytes", 65536),
                    ("max_records", 2000000),
                )
            },
        )
