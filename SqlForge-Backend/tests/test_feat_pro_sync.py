import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from models import ConnectionConfig
from monitor import locks
from monitor.manager import MonitorManager
from pro import backup, sync, transfer


def make_db(path, *statements, **kwargs):
    conn = sqlite3.connect(path)
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()
    return ConnectionConfig(name=path.name, type="sqlite", database=path.name, filepath=str(path), **kwargs)


def rows(config, sql):
    conn = sqlite3.connect(config.filepath)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


SCHEMA = (
    'CREATE TABLE "order" (id INTEGER PRIMARY KEY, "Total" INTEGER)',
    'CREATE TABLE item (order_id INTEGER REFERENCES "order"(id), line INTEGER, qty INTEGER, PRIMARY KEY (order_id, line))',
    "CREATE TABLE log (message TEXT)",
)


@pytest.fixture
def pair(tmp_path):
    source = make_db(tmp_path / "s.db", *SCHEMA,
                     'INSERT INTO "order" VALUES (1, 10), (2, 20)',
                     "INSERT INTO item VALUES (1, 1, 5), (2, 1, 7)")
    target = make_db(tmp_path / "t.db", *SCHEMA,
                     'INSERT INTO "order" VALUES (1, 99), (3, 30)',
                     "INSERT INTO item VALUES (1, 1, 5)")
    return source, target


def test_data_sync_plan_changes_nothing(pair):
    source, target = pair
    plan = transfer.plan_data_sync(source, target)

    assert plan["error"] is None
    assert "order: 1 to insert, 1 to update" in plan["sql"]
    assert "item: 1 to insert, 0 to update" in plan["sql"]
    assert "log: skipped, no primary key" in plan["sql"]
    assert rows(target, 'SELECT * FROM "order"') == [(1, 99), (3, 30)]


def test_data_sync_upserts_and_never_deletes(pair):
    source, target = pair
    assert transfer.sync_data(source, target)["status"] == "success"
    assert rows(target, 'SELECT * FROM "order" ORDER BY id') == [(1, 10), (2, 20), (3, 30)]
    assert rows(target, "SELECT * FROM item ORDER BY order_id") == [(1, 1, 5), (2, 1, 7)]

    again = transfer.sync_data(source, target)
    assert "order: 0 inserted, 0 updated" in again["message"]


def test_data_sync_is_atomic_and_respects_read_only(tmp_path, pair):
    source, _ = pair
    strict = make_db(tmp_path / "strict.db", SCHEMA[0],
                     "CREATE TABLE item (order_id INTEGER, line INTEGER, qty INTEGER CHECK (qty < 6), PRIMARY KEY (order_id, line))")

    assert transfer.sync_data(source, strict)["status"] == "error"
    assert rows(strict, 'SELECT COUNT(*) FROM "order"') == [(0,)]

    strict.read_only = True
    assert transfer.sync_data(source, strict)["status"] == "error"


def test_transfer_copies_parents_first(tmp_path):
    source = make_db(tmp_path / "s.db",
                     "CREATE TABLE a_child (id INTEGER PRIMARY KEY, p INTEGER REFERENCES z_parent(id))",
                     "CREATE TABLE z_parent (id INTEGER PRIMARY KEY)")
    assert transfer._fk_order(source, ["a_child", "z_parent"]) == ["z_parent", "a_child"]


def test_redis_copy_keeps_type_and_ttl():
    source, target = MagicMock(), MagicMock()
    source.scan_iter.return_value = [b"h"]
    source.type.return_value = b"hash"
    source.pttl.return_value = 5000
    source.hgetall.return_value = {b"a": b"1"}
    config = ConnectionConfig(name="r", type="redis", database="0")
    with patch.object(transfer, "_redis_client", side_effect=[source, target]):
        assert transfer.copy_redis_db(config, config, 0) == 1

    pipe = target.pipeline.return_value
    pipe.hset.assert_called_once_with(b"h", mapping={b"a": b"1"})
    pipe.pexpire.assert_called_once_with(b"h", 5000)


def test_schema_sync_adds_indexes_and_quotes_reserved_names(tmp_path):
    source = make_db(tmp_path / "s.db",
                     'CREATE TABLE "group" ("select" INTEGER PRIMARY KEY, name TEXT)',
                     'CREATE UNIQUE INDEX ux_name ON "group" (name)')
    target = make_db(tmp_path / "t.db", "CREATE TABLE other (id INTEGER)")

    result = sync.sync_schemas(source, target, dry_run=False)

    assert result["status"] == "success", result
    assert rows(target, "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'ux_name'") == [("ux_name",)]
    assert "Nothing to synchronize" == sync.sync_schemas(source, target, dry_run=False)["message"]


def test_mysql_restore_keeps_the_password_off_the_command_line(tmp_path):
    dump = tmp_path / "d.sql"
    dump.write_text("SELECT 1;")
    config = ConnectionConfig(name="m", type="mysql", host="h", port=3306, username="u",
                              password="s3cr3t", database="db")
    done = MagicMock(returncode=1, stderr=b"access denied")
    with patch.object(backup.shutil, "which", return_value="/usr/bin/mysql"), \
         patch.object(backup.subprocess, "run", return_value=done) as run:
        result = backup.restore_database(config, str(dump))

    assert result["status"] == "error" and "access denied" in result["message"]
    assert not any("s3cr3t" in part for part in run.call_args[0][0])


def test_redis_kill_and_unsupported_listing():
    config = ConnectionConfig(name="r", type="redis", database="0")
    with patch.object(locks.native, "redis_kill", return_value=False):
        assert locks.kill_session(config, "7")["success"] is False

    sqlite_config = ConnectionConfig(name="s", type="sqlite", database="x.db")
    assert "not supported" in MonitorManager._list_processes(sqlite_config)[0]["query"]
