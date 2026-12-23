import sqlite3
from unittest.mock import MagicMock, patch

import pytest

import database
from models import ConnectionConfig
from monitor import locks
from pro import backup, benchmark, generator, scheduler, sync, transfer, what_if


def make_db(path, *statements, **kwargs):
    conn = sqlite3.connect(path)
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()
    return ConnectionConfig(name=path.name, type="sqlite", database=path.name, filepath=str(path), **kwargs)


def rows(config, sql="SELECT * FROM users ORDER BY id"):
    conn = sqlite3.connect(config.filepath)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


USERS = "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)"
SEED = "INSERT INTO users VALUES (1, 'ana')"


@pytest.fixture
def db(tmp_path):
    return make_db(tmp_path / "data.db", USERS, SEED)


@pytest.fixture
def locked(tmp_path):
    return make_db(tmp_path / "locked.db", USERS, SEED, read_only=True)


def test_read_only_is_enforced(tmp_path, db, locked):
    script = tmp_path / "s.sql"
    script.write_text("DELETE FROM users;")

    blocked = [
        sync.sync_schemas(db, locked, dry_run=False)["message"],
        transfer.transfer_data(db, locked, "users")["message"],
        transfer.transfer_all_tables(db, locked)["message"],
        backup.execute_sql_file(locked, str(script))["message"],
        backup.execute_redis_commands(locked, str(script))["message"],
        backup.restore_database(locked, str(script))["message"],
        generator.hydrate_table(locked, "users", 1, "k", "m")["error"],
        locks.kill_session(locked, "1")["error"],
        benchmark.run_benchmark(locked, "DELETE FROM users", 1, 1)["error"],
        what_if.evaluate_virtual_index(locked, "SELECT 1; DELETE FROM users", "x")["error"],
    ]

    assert blocked == [database.READ_ONLY_ERROR] * len(blocked)
    assert rows(locked) == [(1, "ana")]


def test_sqlite_backup_and_restore_roundtrip(tmp_path, db):
    report = backup.backup_database(db, output_dir=str(tmp_path / "bk"))
    assert report["status"] == "success", report
    sqlite3.connect(db.filepath).execute("DELETE FROM users").connection.commit()

    assert backup.restore_database(db, report["file_path"])["status"] == "success"
    assert rows(db) == [(1, "ana")]


def test_restore_that_cannot_run_is_an_error(tmp_path, db):
    bogus = tmp_path / "users.json"
    bogus.write_text("[]")

    assert backup.restore_database(db, str(bogus))["status"] == "error"
    (tmp_path / "no-tables").mkdir()
    assert backup.restore_database(db, str(tmp_path / "no-tables"))["status"] == "error"
    redis_config = ConnectionConfig(name="r", type="redis", database="0")
    assert backup.restore_database(redis_config, str(bogus))["status"] == "error"


def test_sqlite_multi_statement_script_is_atomic(tmp_path, db):
    script = tmp_path / "s.sql"
    script.write_text("INSERT INTO users VALUES (2, 'bea');\nINSERT INTO users VALUES (3, 'cai'); -- end")
    assert backup.execute_sql_file(db, str(script))["status"] == "success"
    assert len(rows(db)) == 3

    script.write_text("DELETE FROM users;\nINSERT INTO missing VALUES (1);")
    assert backup.execute_sql_file(db, str(script))["status"] == "error"
    assert len(rows(db)) == 3


def test_failed_comparison_is_not_success(db):
    with patch.object(sync, "reflect_schema_to_sql", side_effect=RuntimeError("boom")):
        result = sync.sync_schemas(db, db, dry_run=False)
    assert result["status"] == "error"


def test_transfer_reports_failed_tables(tmp_path, db):
    empty = make_db(tmp_path / "empty.db")
    result = transfer.transfer_all_tables(db, empty)
    assert result["status"] == "error"
    assert "users" in result["message"]


def test_transfer_is_not_truncated(tmp_path):
    source = make_db(tmp_path / "big.db", USERS,
                     "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 12500) "
                     "INSERT INTO users SELECT i, 'x' FROM n")
    target = make_db(tmp_path / "out.db", USERS)

    assert transfer.transfer_data(source, target, "users")["rows_transferred"] == 12500
    assert rows(target, "SELECT COUNT(*) FROM users") == [(12500,)]


def test_redis_non_string_keys_are_read():
    client = MagicMock()
    client.scan_iter.return_value = ["h"]
    client.type.return_value = "hash"
    client.hgetall.return_value = {"a": "1"}
    with patch("redis.Redis", return_value=client):
        source = ConnectionConfig(name="r", type="redis", database="0")
        assert list(transfer.iter_source_rows(source, "DB0")) == [{"key": "h", "value": '{"a": "1"}'}]
    client.get.assert_not_called()


@pytest.mark.parametrize("ddl", [
    USERS,
    "CREATE TABLE users (id BIGINT PRIMARY KEY, name TEXT)",
    "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, name TEXT)",
])
def test_hydrate_never_collides_on_primary_key(tmp_path, ddl):
    config = make_db(tmp_path / "h.db", ddl, "INSERT INTO users VALUES (5, 'ana')")
    with patch.object(generator, "get_generation_strategy", return_value={"id": "integer", "name": "name"}):
        result = generator.hydrate_table(config, "users", 20, "k", "m")
    assert result == {"success": True, "count": 20}


def test_hydrate_count_is_bounded(db):
    assert not generator.hydrate_table(db, "users", generator.MAX_HYDRATE_ROWS + 1, "k", "m")["success"]


def test_invalid_trigger_does_not_drop_other_jobs():
    tasks = [
        {"id": "bad", "enabled": True, "schedule_config": {"type": "cron", "expression": "nope"}},
        {"id": "good", "enabled": True, "schedule_config": {"type": "interval", "minutes": 5}},
    ]
    with patch("internal_db.get_scheduled_tasks", return_value=tasks):
        scheduler.reload_jobs()
    try:
        assert [job.id for job in scheduler.scheduler.get_jobs()] == ["good"]
    finally:
        scheduler.scheduler.remove_all_jobs()


@pytest.mark.parametrize("result,status", [
    ({"status": "error", "error": "disk full"}, "error"),
    ({"columns": [], "rows": [], "error": "no such table"}, "error"),
    ({"columns": [], "rows": [], "error": "Query executed successfully (no rows returned)"}, "success"),
])
def test_scheduler_records_the_real_status(result, status):
    task = {"task_type": "query", "task_config": {"connection_id": "c", "sql": "x"}}
    with patch("internal_db.get_scheduled_task", return_value=task), \
         patch("internal_db.update_task_last_run"), \
         patch("internal_db.add_task_history") as history, \
         patch.object(scheduler, "run_query_task", return_value=result):
        scheduler.execute_task("t")
    assert history.call_args[0][1] == status
