"""
Restorable logical backups: per-table JSON folders (SQL engines and MongoDB)
and a DUMP/RESTORE file for Redis.

Restores only ever add data. Rows, documents and keys that already exist are
left as they are and reported as skipped; nothing is updated or deleted.
"""
import base64
import json
import os
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import MetaData, Table, column, select, table, text

import database
from models import ConnectionConfig
from monitor import native
from pro import transfer

BATCH = 500
REDIS_FILE = "redis_dump.json"
REDIS_FORMAT = "sqlforge-redis-v1"


# --- SQL ---

def _encode(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$base64": base64.b64encode(bytes(value)).decode()}
    if isinstance(value, timedelta):
        return value.total_seconds()
    raise TypeError(f"Can't back up a value of type {type(value).__name__}")


def export_table(config: ConnectionConfig, name: str, file_path: str, where: str = None):
    """Writes a table as a JSON list of rows, keeping the driver's values intact."""
    query = select(text("*")).select_from(table(name))
    if where:
        query = query.where(text(where))
    with database.get_engine(config).connect() as conn:
        result = conn.execution_options(stream_results=True).execute(query)
        with open(file_path, "w") as f:
            f.write("[")
            for index, row in enumerate(result.mappings()):
                f.write((",\n" if index else "\n") + json.dumps(dict(row), default=_encode))
            f.write("\n]")


def _decoder(column_type, dialect: str):
    try:
        kind = column_type.python_type
    except NotImplementedError:
        kind = None

    def decode(value):
        if isinstance(value, dict) and set(value) == {"$base64"}:
            return base64.b64decode(value["$base64"])
        # SQLite stores what it's given: converting would change the stored text
        if value is None or dialect == "sqlite":
            return value
        if kind in (datetime, date, time) and isinstance(value, str):
            return kind.fromisoformat(value)
        if kind is Decimal:
            return Decimal(str(value))
        if kind is timedelta and isinstance(value, (int, float)):
            return timedelta(seconds=value)
        return value

    return decode


def _parents_first(rows: list, target: Table) -> list:
    """Orders the rows of a self-referencing table so parents precede children."""
    links = [fk for fk in target.foreign_keys if fk.column.table is target]
    if not links:
        return rows
    pending, ordered = list(rows), []
    while pending:
        waiting = {fk.column.name: {r.get(fk.column.name) for r in pending} for fk in links}
        ready, blocked = [], []
        for row in pending:
            is_blocked = any(
                row.get(fk.parent.name) is not None
                and row.get(fk.parent.name) != row.get(fk.column.name)
                and row.get(fk.parent.name) in waiting[fk.column.name]
                for fk in links)
            (blocked if is_blocked else ready).append(row)
        if not ready:  # a cycle: let the database decide
            return ordered + blocked
        ordered += ready
        pending = blocked
    return ordered


def _restore_table(conn, target: Table, rows: list) -> tuple[int, int]:
    dialect = conn.dialect.name
    names = {c.name.lower(): c.name for c in target.columns}
    unknown = sorted({k for row in rows for k in row if k.lower() not in names})
    if unknown:
        raise ValueError(f"{target.name}: the backup has columns missing in the database: {', '.join(unknown)}")
    decoders = {c.name: _decoder(c.type, dialect) for c in target.columns}
    rows = [{names[k.lower()]: decoders[names[k.lower()]](v) for k, v in row.items()} for row in rows]

    # SQLite values go in untyped, otherwise SQLAlchemy rejects stored date strings
    if dialect == "sqlite":
        target_table = table(target.name, *[column(c.name) for c in target.columns])
    else:
        target_table = target

    keys = [c.name for c in target.primary_key.columns]
    if not keys:
        if conn.execute(select(text("1")).select_from(target_table).limit(1)).first():
            raise ValueError(
                f"{target.name} has no primary key and isn't empty: restoring would duplicate rows.")
        missing = []
        new = rows
    else:
        missing = [k for k in keys if rows and k not in rows[0]]
        if missing:
            raise ValueError(f"{target.name}: the backup lacks the primary key column(s) {', '.join(missing)}")
        existing = {
            tuple(str(transfer._comparable(v)) for v in row)
            for row in conn.execute(select(*[target_table.c[k] for k in keys]))
        }
        new = [r for r in rows if tuple(str(transfer._comparable(r[k])) for k in keys) not in existing]

    ordered = _parents_first(new, target)
    for start in range(0, len(ordered), BATCH):
        conn.execute(target_table.insert(), ordered[start:start + BATCH])
    if ordered:
        transfer._advance_sequence(conn, target)
    return len(ordered), len(rows) - len(ordered)


def backup_files(folder: str) -> dict:
    return {name[:-5]: os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.endswith(".json")}


def restore_sql_folder(config: ConnectionConfig, folder: str) -> str:
    """Restores every table file in one transaction, parents before children."""
    files = {name.lower(): path for name, path in backup_files(folder).items()}
    engine = database.get_engine(config)
    metadata = MetaData()
    metadata.reflect(bind=engine)
    existing = {t.name.lower() for t in metadata.tables.values()}
    missing = sorted(set(files) - existing)
    if missing:
        raise ValueError(
            f"These tables don't exist in the database: {', '.join(missing)}. "
            "The backup holds data only; create the schema first.")

    report = []
    with engine.begin() as conn:
        for target in metadata.sorted_tables:
            path = files.get(target.name.lower())
            if not path:
                continue
            with open(path) as f:
                rows = json.load(f)
            added, skipped = _restore_table(conn, target, rows)
            report.append(f"{target.name}: {added} added, {skipped} already there")
    return "; ".join(report)


# --- MONGODB ---

def backup_mongo(config: ConnectionConfig, folder: str) -> list:
    from bson import json_util

    client = native._mongo(config)
    try:
        if config.database in ("", "default", None):
            raise ValueError("Set the database name on the connection to back it up.")
        db = client[config.database]
        names = [n for n in db.list_collection_names() if not n.startswith("system.")]
        for name in names:
            with open(os.path.join(folder, f"{name}.json"), "w") as f:
                f.write("[")
                for index, doc in enumerate(db[name].find()):
                    f.write((",\n" if index else "\n") + json_util.dumps(
                        doc, json_options=json_util.CANONICAL_JSON_OPTIONS))
                f.write("\n]")
        return names
    finally:
        client.close()


def restore_mongo_folder(config: ConnectionConfig, folder: str) -> str:
    """Standalone servers have no transactions, so a failure removes what was added."""
    from bson import json_util

    collections = {}
    for name, path in backup_files(folder).items():
        with open(path) as f:
            collections[name] = json_util.loads(f.read())
        if not all(isinstance(doc, dict) and "_id" in doc for doc in collections[name]):
            raise ValueError(f"{name}.json is not a list of documents with _id")

    client = native._mongo(config)
    added, report = [], []
    try:
        db = client[config.database]
        for name, docs in collections.items():
            inserted = 0
            for start in range(0, len(docs), BATCH):
                batch = docs[start:start + BATCH]
                ids = [d["_id"] for d in batch]
                existing = [d["_id"] for d in db[name].find({"_id": {"$in": ids}}, {"_id": 1})]
                new = [d for d in batch if d["_id"] not in existing]
                if new:
                    # Recorded first so a partially applied batch is undone too
                    added.append((name, [d["_id"] for d in new]))
                    db[name].insert_many(new)
                    inserted += len(new)
            report.append(f"{name}: {inserted} added, {len(docs) - inserted} already there")
        return "; ".join(report)
    except Exception:
        for name, ids in added:
            client[config.database][name].delete_many({"_id": {"$in": ids}})
        raise
    finally:
        client.close()


# --- REDIS ---

def _redis(config: ConnectionConfig, db: int):
    import redis

    host, port = native._address(config)
    return redis.Redis(host=host, port=port, password=config.password or None, db=db, **database.redis_tls(config))


def backup_redis(config: ConnectionConfig, file_path: str) -> int:
    client = _redis(config, 0)
    try:
        databases = sorted(int(name[2:]) for name in client.info("keyspace"))
    finally:
        client.close()

    entries = []
    for db in databases:
        client = _redis(config, db)
        try:
            for key in client.scan_iter(count=BATCH):
                payload = client.dump(key)
                ttl = client.pttl(key)
                if payload is None or ttl == -2:  # expired while scanning
                    continue
                entries.append({"db": db, "key": base64.b64encode(key).decode(), "ttl": max(ttl, 0),
                                "dump": base64.b64encode(payload).decode()})
        finally:
            client.close()
    with open(file_path, "w") as f:
        json.dump({"format": REDIS_FORMAT, "keys": entries}, f)
    return len(entries)


def restore_redis(config: ConnectionConfig, file_path: str) -> str:
    """Never replaces an existing key. A failure removes the keys added so far."""
    with open(file_path) as f:
        try:
            data = json.load(f)
        except ValueError:
            data = None
    if not isinstance(data, dict) or data.get("format") != REDIS_FORMAT:
        raise ValueError(
            "Not a SqlForge Redis backup. For an .rdb file, stop the server, replace its dump.rdb and start it again.")

    clients, added, skipped = {}, [], 0
    try:
        for entry in data["keys"]:
            db = entry["db"]
            if db not in clients:
                clients[db] = _redis(config, db)
            key = base64.b64decode(entry["key"])
            if clients[db].exists(key):
                skipped += 1
                continue
            clients[db].restore(key, entry["ttl"], base64.b64decode(entry["dump"]))
            added.append((db, key))
        return f"{len(added)} keys added, {skipped} already there"
    except Exception:
        for db, key in added:
            clients[db].delete(key)
        raise
    finally:
        for client in clients.values():
            client.close()
