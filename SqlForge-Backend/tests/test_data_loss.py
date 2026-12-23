import io
import sqlite3

import pytest

import database
from models import ConnectionConfig
from pro.sync import sync_schemas


def make_db(path, *statements):
    conn = sqlite3.connect(path)
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()
    return ConnectionConfig(name=path.name, type="sqlite", database=path.name, filepath=str(path))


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


def test_sync_keeps_unchanged_tables(tmp_path, db):
    source = make_db(tmp_path / "source.db", USERS, "CREATE TABLE extra (id INTEGER)")

    result = sync_schemas(source, db, dry_run=False)

    assert result["status"] == "success"
    assert "DROP" not in result["sql"]
    assert rows(db) == [(1, "ana")]
    assert rows(db, "SELECT * FROM extra") == []


def test_sync_never_recreates_a_table_it_cannot_alter(tmp_path, db):
    source = make_db(tmp_path / "source.db", "CREATE TABLE users (id INTEGER PRIMARY KEY, name INTEGER, age INTEGER)")

    result = sync_schemas(source, db, dry_run=False)

    assert "DROP TABLE" not in result["sql"]
    assert "MANUAL CHANGE NEEDED: users.name" in result["sql"]
    assert rows(db) == [(1, "ana", None)]


def xlsx(records):
    pd = pytest.importorskip("pandas")
    buffer = io.BytesIO()
    pd.DataFrame(records).to_excel(buffer, index=False)
    return buffer.getvalue()


@pytest.mark.parametrize("file_format,contents", [
    ("csv", b"id,name\n2,bea\n"),
    ("txt", b"id,name\n2,bea\n"),
    ("json", b'[{"id": 2, "name": "bea"}]'),
    ("xlsx", None),
])
def test_truncate_import_inserts_the_file(db, file_format, contents):
    contents = contents or xlsx([{"id": 2, "name": "bea"}])

    result = database.import_data(db, "users", contents, file_format, mode="truncate")

    assert result["success"], result
    assert rows(db) == [(2, "bea")]


@pytest.mark.parametrize("file_format,contents", [
    ("csv", b"id,name\n"),
    ("json", b"not json"),
    ("parquet", b"whatever"),
])
def test_truncate_import_keeps_data_when_file_is_unusable(db, file_format, contents):
    result = database.import_data(db, "users", contents, file_format, mode="truncate")

    assert not result["success"]
    assert rows(db) == [(1, "ana")]


def test_returning_dml_is_committed(db):
    result = database.execute_query(db, "UPDATE users SET name = 'eva' RETURNING *")

    assert result["rows"] == [{"id": 1, "name": "eva"}]
    assert rows(db) == [(1, "eva")]
