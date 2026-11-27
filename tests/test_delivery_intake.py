"""End-to-end PostgreSQL acceptance tests for single-command delivery intake and F01."""

import json
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import reading
from urban_water.datasets import verify_dataset
from urban_water.db import PROJECT_ROOT, connect, migrate
from urban_water.delivery import deliver
from urban_water.files import file_sha
from urban_water.ingestion import accept, claim_source, work_once
from urban_water.settings import Settings
from urban_water.sources import SourceSpec
from urban_water.sources.normalizers import MappedCsv
from urban_water.sources.registration import register_file
from urban_water_cli import main as cli_main
from urban_water_research.field_forecast import evaluate_delivery_forecasts
from urban_water_simulator.delivery_fixtures import generate_delivery_packages

pytestmark = [pytest.mark.postgres, pytest.mark.research]


@contextmanager
def _http_bytes(body: bytes):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/delivery.csv"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _fresh_settings(base_settings: Settings, *, environment: str = "synthetic") -> Settings:
    return replace(
        base_settings,
        environment=environment,
        study_code=f"{environment}-delivery-test",
        cohort_code="cohort-v1",
        timezone="Europe/Istanbul",
    )


def _write_env_file(path: Path, settings: Settings) -> Path:
    values = {
        "UW_ENV": settings.environment,
        "UW_DATABASE_URL": settings.database_url,
        "UW_STORAGE_ROOT": str(settings.storage_root),
        "UW_STUDY_CODE": settings.study_code,
        "UW_COHORT_CODE": settings.cohort_code,
        "UW_TIMEZONE": settings.timezone,
        "UW_CHUNK_SIZE": str(settings.chunk_size),
    }
    path.write_text(
        "".join(f"{key}={json.dumps(val)}\n" for key, val in values.items()),
        encoding="utf-8",
    )
    return path


def test_short_delivery_cli_matches_independent_truth_and_is_idempotent(
    restore_settings, tmp_path, capsys
):
    packages_root = tmp_path / "packages"
    manifest = generate_delivery_packages(packages_root)
    expected = json.loads(Path(manifest["expected"]["short"]).read_text(encoding="utf-8"))

    env_settings = _fresh_settings(restore_settings)
    env_file = _write_env_file(tmp_path / "short.env", env_settings)
    out_dir = tmp_path / "reports"
    cfg_path = Path(manifest["configs"]["directory"]) / "short-delivery.toml"
    reg_path = Path(manifest["short"]["registry"])

    cli_main.main(
        [
            "--env-file",
            str(env_file),
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_path),
            "--registry",
            str(reg_path),
            "--output-dir",
            str(out_dir),
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["format"] == "urban-water.delivery-report.v1"
    assert report["status"] == "partial"
    assert report["elapsed_seconds"] >= 0
    assert Path(report["report_path"]).is_file()
    assert Path(report["markdown_report_path"]).is_file()
    assert (out_dir / "latest.json").is_file()

    init = expected["initial"]
    d_scope = report["delivery_scope"]
    assert d_scope["duplicate_delivery"] is False
    assert d_scope["input_rows"] == init["latest_delivery"]["input_rows"]
    assert d_scope["accepted_rows"] == init["latest_delivery"]["accepted_rows"]
    assert d_scope["newly_published_measurements"] == init["unique_canonical_measurements"]
    assert d_scope["quarantined_rows"] == init["latest_delivery"]["quarantined_rows"]
    assert d_scope["quarantine_by_code"] == init["latest_delivery"]["quarantine_by_code"]
    assert [(q["row_no"], q["code"]) for q in d_scope["quarantine_issues"]] == [
        (q["row_no"], q["code"]) for q in init["latest_delivery"]["quarantine_issues"]
    ]
    assert all(
        q["locator"] == f"source:{d_scope['source_id']}:row:{q['row_no']}"
        for q in d_scope["quarantine_issues"]
    )
    assert d_scope["matched_households"] == ["SHORT-H01", "SHORT-H02", "SHORT-H03"]

    c_scope = report["cohort_scope"]
    assert c_scope["datasets_verified"] is True
    assert Decimal(c_scope["observed_liters"]) == Decimal(init["observed_liters"])
    assert Decimal(c_scope["unallocated_liters"]) == Decimal(init["unallocated_liters"])
    assert c_scope["diagnostics"] == init["diagnostics"]
    assert c_scope["transmission_continuity"]["coverage_status"] == "unknown"
    assert (
        c_scope["transmission_continuity"]["reason"]
        == "expected_transmission_frequency_not_declared"
    )
    actual_daily = {
        (r["household_code"], r["local_date"]): Decimal(r["observed_liters"])
        for r in c_scope["daily_household_totals"]
    }
    expected_daily = {
        (r["household_code"], r["local_date"]): Decimal(r["observed_liters"])
        for r in init["daily_household_totals"]
    }
    assert actual_daily == expected_daily

    forecast = report["forecast_report"]
    assert forecast["status"] == "insufficient_data"
    assert "history_grid_incomplete" in forecast["reason_codes"]
    assert {e["household_code"] for e in forecast["exclusions"]} == {
        "SHORT-H01",
        "SHORT-H02",
        "SHORT-H03",
    }

    # Re-delivering the exact same file must not double observed volume.
    cli_main.main(
        [
            "--env-file",
            str(env_file),
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_path),
            "--output-dir",
            str(out_dir),
        ]
    )
    second = json.loads(capsys.readouterr().out)
    assert second["delivery_scope"]["duplicate_delivery"] is True
    assert second["delivery_scope"]["newly_published_measurements"] == 0
    assert Decimal(second["cohort_scope"]["observed_liters"]) == Decimal(init["observed_liters"])
    assert Decimal(second["cohort_scope"]["unallocated_liters"]) == Decimal(
        init["unallocated_liters"]
    )


def test_alt_columns_and_http_produce_identical_canonical_events(
    settings, restore_settings, tmp_path, monkeypatch
):
    packages_root = tmp_path / "packages"
    manifest = generate_delivery_packages(packages_root)
    cfg_dir = Path(manifest["configs"]["directory"])
    reg_path = Path(manifest["short"]["registry"])

    s1 = _fresh_settings(settings)
    migrate(s1)
    r1 = deliver(
        s1,
        cfg_dir / "short-delivery.toml",
        registry_path=reg_path,
        output_dir=tmp_path / "out1",
        no_forecast=True,
    )

    s2 = _fresh_settings(restore_settings)
    migrate(s2)
    r2 = deliver(
        s2,
        cfg_dir / "short-alt-columns.toml",
        registry_path=reg_path,
        output_dir=tmp_path / "out2",
        no_forecast=True,
    )

    assert (
        r1["cohort_scope"]["daily_household_totals"] == r2["cohort_scope"]["daily_household_totals"]
    )
    assert r1["cohort_scope"]["unallocated_liters"] == r2["cohort_scope"]["unallocated_liters"]
    assert r1["delivery_scope"]["quarantine_by_code"] == r2["delivery_scope"]["quarantine_by_code"]

    with connect(s1) as c1, connect(s2) as c2:
        rows1 = [
            (r["event_id"], r["revision"], r["kind"], r["occurred_at"], r["liters"])
            for r in c1.execute("SELECT * FROM current_measurement ORDER BY event_id, revision")
        ]
        rows2 = [
            (r["event_id"], r["revision"], r["kind"], r["occurred_at"], r["liters"])
            for r in c2.execute("SELECT * FROM current_measurement ORDER BY event_id, revision")
        ]
    assert rows1 == rows2

    # Deliver the semicolon alt-columns CSV over local HTTP into the first DB (same namespace).
    http_cfg = tmp_path / "http-alt.toml"
    http_cfg.write_text(
        "[sources.meter_readings]\n"
        'namespace = "short-delivery"\n'
        'family = "meter_measurements"\n'
        'data_kind = "synthetic"\n'
        'reader = "http_file_v1"\n'
        'normalizer = "mapped_csv_v1"\n'
        'url_env = "UW_TEST_DELIVERY_URL"\n'
        'receipt_basis = "source_receipt"\n'
        'value_semantics = "as_delivered"\n'
        'delimiter = ";"\n\n'
        "[sources.meter_readings.fields]\n"
        'event_id = "olay_kodu"\n'
        'stream_code = "akis_no"\n'
        'revision = "rev"\n'
        'kind = "olcum_turu"\n'
        'interval_start = "baslangic_ani"\n'
        'occurred_at = "bitis_ani"\n'
        'received_at = "alim_ani"\n'
        'value = "okuma_degeri"\n'
        'unit = "olcu_birimi"\n',
        encoding="utf-8",
    )
    alt_bytes = Path(manifest["short"]["measurements_alt_columns"]).read_bytes()
    with _http_bytes(alt_bytes) as url:
        monkeypatch.setenv("UW_TEST_DELIVERY_URL", url)
        r3 = deliver(
            s1,
            http_cfg,
            output_dir=tmp_path / "out1",
            no_forecast=True,
        )
    assert r3["delivery_scope"]["newly_published_measurements"] == 0
    assert Decimal(r3["cohort_scope"]["observed_liters"]) == Decimal(
        r1["cohort_scope"]["observed_liters"]
    )
    with connect(s1) as conn:
        assert conn.execute("SELECT count(*) AS n FROM measurement").fetchone()["n"] == 6


def test_shared_queue_isolation_interrupted_resume_and_correction_snapshot(
    restore_settings, tmp_path
):
    packages_root = tmp_path / "packages"
    manifest = generate_delivery_packages(packages_root)
    expected = json.loads(Path(manifest["expected"]["short"]).read_text(encoding="utf-8"))
    cfg_dir = Path(manifest["configs"]["directory"])
    reg_path = Path(manifest["short"]["registry"])

    s = _fresh_settings(restore_settings)
    migrate(s)
    register_file(s, reg_path)

    # Enqueue an unrelated job first in the shared queue; it must not fulfill short-delivery.
    other_file = tmp_path / "other.jsonl"
    other_file.write_text(json.dumps(reading(event="other-e1")) + "\n", encoding="utf-8")
    other_accepted = accept(s, other_file)

    # Simulate an interrupted short-delivery job at checkpoint=3 with an active lease.
    spec = SourceSpec.model_validate(
        {
            "namespace": "short-delivery",
            "data_kind": "synthetic",
            "reader": "local_file_v1",
            "normalizer": "mapped_csv_v1",
            "path": manifest["short"]["measurements"],
            "fields": {
                "event_id": "reading_id",
                "stream_code": "stream_code",
                "revision": "revision",
                "kind": "kind",
                "interval_start": "period_start",
                "occurred_at": "period_end",
                "received_at": "arrived_at",
                "value": "value",
                "unit": "unit",
            },
        }
    )
    short_accepted = accept(s, Path(manifest["short"]["measurements"]), source=spec)
    # Process only the unrelated queued job.
    assert work_once(s)["state"] in {"succeeded", "insufficient_data"}
    with connect(s) as conn:
        other_job = conn.execute(
            "SELECT state FROM job WHERE source_id=%s", (other_accepted["source_id"],)
        ).fetchone()
        assert other_job["state"] == "succeeded"

    # Simulate short job paused mid-flight while another active lease holds it -> busy/unfinished.
    job = claim_source(s, short_accepted["source_id"])
    assert job is not None
    with connect(s) as conn:
        conn.execute("UPDATE job SET checkpoint=3 WHERE id=%s", (job["id"],))
    out_dir = tmp_path / "reports"
    with pytest.raises(RuntimeError, match="did not succeed"):
        deliver(s, cfg_dir / "short-delivery.toml", output_dir=out_dir, no_forecast=True)
    assert not (out_dir / "latest.json").exists()

    # Expire the interrupted lease so deliver resumes from checkpoint=3 and completes.
    with connect(s) as conn:
        conn.execute(
            "UPDATE job SET lease_until=clock_timestamp()-interval '5 seconds' WHERE id=%s",
            (job["id"],),
        )
    report1 = deliver(s, cfg_dir / "short-delivery.toml", output_dir=out_dir, no_forecast=True)
    assert Decimal(report1["cohort_scope"]["observed_liters"]) == Decimal(
        expected["initial"]["observed_liters"]
    )
    first_day_ds = report1["cohort_scope"]["dataset_ids"]["day"]

    # Apply rev=2 correction delivery -> total rises from 42.50 to 46.50, old snapshot stays valid.
    report2 = deliver(s, cfg_dir / "short-correction.toml", output_dir=out_dir, no_forecast=True)
    assert Decimal(report2["cohort_scope"]["observed_liters"]) == Decimal(
        expected["after_correction"]["observed_liters"]
    )
    by_hh = {
        r["household_code"]: Decimal(r["observed_liters"])
        for r in report2["cohort_scope"]["daily_household_totals"]
    }
    assert by_hh == {"SHORT-H01": Decimal("30.00"), "SHORT-H02": Decimal("16.50")}
    assert verify_dataset(s, first_day_ds)["verified"] is True


def test_bad_header_structural_error_and_mixed_csv_empty_interval_start(restore_settings, tmp_path):
    packages_root = tmp_path / "packages"
    manifest = generate_delivery_packages(packages_root)
    cfg_dir = Path(manifest["configs"]["directory"])
    reg_path = Path(manifest["short"]["registry"])

    s = _fresh_settings(restore_settings)
    migrate(s)
    register_file(s, reg_path)
    out_dir = tmp_path / "reports"

    with pytest.raises(RuntimeError, match="did not succeed"):
        deliver(s, cfg_dir / "short-bad-header.toml", output_dir=out_dir, no_forecast=True)
    assert not (out_dir / "latest.json").exists()
    with connect(s) as conn:
        assert conn.execute("SELECT count(*) AS n FROM measurement").fetchone()["n"] == 0

    # Verify MappedCsv still quarantines interval rows whose interval_start is blank.
    normalizer = MappedCsv(
        "synthetic.measurement.v1",
        {
            "fields": {
                "event_id": "reading_id",
                "stream_code": "stream_code",
                "kind": "kind",
                "interval_start": "period_start",
                "occurred_at": "period_end",
                "received_at": "arrived_at",
                "value": "value",
                "unit": "unit",
            },
            "constants": {},
            "delimiter": ",",
        },
    )
    import io

    bad_interval_csv = (
        b"reading_id,stream_code,kind,period_start,period_end,arrived_at,value,unit\n"
        b"e1,SHORT-S01,interval,,2026-03-01T09:00:00+03:00,2026-03-01T09:05:00+03:00,5,L\n"
    )
    parsed = list(normalizer.rows(io.BytesIO(bad_interval_csv), 65536, 10))
    assert len(parsed) == 1 and parsed[0].record is None and parsed[0].issue == "invalid_contract"


def test_no_forecast_and_model_error_are_separated_from_insufficient_data(
    restore_settings, tmp_path, monkeypatch
):
    packages_root = tmp_path / "packages"
    manifest = generate_delivery_packages(packages_root)
    cfg_dir = Path(manifest["configs"]["directory"])
    reg_path = Path(manifest["short"]["registry"])
    s = _fresh_settings(restore_settings)
    migrate(s)

    r_no = deliver(
        s,
        cfg_dir / "short-delivery.toml",
        registry_path=reg_path,
        output_dir=tmp_path / "out_no",
        no_forecast=True,
    )
    assert r_no["forecast_report"]["status"] == "not_requested"
    assert r_no["forecast_report"]["reason_codes"] == ["forecast_disabled_by_flag"]

    import urban_water_research.field_forecast as ff

    def explode(**_kwargs):
        raise ValueError("synthetic forecast failure")

    monkeypatch.setattr(ff, "evaluate_delivery_forecasts", explode)
    r_err = deliver(
        s,
        cfg_dir / "short-delivery.toml",
        output_dir=tmp_path / "out_err",
        no_forecast=False,
    )
    assert r_err["forecast_report"]["status"] == "model_error"
    assert r_err["forecast_report"]["reason_codes"] == ["ValueError"]
    assert Decimal(r_err["cohort_scope"]["observed_liters"]) == Decimal("42.50")


def test_long_delivery_forecasts_late_intraday_target_outcome_and_supplemental(
    restore_settings, tmp_path
):
    packages_root = tmp_path / "packages"
    manifest = generate_delivery_packages(packages_root, seed=20261126)
    expected = json.loads(Path(manifest["expected"]["long"]).read_text(encoding="utf-8"))
    cfg_dir = Path(manifest["configs"]["directory"])
    reg_path = Path(manifest["long"]["registry"])
    out_dir = tmp_path / "long_reports"

    s = _fresh_settings(restore_settings)
    migrate(s)

    # 1. Initial long delivery: 2026-02-14 is absent; 18:00 and 23:00 forecasts are issued & saved.
    r1 = deliver(
        s,
        cfg_dir / "long-delivery.toml",
        registry_path=reg_path,
        output_dir=out_dir,
    )
    assert Decimal(r1["cohort_scope"]["observed_liters"]) == Decimal(
        expected["initial"]["total_observed_liters"]
    )
    f1 = r1["forecast_report"]
    assert f1["status"] == "partial"
    assert f1["target_day"] == "2026-02-14"
    assert f1["evaluation"]["status"] == "pending_actual_target"
    assert len(f1["predictions"]) == 3 * 2 * 3  # 3 households x 2 hours x 3 methods = 18
    assert {p["household_code"] for p in f1["predictions"]} == {
        "LONG-H01",
        "LONG-H02",
        "LONG-H03",
    }
    assert {e["household_code"] for e in f1["exclusions"]} == {"LONG-H04"}
    assert all(e["reason"] == "history_grid_incomplete" for e in f1["exclusions"])
    assert all("available_complete_history_days=9" in e["detail"] for e in f1["exclusions"])

    saved_18_init = {
        (p["household_code"], p["method"]): (
            p["predicted_liters"],
            p["features_sha256"],
            p["originally_issued_run_id"],
        )
        for p in f1["predictions"]
        if p["issuance_hour"] == 18
    }
    basic_report_path = Path(r1["report_path"])
    basic_report_sha = file_sha(basic_report_path)

    # 2. Late intraday delivery (rev=2 at 19:30+03:00): 18:00 predictions stay unchanged.
    r2 = deliver(s, cfg_dir / "long-late-intraday.toml", output_dir=out_dir)
    f2 = r2["forecast_report"]
    saved_18_late = {
        (p["household_code"], p["method"]): (
            p["predicted_liters"],
            p["features_sha256"],
            p["originally_issued_run_id"],
        )
        for p in f2["predictions"]
        if p["issuance_hour"] == 18
    }
    assert saved_18_late == saved_18_init

    # Also verify independently against expected_long.json's causal 18:00/23:00 intraday views
    # in a fresh storage root (confirming 18:00 ignores 19:30 while 23:00 sees +12.00 L).
    from urban_water.datasets import freeze
    from urban_water.delivery import _query_receipt_records

    hour_ds = freeze(s, "hour")
    fresh_eval = evaluate_delivery_forecasts(
        hourly_dataset_path=Path(hour_ds["directory"]) / "observed_volume.parquet",
        manifest=hour_ds,
        receipt_records=_query_receipt_records(s),
        households=["LONG-H01", "LONG-H02", "LONG-H03", "LONG-H04"],
        protocol_path=PROJECT_ROOT / "research/experiments/field-daily-v1.toml",
        storage_root=tmp_path / "fresh_eval_storage",
        run_id="fresh-eval",
    )
    fresh_18 = {
        (p["household_code"], p["method"]): (p["predicted_liters"], p["features_sha256"])
        for p in fresh_eval["predictions"]
        if p["issuance_hour"] == 18
    }
    assert fresh_18 == {k: (v[0], v[1]) for k, v in saved_18_init.items()}
    fresh_23 = {
        (p["household_code"], p["method"]): p["features_sha256"]
        for p in fresh_eval["predictions"]
        if p["issuance_hour"] == 23
    }
    init_23 = {
        (p["household_code"], p["method"]): p["features_sha256"]
        for p in f1["predictions"]
        if p["issuance_hour"] == 23
    }
    assert (
        fresh_23[("LONG-H01", "history_plus_intraday")]
        != init_23[("LONG-H01", "history_plus_intraday")]
    )
    assert (
        fresh_23[("LONG-H02", "history_plus_intraday")]
        == init_23[("LONG-H02", "history_plus_intraday")]
    )

    # 3. Target outcome arrives (2026-02-14 actuals) + supplemental files.
    r3 = deliver(
        s,
        cfg_dir / "long-target-outcome.toml",
        output_dir=out_dir,
        target_day=datetime.fromisoformat("2026-02-14T00:00:00+03:00").date(),
        household_context_path=Path(manifest["supplemental"]["household_context"]),
        regional_total_path=Path(manifest["supplemental"]["regional_total"]),
        meter_error_curve_path=Path(manifest["supplemental"]["meter_error_curve"]),
    )
    f3 = r3["forecast_report"]
    assert f3["evaluation"]["status"] == "evaluated"
    assert f3["evaluation"]["evaluated_predictions_n"] == 18
    assert len(f3["evaluation"]["paired_18_vs_23"]) == 3
    expected_actuals = expected["after_target_outcome"]["target_day_actual_daily_totals"]
    for pred in f3["predictions"]:
        hh = pred["household_code"]
        assert Decimal(str(pred["actual_liters"])) == Decimal(expected_actuals[hh])
        if pred["issuance_hour"] == 18:
            assert (
                pred["predicted_liters"],
                pred["features_sha256"],
                pred["originally_issued_run_id"],
            ) == saved_18_init[(hh, pred["method"])]

    supp = r3["supplemental_analyses"]
    exp_supp = expected["supplemental"]
    assert (
        supp["household_context"]["matched_households_count"]
        == exp_supp["household_context"]["matched_households_count"]
    )
    assert (
        supp["household_context"]["matched_household_codes"]
        == exp_supp["household_context"]["matched_household_codes"]
    )
    assert supp["household_context"]["file_sha256"] == exp_supp["household_context"]["file_sha256"]
    assert (
        supp["regional_total"]["matched_areas_count"]
        == exp_supp["regional_total"]["matched_areas_count"]
    )
    assert Decimal(supp["regional_total"]["total_regional_liters"]) == Decimal(
        exp_supp["regional_total"]["total_regional_liters"]
    )
    assert (
        supp["meter_error_curve"]["matched_meters_count"]
        == exp_supp["meter_error_curve"]["matched_meters_count"]
    )
    assert (
        supp["meter_error_curve"]["matched_meter_codes"]
        == exp_supp["meter_error_curve"]["matched_meter_codes"]
    )

    # Earlier saved basic report file must stay byte-for-byte intact.
    assert file_sha(basic_report_path) == basic_report_sha


def test_institutional_environment_isolation_and_template(restore_settings, tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        Settings(database_url="not-used", storage_root=tmp_path, environment="production")

    inst = _fresh_settings(restore_settings, environment="institutional")
    migrate(inst)

    registry = tmp_path / "inst_registry.json"
    registry.write_text(
        json.dumps(
            {
                "format": "urban-water.registry.v1",
                "entries": [
                    {
                        "household_code": "INST-H01",
                        "meter_code": "INST-M01",
                        "stream_code": "INST-S01",
                        "kind": "interval",
                        "valid_from": "2026-03-01T00:00:00+03:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    csv_path = tmp_path / "inst_sample.csv"
    csv_path.write_text(
        "MANAS_OLAY_ID,MANAS_AKIS_KODU,MANAS_REVIZYON_NO,MANAS_OLCUM_TURU,"
        "MANAS_DONEM_BASLANGIC,MANAS_OLCUM_ZAMANI,MANAS_ALIM_ZAMANI,MANAS_DEGER,MANAS_BIRIM\n"
        "manas-evt-1,INST-S01,1,interval,2026-03-01T10:00:00+03:00,"
        "2026-03-01T11:00:00+03:00,2026-03-01T11:05:00+03:00,18.75,L\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("UW_INSTITUTIONAL_SOURCE_PATH", str(csv_path))

    report = deliver(
        inst,
        PROJECT_ROOT / "configs/sources/isu-manas-template.toml",
        registry_path=registry,
        output_dir=tmp_path / "inst_reports",
        no_forecast=True,
    )
    assert report["environment"] == "institutional"
    assert report["status"] == "ready"
    assert Decimal(report["cohort_scope"]["observed_liters"]) == Decimal("18.75")

    manifest_path = Path(report["cohort_scope"]["dataset_paths"]["day"]).with_name("manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["environment"] == "institutional"
    assert manifest["purpose"] == "institutional-delivery"

    # Synthetic/public_research settings cannot reuse the institutional database.
    with pytest.raises(ValueError, match="separate database"):
        register_file(replace(inst, environment="synthetic"), registry)
    with pytest.raises(ValueError, match="environment"):
        deliver(
            inst,
            PROJECT_ROOT / "configs/sources/local-demo.toml",
            output_dir=tmp_path / "bad_env",
            no_forecast=True,
        )
    assert sys.executable  # Ensure module environment remains intact.
