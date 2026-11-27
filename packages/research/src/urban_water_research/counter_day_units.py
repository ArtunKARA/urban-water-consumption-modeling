"""Evidence-gated scaling of recorded daily bounds; never imputes targets."""

from decimal import Decimal, localcontext

VOLUME_COLUMNS = ("volume_lower", "volume_upper", "bounds_width", "point_target")


def litre_rows(rows, review):
    if (
        review.get("status") != "verified"
        or review.get("unit") not in {"m3", "L"}
        or not str(review.get("evidence_url", "")).startswith("https://")
        or not review.get("evidence_quote")
    ):
        raise ValueError("litre conversion requires verified source unit evidence")
    result = []
    with localcontext() as context:
        context.prec = 100
        factor = Decimal(1000 if review["unit"] == "m3" else 1)
        for row in rows:
            if row.get("source_unit") != review["unit"]:
                raise ValueError("daily source unit differs from reviewed unit")
            if row.get("training_allowed") is not False:
                raise ValueError("unit conversion does not authorize model training")
            values = [row[k + "_source"] for k in VOLUME_COLUMNS]
            if any(
                v is not None and (not isinstance(v, Decimal) or not v.is_finite() or v < 0)
                for v in values
            ):
                raise ValueError("daily volumes require finite nonnegative exact decimals")
            lower, upper, width, point = values
            if row["status"] == "unresolved":
                valid = all(v is None for v in values)
            elif row["status"] in {"exact_counter", "bounded_counter"}:
                valid = (
                    lower is not None
                    and upper is not None
                    and upper >= lower
                    and width == upper - lower
                    and (
                        point == lower == upper
                        if row["status"] == "exact_counter"
                        else point is None and lower < upper
                    )
                )
            else:
                valid = False
            if not valid:
                raise ValueError("daily target status and bounds disagree")
            result.append(
                {
                    **row,
                    **{
                        k + "_liters": None if v is None else v * factor
                        for k, v in zip(VOLUME_COLUMNS, values, strict=True)
                    },
                    "output_unit": "L",
                }
            )
    return result


def verify_litre_run(directory):
    """Check frozen evidence, lineage, flags and recomputed numeric scaling."""
    import json
    from pathlib import Path

    import pyarrow as pa
    import pyarrow.parquet as pq
    from urban_water.datasets import file_sha

    directory = Path(directory).resolve()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if (
        manifest.get("schema") != "urban-water.counter-day-litres.v1"
        or manifest.get("model_training_allowed") is not False
        or manifest.get("midpoint_imputation_performed") is not False
        or manifest.get("whole_household_total_available") is not False
    ):
        raise ValueError("unsupported or unapproved litre run")
    required = {
        "unit-policy.json",
        "publication-evidence.json",
        "daily-manifest.json",
        "daily-source-manifest.json",
        "water-daily-litres.parquet",
        "hotWater-daily-litres.parquet",
    }
    names = [a["path"] for a in manifest["artifacts"]]
    if len(names) != len(set(names)) or set(names) != required:
        raise ValueError("litre run requires its six distinct artifacts")
    for item in manifest["artifacts"]:
        path = (directory / item["path"]).resolve()
        if not path.is_relative_to(directory) or file_sha(path) != item["sha256"]:
            raise ValueError("litre artifact checksum mismatch")
    policy = json.loads((directory / "unit-policy.json").read_text(encoding="utf-8"))
    evidence = json.loads((directory / "publication-evidence.json").read_text(encoding="utf-8"))
    source = json.loads((directory / "daily-source-manifest.json").read_text(encoding="utf-8"))
    daily = json.loads((directory / "daily-manifest.json").read_text(encoding="utf-8"))
    if (
        file_sha(directory / "unit-policy.json") != manifest["unit_policy_sha256"]
        or file_sha(directory / "daily-manifest.json") != manifest["daily_manifest_sha256"]
        or file_sha(directory / "daily-source-manifest.json") != daily["source_manifest_sha256"]
        or source["policy_sha256"] != manifest["unit_policy_sha256"]
        or evidence["sha256"] != manifest["manuscript_sha256"]
        or source["archive_sha256"] != policy["archive_sha256"]
    ):
        raise ValueError("litre run evidence or source lineage differs")
    rows = 0
    for component in ("water", "hotWater"):
        review = policy["components"][component]["unit_review"]
        if (
            review != source["components"][component]["unit_review"]
            or review.get("evidence_sha256") != evidence["sha256"]
        ):
            raise ValueError("litre unit review differs from evidence or source snapshot")
        path = directory / f"{component}-daily-litres.parquet"
        table = pq.read_table(path)
        if any(not pa.types.is_decimal(table[k + "_liters"].type) for k in VOLUME_COLUMNS):
            raise ValueError("litre columns require exact Arrow decimal types")
        records = table.to_pylist()
        expected_rows = manifest["components"][component]["rows"]
        item = next(a for a in manifest["artifacts"] if a["path"] == path.name)
        if len(records) != expected_rows or item["rows"] != expected_rows:
            raise ValueError("litre row count differs from inventory")
        if litre_rows(records, review) != records:
            raise ValueError("litre values differ from exact source scaling")
        rows += len(records)
    return {
        "verified": True,
        "rows": rows,
        "artifacts": len(required),
        "model_training_allowed": False,
    }
