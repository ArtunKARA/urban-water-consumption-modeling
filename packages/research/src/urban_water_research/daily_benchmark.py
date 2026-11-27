"""Daily point-forecast benchmark with chronological label purging and household holdout."""

import importlib.metadata
import platform
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
from urban_water.files import file_sha
from urban_water.workspace import PROJECT_ROOT, code_sha

from urban_water_research.daily_data import (
    HISTORY_FEATURES,
    INTRADAY_FEATURES,
    build_examples,
    load_config,
    load_hourly,
)
from urban_water_research.forecast.artifacts import read_json, verify_artifact
from urban_water_research.forecast.artifacts import write_json as write_json
from urban_water_research.forecast.daily_fit import METHODS as METHODS
from urban_water_research.forecast.daily_fit import fit_daily_models
from urban_water_research.forecast.daily_reporting import plot_test_scores, write_report
from urban_water_research.forecast.metrics import metric_tables as metric_tables
from urban_water_research.forecast.metrics import paired_tables as paired_tables
from urban_water_research.forecast.metrics import scores as scores


def _example_row(row):
    return {
        "example_key": row.key,
        "household": row.household,
        "target_day": row.target_day.isoformat(),
        "issuance_hour": row.issuance_hour,
        "split": row.split,
        "as_of": row.as_of.isoformat(),
        "target_start": row.target_start.isoformat(),
        "target_end": row.target_end.isoformat(),
        "label_available_at": row.label_available_at.isoformat(),
        "latest_feature_available_at": row.latest_feature_available_at.isoformat(),
        "target_liters": str(row.target_liters),
        "seasonal_naive_liters": str(row.seasonal_naive),
        **row.features,
    }


def verify_run(directory: Path):
    manifest = read_json(directory / "manifest.json")
    if (
        manifest.get("status") != "complete"
        or manifest.get("format") != "urban-water.daily-benchmark.v1"
    ):
        raise ValueError("experiment is not complete")
    required = {
        "protocol.toml",
        "input-dataset-manifest.json",
        "examples.parquet",
        "predictions.parquet",
        "metrics.json",
        "paired.json",
        "folds.json",
        "exclusions.json",
        "inventory.json",
        "report.md",
        "test-mae.png",
        "test-mae.svg",
    }
    if not required <= set(manifest["files"]):
        raise ValueError("experiment manifest omits required artifacts")
    for key, expected in manifest["files"].items():
        verify_artifact(directory, key, expected["sha256"], size=expected["bytes"])
    return {"verified": True, "files": len(manifest["files"]), "run_id": manifest["run_id"]}


def run_benchmark(hourly_path: Path, config_path: Path, output_root: Path):
    config = load_config(config_path)
    hours, input_manifest = load_hourly(hourly_path, config)
    examples, exclusions, inventory = build_examples(hours, config)
    directory = output_root.resolve() / uuid4().hex
    directory.mkdir(parents=True, exist_ok=False)
    run_id = directory.name
    shutil.copyfile(config_path, directory / "protocol.toml")
    shutil.copyfile(
        hourly_path.with_name("manifest.json"), directory / "input-dataset-manifest.json"
    )
    predictions, folds = fit_daily_models(examples, config, directory)
    tables, paired = metric_tables(predictions), paired_tables(predictions)
    pq.write_table(
        pa.Table.from_pylist([_example_row(r) for r in examples]),
        directory / "examples.parquet",
        compression="zstd",
    )
    pq.write_table(
        pa.Table.from_pylist(predictions), directory / "predictions.parquet", compression="zstd"
    )
    write_json(directory / "metrics.json", tables)
    write_json(directory / "paired.json", paired)
    write_json(directory / "folds.json", folds)
    write_json(directory / "exclusions.json", exclusions)
    write_json(directory / "inventory.json", inventory)
    plot_test_scores(directory, tables["pooled"])
    write_report(directory, config, inventory, tables["pooled"], paired)
    files = {
        p.relative_to(directory).as_posix(): {"sha256": file_sha(p), "bytes": p.stat().st_size}
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }
    manifest = {
        "format": "urban-water.daily-benchmark.v1",
        "status": "complete",
        "run_id": run_id,
        "experiment_id": config.experiment_id,
        "created_at": datetime.now(UTC),
        "input": input_manifest,
        "protocol_sha256": file_sha(config_path),
        "code_sha256": code_sha(),
        "dependencies_sha256": file_sha(PROJECT_ROOT / "uv.lock"),
        "versions": {
            name: importlib.metadata.version(name)
            for name in (
                "scikit-learn",
                "numpy",
                "scipy",
                "pyarrow",
                "joblib",
                "threadpoolctl",
                "matplotlib",
            )
        },
        "python": platform.python_version(),
        "model_parameters": config.model.model_dump(),
        "feature_names": {
            "history_only": HISTORY_FEATURES,
            "history_plus_intraday": HISTORY_FEATURES + INTRADAY_FEATURES,
        },
        "scope": config.scope,
        "timezone": config.timezone,
        "availability_basis": config.availability_basis,
        "availability_rule": config.availability_rule,
        "availability_delay_minutes": config.availability_delay_minutes,
        "upstream_retrospective_preprocessing": True,
        "historical_online_performance_proven": False,
        "intervals_estimated": False,
        "thread_limit": 1,
        "files": files,
    }
    write_json(directory / "manifest.json", manifest)
    verify_run(directory)
    result = {
        "run_id": run_id,
        "directory": str(directory),
        "report": str(directory / "report.md"),
        "figure": str(directory / "test-mae.png"),
        "verified": True,
        "inventory": inventory,
        "test_metrics": [r for r in tables["pooled"] if r["split"] == "test"],
    }
    write_json(output_root.resolve() / "latest.json", result)
    return result
