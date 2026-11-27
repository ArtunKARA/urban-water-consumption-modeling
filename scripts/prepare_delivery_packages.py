"""Prepare synthetic short/long delivery packages and optional isolated local databases.

Generates packages under ``var/deliveries/packages`` (or ``--output``), writes
``short.env`` and ``long.env`` referencing ``urban_water_delivery_short`` and
``urban_water_delivery_long``, and optionally provisions those isolated databases
on the marked project-owned local PostgreSQL cluster without touching ``urban_water``.
"""

import argparse
import json
import os
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from urban_water.workspace import PROJECT_ROOT
from urban_water_simulator.delivery_fixtures import generate_delivery_packages

DEFAULT_OUTPUT = PROJECT_ROOT / "var/deliveries/packages"
DELIVERY_TARGETS = (
    ("short", "urban_water_delivery_short", "delivery-short-pilot", "short-20260301"),
    ("long", "urban_water_delivery_long", "delivery-long-pilot", "long-20260101"),
)
CLUSTER_LOCK_ID = 83621004


def _write_bytes(path: Path, data: bytes, *, immutable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and immutable:
        if path.read_bytes() != data:
            raise ValueError("existing delivery environment ownership marker differs")
        return
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _read_cluster_dsn(*, require_marked_cluster: bool) -> str | None:
    """Read UW_DATABASE_URL from .env safely; enforce cluster marker when initializing DBs."""
    env_path = PROJECT_ROOT / ".env"
    cluster_path = PROJECT_ROOT / "var/dev-postgres/cluster.json"
    original = dotenv_values(env_path).get("UW_DATABASE_URL", "") if env_path.is_file() else ""

    if not require_marked_cluster:
        if not original:
            return None
        try:
            conninfo_to_dict(original)
        except Exception:
            return None
        return original

    if not cluster_path.is_file() or not original:
        raise ValueError("initializing delivery DBs requires .env and marked local cluster")
    cluster = json.loads(cluster_path.read_text(encoding="utf-8"))
    info = conninfo_to_dict(original)
    if (
        cluster.get("owner") != "urban-water-synthetic-v1"
        or info.get("host") != "127.0.0.1"
        or info.get("port") != "55432"
        or info.get("dbname") != "urban_water"
    ):
        raise ValueError("initializing delivery DBs requires the marked project-owned cluster")
    return original


def _ensure_isolated_db(
    original_dsn: str,
    *,
    name: str,
    db_name: str,
    storage_root: Path,
    marker_path: Path,
) -> None:
    """Create an isolated delivery database if missing, guarded by a marker file."""
    declaration = {
        "owner": f"urban-water-delivery-{name}-v1",
        "database": db_name,
        "storage_root": storage_root.as_posix(),
        "environment": "synthetic",
    }
    encoded_marker = (json.dumps(declaration, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if marker_path.exists() and marker_path.read_bytes() != encoded_marker:
        raise ValueError("delivery environment ownership marker differs")

    with psycopg.connect(original_dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (CLUSTER_LOCK_ID,))
        try:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname=%s",
                (db_name,),
            ).fetchone()
            if exists and not marker_path.exists():
                raise ValueError("refusing to adopt an existing unmarked delivery database")
            if not exists:
                conn.execute(
                    sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(sql.Identifier(db_name))
                )
            _write_bytes(marker_path, encoded_marker, immutable=True)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (CLUSTER_LOCK_ID,))
    storage_root.mkdir(parents=True, exist_ok=True)


def _write_env_file(
    env_path: Path,
    *,
    db_url: str,
    storage_root: Path,
    study_code: str,
    cohort_code: str,
    is_template: bool,
) -> None:
    """Write a non-committed local env file or template without printing credentials."""
    header = (
        "# Synthetic delivery environment template. Fill credentials before DB use.\n"
        if is_template
        else "# Private local synthetic delivery environment. Do not commit.\n"
    )
    values = {
        "UW_ENV": "synthetic",
        "UW_DATABASE_URL": db_url,
        "UW_STORAGE_ROOT": storage_root.as_posix(),
        "UW_STUDY_CODE": study_code,
        "UW_COHORT_CODE": cohort_code,
        "UW_TIMEZONE": "Europe/Istanbul",
    }
    content = header + "".join(f"{key}={json.dumps(val)}\n" for key, val in values.items())
    _write_bytes(env_path, content.encode("utf-8"))


def prepare(
    output_dir: Path = DEFAULT_OUTPUT,
    *,
    seed: int = 20261126,
    init_dbs: bool = False,
) -> dict:
    """Generate synthetic delivery packages, write env files, and optionally init isolated DBs."""
    output_dir = Path(output_dir).resolve()
    deliveries_root = output_dir.parent
    packages = generate_delivery_packages(output_dir, seed=seed)

    original_dsn = _read_cluster_dsn(require_marked_cluster=init_dbs)
    env_summary = {}
    for name, db_name, study_code, cohort_code in DELIVERY_TARGETS:
        storage_root = (deliveries_root / f"storage-{name}").resolve()
        env_path = deliveries_root / f"{name}.env"
        marker_path = deliveries_root / f"{name}.environment.json"

        if init_dbs:
            assert original_dsn is not None
            _ensure_isolated_db(
                original_dsn,
                name=name,
                db_name=db_name,
                storage_root=storage_root,
                marker_path=marker_path,
            )

        if original_dsn is not None:
            db_url = make_conninfo(original_dsn, dbname=db_name)
            is_template = False
        else:
            db_url = f"postgresql://urban_water:CHANGE_ME@127.0.0.1:55432/{db_name}"
            is_template = True

        _write_env_file(
            env_path,
            db_url=db_url,
            storage_root=storage_root,
            study_code=study_code,
            cohort_code=cohort_code,
            is_template=is_template,
        )
        env_summary[name] = {
            "env_file": str(env_path),
            "database": db_name,
            "storage_root": str(storage_root),
            "template": is_template,
        }

    return {
        "prepared": True,
        "seed": seed,
        "output": str(output_dir),
        "dbs_initialized": init_dbs,
        "environments": env_summary,
        "packages": packages,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--seed", type=int, default=20261126)
    parser.add_argument("--init-dbs", action="store_true")
    args = parser.parse_args()
    result = prepare(args.output, seed=args.seed, init_dbs=args.init_dbs)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
