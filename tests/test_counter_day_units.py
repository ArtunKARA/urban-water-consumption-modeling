from decimal import Decimal, localcontext

import pytest
from urban_water_research.counter_day_units import litre_rows

REVIEW = {
    "status": "verified",
    "unit": "m3",
    "evidence_url": "https://example.test/fixture",
    "evidence_quote": "Fixture unit m3",
}


def row(lower="0.001", upper="0.003", **changes):
    a, b = Decimal(lower), Decimal(upper)
    return {
        "source_unit": "m3",
        "status": "bounded_counter",
        "training_allowed": False,
        "volume_lower_source": a,
        "volume_upper_source": b,
        "bounds_width_source": b - a,
        "point_target_source": None,
        **changes,
    }


def test_scaling_keeps_bounds_not_midpoints_and_does_not_mutate_input():
    original = row()
    result = litre_rows([original], REVIEW)[0]
    assert result["volume_lower_liters"] == 1
    assert result["volume_upper_liters"] == 3
    assert result["bounds_width_liters"] == 2
    assert result["point_target_liters"] is None
    assert result["training_allowed"] is False
    assert "output_unit" not in original


def test_zero_target_and_unresolved_null_are_distinct():
    exact = row("0", "0", status="exact_counter", point_target_source=Decimal(0))
    missing = row(
        status="unresolved",
        **{
            k: None
            for k in (
                "volume_lower_source",
                "volume_upper_source",
                "bounds_width_source",
                "point_target_source",
            )
        },
    )
    a, b = litre_rows([exact, missing], REVIEW)
    assert a["point_target_liters"] == 0
    assert b["point_target_liters"] is None


def test_precision_is_independent_of_calling_decimal_context():
    with localcontext() as ctx:
        ctx.prec = 100
        value = Decimal("0." + "0" * 39 + "1")
        sample = row(
            "0",
            "0",
            volume_lower_source=value,
            volume_upper_source=value,
            status="exact_counter",
            point_target_source=value,
        )
    with localcontext() as ctx:
        ctx.prec = 3
        result = litre_rows([sample], REVIEW)[0]
    assert result["point_target_liters"] == Decimal("1e-37")


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "pending"},
        {"unit": None},
        {"unit": "gallon"},
        {"evidence_url": None},
        {"evidence_quote": ""},
    ],
)
def test_unit_claim_without_usable_evidence_is_rejected(changes):
    with pytest.raises(ValueError, match="verified source unit"):
        litre_rows([row()], {**REVIEW, **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"source_unit": None},
        {"source_unit": "L"},
        {"training_allowed": True},
        {"volume_lower_source": 0.001},
        {"volume_upper_source": Decimal("NaN")},
        {"volume_lower_source": Decimal(-1)},
        {"bounds_width_source": Decimal(2)},
        {"point_target_source": Decimal("0.002")},
        {"status": "exact_counter"},
        {"status": "unresolved"},
    ],
)
def test_inconsistent_or_implicitly_rounded_records_are_rejected(changes):
    with pytest.raises(ValueError):
        litre_rows([row(**changes)], REVIEW)


def test_litre_identity_is_supported_without_double_conversion():
    result = litre_rows([row(source_unit="L")], {**REVIEW, "unit": "L"})[0]
    assert result["volume_lower_liters"] == Decimal("0.001")


@pytest.fixture
def frozen_litres(tmp_path):
    import json

    import pyarrow as pa
    import pyarrow.parquet as pq
    from urban_water.datasets import file_sha

    review = {**REVIEW, "evidence_sha256": "a" * 64}
    components = {k: {"unit_review": review} for k in ("water", "hotWater")}
    policy = {"components": components, "archive_sha256": "b" * 64}
    source = {**policy, "policy_sha256": None}

    def write(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return file_sha(path)

    policy_hash = write("unit-policy.json", policy)
    source["policy_sha256"] = policy_hash
    source_hash = write("daily-source-manifest.json", source)
    daily_hash = write("daily-manifest.json", {"source_manifest_sha256": source_hash})
    write("publication-evidence.json", {"sha256": "a" * 64})
    for component in components:
        values = litre_rows([row()], review)
        inferred = pa.Table.from_pylist(values)
        schema = pa.schema(
            [
                (
                    field.name,
                    pa.decimal256(76, 37) if field.name.endswith("_liters") else field.type,
                )
                for field in inferred.schema
            ]
        )
        pq.write_table(
            pa.Table.from_pylist(values, schema=schema),
            tmp_path / f"{component}-daily-litres.parquet",
        )
    artifacts = [
        {"path": p.name, "sha256": file_sha(p), **({"rows": 1} if p.suffix == ".parquet" else {})}
        for p in sorted(tmp_path.iterdir())
    ]
    manifest = {
        "schema": "urban-water.counter-day-litres.v1",
        "model_training_allowed": False,
        "midpoint_imputation_performed": False,
        "whole_household_total_available": False,
        "unit_policy_sha256": policy_hash,
        "daily_manifest_sha256": daily_hash,
        "manuscript_sha256": "a" * 64,
        "artifacts": artifacts,
        "components": {c: {"rows": 1} for c in components},
    }
    write("manifest.json", manifest)
    return tmp_path, manifest


def test_frozen_litres_verify(frozen_litres):
    from urban_water_research.counter_day_units import verify_litre_run

    path, _ = frozen_litres
    assert verify_litre_run(path) == {
        "verified": True,
        "rows": 2,
        "artifacts": 6,
        "model_training_allowed": False,
    }


def test_changed_parquet_is_detected(frozen_litres):
    from urban_water_research.counter_day_units import verify_litre_run

    path, _ = frozen_litres
    (path / "water-daily-litres.parquet").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_litre_run(path)


def test_changed_training_gate_is_detected(frozen_litres):
    import json

    from urban_water_research.counter_day_units import verify_litre_run

    path, manifest = frozen_litres
    manifest["model_training_allowed"] = True
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="unapproved litre run"):
        verify_litre_run(path)


def test_wrong_numeric_scaling_is_detected_even_with_updated_file_hash(frozen_litres):
    import json

    import pyarrow as pa
    import pyarrow.parquet as pq
    from urban_water.datasets import file_sha
    from urban_water_research.counter_day_units import verify_litre_run

    path, manifest = frozen_litres
    parquet = path / "water-daily-litres.parquet"
    table = pq.read_table(parquet)
    rows = table.to_pylist()
    rows[0]["volume_upper_liters"] = Decimal(4)
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), parquet)
    for item in manifest["artifacts"]:
        if item["path"] == parquet.name:
            item["sha256"] = file_sha(parquet)
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="exact source scaling"):
        verify_litre_run(path)


def test_float_output_is_rejected_even_when_values_compare_equal(frozen_litres):
    import json

    import pyarrow as pa
    import pyarrow.parquet as pq
    from urban_water.datasets import file_sha
    from urban_water_research.counter_day_units import VOLUME_COLUMNS, verify_litre_run

    path, manifest = frozen_litres
    parquet = path / "water-daily-litres.parquet"
    table = pq.read_table(parquet)
    for key in VOLUME_COLUMNS:
        name = key + "_liters"
        table = table.set_column(
            table.schema.get_field_index(name), name, table[name].cast(pa.float64())
        )
    pq.write_table(table, parquet)
    for item in manifest["artifacts"]:
        if item["path"] == parquet.name:
            item["sha256"] = file_sha(parquet)
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="exact Arrow decimal"):
        verify_litre_run(path)
