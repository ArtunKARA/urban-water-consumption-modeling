"""Tests for synthetic delivery packages, independent expected truths, and source TOMLs."""

import ast
import csv
import hashlib
import io
import json
import tomllib
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import get_args

import pytest
from urban_water.db import PROJECT_ROOT
from urban_water.sources.config import SourceSpec, load_source, validate_options
from urban_water.sources.normalizers import NormalizationError, get_normalizer
from urban_water.sources.registration import RegistryDocument
from urban_water_cli import main as cli_main
from urban_water_simulator import generate
from urban_water_simulator.delivery_fixtures import generate_delivery_packages

REPO_SOURCE_TOMLS = (
    "configs/sources/short-delivery.toml",
    "configs/sources/short-alt-columns.toml",
    "configs/sources/short-correction.toml",
    "configs/sources/long-delivery.toml",
    "configs/sources/long-late-intraday.toml",
    "configs/sources/long-target-outcome.toml",
)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_csv_rows(path: Path, *, delimiter: str = ",") -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        header = next(reader)
        rows = [dict(zip(header, cells, strict=True)) for cells in reader]
    return header, rows


def test_delivery_fixtures_does_not_import_core_or_research():
    source_path = PROJECT_ROOT / "packages/simulator/src/urban_water_simulator/delivery_fixtures.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert "urban_water" not in imported_roots
    assert "urban_water_research" not in imported_roots


def test_package_layout_and_registry_validation(tmp_path):
    root = tmp_path / "packages"
    manifest = generate_delivery_packages(root)

    assert manifest["seed"] == 20261126
    expected_dir = root / "expected"
    assert sorted(p.name for p in expected_dir.iterdir()) == [
        "expected_long.json",
        "expected_short.json",
    ]
    for data_dir in (root / "short", root / "long", root / "supplemental"):
        assert not any("expected" in p.name or "truth" in p.name for p in data_dir.iterdir())

    short_reg = RegistryDocument.model_validate_json(
        (root / "short/registry.json").read_text(encoding="utf-8")
    )
    assert [e.household_code for e in short_reg.entries] == [
        "SHORT-H01",
        "SHORT-H02",
        "SHORT-H03",
    ]
    assert short_reg.entries[1].kind == "pulse"
    assert short_reg.entries[1].liters_per_pulse == Decimal("0.5")

    long_reg = RegistryDocument.model_validate_json(
        (root / "long/registry.json").read_text(encoding="utf-8")
    )
    assert [e.household_code for e in long_reg.entries] == [
        "LONG-H01",
        "LONG-H02",
        "LONG-H03",
        "LONG-H04",
    ]
    assert long_reg.entries[3].valid_from == datetime.fromisoformat("2026-02-04T00:00:00+03:00")


def test_short_package_rows_alt_columns_bad_header_and_truths(tmp_path):
    root = tmp_path / "packages"
    generate_delivery_packages(root)

    header, std_rows = _read_csv_rows(root / "short/measurements.csv")
    alt_header, alt_rows = _read_csv_rows(
        root / "short/measurements_alt_columns.csv", delimiter=";"
    )
    assert header == [
        "reading_id",
        "stream_code",
        "revision",
        "kind",
        "period_start",
        "period_end",
        "arrived_at",
        "value",
        "unit",
    ]
    assert alt_header == [
        "olay_kodu",
        "akis_no",
        "rev",
        "olcum_turu",
        "baslangic_ani",
        "bitis_ani",
        "alim_ani",
        "okuma_degeri",
        "olcu_birimi",
    ]
    assert len(std_rows) == 9
    assert len(alt_rows) == 9
    for std_row, alt_row in zip(std_rows, alt_rows, strict=True):
        assert list(std_row.values()) == list(alt_row.values())

    bad_spec = load_source(root / "configs/short-bad-header.toml", "meter_readings")
    normalizer = get_normalizer(bad_spec.contract, bad_spec.parser, bad_spec.options)
    bad_bytes = (root / "short/measurements_bad_header.csv").read_bytes()
    with pytest.raises(NormalizationError, match="missing a mapped column"):
        list(normalizer.rows(io.BytesIO(bad_bytes), 65536, 100))

    expected = json.loads((root / "expected/expected_short.json").read_text(encoding="utf-8"))
    init = expected["initial"]
    assert init["latest_delivery"]["input_rows"] == 9
    assert init["latest_delivery"]["accepted_rows"] == 7
    assert init["unique_canonical_measurements"] == 6
    assert init["latest_delivery"]["quarantined_rows"] == 2
    assert init["latest_delivery"]["quarantine_by_code"] == {
        "invalid_contract": 1,
        "unknown_stream": 1,
    }
    assert [(q["row_no"], q["code"]) for q in init["latest_delivery"]["quarantine_issues"]] == [
        (8, "unknown_stream"),
        (9, "invalid_contract"),
    ]
    assert Decimal(init["observed_liters"]) == Decimal("42.50")
    assert Decimal(init["unallocated_liters"]) == Decimal("5.00")
    assert init["diagnostics"] == {"cross_bucket_interval": 1}
    by_hh_init = {
        r["household_code"]: Decimal(r["observed_liters"]) for r in init["daily_household_totals"]
    }
    assert by_hh_init == {"SHORT-H01": Decimal("26.00"), "SHORT-H02": Decimal("16.50")}

    after = expected["after_correction"]
    assert Decimal(after["observed_liters"]) == Decimal("46.50")
    assert Decimal(after["unallocated_liters"]) == Decimal("5.00")
    by_hh_after = {
        r["household_code"]: Decimal(r["observed_liters"]) for r in after["daily_household_totals"]
    }
    assert by_hh_after == {"SHORT-H01": Decimal("30.00"), "SHORT-H02": Decimal("16.50")}


def test_long_package_causal_intraday_exclusion_and_target_truths(tmp_path):
    root = tmp_path / "packages"
    generate_delivery_packages(root, seed=20261126)

    _, init_rows = _read_csv_rows(root / "long/measurements_initial.csv")
    _, late_rows = _read_csv_rows(root / "long/measurements_late_intraday.csv")
    _, target_rows = _read_csv_rows(root / "long/measurements_target_outcome.csv")

    assert len(init_rows) == 3 * (43 * 24 + 22) + (9 * 24 + 22)
    assert len(late_rows) == 5
    assert len(target_rows) == 4 + 4 * 24

    assert all(not r["period_start"].startswith("2026-02-14") for r in init_rows)
    assert all(not r["period_start"].startswith("2026-02-14") for r in late_rows)
    for row in init_rows + late_rows + target_rows:
        val = Decimal(row["value"])
        assert val >= Decimal("1.00")
        assert val == val.quantize(Decimal("0.01"))

    expected = json.loads((root / "expected/expected_long.json").read_text(encoding="utf-8"))
    assert expected["eligibility"]["eligible_households"] == ["LONG-H01", "LONG-H02", "LONG-H03"]
    assert expected["eligibility"]["excluded_households"] == [
        {
            "household_code": "LONG-H04",
            "target_day": "2026-02-14",
            "reason": "history_grid_incomplete",
            "available_complete_history_days": 9,
            "required_lookback_days": 28,
        }
    ]

    init_18 = expected["initial"]["intraday_availability"]["18:00"]
    late_18 = expected["after_late_intraday"]["intraday_availability"]["18:00"]
    assert init_18 == late_18
    for hh in ("LONG-H01", "LONG-H02", "LONG-H03", "LONG-H04"):
        assert init_18["by_household"][hh]["available_hours"] == 17

    init_23 = expected["initial"]["intraday_availability"]["23:00"]["by_household"]
    late_23 = expected["after_late_intraday"]["intraday_availability"]["23:00"]["by_household"]
    for hh in ("LONG-H01", "LONG-H02", "LONG-H03", "LONG-H04"):
        assert init_23[hh]["available_hours"] == 22
        assert late_23[hh]["available_hours"] == 22
    assert Decimal(late_23["LONG-H01"]["observed_liters"]) == (
        Decimal(init_23["LONG-H01"]["observed_liters"]) + Decimal("12.00")
    )
    for hh in ("LONG-H02", "LONG-H03", "LONG-H04"):
        assert late_23[hh] == init_23[hh]

    # Independently re-sum initial CSV and target outcome CSV in the test to cross-check truth JSON.
    init_sum = sum((Decimal(r["value"]) for r in init_rows), Decimal(0))
    assert Decimal(expected["initial"]["total_observed_liters"]) == init_sum

    target_day_sums = {
        "LONG-H01": Decimal(0),
        "LONG-H02": Decimal(0),
        "LONG-H03": Decimal(0),
        "LONG-H04": Decimal(0),
    }
    stream_to_hh = {f"LONG-S0{i}": f"LONG-H0{i}" for i in range(1, 5)}
    for row in target_rows:
        if row["period_start"].startswith("2026-02-14"):
            target_day_sums[stream_to_hh[row["stream_code"]]] += Decimal(row["value"])
    actual_truth = expected["after_target_outcome"]["target_day_actual_daily_totals"]
    assert {hh: Decimal(v) for hh, v in actual_truth.items()} == target_day_sums


def test_supplemental_fixtures_and_truths(tmp_path):
    root = tmp_path / "packages"
    generate_delivery_packages(root)
    expected = json.loads((root / "expected/expected_long.json").read_text(encoding="utf-8"))[
        "supplemental"
    ]

    ctx_path = root / "supplemental/household_context.json"
    reg_path = root / "supplemental/regional_total.json"
    curve_path = root / "supplemental/meter_error_curve.json"

    ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    curve = json.loads(curve_path.read_text(encoding="utf-8"))

    assert [r["household_code"] for r in ctx["records"]] == [
        "LONG-H01",
        "LONG-H02",
        "UNKNOWN-H99",
    ]
    assert expected["household_context"]["matched_households_count"] == 2
    assert expected["household_context"]["matched_household_codes"] == ["LONG-H01", "LONG-H02"]
    assert expected["household_context"]["unmatched_household_codes"] == ["UNKNOWN-H99"]
    assert expected["household_context"]["file_sha256"] == _file_sha256(ctx_path)

    assert reg["records"][0]["area_id"] == "AREA-IST-01"
    assert Decimal(reg["records"][0]["value"]) == Decimal("125000.00")
    assert expected["regional_total"]["matched_areas_count"] == 1
    assert expected["regional_total"]["file_sha256"] == _file_sha256(reg_path)

    assert [c["meter_code"] for c in curve["curves"]] == ["LONG-M01", "OTHER-M99"]
    assert expected["meter_error_curve"]["matched_meters_count"] == 1
    assert expected["meter_error_curve"]["matched_meter_codes"] == ["LONG-M01"]
    assert expected["meter_error_curve"]["file_sha256"] == _file_sha256(curve_path)


def test_generation_is_deterministic_with_seed(tmp_path):
    run_a = tmp_path / "a"
    run_b = tmp_path / "b"
    run_other = tmp_path / "other"

    generate_delivery_packages(run_a, seed=20261126)
    generate_delivery_packages(run_b, seed=20261126)
    generate_delivery_packages(run_other, seed=999)

    for rel in (
        "short/measurements.csv",
        "short/measurements_alt_columns.csv",
        "short/measurements_correction.csv",
        "long/measurements_initial.csv",
        "long/measurements_late_intraday.csv",
        "long/measurements_target_outcome.csv",
        "expected/expected_short.json",
        "expected/expected_long.json",
    ):
        assert (run_a / rel).read_bytes() == (run_b / rel).read_bytes()

    assert (run_a / "long/measurements_initial.csv").read_bytes() != (
        run_other / "long/measurements_initial.csv"
    ).read_bytes()
    assert (run_a / "short/measurements.csv").read_bytes() == (
        run_other / "short/measurements.csv"
    ).read_bytes()


def test_self_contained_and_repo_source_tomls_validate(tmp_path, monkeypatch):
    root = tmp_path / "packages"
    manifest = generate_delivery_packages(root)

    monkeypatch.chdir(tmp_path)
    for cfg in manifest["configs"]["files"]:
        spec = load_source(Path(cfg), "meter_readings")
        assert Path(spec.path).is_file()

    for rel in REPO_SOURCE_TOMLS:
        spec = load_source(PROJECT_ROOT / rel, "meter_readings")
        assert spec.data_kind == "synthetic"
        assert spec.receipt_basis == "source_receipt"
        assert spec.value_semantics == "as_delivered"
        assert spec.reader == "local_file_v1"
        assert spec.normalizer == "mapped_csv_v1"

    assert (
        load_source(
            PROJECT_ROOT / "configs/sources/short-alt-columns.toml", "meter_readings"
        ).delimiter
        == ";"
    )

    template_path = PROJECT_ROOT / "configs/sources/isu-manas-template.toml"
    raw = tomllib.loads(template_path.read_text(encoding="utf-8"))
    assert set(raw) == {"sources"}
    entry = raw["sources"]["meter_readings"]
    assert entry["namespace"] == "isu-manas-pilot"
    assert entry["data_kind"] == "institutional"
    assert entry["reader"] == "local_file_v1"
    assert entry["normalizer"] == "mapped_csv_v1"
    assert entry["path_env"] == "UW_INSTITUTIONAL_SOURCE_PATH"
    assert entry["receipt_basis"] == "source_receipt"
    assert entry["value_semantics"] == "as_delivered"
    validate_options(
        "mapped_csv_v1",
        {
            "fields": entry["fields"],
            "constants": entry.get("constants", {}),
            "delimiter": entry.get("delimiter", ","),
        },
    )
    if "institutional" in get_args(SourceSpec.model_fields["data_kind"].annotation):
        dummy_csv = tmp_path / "institutional_sample.csv"
        dummy_csv.write_text("MANAS_OLAY_ID\n", encoding="utf-8")
        monkeypatch.setenv("UW_INSTITUTIONAL_SOURCE_PATH", str(dummy_csv))
        spec = load_source(template_path, "meter_readings")
        assert spec.data_kind == "institutional"


def test_legacy_uw_simulate_is_completely_unchanged(tmp_path, capsys):
    direct = generate(tmp_path / "direct", households=2, days=2, seed=42)
    assert direct["truth"] == {
        "profile": "correctness-v1",
        "seed": 42,
        "households": 2,
        "days": 2,
        "pulse_count": 2208,
        "expected_daily_liters": {
            "H0001/2026-01-01": "54.0",
            "H0001/2026-01-02": "54.0",
            "H0002/2026-01-01": "56.4",
            "H0002/2026-01-02": "56.4",
        },
    }

    cli_dir = tmp_path / "cli"
    cli_main.main(["simulate", str(cli_dir), "--households", "2", "--days", "2", "--seed", "42"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["truth"] == direct["truth"]
    assert Path(payload["source"]).read_bytes() == Path(direct["source"]).read_bytes()


def test_prepare_delivery_packages_script_writes_safe_envs(tmp_path, capsys, monkeypatch):
    import scripts.prepare_delivery_packages as prep

    # Isolate from repo .env to verify template fallback and zero secret emission.
    monkeypatch.setattr(prep, "PROJECT_ROOT", tmp_path)
    out = tmp_path / "deliveries/packages"
    summary = prep.prepare(out, seed=20261126, init_dbs=False)
    assert summary["prepared"] is True
    assert summary["dbs_initialized"] is False

    short_env = (tmp_path / "deliveries/short.env").read_text(encoding="utf-8")
    long_env = (tmp_path / "deliveries/long.env").read_text(encoding="utf-8")
    assert "urban_water_delivery_short" in short_env
    assert "storage-short" in short_env
    assert "urban_water_delivery_long" in long_env
    assert "storage-long" in long_env

    monkeypatch.setattr("sys.argv", ["prepare_delivery_packages.py", "--output", str(out)])
    prep.main()
    stdout = capsys.readouterr().out
    parsed = json.loads(stdout)
    assert parsed["prepared"] is True
    assert "CHANGE_ME" not in stdout
    assert "password=" not in stdout


def test_prepare_delivery_packages_reads_env_dsn_without_printing_secret(
    tmp_path, capsys, monkeypatch
):
    import scripts.prepare_delivery_packages as prep

    secret = "super-secret-delivery-token-987"
    (tmp_path / ".env").write_text(
        f"UW_DATABASE_URL=postgresql://urban_water:{secret}@127.0.0.1:55432/urban_water\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(prep, "PROJECT_ROOT", tmp_path)
    out = tmp_path / "deliveries/packages"
    monkeypatch.setattr("sys.argv", ["prepare_delivery_packages.py", "--output", str(out)])
    prep.main()
    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err
    parsed = json.loads(captured.out)
    assert parsed["environments"]["short"]["template"] is False
    assert parsed["environments"]["long"]["template"] is False

    short_env = (tmp_path / "deliveries/short.env").read_text(encoding="utf-8")
    long_env = (tmp_path / "deliveries/long.env").read_text(encoding="utf-8")
    assert secret in short_env and "urban_water_delivery_short" in short_env
    assert secret in long_env and "urban_water_delivery_long" in long_env
