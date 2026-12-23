import os
import time
import json
import subprocess
import shutil
import tempfile
from contextlib import contextmanager
import re
import sqlite3
from datetime import datetime
import database
from models import ConnectionConfig
import internal_db
from pro import logical

BACKUP_DIR = os.path.join(internal_db.get_data_dir(), "backups")

_OWN_TRANSACTION = re.compile(
    r"^\s*BEGIN(\s+(DEFERRED|IMMEDIATE|EXCLUSIVE))?(\s+TRANSACTION)?\s*;", re.IGNORECASE | re.MULTILINE
)

@contextmanager
def _mongo_args(config: ConnectionConfig):
    """Credentials for mongodump/mongorestore, with the password in a private config file."""
    if not config.username:
        yield []
        return
    handle, path = tempfile.mkstemp(suffix=".yaml")  # created with mode 0600
    try:
        with os.fdopen(handle, "w") as f:
            f.write(f"password: {json.dumps(config.password or '')}\n")
        yield [f"--config={path}", "--username", config.username, "--authenticationDatabase", "admin"]
    finally:
        os.unlink(path)

@contextmanager
def _mysql_args(config: ConnectionConfig):
    """Connection arguments with the password in a private option file, not on the command line."""
    password = (config.password or "").replace("\\", "\\\\").replace('"', '\\"')
    handle, path = tempfile.mkstemp(suffix=".cnf")  # created with mode 0600
    try:
        with os.fdopen(handle, "w") as f:
            f.write(f'[client]\npassword="{password}"\n')
        # --defaults-extra-file has to be the first argument
        yield [f"--defaults-extra-file={path}", "-h", config.host, "-P", str(config.port), "-u", config.username]
    finally:
        os.unlink(path)

def _pg_env(config: ConnectionConfig):
    env = os.environ.copy()
    if config.password:
        env["PGPASSWORD"] = config.password
    if database.ssl_enabled(config):
        env["PGSSLMODE"] = config.ssl.mode
        # libpq upgrades 'require' to 'verify-ca' when given a root certificate
        ca_path = None if config.ssl.mode == "require" else config.ssl.ca_path
        for name, value in (("PGSSLROOTCERT", ca_path), ("PGSSLCERT", config.ssl.cert_path),
                            ("PGSSLKEY", config.ssl.key_path)):
            if value:
                env[name] = value
    return env

def _tls_args(config: ConnectionConfig):
    """Command line TLS flags, so native tools don't silently connect in plain text."""
    if not database.ssl_enabled(config):
        return []
    ssl, mode = config.ssl, config.ssl.mode
    if config.type == "mysql":
        args = ["--ssl-mode=" + {"require": "REQUIRED", "verify-ca": "VERIFY_CA", "verify-full": "VERIFY_IDENTITY"}[mode]]
        flags = (("--ssl-ca=", ssl.ca_path), ("--ssl-cert=", ssl.cert_path), ("--ssl-key=", ssl.key_path))
        return args + [flag + value for flag, value in flags if value]
    if config.type == "mongodb":
        args = ["--tls"]
        if mode == "require":
            args.append("--tlsInsecure")
        elif mode == "verify-ca":
            args.append("--tlsAllowInvalidHostnames")
        flags = (("--tlsCAFile=", ssl.ca_path), ("--tlsCertificateKeyFile=", ssl.cert_path))
        return args + [flag + value for flag, value in flags if value]
    return []

def _run_restore(command: list, **kwargs):
    try:
        done = subprocess.run(command, capture_output=True, **kwargs)
    except FileNotFoundError:
        raise RuntimeError(f"'{command[0]}' client not found. Install it to restore this backup.")
    if done.returncode != 0:
        detail = (done.stderr or b"").decode(errors="replace").strip()[-2000:]
        raise RuntimeError(f"{command[0]} exited with code {done.returncode}: {detail}")

def _read_only_error():
    return {"status": "error", "message": database.READ_ONLY_ERROR}

def _execute_sqlite_script(config: ConnectionConfig, sql: str):
    """sqlite3 runs one statement per execute(); scripts need executescript()."""
    raw = database.get_engine(config).raw_connection()
    try:
        db = raw.driver_connection
        if not _OWN_TRANSACTION.search(sql):
            sql = f"BEGIN;\n{sql}\n;COMMIT;"
        try:
            db.executescript(sql)
        except Exception:
            db.rollback()
            raise
    finally:
        raw.close()

def execute_sql_file(config: ConnectionConfig, file_path: str):
    """Executes a SQL file against the target connection."""
    if database.read_only_block(config):
        return _read_only_error()
    if not os.path.exists(file_path):
        return {"status": "error", "message": "File not found"}
    
    try:
        with open(file_path, 'r') as f:
            sql = f.read()
        
        # Split by semicolon for basic execution if needed, 
        # or use engine.execute(text(sql)) for the whole block
        # For large dumps, we might need a more robust parser or use CLI tools.
        if config.type == 'sqlite':
            _execute_sqlite_script(config, sql)
            return {"status": "success", "message": "SQL file executed successfully"}

        from sqlalchemy import text
        engine = database.get_engine(config)
        with engine.begin() as conn:
            # Simple approach: execute as a single block. 
            # Note: Some dialects might fail if multiple statements are passed without configuration.
            conn.execute(text(sql))
        
        return {"status": "success", "message": "SQL file executed successfully"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

def execute_redis_commands(config: ConnectionConfig, file_path: str):
    """Executes a file containing Redis commands (one per line)."""
    if database.read_only_block(config):
        return _read_only_error()
    if not os.path.exists(file_path):
        return {"status": "error", "message": "File not found"}
    
    try:
        import redis
        import shlex
        r = redis.Redis(host=config.host, port=config.port, password=config.password or None, db=0, **database.redis_tls(config))
        
        with open(file_path, 'r') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'): continue
                
                parts = shlex.split(line)
                r.execute_command(*parts)
        
        return {"status": "success", "message": "Redis commands executed successfully"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

def _copy_sqlite(source_path: str, target_path: str):
    """Consistent copy through SQLite's backup API (includes WAL contents)."""
    if not os.path.isfile(source_path):
        raise FileNotFoundError(f"SQLite database not found: {source_path}")
    source = sqlite3.connect(source_path)
    try:
        target = sqlite3.connect(target_path)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()

def backup_database(config: ConnectionConfig, output_dir: str = BACKUP_DIR, incremental: bool = False, native: bool = True):
    """
    Creates a backup of the entire database.
    If native=True, uses CLI tools like pg_dump, mysqldump, mongodump if available.
    """
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_folder = os.path.join(output_dir, f"{config.name}_{timestamp}")
    os.makedirs(backup_folder)
    
    report = {
        "timestamp": timestamp,
        "connection": config.name,
        "type": config.type,
        "native": native,
        "status": "success",
        "file_path": None
    }

    try:
        if config.type == 'redis':
            dump_path = os.path.join(backup_folder, logical.REDIS_FILE)
            report["keys"] = logical.backup_redis(config, dump_path)
            report["file_path"] = dump_path
        elif native:
            file_name = f"dump_{timestamp}.sql"
            full_path = os.path.join(backup_folder, file_name)
            
            if config.type == 'postgresql':
                env = _pg_env(config)
                cmd = ["pg_dump", "-h", config.host, "-p", str(config.port), "-U", config.username, "-d", config.database, "-f", full_path]
                subprocess.run(cmd, env=env, check=True)
                report["file_path"] = full_path
                
            elif config.type == 'mysql':
                with _mysql_args(config) as args:
                    subprocess.run(["mysqldump", *args, *_tls_args(config), config.database, "--result-file=" + full_path], check=True)
                report["file_path"] = full_path
                
            elif config.type == 'mongodb':
                # MongoDB uses mongodump, usually creating a folder
                mongo_path = os.path.join(backup_folder, "mongo_dump")
                with _mongo_args(config) as auth:
                    subprocess.run(["mongodump", "--host", config.host, "--port", str(config.port), "--db", config.database,
                                    "--out", mongo_path, *auth, *_tls_args(config)], check=True)
                report["file_path"] = mongo_path
                
            elif config.type == 'sqlite':
                if incremental:
                    # Incremental backups require row-level filtering — use logical JSON path
                    inc_folder = os.path.join(output_dir, f"{config.name}_{timestamp}_incremental")
                    os.makedirs(inc_folder, exist_ok=True)
                    return logical_json_backup(config, inc_folder, incremental=True)
                # Full backup: fast binary file copy
                sqlite_path = os.path.join(backup_folder, "backup.db")
                _copy_sqlite(config.filepath, sqlite_path)
                report["file_path"] = sqlite_path
                # Populate tables list so callers can inspect what was backed up
                try:
                    tables = database.get_tables(config)
                    report["tables"] = [t.name for t in tables if t.type == 'table']
                except Exception:
                    report["tables"] = []
                # Write metadata for incremental backup tracking (same as logical_json_backup)
                metadata_path = os.path.join(output_dir, f"metadata_{config.id}.json")
                current_backup_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with open(metadata_path, "w") as f:
                    json.dump({"last_backup_time": current_backup_iso}, f)
                report["incremental"] = incremental
                report["last_backup_time"] = None  # full backup has no prior reference
            
            else:
                # Fallback to logical JSON backup
                return logical_json_backup(config, backup_folder, incremental)
        else:
            return logical_json_backup(config, backup_folder, incremental)
            
    except Exception as e:
        report["status"] = "error"
        report["error"] = str(e)
        
    return report

def logical_json_backup(config: ConnectionConfig, backup_path: str, incremental: bool):
    # (Moved existing logic here)
    metadata_path = os.path.join(os.path.dirname(backup_path), f"metadata_{config.id}.json")
    last_backup_time = None
    if incremental and os.path.exists(metadata_path):
        with open(metadata_path, "r") as f:
            last_backup_time = json.load(f).get("last_backup_time")

    current_backup_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    report = {"status": "success", "tables": [], "incremental": incremental, "last_backup_time": last_backup_time,
              "file_path": backup_path}
    try:
        if config.type == 'mongodb':
            report["tables"] = logical.backup_mongo(config, backup_path)
            report["incremental"] = False  # collections are always copied whole
        tables = [] if config.type == 'mongodb' else database.get_tables(config)
        for table in tables:
            if table.type != 'table': continue
            file_path = os.path.join(backup_path, f"{table.name}.json")
            # Apply incremental filter: only export rows modified since the last backup
            where_clause = None
            if incremental and last_backup_time:
                where_clause = f"updated_at > '{last_backup_time}'"
            logical.export_table(config, table.name, file_path, where_clause)
            report["tables"].append(table.name)
        
        with open(metadata_path, "w") as f:
            json.dump({"last_backup_time": current_backup_iso}, f)
    except Exception as e:
        report["status"] = "error"
        report["error"] = str(e)
    return report

def restore_database(config: ConnectionConfig, backup_path: str):
    """Restores a database from a backup file/folder."""
    if database.read_only_block(config):
        return _read_only_error()

    def error(message):
        return {"status": "error", "message": message}

    try:
        # Native dumps need their own client (COPY, DELIMITER, many statements)
        native_client = {"postgresql": "psql", "mysql": "mysql"}.get(config.type)
        if backup_path.endswith(".sql") and not (native_client and shutil.which(native_client)):
            return execute_sql_file(config, backup_path)

        if not os.path.exists(backup_path):
            return error("Backup not found")

        if config.type == 'redis':
            if os.path.isdir(backup_path):
                backup_path = os.path.join(backup_path, logical.REDIS_FILE)
                if not os.path.exists(backup_path):
                    return error("No Redis backup in this folder")
            return {"status": "success", "message": "Restore completed. " + logical.restore_redis(config, backup_path)}

        if os.path.isdir(backup_path):
            if logical.backup_files(backup_path):
                restore = logical.restore_mongo_folder if config.type == 'mongodb' else logical.restore_sql_folder
                return {"status": "success", "message": "Restore completed. " + restore(config, backup_path)}
            if config.type != 'mongodb':
                return error("No table backups (.json) in this folder")

        # Handle native formats
        if config.type == 'postgresql':
            env = _pg_env(config)
            cmd = ["psql", "-v", "ON_ERROR_STOP=1", "-h", config.host, "-p", str(config.port), "-U", config.username, "-d", config.database, "-f", backup_path]
            _run_restore(cmd, env=env)

        elif config.type == 'mysql':
            with _mysql_args(config) as args, open(backup_path, "rb") as dump:
                _run_restore(["mysql", *args, *_tls_args(config), config.database], stdin=dump)

        elif config.type == 'mongodb':
            with _mongo_args(config) as auth:
                _run_restore(["mongorestore", "--host", config.host, "--port", str(config.port), "--db", config.database,
                              *auth, *_tls_args(config), backup_path])

        elif config.type == 'sqlite':
            with open(backup_path, "rb") as f:
                if f.read(16) != b"SQLite format 3\x00":
                    return error("Not a SQLite database file")
            if os.path.exists(config.filepath) and os.path.samefile(backup_path, config.filepath):
                return error("The backup file is the database itself")
            _copy_sqlite(backup_path, config.filepath)

        else:
            return error(f"Restore is not supported for {config.type} with this file")

        return {"status": "success", "message": "Restore completed"}
    except Exception as e:
        return error(str(e))
