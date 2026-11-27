"""Audit a frozen local experiment; --replay-models loads its verified local joblib bundles.

Writes a separate audit directory, never changes models, predictions or the training protocol.
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from urban_water.files import file_sha
from urban_water.workspace import PROJECT_ROOT
from urban_water_research import counter_audit, counter_diagnostics, counter_forecast, counter_io
from urban_water_research.forecast.artifacts import read_json, resolve_pointer, write_json
from urban_water_research.forecast.counter_run import load_run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path)
    parser.add_argument("--replay-models", action="store_true")
    parser.add_argument("--rebuild-features", action="store_true")
    args = parser.parse_args()
    path, expected_digest = (
        resolve_pointer(PROJECT_ROOT / "var/experiments/hihaigua-utc-daily-v1/latest.json")
        if args.run is None
        else (args.run.resolve(), None)
    )
    print("Checking frozen identities, fits, coverage and reports...", flush=True)
    run = load_run(path)
    if expected_digest is not None and run.manifest_sha256 != expected_digest:
        raise ValueError("forecast pointer differs from frozen manifest")
    result = counter_audit.audit_loaded_run(
        run, replay=args.replay_models, rebuild=args.rebuild_features
    )
    directory = PROJECT_ROOT / "var/audits/counter-forecast" / uuid4().hex
    directory.mkdir(parents=True)
    diagnostic = counter_diagnostics.diagnostics(run.predictions)
    write_json(directory / "diagnostics.json", diagnostic, immutable=True)
    coverage = read_json(run.directory / "coverage.json")
    counter_diagnostics.plot_coverage(directory, coverage)
    write_json(directory / "checks.json", result, immutable=True)
    run.assert_unchanged()
    report = {
        "schema": "urban-water.counter-forecast-audit.v1",
        "completed_at": datetime.now(UTC).isoformat(),
        "source_run": str(run.directory),
        "source_manifest_sha256": run.manifest_sha256,
        "audit_directory": str(directory.relative_to(PROJECT_ROOT)),
        "checks": {k: v for k, v in result.items() if k != "model_replay"},
        "maximum_model_replay_difference_liters": max(
            (r["maximum_absolute_difference_liters"] for r in result["model_replay"]), default=None
        ),
        "code_sha256": {
            str(Path(m.__file__).relative_to(PROJECT_ROOT)): file_sha(Path(m.__file__))
            for m in (counter_audit, counter_diagnostics, counter_forecast, counter_io)
        },
        "audit_runner_sha256": file_sha(Path(__file__)),
        "original_code_matches_current": {
            name: file_sha(PROJECT_ROOT / name) == digest
            for name, digest in run.manifest["code"].items()
        },
        "files": {p.name: file_sha(p) for p in sorted(directory.iterdir())},
        "source_manifest_unchanged": True,
        "models_refitted": False,
        "hyperparameters_changed": False,
        "operational_readiness": False,
    }
    write_json(directory / "manifest.json", report, immutable=True)
    write_json(
        PROJECT_ROOT / "research/experiments/results/hihaigua-utc-daily-audit.v1.json", report
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
