import subprocess
import sys

import pytest
from urban_water.files import file_sha
from urban_water_research.forecast import artifacts


def test_metrics_and_frozen_run_reader_do_not_import_training_or_database():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; "
            "import urban_water_research.forecast.metrics; "
            "import urban_water_research.forecast.counter_run; "
            "import urban_water.calendar; "
            "assert not {'sklearn', 'joblib', 'psycopg', "
            "'urban_water_research.counter_benchmark', "
            "'urban_water_research.daily_benchmark'} & sys.modules.keys()",
        ],
        check=True,
    )


def test_failed_promotion_leaves_previous_pointer_and_no_partial_file(tmp_path, monkeypatch):
    pointer = tmp_path / "latest.json"
    artifacts.write_json(pointer, {"directory": "old"})

    def fail_replace(*args):
        raise OSError("simulated promotion failure")

    monkeypatch.setattr(artifacts.os, "replace", fail_replace)
    with pytest.raises(OSError, match="promotion failure"):
        artifacts.write_json(pointer, {"directory": "new"})
    assert artifacts.read_json(pointer) == {"directory": "old"}
    assert list(tmp_path.iterdir()) == [pointer]


def test_pointer_and_artifact_paths_keep_integrity_checks(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    manifest = run / "manifest.json"
    manifest.write_bytes(b"{}")
    digest = file_sha(manifest)
    pointer = tmp_path / "latest.json"
    artifacts.write_json(pointer, {"directory": str(run), "manifest_sha256": digest})
    assert artifacts.resolve_pointer(pointer) == (run.resolve(), digest)
    with pytest.raises(ValueError, match="checksum/path"):
        artifacts.verify_artifact(run, "../latest.json", file_sha(pointer))
    manifest.write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum differs"):
        artifacts.resolve_pointer(pointer)
