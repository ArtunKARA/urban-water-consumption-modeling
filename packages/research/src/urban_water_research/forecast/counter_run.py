"""Read and verify a frozen counter run without fitting or loading model bundles."""

import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pyarrow.parquet as pq
from urban_water.files import file_sha

from urban_water_research.forecast.artifacts import read_json, verify_artifact
from urban_water_research.forecast.counter_protocol import METHODS, load_protocol


@dataclass(frozen=True)
class FrozenCounterRun:
    directory: Path
    manifest: dict
    manifest_sha256: str
    protocol: dict
    examples: list[dict]
    predictions: list[dict]
    fits: list[dict]

    def summary(self) -> dict:
        return {
            "verified": True,
            "examples": len(self.examples),
            "predictions": len(self.predictions),
            "files": len(self.manifest["files"]),
            "operational_readiness": False,
        }

    def assert_unchanged(self) -> None:
        if file_sha(self.directory / "manifest.json") != self.manifest_sha256:
            raise ValueError("source forecast changed while its audit was running")
        for name, digest in self.manifest["files"].items():
            verify_artifact(self.directory, name, digest)


def load_run(directory: Path) -> FrozenCounterRun:
    directory = directory.resolve()
    if (directory / "erratum.json").exists():
        raise ValueError("forecast run has an invalidation erratum")
    manifest_path = directory / "manifest.json"
    digest = file_sha(manifest_path)
    manifest = read_json(manifest_path)
    if (
        manifest.get("schema") != "urban-water.counter-forecast-run.v1"
        or manifest.get("status") != "complete"
        or manifest.get("operational_readiness") is not False
    ):
        raise ValueError("incomplete or unscoped counter forecast run")
    required = {
        "protocol.json",
        "input-source-manifest.json",
        "input-litre-manifest.json",
        "examples.parquet",
        "predictions.parquet",
        "metrics.json",
        "paired.json",
        "households.json",
        "exclusions.json",
        "fits.json",
        "coverage.json",
        "report.md",
        "test-mae.png",
    }
    if not required <= set(manifest["files"]):
        raise ValueError("forecast run omits required artifacts")
    for name, checksum in manifest["files"].items():
        verify_artifact(directory, name, checksum)
    protocol = load_protocol(directory / "protocol.json")
    records = pq.read_table(directory / "examples.parquet").to_pylist()
    keys = [
        (r["component"], r["household"], r["target_date"], r["delay_minutes"], r["hour"])
        for r in records
    ]
    if len(keys) != len(set(keys)) or len(keys) != manifest["example_rows"]:
        raise ValueError("forecast examples have duplicate keys or wrong inventory")
    if any(r["latest_assumed_feature_available_at"] >= r["as_of"] for r in records):
        raise ValueError("feature availability leaks beyond issuance")
    predictions = pq.read_table(directory / "predictions.parquet").to_pylist()
    if len(predictions) != manifest["prediction_rows"]:
        raise ValueError("forecast prediction inventory differs")
    if any(
        not math.isfinite(r["prediction_liters"]) or r["prediction_liters"] < 0 for r in predictions
    ):
        raise ValueError("invalid forecast values")
    fits = read_json(directory / "fits.json")
    by_fit = {fit["fit_id"]: fit for fit in fits}
    if len(by_fit) != len(fits):
        raise ValueError("duplicate fit identities")
    required_models = {
        f"model-{fit['fit_id']}-{method}.joblib" for fit in fits for method in METHODS[1:]
    }
    if not required_models <= set(manifest["files"]):
        raise ValueError("forecast run omits trained model bundles")
    if any(
        datetime.fromisoformat(by_fit[r["fit_id"]]["origin"]) >= r["as_of"] for r in predictions
    ):
        raise ValueError("forecast model was fitted after its issuance")
    for fit in fits:
        if datetime.fromisoformat(fit["latest_label_available_at"]) >= datetime.fromisoformat(
            fit["origin"]
        ):
            raise ValueError("training label available after fit origin")
        if fit["scope"] == "holdout" and set(fit["households"]) & set(
            protocol["holdout_households"]
        ):
            raise ValueError("held-out household entered fitting")
    if file_sha(manifest_path) != digest:
        raise ValueError("forecast manifest changed while being read")
    return FrozenCounterRun(directory, manifest, digest, protocol, records, predictions, fits)


def verify_run(directory: Path) -> dict:
    return load_run(directory).summary()
