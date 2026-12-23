import database
import logging
import json
import uuid
from decimal import Decimal
from graphlib import TopologicalSorter, CycleError
import redis
from pymongo import MongoClient
from sqlalchemy import text, inspect, select, and_, or_, MetaData
from database import get_engine, validate_identifier, read_only_block, READ_ONLY_ERROR
from models import ConnectionConfig

logger = logging.getLogger(__name__)

BATCH_SIZE = 1000

def _mongo_client(config: ConnectionConfig):
    return MongoClient(database.mongo_url(config, config.host, config.port), **database.mongo_tls(config))

def _batched(items):
    batch = []
    for item in items:
        batch.append(item)
        if len(batch) >= BATCH_SIZE:
            yield batch
            batch = []
    if batch:
        yield batch

def _redis_row(r, key: str) -> dict:
    key_type = r.type(key)
    readers = {
        "hash": lambda: r.hgetall(key),
        "list": lambda: r.lrange(key, 0, -1),
        "set": lambda: sorted(r.smembers(key)),
        "zset": lambda: r.zrange(key, 0, -1, withscores=True),
        "stream": lambda: r.xrange(key),
    }
    if key_type in readers:
        return {"key": key, "value": json.dumps(readers[key_type]())}
    if key_type not in ("string", None) and isinstance(key_type, str):
        raise ValueError(f"Unsupported Redis type '{key_type}' for key {key!r}")

    val = r.get(key)
    try:
        # Assume JSON for structured transfer
        data = json.loads(val)
        if isinstance(data, dict):
            data['_key'] = key
            return data
    except (TypeError, ValueError):
        pass
    return {"key": key, "value": val}

def iter_source_rows(config: ConnectionConfig, table_name: str):
    """Yields every row from any supported source without loading it all."""
    if config.type == 'redis':
        # For Redis, 'table_name' is interpreted as a key pattern or DB name
        db_id = int(table_name[2:]) if table_name.startswith("DB") else 0
        r = redis.Redis(host=config.host, port=config.port, password=config.password or None, db=db_id, decode_responses=True, **database.redis_tls(config))
        for key in r.scan_iter("*"):
            yield _redis_row(r, key)
        return

    if config.type == 'mongodb':
        db = _mongo_client(config)[config.database]
        for doc in db[table_name].find({}):
            doc['_id'] = str(doc['_id'])
            yield doc
        return

    # SQL
    validate_identifier(table_name, "table name")
    engine = get_engine(config)
    with engine.connect() as conn:
        result = conn.execution_options(stream_results=True).execute(text(f"SELECT * FROM {table_name}"))
        for row in result:
            yield dict(row._mapping)

def get_data_from_source(config: ConnectionConfig, table_name: str) -> list[dict]:
    """All rows of one source table, in memory."""
    return list(iter_source_rows(config, table_name))

def write_data_to_target(config: ConnectionConfig, table_name: str, batches):
    """Writes batches of rows to any supported target and returns the row count."""
    count = 0

    if config.type == 'redis':
        db_id = int(table_name[2:]) if table_name.startswith("DB") else 0
        r = redis.Redis(host=config.host, port=config.port, password=config.password or None, db=db_id, **database.redis_tls(config))
        for rows in batches:
            pipe = r.pipeline()
            for row in rows:
                # Generate a key: table_name:id or similar
                key_val = row.get('id') or row.get('_key') or row.get('_id') or count
                pipe.set(f"{table_name}:{key_val}", json.dumps(row, default=str))
                count += 1
            pipe.execute()
        return count

    if config.type == 'mongodb':
        db = _mongo_client(config)[config.database]
        for rows in batches:
            # Clean up _id if it's already there to avoid duplicates if re-transferring
            db[table_name].insert_many([{k: v for k, v in row.items() if k != '_id'} for row in rows])
            count += len(rows)
        return count

    # SQL: one transaction per table, so a failure leaves the target untouched
    validate_identifier(table_name, "table name")
    engine = get_engine(config)
    with engine.begin() as conn:
        for rows in batches:
            # Union of keys (documents may differ); SQL tables don't like
            # MongoDB's _id or Redis specific keys usually
            columns = [c for c in dict.fromkeys(k for row in rows for k in row) if c not in ['_id', '_key']]
            for col in columns:
                validate_identifier(col, "column name")
            placeholders = ", ".join([f":{col}" for col in columns])
            insert_sql = f"INSERT INTO {table_name} ({', '.join(columns)}) VALUES ({placeholders})"
            conn.execute(text(insert_sql), [{col: row.get(col) for col in columns} for row in rows])
            count += len(rows)
    return count

SQL_TYPES = ('sqlite', 'postgresql', 'mysql', 'mssql', 'oracle')

def _redis_db_index(name: str) -> int:
    return int(name[2:]) if name.startswith("DB") else 0

def _redis_client(config: ConnectionConfig, db: int):
    # Binary-safe on purpose: values are copied byte for byte
    return redis.Redis(host=config.host, port=config.port, password=config.password or None, db=db, **database.redis_tls(config))

def copy_redis_db(source_config: ConnectionConfig, target_config: ConnectionConfig, db: int) -> int:
    """Copies every key under its own name, keeping its type and TTL. Existing keys are replaced."""
    source = _redis_client(source_config, db)
    target = _redis_client(target_config, db)
    count = 0
    for key in source.scan_iter("*"):
        key_type = source.type(key)
        key_type = key_type.decode() if isinstance(key_type, bytes) else key_type
        if key_type == "none":
            continue  # expired while scanning
        ttl = source.pttl(key)
        # MULTI/EXEC, so a key is never left deleted or half written
        pipe = target.pipeline(transaction=True)
        pipe.delete(key)
        if key_type == "string":
            pipe.set(key, source.get(key))
        elif key_type == "hash":
            pipe.hset(key, mapping=source.hgetall(key))
        elif key_type == "list":
            pipe.rpush(key, *source.lrange(key, 0, -1))
        elif key_type == "set":
            pipe.sadd(key, *source.smembers(key))
        elif key_type == "zset":
            pipe.zadd(key, dict(source.zrange(key, 0, -1, withscores=True)))
        elif key_type == "stream":
            for entry_id, fields in source.xrange(key):
                pipe.xadd(key, fields, id=entry_id)
        else:
            raise ValueError(f"Unsupported Redis type '{key_type}' for key {key!r}")
        if ttl and ttl > 0:
            pipe.pexpire(key, ttl)
        pipe.execute()
        count += 1
    return count

def _fk_order(config: ConnectionConfig, tables: list[str]) -> list[str]:
    """Orders tables so that referenced ones come first. Keeps the given order if that's impossible."""
    if config.type not in SQL_TYPES:
        return tables
    inspector = inspect(get_engine(config))
    by_name = {t.lower(): t for t in tables}
    graph = {}
    for table in tables:
        try:
            foreign_keys = inspector.get_foreign_keys(table)
        except Exception:
            foreign_keys = []  # e.g. missing on this side; the copy itself reports it
        parents = {by_name.get(fk["referred_table"].lower()) for fk in foreign_keys}
        graph[table] = [p for p in parents if p and p != table]
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError:
        return tables

# --- DATA SYNC (insert missing rows, update changed ones, never delete) ---

SYNC_BATCH = 500

def _comparable(value):
    """Smooths over driver differences so equal values from two engines compare equal."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (memoryview, bytearray)):
        return bytes(value)
    return value

def _reflect(engine) -> MetaData:
    metadata = MetaData()
    metadata.reflect(bind=engine)
    return metadata

def _sync_table(source_conn, target_conn, source, target, apply: bool) -> tuple[int, int, list[str]]:
    source_columns = {c.name.lower(): c for c in source.columns}
    pairs = [(source_columns[c.name.lower()], c) for c in target.columns if c.name.lower() in source_columns]
    key_names = [c.name for c in target.primary_key.columns]
    notes = []
    skipped = [c for c in source_columns if c not in {t.name.lower() for t in target.columns}]
    if skipped:
        notes.append(f"columns missing in target, not synced: {', '.join(skipped)}")

    query = select(*[s.label(t.name) for s, t in pairs]).order_by(
        *[source_columns[k.lower()] for k in key_names])
    result = source_conn.execution_options(stream_results=True).execute(query)

    inserted = updated = 0
    for batch in result.mappings().partitions(SYNC_BATCH):
        keys = [tuple(row[k] for k in key_names) for row in batch]
        if len(key_names) == 1:
            condition = target.c[key_names[0]].in_([k[0] for k in keys])
        else:  # tuple IN is not supported everywhere
            condition = or_(*[and_(*[target.c[n] == v for n, v in zip(key_names, key)]) for key in keys])
        existing = {
            tuple(_comparable(row[k]) for k in key_names): row
            for row in target_conn.execute(select(*[t for _, t in pairs]).where(condition)).mappings()
        }

        inserts = []
        for row in batch:
            current = existing.get(tuple(_comparable(row[k]) for k in key_names))
            if current is None:
                inserts.append(dict(row))
                continue
            changes = {
                t.name: row[t.name] for _, t in pairs
                if _comparable(row[t.name]) != _comparable(current[t.name])
            }
            if changes:
                updated += 1
                if apply:
                    where = and_(*[target.c[n] == row[n] for n in key_names])
                    target_conn.execute(target.update().where(where).values(changes))
        inserted += len(inserts)
        if apply and inserts:
            target_conn.execute(target.insert(), inserts)

    return inserted, updated, notes

def _advance_sequence(target_conn, table):
    """PostgreSQL: rows inserted with explicit ids don't move the sequence behind them."""
    columns = list(table.primary_key.columns)
    if target_conn.dialect.name != 'postgresql' or len(columns) != 1:
        return
    preparer = target_conn.dialect.identifier_preparer
    name, column = preparer.format_table(table), columns[0].name
    sequence = target_conn.execute(
        text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": name, "c": column}).scalar()
    if sequence:
        target_conn.execute(
            text(f"SELECT setval(:s, COALESCE(MAX({preparer.quote(column)}), 1)) FROM {name}"), {"s": sequence})

def _run_data_sync(source_config: ConnectionConfig, target_config: ConnectionConfig, apply: bool) -> list[str]:
    """One line per table. Everything is applied in a single target transaction."""
    if source_config.type not in SQL_TYPES or target_config.type not in SQL_TYPES:
        raise ValueError("Data synchronization needs two SQL databases. Use Data Transfer for MongoDB or Redis.")
    source_engine, target_engine = get_engine(source_config), get_engine(target_config)
    source_tables = {t.name.lower(): t for t in _reflect(source_engine).tables.values()}
    target_metadata = _reflect(target_engine)
    target_names = {t.name.lower() for t in target_metadata.tables.values()}

    report = [f"{name}: skipped, table does not exist in target" for name in source_tables if name not in target_names]
    context = target_engine.begin() if apply else target_engine.connect()
    with source_engine.connect() as source_conn, context as target_conn:
        for target in target_metadata.sorted_tables:  # parents before children
            source = source_tables.get(target.name.lower())
            if source is None:
                continue
            keys = [c.name.lower() for c in target.primary_key.columns]
            if not keys:
                report.append(f"{target.name}: skipped, no primary key")
                continue
            if not set(keys) <= {c.name.lower() for c in source.columns}:
                report.append(f"{target.name}: skipped, source lacks the primary key columns")
                continue
            inserted, updated, notes = _sync_table(source_conn, target_conn, source, target, apply)
            if apply and inserted:
                _advance_sequence(target_conn, target)
            report.append(f"{target.name}: {inserted} to insert, {updated} to update"
                          if not apply else f"{target.name}: {inserted} inserted, {updated} updated")
            report.extend(f"{target.name}: {note}" for note in notes)
    return report

def plan_data_sync(source_config: ConnectionConfig, target_config: ConnectionConfig) -> dict:
    """Read-only preview of sync_data. Returns {"sql": text, "error": str | None}."""
    header = [
        f"-- DATA SYNC PLAN from {source_config.name} to {target_config.name}",
        "-- Missing rows are inserted and changed rows updated (by primary key). Nothing is deleted.",
    ]
    try:
        report = _run_data_sync(source_config, target_config, apply=False)
        lines = [f"-- {line}" for line in report] or ["-- No tables to synchronize."]
        return {"sql": "\n".join(header + lines), "error": None}
    except Exception as e:
        return {"sql": f"-- Error: {e}", "error": str(e)}

def sync_data(source_config: ConnectionConfig, target_config: ConnectionConfig) -> dict:
    if read_only_block(target_config):
        return {"status": "error", "message": READ_ONLY_ERROR}
    try:
        report = _run_data_sync(source_config, target_config, apply=True)
        return {"status": "success", "message": "Data synchronized. " + ("; ".join(report) or "No tables to synchronize.")}
    except Exception as e:
        logger.error(f"Data sync error: {e}")
        return {"status": "error", "message": f"Data synchronization failed, nothing was changed: {e}"}

def transfer_data(
    source_config: ConnectionConfig, 
    target_config: ConnectionConfig, 
    table_name: str,
):
    if read_only_block(target_config):
        return {"status": "error", "message": READ_ONLY_ERROR, "rows_transferred": 0}
    try:
        if source_config.type == 'redis' and target_config.type == 'redis':
            count = copy_redis_db(source_config, target_config, _redis_db_index(table_name))
            return {"status": "success", "message": f"Copied {count} keys.", "rows_transferred": count}
        # In NoSQL -> NoSQL, table_name is maintained. 
        # In SQL -> NoSQL, table_name is used as prefix.
        # In NoSQL -> SQL, we assume target table exists with table_name.
        count = write_data_to_target(target_config, table_name, _batched(iter_source_rows(source_config, table_name)))
        if not count:
            return {"status": "success", "message": "No data found to transfer.", "rows_transferred": 0}

        return {
            "status": "success", 
            "message": f"Successfully transferred {count} rows from {source_config.type} to {target_config.type}.",
            "rows_transferred": count
        }
    except Exception as e:
        logger.error(f"Transfer error: {str(e)}")
        return {"status": "error", "message": f"Transfer failed: {str(e)}", "rows_transferred": 0}

def transfer_all_tables(source_config: ConnectionConfig, target_config: ConnectionConfig):
    if read_only_block(target_config):
        return {"status": "error", "message": READ_ONLY_ERROR}
    try:
        tables = []
        if source_config.type == 'redis':
            tables = ["DB0"] # For Redis we just sync DB0 by default
        elif source_config.type == 'mongodb':
            db = _mongo_client(source_config)[source_config.database]
            tables = db.list_collection_names()
        else:
            engine = get_engine(source_config)
            tables = inspect(engine).get_table_names()
        
        if source_config.type != 'redis':
            tables = _fk_order(target_config if target_config.type in SQL_TYPES else source_config, tables)

        results = []
        for table in tables:
            res = transfer_data(source_config, target_config, table)
            results.append({"table": table, "result": res})

        failed = [r["table"] for r in results if r["result"]["status"] == "error"]
        if failed:
            return {
                "status": "error",
                "message": f"Transfer failed for {len(failed)} of {len(results)} tables: {', '.join(failed)}",
                "details": results
            }
        return {
            "status": "success", 
            "message": f"Cross-paradigm transfer completed.",
            "details": results
        }
    except Exception as e:
        return {"status": "error", "message": f"Batch transfer failed: {str(e)}"}
