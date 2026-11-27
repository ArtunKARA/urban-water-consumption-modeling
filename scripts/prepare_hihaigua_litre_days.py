"""Convert a verified frozen UTC daily inspection to litres, with training still disabled.

Run source preparation and prepare_hihaigua_days.py first after a source policy change.
This creates a separate immutable derivation; it never edits the original daily run.
"""

import json
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import urban_water_research.counter_day_units as units
from urban_water.db import PROJECT_ROOT
from urban_water.sources import hihaigua_reference as reference
from urban_water_research.counter_days import verify_counter_day_run

ROOT = PROJECT_ROOT / "var/research/hihaigua/v2"


def run():
    latest = json.loads((ROOT / "counter-days/latest.json").read_text(encoding="utf-8"))
    daily = Path(latest["directory"])
    if reference.sha256(daily / "manifest.json") != latest["manifest_sha256"]:
        raise ValueError("daily pointer manifest changed")
    verification = verify_counter_day_run(daily)
    if not verification["algorithm_matches_current"]:
        raise ValueError("recompute daily inspection with the current algorithm")
    source = json.loads((daily / "source-manifest.json").read_text(encoding="utf-8"))
    if source["policy_sha256"] != reference.sha256(reference.POLICY):
        raise ValueError("recompute source/daily preparation after unit review")
    policy = reference.load_policy(reference.POLICY)
    evidence = PROJECT_ROOT / policy["publication_evidence"]
    record = json.loads(evidence.read_text(encoding="utf-8"))
    pdf = PROJECT_ROOT / record["local_path"]
    if reference.sha256(pdf) != record["sha256"] or pdf.stat().st_size != record["bytes"]:
        raise ValueError("publication evidence artifact differs from the reviewed manuscript")
    output = ROOT / "litre-days" / uuid.uuid4().hex
    output.mkdir(parents=True)
    artifacts, summaries = [], {}
    for component in sorted(reference.COMPONENTS):
        review = policy["components"][component]["unit_review"]
        if review.get("evidence_sha256") != record["sha256"]:
            raise ValueError("unit review differs from pinned publication evidence")
        if source["components"][component]["unit_review"] != review:
            raise ValueError("daily source snapshot differs from current unit review")
        table = pq.read_table(daily / f"{component}-daily.parquet")
        converted = units.litre_rows(table.to_pylist(), review)
        # m3 * 1000 moves three decimal places; no fractional precision is lost.
        # Retain 40 places too for the identity L case. Reject overflow, never round.
        scale = 37 if review["unit"] == "m3" else 40
        schema = pa.schema(
            [
                *table.schema,
                *[(k + "_liters", pa.decimal256(76, scale)) for k in units.VOLUME_COLUMNS],
                ("output_unit", pa.string()),
            ]
        )
        path = output / f"{component}-daily-litres.parquet"
        pq.write_table(pa.Table.from_pylist(converted, schema=schema), path, compression="zstd")
        # Round-trip the numeric output; the original source columns remain intact.
        roundtrip = pq.read_table(path).to_pylist()
        if roundtrip != converted:
            raise ValueError("litre Parquet round trip changed daily records")
        artifacts.append(
            {"path": path.name, "sha256": reference.sha256(path), "rows": len(converted)}
        )
        widths = [
            r["bounds_width_liters"] for r in converted if r["bounds_width_liters"] is not None
        ]
        summaries[component] = {
            "rows": len(converted),
            "statuses": dict(Counter(r["status"] for r in converted)),
            "maximum_bounds_width_liters": str(max(widths)),
            "counter_step_liters": "1",
            "model_training_allowed": False,
        }
    for name, content in {
        "unit-policy.json": reference.POLICY.read_bytes(),
        "publication-evidence.json": evidence.read_bytes(),
        "daily-manifest.json": (daily / "manifest.json").read_bytes(),
        "daily-source-manifest.json": (daily / "source-manifest.json").read_bytes(),
    }.items():
        path = output / name
        reference.write_bytes(path, content, immutable=True)
        artifacts.append({"path": name, "sha256": reference.sha256(path)})
    manifest = {
        "schema": "urban-water.counter-day-litres.v1",
        "prepared_at_utc": datetime.now(UTC).isoformat(),
        "prepared_directory": str(output.relative_to(PROJECT_ROOT)),
        "source_daily_directory": str(daily.relative_to(PROJECT_ROOT)),
        "daily_manifest_sha256": latest["manifest_sha256"],
        "unit_policy_sha256": reference.sha256(reference.POLICY),
        "manuscript_sha256": record["sha256"],
        "algorithm_sha256": reference.sha256(Path(units.__file__)),
        "runner_sha256": reference.sha256(Path(__file__)),
        "components": summaries,
        "artifacts": artifacts,
        "timezone": "UTC",
        "clock_basis": "Explicit epoch reference; publisher GMT+1 discrepancy unresolved",
        "model_training_allowed": False,
        "midpoint_imputation_performed": False,
        "whole_household_total_available": False,
        "physical_accuracy_verified": False,
        "receipt_basis": (
            "research_archive_import; sample-clock label availability is not historic arrival"
        ),
    }
    reference.write_json(output / "manifest.json", manifest, immutable=True)
    units.verify_litre_run(output)
    reference.write_json(
        ROOT / "litre-days/latest.json",
        {"directory": str(output), "manifest_sha256": reference.sha256(output / "manifest.json")},
    )
    reference.write_json(
        PROJECT_ROOT / "research/experiments/results/hihaigua-litre-days-v1.json", manifest
    )
    print(json.dumps(manifest, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run()
