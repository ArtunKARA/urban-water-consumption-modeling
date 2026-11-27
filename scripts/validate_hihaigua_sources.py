"""Read every prepared public counter through the existing source normalizer.

This is a local interface proof, not a database publication or model training run.
"""

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from urban_water.db import PROJECT_ROOT
from urban_water.settings import Settings
from urban_water.sources import hihaigua_reference as reference
from urban_water.sources.config import load_source
from urban_water.sources.normalizers import get_normalizer


def run():
    pointer = PROJECT_ROOT / "var/research/hihaigua/v2/latest.json"
    latest = json.loads(pointer.read_text(encoding="utf-8"))
    directory = Path(latest["directory"])
    if reference.sha256(directory / "manifest.json") != latest["manifest_sha256"]:
        raise ValueError("source preparation pointer changed")
    manifest = reference.verify_prepared(directory, reference.sha256(reference.POLICY))
    if manifest is None:
        raise ValueError("prepare the reference first")
    settings = Settings(database_url="not-used", storage_root=directory)
    components = {}
    for component, info in manifest["components"].items():
        spec = load_source(directory / component / "sources.toml", "meter_readings")
        path = Path(spec.path)
        if reference.sha256(path) != spec.expected_sha256:
            raise ValueError("source CSV differs from its configured checksum")
        if path.stat().st_size > settings.max_source_bytes:
            raise ValueError("source CSV exceeds the unchanged ingestion byte limit")
        valid, issues, stream_rows = 0, Counter(), Counter()
        with path.open("rb") as stream:
            for item in get_normalizer(spec.contract, spec.parser, spec.options).rows(
                stream, settings.max_line_bytes, settings.max_records
            ):
                if item.record is None:
                    issues[item.issue] += 1
                    continue
                record = item.record
                if (
                    record.kind != "index"
                    or record.unit != info["unit_review"]["unit"]
                    or record.received_at != datetime.fromisoformat(manifest["archive_received_at"])
                ):
                    raise ValueError("normalized counter semantics differ from source preparation")
                valid += 1
                stream_rows[record.stream_code] += 1
        if valid + sum(issues.values()) != info["rows"]:
            raise ValueError("normalizer lost or duplicated source rows")
        expected = {s["stream_code"] for s in info["streams"]}
        if set(stream_rows) != expected:
            raise ValueError("normalizer changed source stream identity")
        components[component] = {
            "source_rows": info["rows"],
            "contract_valid_rows": valid,
            "contract_invalid_rows": sum(issues.values()),
            "contract_issues": dict(issues),
            "valid_rows_by_stream": dict(sorted(stream_rows.items())),
            "csv_bytes": path.stat().st_size,
            "csv_sha256": spec.expected_sha256,
            "normalizer": spec.normalizer,
            "unit": spec.constants["unit"],
            "receipt_basis": spec.receipt_basis,
            "physical_quality_validated_by_contract": False,
        }
        print(
            f"checked {component}: {valid} contract-valid; {sum(issues.values())} invalid",
            flush=True,
        )
    report = {
        "schema": "urban-water.hihaigua-source-interface-proof.v1",
        "prepared_directory": str(directory.relative_to(PROJECT_ROOT)),
        "source_manifest_sha256": latest["manifest_sha256"],
        "unit_policy_sha256": reference.sha256(reference.POLICY),
        "runner_sha256": reference.sha256(Path(__file__)),
        "components": components,
        "verified": True,
        "database_published": False,
        "model_trained": False,
        "caveat": (
            "Counter decreases and sampling gaps need downstream quality handling; "
            "contract validity is not complete coverage or leak truth."
        ),
    }
    reference.write_json(directory / "source-interface-proof.json", report)
    reference.write_json(
        PROJECT_ROOT / "research/reference_data/hihaigua-source-interface-proof.v1.json", report
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run()
