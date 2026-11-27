import argparse
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path

from urban_water.backup import create_backup, restore_backup
from urban_water.datasets import freeze, verify_dataset
from urban_water.db import connect, migrate
from urban_water.delivery import deliver
from urban_water.ingestion import accept, retry
from urban_water.processing import summarize
from urban_water.registry import seed_synthetic
from urban_water.settings import Settings
from urban_water.sources import collect
from urban_water.sources.registration import register_file
from urban_water_contracts import Measurement
from urban_water_simulator import generate


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for all urban-water commands."""
    parser = argparse.ArgumentParser(description="Urban water research infrastructure")
    parser.add_argument(
        "--env-file", type=Path, help="Explicit environment file; shell variables win"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("status")
    sub.add_parser("contract")
    seed = sub.add_parser("seed")
    seed.add_argument("--households", type=int, default=2)
    seed.add_argument("--kind", choices=["pulse", "interval", "index"], default="pulse")
    simulator = sub.add_parser("simulate")
    simulator.add_argument("directory", type=Path)
    simulator.add_argument("--households", type=int, default=2)
    simulator.add_argument("--days", type=int, default=2)
    simulator.add_argument("--seed", type=int, default=42)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("source", type=Path)
    collection = sub.add_parser("collect", help="Acquire a configured file/HTTP source point")
    collection.add_argument("name")
    collection.add_argument("--config", type=Path, required=True)
    delivery = sub.add_parser("deliver", help="Ingest, summarize, evaluate, and report a delivery")
    delivery.add_argument("name", nargs="?", default="meter_readings")
    delivery.add_argument("--config", type=Path, required=True)
    delivery.add_argument("--registry", type=Path)
    delivery.add_argument("--output-dir", type=Path)
    delivery.add_argument("--target-day", type=date.fromisoformat)
    delivery.add_argument("--protocol", type=Path)
    delivery.add_argument("--no-forecast", action="store_true")
    delivery.add_argument("--household-context", type=Path)
    delivery.add_argument("--regional-total", type=Path)
    delivery.add_argument("--meter-error-curve", type=Path)
    registration = sub.add_parser("register", help="Import explicit household/meter relationships")
    registration.add_argument("source", type=Path)
    reprocess = sub.add_parser("retry")
    reprocess.add_argument("source_id")
    for name in ("summarize", "freeze"):
        command = sub.add_parser(name)
        command.add_argument("--grain", choices=["hour", "day"], default="day")
    verify = sub.add_parser("verify-dataset")
    verify.add_argument("dataset_id")
    for name in ("backup", "restore"):
        command = sub.add_parser(name)
        command.add_argument("directory", type=Path)
        command.add_argument("--pg-bin", type=Path)
        if name == "restore":
            command.add_argument("--storage-root", required=True, type=Path)
    return parser


def _run_seed(settings: Settings, args: argparse.Namespace) -> dict:
    seed_synthetic(settings, args.households, args.kind)
    return {"seeded": args.households, "kind": args.kind}


def _run_retry(settings: Settings, args: argparse.Namespace) -> dict:
    retry(settings, args.source_id)
    return {"requeued": args.source_id}


def _run_restore(settings: Settings, args: argparse.Namespace) -> object:
    dsn = os.environ.get("UW_RESTORE_DATABASE_URL")
    if not dsn:
        raise ValueError("UW_RESTORE_DATABASE_URL is required")
    target = replace(settings, database_url=dsn, storage_root=args.storage_root.resolve())
    return restore_backup(target, args.directory, args.pg_bin)


def _run_deliver(settings: Settings, args: argparse.Namespace) -> dict:
    return deliver(
        settings,
        args.config,
        args.name,
        registry_path=args.registry,
        output_dir=args.output_dir,
        target_day=args.target_day,
        protocol_path=args.protocol,
        no_forecast=args.no_forecast,
        household_context_path=args.household_context,
        regional_total_path=args.regional_total,
        meter_error_curve_path=args.meter_error_curve,
    )


def _query_status(settings: Settings) -> dict:
    with connect(settings) as conn:
        return {
            "jobs": list(
                conn.execute(
                    "SELECT id,source_id,state,attempts,max_attempts,"
                    "checkpoint,error_code FROM job ORDER BY id"
                )
            ),
            "quality": list(
                conn.execute(
                    "SELECT source_id,code,count(*) AS count "
                    "FROM quality_issue GROUP BY source_id,code"
                )
            ),
            "measurements": conn.execute("SELECT count(*) AS n FROM measurement").fetchone()["n"],
        }


_SETTINGS_COMMANDS: dict[str, Callable[[Settings, argparse.Namespace], object]] = {
    "migrate": lambda settings, _args: {"applied": migrate(settings)},
    "seed": _run_seed,
    "ingest": lambda settings, args: accept(settings, args.source),
    "collect": lambda settings, args: collect(settings, args.config, args.name),
    "deliver": _run_deliver,
    "register": lambda settings, args: register_file(settings, args.source),
    "retry": _run_retry,
    "summarize": lambda settings, args: summarize(settings, args.grain),
    "freeze": lambda settings, args: freeze(settings, args.grain),
    "verify-dataset": lambda settings, args: verify_dataset(settings, args.dataset_id),
    "backup": lambda settings, args: create_backup(settings, args.directory, args.pg_bin),
    "restore": _run_restore,
    "status": lambda settings, _args: _query_status(settings),
}


def dispatch_command(args: argparse.Namespace) -> object:
    """Dispatch parsed CLI arguments to the explicit command handler."""
    if args.command == "contract":
        return Measurement.model_json_schema()
    if args.command == "simulate":
        return generate(args.directory, args.households, args.days, args.seed)
    handler = _SETTINGS_COMMANDS.get(args.command)
    if handler is None:
        raise ValueError(f"unsupported command: {args.command!r}")
    settings = Settings.from_env(args.env_file)
    return handler(settings, args)


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint: parse arguments, execute command, and emit JSON output."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = dispatch_command(args)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    except Exception as exc:
        # Do not print DSNs, source content, database query parameters or participant data.
        print(
            json.dumps(
                {
                    "error_code": type(exc).__name__,
                    "hint": "check configuration, job status and documented prerequisites",
                }
            )
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
