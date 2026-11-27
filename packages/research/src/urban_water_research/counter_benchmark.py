"""Run the counter experiment. The older import paths remain available."""

import importlib.metadata
import platform
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
from urban_water.files import file_sha
from urban_water.workspace import PROJECT_ROOT, code_sha

from urban_water_research import counter_forecast as logic
from urban_water_research import counter_io
from urban_water_research.forecast.artifacts import write_bytes, write_json
from urban_water_research.forecast.counter_fit import fit_counter_models
from urban_water_research.forecast.counter_fit import matrix as matrix
from urban_water_research.forecast.counter_inputs import build_candidates, load_current_inputs
from urban_water_research.forecast.counter_protocol import METHODS as METHODS
from urban_water_research.forecast.counter_reporting import coverage_rows
from urban_water_research.forecast.counter_reporting import plot_and_report as plot_and_report
from urban_water_research.forecast.counter_run import verify_run as verify_run
from urban_water_research.forecast.metrics import counter_metric_groups as metric_groups
from urban_water_research.forecast.metrics import counter_metrics as metrics
from urban_water_research.forecast.metrics import paired_counter_hours as paired

__all__ = [
    "METHODS",
    "matrix",
    "metric_groups",
    "metrics",
    "paired",
    "plot_and_report",
    "run_benchmark",
    "verify_run",
]

PROTOCOL = PROJECT_ROOT / "research/experiments/hihaigua-utc-daily-v1.json"
ROOT = PROJECT_ROOT / "var/experiments/hihaigua-utc-daily-v1"
RESULT = PROJECT_ROOT / "research/experiments/results/hihaigua-utc-daily-v1.json"


def _write_tables(directory, examples, predictions, excluded, fits):
    for name, rows in (("examples", examples), ("predictions", predictions)):
        pq.write_table(
            pa.Table.from_pylist(rows), directory / f"{name}.parquet", compression="zstd"
        )
    metric_rows = metric_groups(predictions)
    for name, rows in (
        ("metrics", metric_rows),
        ("households", metric_groups(predictions, household=True)),
        ("paired", paired(predictions)),
        ("fits", fits),
        ("exclusions", excluded),
        ("coverage", coverage_rows(examples, excluded)),
    ):
        write_json(directory / f"{name}.json", rows)
    return metric_rows


def _run_manifest(directory, protocol, inputs, examples, predictions, excluded):
    manifest = {
        "schema": "urban-water.counter-forecast-run.v1",
        "status": "complete",
        "experiment_id": protocol["experiment_id"],
        "completed_at": datetime.now(UTC).isoformat(),
        "directory": str(directory.relative_to(PROJECT_ROOT)),
        "example_rows": len(examples),
        "prediction_rows": len(predictions),
        "excluded_rows": len(excluded),
        "input_source_directory": str(inputs.source_directory.relative_to(PROJECT_ROOT)),
        "input_litre_directory": str(inputs.litre_directory.relative_to(PROJECT_ROOT)),
        "code": {
            str(p.relative_to(PROJECT_ROOT)): file_sha(p)
            for p in (Path(__file__), Path(logic.__file__), Path(counter_io.__file__))
        },
        "runtime": {
            "python": platform.python_version(),
            **{
                n: importlib.metadata.version(n)
                for n in ("scikit-learn", "numpy", "pyarrow", "joblib")
            },
        },
        "workspace_code_sha256": code_sha(),
        "dependency_lock_sha256": file_sha(PROJECT_ROOT / "uv.lock"),
        "files": {p.name: file_sha(p) for p in sorted(directory.iterdir()) if p.is_file()},
        "operational_readiness": False,
        "online_availability_measured": False,
        "clock_reconciliation_resolved": False,
        "test_consumed_by_this_run": True,
    }
    return manifest


def run_benchmark(
    protocol_path: Path = PROTOCOL,
    output_root: Path = ROOT,
    *,
    result_path: Path | None = RESULT,
) -> dict:
    """Write a new run; result_path=None leaves the published result index untouched."""
    inputs = load_current_inputs(PROJECT_ROOT / "var/research/hihaigua/v2")
    directory = output_root.resolve() / uuid4().hex
    directory.mkdir(parents=True)
    protocol_snapshot = directory / "protocol.json"
    write_bytes(protocol_snapshot, protocol_path.read_bytes(), immutable=True)
    protocol = logic.load_protocol(protocol_snapshot)
    examples, excluded = build_candidates(
        inputs, protocol, on_stream=lambda stream: print(f"features {stream}", flush=True)
    )
    predictions, fits = fit_counter_models(
        examples, protocol, directory, file_sha(protocol_snapshot)
    )
    metrics_rows = _write_tables(directory, examples, predictions, excluded, fits)
    for name, path in (
        ("input-source-manifest.json", inputs.source_directory / "manifest.json"),
        ("input-litre-manifest.json", inputs.litre_directory / "manifest.json"),
    ):
        write_bytes(directory / name, path.read_bytes(), immutable=True)
    plot_and_report(directory, metrics_rows, protocol, examples, excluded)
    manifest = _run_manifest(directory, protocol, inputs, examples, predictions, excluded)
    write_json(directory / "manifest.json", manifest)
    verify_run(directory)
    write_json(
        output_root / "latest.json",
        {"directory": str(directory), "manifest_sha256": file_sha(directory / "manifest.json")},
    )
    if result_path is not None:
        write_json(result_path, manifest)
    return manifest
