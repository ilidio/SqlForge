import sqlite3

import pytest
from fastapi.testclient import TestClient

import database
import main
from models import ConnectionConfig

client = TestClient(main.app)


def test_no_origin_and_dev_origin_are_allowed():
    assert client.get("/").status_code == 200
    res = client.get("/", headers={"Origin": "http://localhost:5173"})
    assert res.status_code == 200
    assert res.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_foreign_origin_and_host_are_rejected():
    assert client.get("/", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_null_origin_requires_the_token(monkeypatch):
    headers = {"Origin": "null"}
    monkeypatch.delenv("SQLFORGE_TOKEN", raising=False)
    assert client.get("/", headers={**headers, "X-SqlForge-Token": ""}).status_code == 403
    monkeypatch.setenv("SQLFORGE_TOKEN", "secret")
    assert client.get("/", headers=headers).status_code == 403
    assert client.get("/", headers={**headers, "X-SqlForge-Token": "nope"}).status_code == 403
    assert client.get("/", headers={**headers, "X-SqlForge-Token": "secret"}).status_code == 200
    preflight = client.options("/query", headers={
        **headers, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-sqlforge-token",
    })
    assert preflight.status_code == 200


@pytest.mark.parametrize("sql", [
    "SELECT 1; DELETE FROM t",
    "WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x",
    "WITH x AS (SELECT 1) DELETE FROM t",
    "(DELETE FROM t)",
    "CALL p()",
    "DO $$ BEGIN END $$",
    "EXEC p",
    "COPY t FROM '/tmp/x'",
    "UPSERT INTO t VALUES (1)",
    "EXPLAIN ANALYZE DELETE FROM t",
    "EXPLAIN (ANALYZE, BUFFERS) DELETE FROM t",
    "SELECT * INTO backup FROM t",
    "PRAGMA user_version = 3",
    "COMMIT",
    "EXPLAIN SELECT 1; DELETE FROM t",
    "SHOW x; DELETE FROM t",
    "EXPLAIN /* c */ ANALYZE DELETE FROM t",
    "garbage ((",
])
def test_bypasses_are_mutating(sql):
    assert database.is_mutating_sql(sql, "postgresql")


def test_tsql_batch_without_semicolon_is_mutating():
    assert database.is_mutating_sql("SELECT 1 DELETE FROM t", "mssql")


@pytest.mark.parametrize("sql", [
    "SELECT ';DELETE' AS x;",
    "(SELECT 1) UNION (SELECT 2)",
    "SELECT replace(name, 'a', 'b') FROM t",
    "EXPLAIN SELECT 1",
    "EXPLAIN ANALYZE SELECT 1",
    "SHOW TABLES",
    "PRAGMA table_info(t)",
    "",
])
def test_reads_are_not_mutating(sql):
    assert not database.is_mutating_sql(sql, "postgresql")


@pytest.fixture
def ro_db(tmp_path):
    path = str(tmp_path / "ro.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (i)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    return ConnectionConfig(id="ro-core", name="ro", type="sqlite", database="ro.db", filepath=path, read_only=True)


def test_read_only_sqlite_session_is_enforced_and_reset(ro_db, monkeypatch):
    # Even if the parser is fooled, the database refuses the write
    monkeypatch.setattr(database, "is_mutating_sql", lambda *a: False)
    result = database.execute_query(ro_db, "DELETE FROM t")
    assert "readonly" in result["error"]
    ro_db.read_only = False
    assert "successfully" in database.execute_query(ro_db, "DELETE FROM t")["error"]


def test_sqlite_timeout_interrupts_the_query(ro_db):
    endless = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM c) SELECT count(*) FROM c"
    result = database.execute_query(ro_db, endless, timeout_seconds=0.3)
    assert "timed out" in result["error"]
    assert database.execute_query(ro_db, "SELECT i FROM t")["rows"] == [{"i": 1}]


def test_credentials_are_url_encoded():
    from sqlalchemy.engine import make_url

    config = ConnectionConfig(name="x", type="postgresql", host="db", port=5432,
                              username="a@b", password="p@ss/w#rd:%", database="d")
    url = make_url(database.get_connection_url(config))
    assert (url.host, url.username, url.password) == ("db", "a@b", "p@ss/w#rd:%")


def test_sql_export_and_unsupported_formats(ro_db):
    body = "".join(database.stream_export_data(ro_db, "t", "sql"))
    assert "INSERT INTO t (i) VALUES (1);" in body
    with pytest.raises(ValueError):
        database.stream_export_data(ro_db, "t", "parquet")


@pytest.mark.parametrize("value", ["INT); DROP TABLE t; --", "TEXT REFERENCES x(id)"])
def test_column_type_injection_is_rejected(value):
    with pytest.raises(ValueError):
        database.validate_column_type(value)


def test_column_type_and_default_accept_normal_values():
    for value in ["int", "VARCHAR(255)", "NUMERIC(10, 2)", "double precision", "timestamp with time zone", "nvarchar(max)"]:
        database.validate_column_type(value)
    for value in ["0", "-1.5", "'it''s'", "now()", "CURRENT_TIMESTAMP"]:
        database.validate_column_default(value)
    with pytest.raises(ValueError):
        database.validate_column_default("0; DROP TABLE t")
