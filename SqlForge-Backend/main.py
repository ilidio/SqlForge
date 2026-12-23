import sys
import os
import re
import hmac
import logging
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Any
import time

# Import from local modules
from models import ConnectionConfig, QueryRequest, QueryResult, TableInfo, AIRequest, SyncRequest, TableSchema, AlterTableRequest, CancelQueryRequest, TranslateQueryRequest, TranslateQueryResult, FederatedQueryRequest, FederatedQueryResult, MultiQueryRequest, FavoriteRequest, ConnectionImport
import database
import internal_db
from google import genai
from pro import sync as pro_sync
from pro import transfer as pro_transfer
from pro import index_advisor
from pro import what_if
from pro import refactorer
from pro import generator
from pro import scheduler
from pro import briefing
from pro import federated as pro_federated
from monitor import locks
from monitor.health import HealthAuditor
from monitor.manager import MonitorManager
from pro import benchmark
from pro import backup

app = FastAPI(title="SqlForge API")

CONNECTION_TYPES = {"sqlite", "postgresql", "mysql", "mssql", "oracle", "mongodb", "redis"}
MAX_MULTI_CONNECTIONS = 50
MAX_IMPORTED_CONNECTIONS = 500

# The API hands out decrypted credentials and runs arbitrary SQL, so only the
# app itself may call it from a browser context.
ALLOWED_ORIGINS = {
    "http://localhost:5173", "http://127.0.0.1:5173",  # Vite dev server
    "http://localhost:8000", "http://127.0.0.1:8000",  # the API's own /docs
}
FILE_ORIGINS = {"null", "file://"}


@app.middleware("http")
async def check_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin is not None and origin not in ALLOWED_ORIGINS:
        # "null"/"file://" is the packaged Electron app, but "null" is also any sandboxed
        # iframe, so it must prove itself with the token Electron generated.
        allowed = origin in FILE_ORIGINS
        if allowed and request.method != "OPTIONS":
            expected = os.environ.get("SQLFORGE_TOKEN", "")
            given = request.headers.get("x-sqlforge-token", "")
            allowed = bool(expected) and hmac.compare_digest(given.encode(), expected.encode())
        if not allowed:
            return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS | FILE_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
)
# Rejects DNS-rebinding requests that reach us under an attacker's host name
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


class RedactApiKey(logging.Filter):
    """Keeps API keys passed as query parameters out of the access log."""

    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(
                re.sub(r"(api_key=)[^&\s]+", r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(RedactApiKey())

@app.on_event("startup")
def startup_event():
    internal_db.init_db()
    scheduler.start_scheduler()

@app.get("/")
def read_root():
    return {"status": "ok", "app": "SqlForge"}

@app.get("/ai/briefing", response_model=briefing.SessionSummary)
def get_daily_briefing(api_key: str = None, model: str = "gemini-1.5-flash",
                       x_gemini_api_key: str = Header(None)):
    # Prefer the header; the query param is kept for older clients
    return briefing.generate_daily_briefing(x_gemini_api_key or api_key, model)

# --- Automation / Scheduling Endpoints ---

@app.get("/automation/tasks")
def get_scheduled_tasks():
    return internal_db.get_scheduled_tasks()

@app.post("/automation/tasks")
def create_scheduled_task(task: Dict[str, Any]):
    if not task.get("id"):
        task["id"] = str(uuid.uuid4())

    try:
        scheduler.build_trigger(task["schedule_config"])
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid schedule: {e}")

    internal_db.save_scheduled_task(task)
    scheduler.reload_jobs() # Refresh scheduler
    return task

@app.delete("/automation/tasks/{task_id}")
def delete_scheduled_task(task_id: str):
    internal_db.delete_scheduled_task(task_id)
    scheduler.reload_jobs()
    return {"status": "deleted"}

@app.post("/automation/tasks/{task_id}/run")
def run_task_manually(task_id: str):
    # Run in background via scheduler or immediately?
    # Running immediately in this thread might block, but good for feedback.
    # Better: Trigger via scheduler's job store or just call execute_task
    # We'll call execute_task directly but wrap it to not block too long if possible,
    # or just return "Triggered".
    # For user feedback, let's run it and return result, assuming it's not hours long.
    # If it is long, the client should probably use a background trigger.
    # For now, synchronous execution for simplicity of feedback.
    try:
        status = scheduler.execute_task(task_id)
        return {"status": "error" if status == "error" else "triggered"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/automation/history")
def get_task_history_endpoint(task_id: str = None):
    return internal_db.get_task_history(task_id)

@app.get("/connections", response_model=List[ConnectionConfig])
def get_connections():
    return internal_db.get_connections()

@app.post("/connections")
def save_connection(config: ConnectionConfig):
    if not config.id:
        config.id = str(uuid.uuid4())
    
    # For SQLite, if database is missing, use filename from filepath
    if config.type == "sqlite" and not config.database and config.filepath:
        config.database = config.filepath.split("/")[-1] or "sqlite.db"
    elif not config.database:
        config.database = "default"
        
    internal_db.save_connection(config)
    # Drop any cached engine for this id - if this was an edit (new host,
    # password, etc.) the old pooled connection is now stale.
    database.dispose_engine(config.id)
    database.tunnel_manager.stop_tunnel(config.id)
    return config

@app.delete("/connections/{conn_id}")
def delete_connection_endpoint(conn_id: str):
    internal_db.delete_connection(conn_id)
    database.dispose_engine(conn_id)
    database.tunnel_manager.stop_tunnel(conn_id)
    return {"status": "deleted"}

@app.delete("/connections")
def delete_all_connections_endpoint():
    internal_db.delete_all_connections()
    database.dispose_all_engines()
    database.tunnel_manager.stop_all()
    return {"status": "all deleted"}

@app.get("/connections/export")
def export_connections():
    """Connection definitions for moving to another machine, without secrets."""
    connections = []
    for config in internal_db.get_connections():
        data = config.model_dump(exclude={"id", "password"})
        if data.get("ssh"):
            data["ssh"].pop("password", None)
        connections.append(data)
    return {"version": 1, "connections": connections}

@app.post("/connections/import")
def import_connections(payload: ConnectionImport):
    if payload.version != 1:
        raise HTTPException(status_code=400, detail=f"Unsupported export version: {payload.version}")
    if len(payload.connections) > MAX_IMPORTED_CONNECTIONS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_IMPORTED_CONNECTIONS} connections per import")
    unknown = sorted({c.type for c in payload.connections} - CONNECTION_TYPES)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown connection type(s): {', '.join(unknown)}")

    # Everything is validated above, so this never imports half a file
    for config in payload.connections:
        config.id = str(uuid.uuid4())
        internal_db.save_connection(config)
    return {"imported": len(payload.connections)}

@app.get("/connections/discover")
def discover_local_databases():
    import socket
    import os
    
    discovered = []
    
    # 1. Discover SQLite files in backend directory
    backend_dir = os.path.dirname(os.path.abspath(__file__))
    for file in os.listdir(backend_dir):
        if file.endswith(".db") and file != "sqlforge_metadata.db":
            discovered.append({
                "type": "sqlite",
                "filepath": os.path.join(backend_dir, file),
                "name": f"Discovered SQLite ({file})"
            })

    # 2. Discover networked databases via port scanning
    common_ports = {
        5432: "postgresql",
        3306: "mysql",
        27017: "mongodb",
        6379: "redis",
        1433: "mssql",
        1521: "oracle"
    }
    
    for port, db_type in common_ports.items():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.1) # Fast scan
            result = s.connect_ex(('127.0.0.1', port))
            if result == 0:
                discovered.append({
                    "type": db_type,
                    "host": "localhost",
                    "port": port,
                    "database": "testdb" if db_type == "mongodb" else "default",
                    "name": f"Discovered {db_type.capitalize()} (localhost:{port})"
                })
    return discovered

@app.post("/connections/test")
def test_connection_endpoint(config: ConnectionConfig):
    success, msg = database.test_connection(config)
    return {"success": success, "message": msg}

@app.get("/connections/health")
def connections_health():
    connections = internal_db.get_connections()
    health_status = {}
    for conn in connections:
        success, _ = database.test_connection(conn)
        health_status[conn.id] = "online" if success else "offline"
    return health_status

@app.get("/connections/{conn_id}/tables", response_model=List[TableInfo])
def get_tables_endpoint(conn_id: str):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    try:
        return database.get_tables(config)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/connections/{conn_id}/schema", response_model=List[TableSchema])
def get_schema_details_endpoint(conn_id: str):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    try:
        return database.get_schema_details(config)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/connections/{conn_id}/schema/alter")
def alter_table_endpoint(conn_id: str, request: AlterTableRequest):
    if conn_id != request.connection_id:
         raise HTTPException(status_code=400, detail="Connection ID mismatch")
         
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
        
    result = database.alter_table(config, request)
    if not result["success"]:
        raise HTTPException(status_code=500, detail=result["error"])
    return result

@app.post("/query", response_model=QueryResult)
def run_query(query: QueryRequest):
    config = internal_db.get_connection(query.connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    start_time = time.time()
    result = database.execute_query(config, query.sql, max_rows=query.max_rows, query_id=query.query_id, timeout_seconds=query.timeout_seconds, params=query.params)
    duration_ms = (time.time() - start_time) * 1000

    status = "error" if result.get("error") else "success"
    internal_db.add_history(query.connection_id, query.sql, duration_ms, status)

    return result

@app.post("/query/multi")
def run_multi_query(request: MultiQueryRequest):
    """Runs the same statement on several connections; each one reports its own outcome."""
    ids = list(dict.fromkeys(request.connection_ids))
    if len(ids) > MAX_MULTI_CONNECTIONS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_MULTI_CONNECTIONS} connections per run")

    def run_one(conn_id: str):
        entry = {"connection_id": conn_id, "name": conn_id, "columns": [], "rows": [], "error": None, "truncated": False}
        try:
            config = internal_db.get_connection(conn_id)
            if not config:
                return {**entry, "error": "Connection not found"}
            entry["name"] = config.name
            start_time = time.time()
            result = database.execute_query(config, request.sql, max_rows=request.max_rows)
            entry.update({k: result[k] for k in ("columns", "rows", "error", "truncated") if k in result})
            status = "error" if entry["error"] else "success"
            internal_db.add_history(conn_id, request.sql, (time.time() - start_time) * 1000, status)
        except Exception as e:
            entry["error"] = str(e)
        return entry

    # This is a sync route, so FastAPI already keeps it off the event loop
    with ThreadPoolExecutor(max_workers=8) as pool:
        return {"results": list(pool.map(run_one, ids))}

@app.post("/query/cancel")
def cancel_query_endpoint(request: CancelQueryRequest):
    cancelled = database.cancel_query(request.query_id)
    return {"success": cancelled}

@app.post("/query/translate", response_model=TranslateQueryResult)
def translate_query_endpoint(request: TranslateQueryRequest):
    return pro_sync.translate_sql(request.sql, request.target_type, request.source_type)

@app.post("/query/federated", response_model=FederatedQueryResult)
def run_federated_query_endpoint(request: FederatedQueryRequest):
    return pro_federated.run_federated_query(
        [s.model_dump() for s in request.sources], request.query, request.max_rows
    )

@app.post("/query/explain")
def explain_query(query: QueryRequest):
    config = internal_db.get_connection(query.connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    result = database.get_execution_plan(config, query.sql, analyze=query.analyze)
    return result

@app.post("/query/benchmark")
def run_query_benchmark(request: Dict[str, Any]):
    # request: { connection_id, sql, concurrency, duration }
    conn_id = request.get("connection_id")
    sql = request.get("sql")
    concurrency = int(request.get("concurrency", 5))
    duration = int(request.get("duration", 5))
    
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    if database.read_only_block(config) and database.is_mutating_sql(sql, config.type):
        raise HTTPException(status_code=403, detail=database.READ_ONLY_ERROR)
        
    return benchmark.run_benchmark(config, sql, concurrency, duration)

@app.post("/query/batch")
def run_batch_queries(request: Dict[str, Any]):
    conn_id = request.get("connection_id")
    operations = request.get("operations", [])

    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")

    results = database.execute_batch_mutations(config, operations)
    return {"results": results}

# --- Backup & Restore ---

@app.post("/pro/backup")
def run_backup(request: Dict[str, Any]):
    # request: { connection_id, incremental, native }
    conn_id = request.get("connection_id")
    incremental = request.get("incremental", False)
    native = request.get("native", True)
    
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
        
    return backup.backup_database(config, incremental=incremental, native=native)

@app.post("/pro/restore")
def run_restore(request: Dict[str, Any]):
    # request: { connection_id, backup_path }
    conn_id = request.get("connection_id")
    backup_path = request.get("backup_path")
    
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    if database.read_only_block(config):
        return {"status": "error", "message": database.READ_ONLY_ERROR}
        
    return backup.restore_database(config, backup_path)

@app.post("/pro/execute-script")
def execute_db_script(request: Dict[str, Any]):
    # request: { connection_id, file_path }
    conn_id = request.get("connection_id")
    file_path = request.get("file_path")
    
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    if database.read_only_block(config):
        return {"status": "error", "message": database.READ_ONLY_ERROR}
        
    if config.type == 'redis':
        return backup.execute_redis_commands(config, file_path)
    else:
        return backup.execute_sql_file(config, file_path)

@app.get("/history", response_model=List[Dict[str, Any]])
def get_history_endpoint():
    return internal_db.get_history()

# --- Model Workspaces ---

@app.get("/workspaces/{conn_id}")
def list_workspaces(conn_id: str):
    return internal_db.get_model_workspaces(conn_id)

@app.get("/workspaces/load/{workspace_id}")
def load_workspace(workspace_id: str):
    ws = internal_db.get_model_workspace(workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return ws

@app.post("/workspaces/save")
def save_workspace(request: Dict[str, Any]):
    # request: { id, connection_id, name, content }
    ws_id = request.get("id") or str(uuid.uuid4())
    internal_db.save_model_workspace(
        ws_id,
        request["connection_id"],
        request["name"],
        request["content"]
    )
    return {"id": ws_id}

@app.delete("/workspaces/{workspace_id}")
def delete_workspace(workspace_id: str):
    internal_db.delete_model_workspace(workspace_id)
    return {"status": "deleted"}

# --- Favorites ---

@app.get("/favorites")
def list_favorites():
    return internal_db.get_favorites()

@app.post("/favorites")
def add_favorite(request: FavoriteRequest):
    target = request.target if request.target is not None else request.sql
    if target is None:
        raise HTTPException(status_code=422, detail="A favorite needs a 'target' (or 'sql')")
    fav_id = request.id or str(uuid.uuid4())
    internal_db.save_favorite(
        fav_id, request.type, request.name, request.connection_id, target,
        [p.model_dump() for p in request.parameters or []],
    )
    return {"id": fav_id}

@app.delete("/favorites/{fav_id}")
def remove_favorite(fav_id: str):
    internal_db.delete_favorite(fav_id)
    return {"status": "deleted"}

@app.get("/ai/models")
def list_ai_models(api_key: str = None, x_gemini_api_key: str = Header(None)):
    api_key = x_gemini_api_key or api_key
    if not api_key:
        raise HTTPException(status_code=400, detail="Missing Gemini API key")
    try:
        client = genai.Client(api_key=api_key)
        models = []
        for m in client.models.list():
            # In new SDK, capabilities might be different, 
            # but usually we want those that support content generation
            models.append({
                "name": m.name,
                "display_name": m.display_name or m.name,
                "description": m.description or ""
            })
        return models
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/ai/generate")
def generate_sql(request: AIRequest):
    config = internal_db.get_connection(request.connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    try:
        # 1. Get Schema Context
        schema_context = database.get_schema_context(config)
        
        # 2. Initialize Client
        client = genai.Client(api_key=request.api_key)
        
        # 3. Construct Prompt
        db_type_map = {
            'redis': 'Redis (Output should be raw Redis commands like SET, GET, KEYS, etc.)',
            'mongodb': 'MongoDB (Output should be just the collection name to find, or collection.find({...}) syntax)',
            'postgresql': 'PostgreSQL',
            'mysql': 'MySQL',
            'sqlite': 'SQLite',
            'mssql': 'SQL Server',
            'oracle': 'Oracle'
        }
        db_desc = db_type_map.get(config.type, config.type)

        system_prompt = f"""
        You are a database expert. Convert the user's natural language request into a valid query for {db_desc}.
        
        Database Metadata/Schema:
        {schema_context}
        
        Rules:
        - Return ONLY the query/command. No markdown formatting (like ```sql), no explanations.
        - For Redis, return the full command (e.g., SET key value).
        - For MongoDB, return either the collection name to list it, or a find query (e.g., users.find({{"age": {{"$gt": 18}}}})).
        - For SQL, return a valid SQL statement.
        - If the request is ambiguous, make a reasonable guess based on the metadata provided.
        """
        
        full_prompt = f"{system_prompt}\n\nUser Request: {request.prompt}"
        
        # 4. Generate Content
        response = client.models.generate_content(
            model=request.model,
            contents=full_prompt
        )
        
        # 5. Clean up response
        sql = response.text.strip()
        if sql.startswith("```sql"):
            sql = sql[6:]
        if sql.startswith("```"):
            sql = sql[3:]
        if sql.endswith("```"):
            sql = sql[:-3]
            
        return {"sql": sql.strip()}
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/pro/index-advisor/analyze")
def analyze_query_performance(request: AIRequest):
    config = internal_db.get_connection(request.connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    # We use the AIRequest model because it has 'prompt' (which we use for SQL) and 'api_key'/'model'
    result = index_advisor.generate_index_recommendations(
        config, 
        request.prompt, 
        request.api_key, 
        request.model
    )
    return result

@app.post("/pro/refactorer/refactor")
def refactor_sql_endpoint(request: AIRequest):
    config = internal_db.get_connection(request.connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    result = refactorer.refactor_sql(
        config, 
        request.prompt, 
        request.api_key, 
        request.model,
        request.task
    )
    if "error" in result:
        raise HTTPException(status_code=500, detail=result["error"])
    return result

@app.post("/pro/generator/hydrate")
def hydrate_table_endpoint(request: Dict[str, Any]):
    # request: { connection_id, table_name, count, api_key, model }
    conn_id = request.get("connection_id")
    table_name = request.get("table_name")
    count = int(request.get("count", 100))
    api_key = request.get("api_key")
    model = request.get("model")
    
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
        
    result = generator.hydrate_table(config, table_name, count, api_key, model)
    if not result["success"]:
        raise HTTPException(status_code=500, detail=result["error"])
    return result

@app.post("/pro/what-if/analyze")
def run_what_if_analysis(request: Dict[str, Any]):
    # request: { connection_id, sql, index_ddl }
    conn_id = request.get("connection_id")
    sql = request.get("sql")
    index_ddl = request.get("index_ddl")
    
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
        
    return what_if.evaluate_virtual_index(config, sql, index_ddl)

@app.get("/monitor/locks/{conn_id}")
def get_locks(conn_id: str):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    return locks.get_lock_tree(config)

@app.get("/monitor/health/{conn_id}")
def get_health_audit(conn_id: str):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    return HealthAuditor.get_health_score(config)

@app.get("/monitor/metrics/{conn_id}")
def get_realtime_metrics_endpoint(conn_id: str):
    # A plain def: it samples for a second, so it must run in the threadpool
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    return MonitorManager.get_realtime_metrics(config)

@app.get("/monitor/processes/{conn_id}")
async def get_active_processes_endpoint(conn_id: str):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    return await MonitorManager.get_active_processes(config)

@app.post("/monitor/kill")
def kill_session_endpoint(request: Dict[str, str]):
    # request: { connection_id, pid }
    conn_id = request.get("connection_id")
    pid = request.get("pid")
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    return locks.kill_session(config, pid)

@app.post("/pro/sync/visual-diff")
def visual_schema_diff(request: Dict[str, Any]):
    # request: { connection_id: str, schema: List[TableSchema] }
    conn_id = request.get("connection_id")
    schema_data = request.get("schema", [])
    
    # Parse schema_data into TableSchema objects
    from models import TableSchema, ColumnInfo
    desired_schema = []
    for table in schema_data:
        cols = [ColumnInfo(**c) for c in table.get("columns", [])]
        desired_schema.append(TableSchema(name=table["name"], columns=cols, foreign_keys=[]))
        
    target = internal_db.get_connection(conn_id)
    if not target:
        raise HTTPException(status_code=404, detail="Connection not found")
        
    result = pro_sync.diff_provided_schema_to_db(desired_schema, target)
    return result

@app.post("/pro/sync/diff")
def schema_diff(request: SyncRequest):
    source = internal_db.get_connection(request.source_connection_id)
    target = internal_db.get_connection(request.target_connection_id)
    
    if not source or not target:
        raise HTTPException(status_code=404, detail="Source or target connection not found")
    
    if request.mode == 'data':
        plan = pro_transfer.plan_data_sync(source, target)
        return {"sql": plan["sql"], "error": plan.get("error")}

    if request.mode == 'transfer':
        return {"sql": f"-- DATA TRANSFER PLAN\n-- Source: {source.name}\n-- Target: {target.name}\n-- Action: Transfer all rows for all matching tables.\n-- Note: This will append data to existing tables."}
    
    result = pro_sync.diff_schemas(source, target)
    return {"sql": result["sql_text"]}

@app.post("/pro/sync/execute")
def schema_sync(request: SyncRequest):
    source = internal_db.get_connection(request.source_connection_id)
    target = internal_db.get_connection(request.target_connection_id)
    
    if not source or not target:
        raise HTTPException(status_code=404, detail="Source or target connection not found")
    
    if request.mode == 'data':
        if request.dry_run:
            plan = pro_transfer.plan_data_sync(source, target)
            if plan.get("error"):
                return {"status": "error", "message": plan["error"], "sql": plan["sql"]}
            return {"status": "success", "message": "Dry run completed for data sync.", "sql": plan["sql"]}
        return pro_transfer.sync_data(source, target)

    if request.mode == 'transfer':
        if request.dry_run:
            return {"status": "success", "message": "Dry run completed for data transfer."}
        return pro_transfer.transfer_all_tables(source, target)
    
    result = pro_sync.sync_schemas(source, target, dry_run=request.dry_run)
    return result

@app.post("/connections/{conn_id}/drop")
def drop_db_object(conn_id: str, request: Dict[str, str]):
    # request format: { "name": str, "type": str }
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    result = database.drop_object(config, request.get("name", ""), request.get("type", "table"))
    if not result["success"]:
        raise HTTPException(status_code=500, detail=result["error"])
    return result

@app.post("/connections/{conn_id}/import/{table_name}")
async def import_table_data(
    conn_id: str, 
    table_name: str,
    file: UploadFile = File(...),
    mode: str = Form("append"), # 'append' or 'truncate'
    format: str = Form("csv")   # 'csv' or 'json'
):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    content = await file.read()
    
    result = await run_in_threadpool(database.import_data, config, table_name, content, format, mode)
    if not result["success"]:
        raise HTTPException(status_code=500, detail=result["error"])
        
    return result

@app.get("/connections/{conn_id}/export/{table_name}")
def export_table_data(conn_id: str, table_name: str, format: str = "csv", masked: bool = False):
    config = internal_db.get_connection(conn_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    
    try:
        gen = database.stream_export_data(config, table_name, format, mask_pii=masked)
        
        media_types = {
            "csv": "text/csv",
            "txt": "text/plain",
            "json": "application/json",
            "xml": "application/xml",
            "sql": "application/sql",
            "excel": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "dbf": "application/x-dbf"
        }
        
        return StreamingResponse(
            gen, 
            media_type=media_types.get(format, "text/plain"),
            headers={"Content-Disposition": f"attachment; filename={table_name}.{format}"}
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    # Check if we are running in a PyInstaller bundle
    is_frozen = getattr(sys, 'frozen', False)
    
    if is_frozen:
        # If packaged, don't use string format and reload
        uvicorn.run(app, host="127.0.0.1", port=8000)
    else:
        # In development, reload is useful
        uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)