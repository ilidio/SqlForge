import io
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

import database
import internal_db
from main import app
from models import ConnectionConfig, SSLConfig
from pro import transfer

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_store():
    internal_db.init_db()
    internal_db.delete_all_connections()
    yield
    internal_db.delete_all_connections()


def sqlite_config(tmp_path, name="db", **extra):
    path = tmp_path / f"{name}.db"
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE "order" (id INTEGER PRIMARY KEY, "select" TEXT)')
    conn.execute('INSERT INTO "order" VALUES (1, \'ana\')')
    conn.commit()
    conn.close()
    config = ConnectionConfig(id=name, name=name, type="sqlite", database=path.name, filepath=str(path), **extra)
    internal_db.save_connection(config)
    return config


def server_config(db_type, **ssl_options):
    return ConnectionConfig(name="s", type=db_type, host="db.example", port=1234, username="u", password="p",
                            database="d", ssl=SSLConfig(enabled=True, **ssl_options))


def test_ssl_options_per_engine():
    pg = database.sql_connect_args(server_config("postgresql", mode="verify-full", ca_path="/ca.pem"))
    assert (pg["sslmode"], pg["sslrootcert"]) == ("verify-full", "/ca.pem")
    assert database.sql_connect_args(server_config("mssql"))["encryption"] == "require"
    assert database.sql_connect_args(server_config("mysql"))["ssl"].check_hostname is False
    oracle = database.sql_connect_args(server_config("oracle", mode="verify-ca"))
    assert oracle["dsn"] == "tcps://db.example:1234/d" and oracle["ssl_server_dn_match"] is False
    assert database.redis_tls(server_config("redis"))["ssl_cert_reqs"] == "none"
    assert database.mongo_tls(server_config("mongodb", mode="verify-ca")) == {"tls": True, "tlsAllowInvalidHostnames": True}


@pytest.mark.parametrize("config", [
    server_config("mssql", mode="verify-full"),
    server_config("sqlite"),
    server_config("postgresql", key_path="/key.pem"),
])
def test_ssl_fails_closed(config):
    with pytest.raises(ValueError):
        database.sql_connect_args(config)


def test_ssl_change_builds_a_new_engine():
    plain = server_config("postgresql")
    plain.ssl = None
    assert database._engine_cache_key(plain) != database._engine_cache_key(server_config("postgresql"))


def test_multi_query_isolates_failures_and_read_only(tmp_path):
    sqlite_config(tmp_path, "one")
    sqlite_config(tmp_path, "two", read_only=True)

    res = client.post("/query/multi", json={"connection_ids": ["one", "two", "nope"], "sql": 'DELETE FROM "order"'})

    one, two, nope = res.json()["results"]
    assert "successfully" in one["error"]
    assert two["error"] == database.READ_ONLY_ERROR
    assert nope["error"] == "Connection not found"


def test_query_params_are_bound(tmp_path):
    sqlite_config(tmp_path, "one")
    body = {"connection_id": "one", "sql": 'SELECT * FROM "order" WHERE "select" = :name'}

    assert client.post("/query", json={**body, "params": {"name": "ana"}}).json()["rows"] == [{"id": 1, "select": "ana"}]
    assert client.post("/query", json={**body, "params": {"name": "' OR 1=1 --"}}).json()["rows"] == []


def test_favorites_keep_old_shape_and_store_parameters():
    old = {"type": "table", "name": "t", "connection_id": "c", "target": "users"}
    new = {"name": "q", "sql": "SELECT :x", "parameters": [{"name": "x", "default": 1}]}
    ids = [client.post("/favorites", json=body).json()["id"] for body in (old, new)]

    favorites = {f["id"]: f for f in client.get("/favorites").json()}

    assert favorites[ids[0]]["target"] == "users" and favorites[ids[0]]["parameters"] == []
    assert favorites[ids[1]]["parameters"] == [{"name": "x", "default": 1}]
    assert favorites[ids[1]]["connection_id"] is None


def test_favorites_table_is_migrated(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE favorites (id TEXT PRIMARY KEY, type TEXT, name TEXT, connection_id TEXT, target TEXT, timestamp DATETIME)")
    conn.execute("INSERT INTO favorites VALUES ('a', 'query', 'n', 'c', 'SELECT 1', '2026-01-01')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(internal_db, "DB_PATH", path)

    internal_db.init_db()

    assert internal_db.get_favorites()[0]["parameters"] == []


def test_connection_export_has_no_secrets_and_round_trips():
    internal_db.save_connection(ConnectionConfig(
        id="x", name="pg", type="postgresql", host="h", port=1, username="u", password="s3cret",
        ssh={"enabled": True, "host": "j", "username": "u", "password": "sshpass"}))

    exported = client.get("/connections/export").json()

    assert "s3cret" not in json.dumps(exported) and "sshpass" not in json.dumps(exported)
    assert client.post("/connections/import", json=exported).json() == {"imported": 1}
    assert len({c.id for c in internal_db.get_connections()}) == 2


def test_connection_import_rejects_the_whole_file_on_a_bad_entry():
    body = {"version": 1, "connections": [{"name": "a", "type": "sqlite"}, {"name": "b", "type": "nope"}]}

    assert client.post("/connections/import", json=body).status_code == 400
    assert internal_db.get_connections() == []


def test_reserved_words_work_in_edit_import_export_and_drop(tmp_path):
    config = sqlite_config(tmp_path)

    edited = database.execute_batch_mutations(config, [
        {"type": "update", "table": "order", "data": {"select": "bea"}, "where": {"id": 1}}])
    assert edited[0]["success"], edited
    assert database.import_data(config, "order", b"id,select\n2,eva\n", "csv")["success"]
    sql = "".join(database.stream_export_data(config, "order", "sql"))
    assert '"order"' in sql and "bea" in sql and "eva" in sql
    assert database.drop_object(config, "order", "table")["success"]


def test_dbf_export_round_trips(tmp_path):
    from dbfread import DBF
    config = sqlite_config(tmp_path)

    content = b"".join(database.stream_export_data(config, "order", "dbf"))

    path = tmp_path / "out.dbf"
    path.write_bytes(content)
    assert [dict(r) for r in DBF(str(path), encoding="cp1252")] == [{"ID": 1, "SELECT": "ana"}]


def test_dbf_export_rejects_long_text():
    with pytest.raises(ValueError):
        database.build_dbf(["a"], [["x" * 255]])


@pytest.mark.parametrize("text,expected", [
    ("", []),
    ('{"a": true}', [{"a": True}]),
    ("{'a': 1}, {'_id': 0}", [{"a": 1}, {"_id": 0}]),
])
def test_mongo_argument_parsing(text, expected):
    assert database.parse_mongo_args(text) == expected


def test_mongo_argument_parsing_never_guesses():
    with pytest.raises(ValueError):
        database.parse_mongo_args("{name: 'ana'}")


def test_data_sync_routes_use_the_data_sync_functions(tmp_path, monkeypatch):
    sqlite_config(tmp_path, "one")
    sqlite_config(tmp_path, "two")
    monkeypatch.setattr(transfer, "plan_data_sync", lambda s, t: {"sql": "-- plan", "error": None}, raising=False)
    monkeypatch.setattr(transfer, "sync_data", lambda s, t: {"status": "success", "message": "synced"}, raising=False)
    body = {"source_connection_id": "one", "target_connection_id": "two", "mode": "data", "dry_run": False}

    assert client.post("/pro/sync/diff", json=body).json() == {"sql": "-- plan", "error": None}
    assert client.post("/pro/sync/execute", json=body).json()["message"] == "synced"
