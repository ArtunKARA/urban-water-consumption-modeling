"""End-to-end delivery intake acceptance proof through the actual CLI in disposable test DBs.

Uses only the marked project-owned local PostgreSQL cluster, never resets an existing DB.
Run from repository root: .\\.venv\\Scripts\\python.exe scripts/prove_delivery_intake.py
"""

import json
import os
import subprocess
import sys
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import psycopg
from dotenv import dotenv_values
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from urban_water.db import PROJECT_ROOT
from urban_water.files import file_sha
from urban_water_simulator.delivery_fixtures import generate_delivery_packages


def _run_cli(env: dict[str, str], *args: str, expect_ok: bool = True) -> dict:
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-m", "urban_water_cli.main", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    wall = round(time.monotonic() - started, 4)
    if expect_ok and result.returncode != 0:
        raise RuntimeError(f"CLI failed ({args}): {result.stdout} {result.stderr}")
    if not expect_ok and result.returncode == 0:
        raise RuntimeError(f"CLI unexpectedly succeeded ({args})")
    return {
        "payload": json.loads(result.stdout),
        "wall_seconds": wall,
        "returncode": result.returncode,
    }


def main() -> None:
    marker = PROJECT_ROOT / "var/dev-postgres/cluster.json"
    state = json.loads(marker.read_text(encoding="utf-8"))
    original = dotenv_values(PROJECT_ROOT / ".env").get("UW_DATABASE_URL", "")
    info = conninfo_to_dict(original)
    if (
        state.get("owner") != "urban-water-synthetic-v1"
        or info.get("host") != "127.0.0.1"
        or info.get("port") != "55432"
        or info.get("dbname") != "urban_water"
    ):
        raise ValueError("proof requires the marked project-owned synthetic cluster")

    run_id = uuid4().hex
    short_db = f"uw_deliv_s_{run_id[:10]}_test"
    long_db = f"uw_deliv_l_{run_id[:10]}_test"
    inst_db = f"uw_deliv_i_{run_id[:10]}_test"
    proof_dir = (PROJECT_ROOT / "var/proofs/delivery-intake" / run_id).resolve()
    pkg_dir = proof_dir / "packages"
    manifest = generate_delivery_packages(pkg_dir, seed=20261126)
    expected_short = json.loads(Path(manifest["expected"]["short"]).read_text(encoding="utf-8"))
    expected_long = json.loads(Path(manifest["expected"]["long"]).read_text(encoding="utf-8"))
    cfg_dir = Path(manifest["configs"]["directory"])

    with psycopg.connect(original, autocommit=True) as conn:
        for db in (short_db, long_db, inst_db):
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))

    try:
        # 1. Short delivery flow (initial, duplicate, alt-columns, HTTP, bad-header, correction)
        short_env = {
            **os.environ,
            "UW_ENV": "synthetic",
            "UW_DATABASE_URL": make_conninfo(original, dbname=short_db),
            "UW_STORAGE_ROOT": str(proof_dir / "short_storage"),
            "UW_STUDY_CODE": "proof-short",
            "UW_COHORT_CODE": "short-v1",
            "UW_TIMEZONE": "Europe/Istanbul",
            "UW_CHUNK_SIZE": "3",
        }
        short_out = proof_dir / "short_reports"
        short_res = _run_cli(
            short_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "short-delivery.toml"),
            "--registry",
            str(manifest["short"]["registry"]),
            "--output-dir",
            str(short_out),
        )
        short_rep = short_res["payload"]
        assert Decimal(short_rep["cohort_scope"]["observed_liters"]) == Decimal(
            expected_short["initial"]["observed_liters"]
        )
        assert Decimal(short_rep["cohort_scope"]["unallocated_liters"]) == Decimal(
            expected_short["initial"]["unallocated_liters"]
        )
        assert short_rep["delivery_scope"]["quarantined_rows"] == 2
        first_day_ds = short_rep["cohort_scope"]["dataset_ids"]["day"]

        dup_res = _run_cli(
            short_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "short-delivery.toml"),
            "--output-dir",
            str(short_out),
        )["payload"]
        assert dup_res["delivery_scope"]["duplicate_delivery"] is True
        assert Decimal(dup_res["cohort_scope"]["observed_liters"]) == Decimal("42.50")

        alt_res = _run_cli(
            short_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "short-alt-columns.toml"),
            "--output-dir",
            str(short_out),
        )["payload"]
        assert alt_res["delivery_scope"]["newly_published_measurements"] == 0
        assert Decimal(alt_res["cohort_scope"]["observed_liters"]) == Decimal("42.50")

        alt_bytes = Path(manifest["short"]["measurements_alt_columns"]).read_bytes()
        http_cfg = proof_dir / "http-alt.toml"
        http_cfg.write_text(
            "[sources.meter_readings]\n"
            'namespace = "short-delivery"\n'
            'family = "meter_measurements"\n'
            'data_kind = "synthetic"\n'
            'reader = "http_file_v1"\n'
            'normalizer = "mapped_csv_v1"\n'
            'url_env = "UW_PROOF_DELIVERY_URL"\n'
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

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(alt_bytes)))
                self.end_headers()
                self.wfile.write(alt_bytes)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            short_env["UW_PROOF_DELIVERY_URL"] = f"http://127.0.0.1:{server.server_port}/alt.csv"
            http_res = _run_cli(
                short_env,
                "deliver",
                "meter_readings",
                "--config",
                str(http_cfg),
                "--output-dir",
                str(short_out),
            )["payload"]
            assert http_res["delivery_scope"]["newly_published_measurements"] == 0
            assert Decimal(http_res["cohort_scope"]["observed_liters"]) == Decimal("42.50")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

        bad_out = proof_dir / "bad_reports"
        bad_res = _run_cli(
            short_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "short-bad-header.toml"),
            "--output-dir",
            str(bad_out),
            expect_ok=False,
        )
        assert bad_res["returncode"] == 1
        assert not (bad_out / "latest.json").exists()

        corr_rep = _run_cli(
            short_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "short-correction.toml"),
            "--output-dir",
            str(short_out),
        )["payload"]
        assert Decimal(corr_rep["cohort_scope"]["observed_liters"]) == Decimal(
            expected_short["after_correction"]["observed_liters"]
        )
        verified_old = _run_cli(short_env, "verify-dataset", first_day_ds)["payload"]
        assert verified_old["verified"] is True

        # 2. Long delivery flow (18:00/23:00 before target, late intraday, target & supplemental)
        long_env = {
            **os.environ,
            "UW_ENV": "synthetic",
            "UW_DATABASE_URL": make_conninfo(original, dbname=long_db),
            "UW_STORAGE_ROOT": str(proof_dir / "long_storage"),
            "UW_STUDY_CODE": "proof-long",
            "UW_COHORT_CODE": "long-v1",
            "UW_TIMEZONE": "Europe/Istanbul",
            "UW_CHUNK_SIZE": "500",
        }
        long_out = proof_dir / "long_reports"
        long_res = _run_cli(
            long_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "long-delivery.toml"),
            "--registry",
            str(manifest["long"]["registry"]),
            "--output-dir",
            str(long_out),
        )
        long_rep = long_res["payload"]
        assert Decimal(long_rep["cohort_scope"]["observed_liters"]) == Decimal(
            expected_long["initial"]["total_observed_liters"]
        )
        assert long_rep["forecast_report"]["target_day"] == "2026-02-14"
        assert long_rep["forecast_report"]["evaluation"]["status"] == "pending_actual_target"
        assert {e["household_code"] for e in long_rep["forecast_report"]["exclusions"]} == {
            "LONG-H04"
        }
        basic_report_sha = file_sha(Path(long_rep["report_path"]))
        init_18 = {
            (p["household_code"], p["method"]): (p["predicted_liters"], p["features_sha256"])
            for p in long_rep["forecast_report"]["predictions"]
            if p["issuance_hour"] == 18
        }

        late_rep = _run_cli(
            long_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "long-late-intraday.toml"),
            "--output-dir",
            str(long_out),
        )["payload"]
        late_18 = {
            (p["household_code"], p["method"]): (p["predicted_liters"], p["features_sha256"])
            for p in late_rep["forecast_report"]["predictions"]
            if p["issuance_hour"] == 18
        }
        assert late_18 == init_18

        target_rep = _run_cli(
            long_env,
            "deliver",
            "meter_readings",
            "--config",
            str(cfg_dir / "long-target-outcome.toml"),
            "--output-dir",
            str(long_out),
            "--target-day",
            "2026-02-14",
            "--household-context",
            str(manifest["supplemental"]["household_context"]),
            "--regional-total",
            str(manifest["supplemental"]["regional_total"]),
            "--meter-error-curve",
            str(manifest["supplemental"]["meter_error_curve"]),
        )["payload"]
        assert target_rep["forecast_report"]["evaluation"]["status"] == "evaluated"
        assert target_rep["forecast_report"]["evaluation"]["evaluated_predictions_n"] == 18
        assert (
            target_rep["supplemental_analyses"]["household_context"]["matched_households_count"]
            == 2
        )
        assert target_rep["supplemental_analyses"]["regional_total"]["matched_areas_count"] == 1
        assert target_rep["supplemental_analyses"]["meter_error_curve"]["matched_meters_count"] == 1
        assert file_sha(Path(long_rep["report_path"])) == basic_report_sha

        # 3. Institutional environment check with synthetic fixture
        inst_reg = proof_dir / "inst_registry.json"
        inst_reg.write_text(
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
        inst_csv = proof_dir / "inst.csv"
        inst_csv.write_text(
            "MANAS_OLAY_ID,MANAS_AKIS_KODU,MANAS_REVIZYON_NO,MANAS_OLCUM_TURU,"
            "MANAS_DONEM_BASLANGIC,MANAS_OLCUM_ZAMANI,MANAS_ALIM_ZAMANI,MANAS_DEGER,MANAS_BIRIM\n"
            "inst-evt-1,INST-S01,1,interval,2026-03-01T10:00:00+03:00,"
            "2026-03-01T11:00:00+03:00,2026-03-01T11:05:00+03:00,18.75,L\n",
            encoding="utf-8",
        )
        inst_env = {
            **os.environ,
            "UW_ENV": "institutional",
            "UW_DATABASE_URL": make_conninfo(original, dbname=inst_db),
            "UW_STORAGE_ROOT": str(proof_dir / "inst_storage"),
            "UW_STUDY_CODE": "proof-institutional",
            "UW_COHORT_CODE": "inst-pilot",
            "UW_TIMEZONE": "Europe/Istanbul",
            "UW_INSTITUTIONAL_SOURCE_PATH": str(inst_csv),
        }
        inst_rep = _run_cli(
            inst_env,
            "deliver",
            "meter_readings",
            "--config",
            str(PROJECT_ROOT / "configs/sources/isu-manas-template.toml"),
            "--registry",
            str(inst_reg),
            "--output-dir",
            str(proof_dir / "inst_reports"),
            "--no-forecast",
        )["payload"]
        assert inst_rep["environment"] == "institutional"
        assert Decimal(inst_rep["cohort_scope"]["observed_liters"]) == Decimal("18.75")

        proof = {
            "proved": True,
            "proof_dir": str(proof_dir),
            "short_delivery": {
                "wall_seconds": short_res["wall_seconds"],
                "elapsed_seconds": short_rep["elapsed_seconds"],
                "input_rows": short_rep["delivery_scope"]["input_rows"],
                "observed_liters": short_rep["cohort_scope"]["observed_liters"],
                "unallocated_liters": short_rep["cohort_scope"]["unallocated_liters"],
                "corrected_observed_liters": corr_rep["cohort_scope"]["observed_liters"],
                "old_snapshot_verified": verified_old["verified"],
                "report_path": short_rep["report_path"],
            },
            "long_delivery": {
                "wall_seconds": long_res["wall_seconds"],
                "elapsed_seconds": long_rep["elapsed_seconds"],
                "input_rows": long_rep["delivery_scope"]["input_rows"],
                "observed_liters": long_rep["cohort_scope"]["observed_liters"],
                "predictions_issued": len(long_rep["forecast_report"]["predictions"]),
                "evaluated_predictions": target_rep["forecast_report"]["evaluation"][
                    "evaluated_predictions_n"
                ],
                "report_path": long_rep["report_path"],
                "evaluated_report_path": target_rep["report_path"],
            },
            "institutional_synthetic_check": {
                "environment": inst_rep["environment"],
                "observed_liters": inst_rep["cohort_scope"]["observed_liters"],
                "provider_sample_verified": False,
            },
        }
        proof_path = proof_dir / "proof.json"
        proof_path.write_text(json.dumps(proof, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"proved": True, "proof": str(proof_path), **proof}, ensure_ascii=False))
    finally:
        with psycopg.connect(original, autocommit=True) as conn:
            for db in (short_db, long_db, inst_db):
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db)))


if __name__ == "__main__":
    main()
