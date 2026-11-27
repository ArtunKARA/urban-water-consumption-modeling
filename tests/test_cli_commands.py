"""CLI unit tests covering parsing, explicit dispatch, error handling, and offline commands."""

import argparse
import json
from pathlib import Path

import pytest
from urban_water.settings import Settings
from urban_water_cli import main as cli_main
from urban_water_contracts import Measurement


def _clear_uw_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(cli_main.os.environ):
        if key.startswith("UW_"):
            monkeypatch.delenv(key, raising=False)


def test_help_displays_options_and_subcommands(capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["--help"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "--env-file" in output
    for subcommand in ("migrate", "status", "contract", "simulate", "restore"):
        assert subcommand in output


def test_contract_succeeds_without_loading_settings(monkeypatch, capsys):
    _clear_uw_env(monkeypatch)

    def fail_from_env(_env_file=None):
        raise AssertionError("Settings.from_env must not be called for contract")

    monkeypatch.setattr(cli_main.Settings, "from_env", staticmethod(fail_from_env))
    cli_main.main(["contract"])
    payload = json.loads(capsys.readouterr().out)
    assert payload == Measurement.model_json_schema()


def test_simulate_runs_in_tmp_path_without_loading_settings(tmp_path, monkeypatch, capsys):
    _clear_uw_env(monkeypatch)

    def fail_from_env(_env_file=None):
        raise AssertionError("Settings.from_env must not be called for simulate")

    monkeypatch.setattr(cli_main.Settings, "from_env", staticmethod(fail_from_env))
    out_dir = tmp_path / "sim"
    cli_main.main(["simulate", str(out_dir), "--households", "1", "--days", "1", "--seed", "7"])
    payload = json.loads(capsys.readouterr().out)
    source_path = Path(payload["source"])
    assert source_path.exists()
    assert source_path.parent == out_dir


def test_invalid_command_exits_with_argparse_usage_code_2(capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["nonexistent-command"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_execution_error_emits_safe_json_and_exits_1(monkeypatch, capsys):
    def explode(_args):
        raise RuntimeError("postgresql://secret:password@db/internal")

    monkeypatch.setattr(cli_main, "dispatch_command", explode)
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["status"])
    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "error_code": "RuntimeError",
        "hint": "check configuration, job status and documented prerequisites",
    }
    assert "secret" not in json.dumps(payload)


def test_status_returns_expected_json_keys_with_stub_connection(tmp_path, monkeypatch, capsys):
    seen_env_files = []
    stub_settings = Settings(
        database_url="postgresql://stub:stub@localhost/unused",
        storage_root=tmp_path / "storage",
    )

    def fake_from_env(env_file=None):
        seen_env_files.append(env_file)
        return stub_settings

    class _StubResult:
        def __init__(self, rows, one=None):
            self._rows = rows
            self._one = one

        def __iter__(self):
            return iter(self._rows)

        def fetchone(self):
            return self._one

    class _StubConn:
        def __init__(self):
            self.queries = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql: str):
            self.queries.append(sql)
            if "FROM job" in sql:
                return _StubResult([{"id": 1, "state": "succeeded"}])
            if "FROM quality_issue" in sql:
                return _StubResult([{"source_id": "s1", "code": "duplicate", "count": 2}])
            if "FROM measurement" in sql:
                return _StubResult([], one={"n": 42})
            raise AssertionError(f"unexpected query: {sql}")

    stub_conn = _StubConn()
    monkeypatch.setattr(cli_main.Settings, "from_env", staticmethod(fake_from_env))
    monkeypatch.setattr(cli_main, "connect", lambda _settings: stub_conn)

    env_path = tmp_path / "explicit.env"
    cli_main.main(["--env-file", str(env_path), "status"])
    payload = json.loads(capsys.readouterr().out)
    assert seen_env_files == [env_path]
    assert set(payload) == {"jobs", "quality", "measurements"}
    assert payload["jobs"] == [{"id": 1, "state": "succeeded"}]
    assert payload["quality"] == [{"source_id": "s1", "code": "duplicate", "count": 2}]
    assert payload["measurements"] == 42
    assert len(stub_conn.queries) == 3


def test_unknown_command_raises_instead_of_falling_back_to_status(monkeypatch):
    def fail_connect(_settings):
        raise AssertionError("connect must not be called for unknown commands")

    def fail_from_env(_env_file=None):
        raise AssertionError("Settings.from_env must not be called for unknown commands")

    monkeypatch.setattr(cli_main, "connect", fail_connect)
    monkeypatch.setattr(cli_main.Settings, "from_env", staticmethod(fail_from_env))
    with pytest.raises(ValueError, match="unsupported command"):
        cli_main.dispatch_command(argparse.Namespace(command="bogus", env_file=None))


def test_restore_requires_target_dsn_and_overrides_storage_root(tmp_path, monkeypatch, capsys):
    _clear_uw_env(monkeypatch)
    base_settings = Settings(
        database_url="postgresql://source:source@localhost/source_db",
        storage_root=tmp_path / "source_storage",
    )
    monkeypatch.setattr(
        cli_main.Settings, "from_env", staticmethod(lambda _env=None: base_settings)
    )

    backup_dir = tmp_path / "backup"
    restore_storage = tmp_path / "restored_storage"

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["restore", str(backup_dir), "--storage-root", str(restore_storage)])
    assert exc.value.code == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["error_code"] == "ValueError"

    captured = {}

    def fake_restore(target, directory, pg_bin):
        captured["target"] = target
        captured["directory"] = directory
        captured["pg_bin"] = pg_bin
        return {"restored": True}

    monkeypatch.setenv("UW_RESTORE_DATABASE_URL", "postgresql://target:target@localhost/restore_db")
    monkeypatch.setattr(cli_main, "restore_backup", fake_restore)

    pg_bin = tmp_path / "pg_bin"
    cli_main.main(
        [
            "restore",
            str(backup_dir),
            "--storage-root",
            str(restore_storage),
            "--pg-bin",
            str(pg_bin),
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"restored": True}
    assert captured["target"].database_url == "postgresql://target:target@localhost/restore_db"
    assert captured["target"].storage_root == restore_storage.resolve()
    assert captured["directory"] == backup_dir
    assert captured["pg_bin"] == pg_bin
