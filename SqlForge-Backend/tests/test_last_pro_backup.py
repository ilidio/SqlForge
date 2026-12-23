import json
import sqlite3
from unittest.mock import patch

import pytest

from models import ConnectionConfig
from monitor.manager import MonitorManager
from pro import backup

SCHEMA = [
    "CREATE TABLE parent (id INTEGER PRIMARY KEY, name TEXT, created DATETIME, blob BLOB, boss INTEGER REFERENCES parent(id))",
    "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))",
]


def make(path, *statements):
    conn = sqlite3.connect(path)
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()
    return ConnectionConfig(id=path.stem, name=path.stem, type="sqlite", database=path.name, filepath=str(path))


def rows(config, sql):
    conn = sqlite3.connect(config.filepath)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


@pytest.fixture
def source(tmp_path):
    return make(tmp_path / "source.db", *SCHEMA,
                "INSERT INTO parent VALUES (2, 'boss', '2026-01-02 03:04:05', x'00ff', NULL)",
                "INSERT INTO parent VALUES (1, 'ana', NULL, NULL, 2)",
                "INSERT INTO child VALUES (10, 1)")


def logical_backup(config, tmp_path):
    report = backup.backup_database(config, output_dir=str(tmp_path / "bk"), native=False)
    assert report["status"] == "success", report
    return report["file_path"]


def test_folder_round_trip_keeps_values_and_is_repeatable(tmp_path, source):
    folder = logical_backup(source, tmp_path)
    target = make(tmp_path / "target.db", *SCHEMA)

    first = backup.restore_database(target, folder)
    second = backup.restore_database(target, folder)

    assert first["status"] == "success", first
    assert "0 added" in second["message"]
    for sql in ("SELECT * FROM parent ORDER BY id", "SELECT * FROM child"):
        assert rows(target, sql) == rows(source, sql)


def test_restore_never_overwrites_existing_rows(tmp_path, source):
    folder = logical_backup(source, tmp_path)
    target = make(tmp_path / "target.db", *SCHEMA, "INSERT INTO parent (id, name) VALUES (1, 'kept')",
                  "INSERT INTO parent (id, name) VALUES (99, 'extra')")

    assert backup.restore_database(target, folder)["status"] == "success"
    assert rows(target, "SELECT id, name FROM parent ORDER BY id") == [(1, "kept"), (2, "boss"), (99, "extra")]


def test_failed_restore_leaves_nothing_behind(tmp_path, source):
    folder = logical_backup(source, tmp_path)
    # child violates its own constraint, after parent has been inserted
    target = make(tmp_path / "target.db", SCHEMA[0],
                  "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER CHECK (parent_id > 5))")

    assert backup.restore_database(target, folder)["status"] == "error"
    assert rows(target, "SELECT * FROM parent") == []


def test_restore_needs_existing_tables_and_respects_read_only(tmp_path, source):
    folder = logical_backup(source, tmp_path)
    empty = make(tmp_path / "empty.db")
    locked = make(tmp_path / "locked.db", *SCHEMA)
    locked.read_only = True

    assert "don't exist" in backup.restore_database(empty, folder)["message"]
    assert backup.restore_database(locked, folder)["status"] == "error"
    assert rows(locked, "SELECT * FROM parent") == []


def test_table_without_key_is_only_restored_when_empty(tmp_path):
    source = make(tmp_path / "s.db", "CREATE TABLE log (line TEXT)", "INSERT INTO log VALUES ('a')")
    folder = logical_backup(source, tmp_path)

    result = backup.restore_database(source, folder)

    assert result["status"] == "error" and "primary key" in result["message"]
    assert rows(source, "SELECT * FROM log") == [("a",)]


@pytest.mark.parametrize("db_type", ["mongodb"])
def test_mongo_tools_never_get_the_password_as_an_argument(tmp_path, db_type):
    config = ConnectionConfig(name="m", type=db_type, host="h", port=1, database="d",
                              username="u", password='s3cr"et')
    seen = []

    def fake_run(command, **kwargs):
        seen.append(command)
        path = next(a for a in command if a.startswith("--config=")).split("=", 1)[1]
        with open(path) as f:
            assert json.loads(f.read().split(":", 1)[1]) == config.password
        return type("Done", (), {"returncode": 0, "stderr": b""})()

    with patch.object(backup.subprocess, "run", fake_run):
        backup.backup_database(config, output_dir=str(tmp_path))
        backup.restore_database(config, str(tmp_path))

    assert len(seen) == 2
    assert not any(config.password in part for command in seen for part in command)


def test_metrics_are_unavailable_rather_than_invented(tmp_path):
    config = make(tmp_path / "m.db")

    assert MonitorManager.get_realtime_metrics(config) == {"tps": None, "cpu": None, "connections": None}
