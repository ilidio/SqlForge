import logging
import json
import redis
from pymongo import MongoClient
from sqlalchemy import text, inspect
from database import get_engine, validate_identifier, read_only_block, READ_ONLY_ERROR
from models import ConnectionConfig

logger = logging.getLogger(__name__)

BATCH_SIZE = 1000

def _mongo_client(config: ConnectionConfig):
    return MongoClient(f"mongodb://{config.username}:{config.password}@{config.host}:{config.port}/" if config.username else f"mongodb://{config.host}:{config.port}/")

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
        r = redis.Redis(host=config.host, port=config.port, password=config.password or None, db=db_id, decode_responses=True)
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
        r = redis.Redis(host=config.host, port=config.port, password=config.password or None, db=db_id)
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

def transfer_data(
    source_config: ConnectionConfig, 
    target_config: ConnectionConfig, 
    table_name: str,
):
    if read_only_block(target_config):
        return {"status": "error", "message": READ_ONLY_ERROR, "rows_transferred": 0}
    try:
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
