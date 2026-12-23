import tempfile
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from urllib.parse import quote
from decimal import Decimal
import math
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.tokens import TokenType
from models import ConnectionConfig, TableInfo, ColumnInfo, ForeignKeyInfo, TableSchema, AlterTableRequest, ColumnDefinition, IndexInfo
import os
import atexit
from sqlalchemy import event
from pymysql.constants import CLIENT
from datetime import date
import pymysql
import dbf
import ssl
import ast
import re
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from pymongo import MongoClient
import csv
import json
import io
import shlex
from sshtunnel import SSHTunnelForwarder
import time
import threading
import hashlib
from typing import Any, Dict, Set
from pro import masking

# --- IDENTIFIER VALIDATION ---
#
# Table/column names can't be parameterized like values (there's no ":name"
# placeholder for an identifier in SQLAlchemy's text()), so every DDL/DML
# statement built by string-interpolating a table or column name is a
# potential injection point if that name ever originates from a request
# instead of a name SqlForge itself reflected from the schema. The helpers
# below are used at every such interpolation site in this module,
# pro/transfer.py and pro/sync.py.
_IDENTIFIER_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def validate_identifier(name: str, kind: str = "identifier") -> str:
    """Raises ValueError unless `name` is a plain [A-Za-z_][A-Za-z0-9_]* token.

    Deliberately conservative rather than trying to detect/escape hostile
    input: a legitimate identifier with spaces or special characters would
    need dialect-specific quoting we don't want to guess at, so it's
    rejected the same as an actively malicious one.
    """
    if not isinstance(name, str) or not _IDENTIFIER_RE.match(name):
        raise ValueError(
            f"Invalid {kind}: {name!r}. Only letters, digits and underscores are allowed, and it can't start with a digit."
        )
    return name


_ALLOWED_DROP_TYPES = {"TABLE", "VIEW", "INDEX", "TRIGGER", "SEQUENCE", "FUNCTION", "PROCEDURE"}


def validate_drop_type(sql_type: str) -> str:
    """Whitelists the SQL keyword used in `DROP <TYPE> <name>` - this isn't
    an identifier (no quoting would help), so it's checked against a fixed
    set of object types instead."""
    normalized = (sql_type or "").strip().upper()
    if normalized not in _ALLOWED_DROP_TYPES:
        raise ValueError(f"Unsupported object type for DROP: {sql_type!r}")
    return normalized

# Ad-hoc query results are capped by default so a `SELECT *` on a huge table
# can't load the whole result set into memory and freeze the UI. Callers can
# override via QueryRequest.max_rows (see main.py's /query endpoint).
DEFAULT_MAX_QUERY_ROWS = 5000

# A query with no explicit timeout still gets one, so a runaway statement
# can't block a backend worker (and its DB connection) forever.
DEFAULT_QUERY_TIMEOUT_SECONDS = 30

# Tracks SQL queries currently executing on a worker thread so `/query/cancel`
# can abort them from a different request. Keyed by the client-supplied
# query_id. See register_active_connection/cancel_query below.
_active_connections_lock = threading.Lock()
_active_connections: Dict[str, Dict[str, Any]] = {}


def _close_quietly(raw_conn) -> None:
    try:
        raw_conn.close()
    except Exception:
        pass


def register_active_connection(query_id: str, raw_conn, canceller=None) -> None:
    if not query_id:
        return
    canceller = canceller or (lambda: _close_quietly(raw_conn))
    with _active_connections_lock:
        _active_connections[query_id] = {"cancel": canceller, "cancelled": False}


def unregister_active_connection(query_id: str) -> None:
    if not query_id:
        return
    with _active_connections_lock:
        _active_connections.pop(query_id, None)


def _make_canceller(config: ConnectionConfig, engine, raw_conn):
    """Builds a function that aborts the statement running on `raw_conn`
    *on the server*. Closing a pooled connection is not enough: SQLAlchemy
    just returns it to the pool while the query keeps running."""
    dbapi_conn = getattr(raw_conn, "dbapi_connection", raw_conn)

    if config.type == 'mysql' and hasattr(dbapi_conn, "thread_id"):
        thread_id = int(dbapi_conn.thread_id())

        def kill():
            try:
                with engine.connect() as killer:
                    killer.execute(text(f"KILL QUERY {thread_id}"))
            except Exception:
                _close_quietly(dbapi_conn)
        return kill

    if config.type == 'mssql':
        # pymssql can't cancel from another thread: end the session instead
        try:
            cursor = dbapi_conn.cursor()
            cursor.execute("SELECT @@SPID")
            spid = int(cursor.fetchone()[0])
            cursor.close()
        except Exception:
            spid = None

        def kill_session():
            if spid is None:
                return False
            try:
                # KILL is not allowed inside a transaction
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as killer:
                    killer.exec_driver_sql(f"KILL {spid}")
                return True
            except Exception:
                return False  # typically missing ALTER ANY CONNECTION
        return kill_session

    # sqlite3 has interrupt(); psycopg2 and oracledb have a thread-safe cancel()
    abort = getattr(dbapi_conn, "interrupt" if config.type == 'sqlite' else "cancel", None)
    if not callable(abort):
        return lambda: _close_quietly(dbapi_conn)

    def call():
        try:
            abort()
        except Exception:
            _close_quietly(dbapi_conn)
    return call


def cancel_query(query_id: str) -> bool:
    """Best-effort server-side cancellation of a running SQL query."""
    with _active_connections_lock:
        entry = _active_connections.get(query_id)
        if entry is None:
            return False
        entry["cancelled"] = True
        canceller = entry["cancel"]
    # None means "asked to stop"; False means the server could not be told to
    return canceller() is not False


def is_query_cancelled(query_id: str) -> bool:
    with _active_connections_lock:
        entry = _active_connections.get(query_id)
        return bool(entry and entry["cancelled"])

# --- READ-ONLY CONNECTION GUARD ---
#
# ConnectionConfig.read_only (models.py) lets a user flag a connection -
# typically production - so SqlForge refuses to run anything that could
# mutate it, even if the UI itself would never normally send such a
# statement (a stray paste into the query editor, a scripted /query call,
# etc). This is enforced here in the backend rather than only in the UI,
# since the UI is explicitly documented as stateless about connections
# (CLAUDE.md: "Backend owns state").
_SQLGLOT_DIALECTS = {
    "postgresql": "postgres", "mysql": "mysql", "sqlite": "sqlite",
    "mssql": "tsql", "oracle": "oracle",
}
_READ_PRAGMAS = {
    "table_info", "table_xinfo", "table_list", "index_list", "index_info",
    "index_xinfo", "foreign_key_list", "database_list", "compile_options",
}
# T-SQL does not need ';' between statements, so look for these anywhere.
_TSQL_WRITE_WORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE",
    "MERGE", "GRANT", "REVOKE", "DENY", "EXEC", "EXECUTE", "INTO", "BULK",
}
_WRITE_NODES = tuple(
    getattr(exp, name)
    for name in ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "Into", "Command")
    if hasattr(exp, name)
)


_EXPLAIN_RE = re.compile(
    r"^EXPLAIN\b(?P<options>\s*(?:\([^()]*\)|(?:(?:ANALYZE|ANALYSE|VERBOSE|QUERY\s+PLAN|FORMAT\s*=\s*\w+)\b\s*)*))\s*(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)


def _is_read_statement(statement: str, dialect: str) -> bool:
    tokens = Dialect.get_or_raise(dialect).tokenize(statement)
    if not tokens:
        return True
    words = [t.text.upper() for t in tokens]
    first = words[0]

    if first in ("SHOW", "DESCRIBE", "DESC"):
        return True
    if first == "EXPLAIN":
        # The tokenizer may keep the rest of EXPLAIN as one opaque string
        match = _EXPLAIN_RE.match(re.sub(r"/\*.*?\*/|--[^\n]*", " ", statement, flags=re.DOTALL).strip())
        if not re.search(r"ANALY[SZ]E", match.group("options"), re.IGNORECASE):
            return True
        rest = match.group("rest")
        return bool(rest) and _is_read_statement(rest, dialect)
    if first == "PRAGMA":
        return "=" not in words and any(w.lower() in _READ_PRAGMAS for w in words[1:])

    tree = sqlglot.parse_one(statement, read=dialect)
    while isinstance(tree, (exp.Subquery, exp.Paren)):
        tree = tree.this
    return isinstance(tree, exp.Query) and not tree.find(*_WRITE_NODES)


def is_mutating_sql(sql: str, db_type: str = None) -> bool:
    """Fails closed: anything that is not recognisably a read is mutating."""
    dialect = _SQLGLOT_DIALECTS.get(db_type)
    sql = sql or ""
    try:
        tokens = Dialect.get_or_raise(dialect).tokenize(sql)
        statements, current = [], []
        for token in tokens:
            if token.token_type == TokenType.SEMICOLON:
                statements.append(current)
                current = []
            else:
                current.append(token)
        statements.append(current)

        for part in filter(None, statements):
            if dialect == "tsql" and any(
                t.token_type not in (TokenType.STRING, TokenType.IDENTIFIER) and t.text.upper() in _TSQL_WRITE_WORDS
                for t in part
            ):
                return True
            if not _is_read_statement(sql[part[0].start:part[-1].end + 1], dialect):
                return True
        return False
    except Exception:
        return True


def apply_read_only_session(conn, config: ConnectionConfig) -> None:
    """Database-level backstop for the parser above (e.g. a function with side
    effects inside a SELECT). MSSQL has no equivalent."""
    if not read_only_block(config):
        return
    if config.type == 'sqlite':
        conn.exec_driver_sql("PRAGMA query_only = ON")
    elif config.type in ('postgresql', 'mysql', 'oracle'):
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")


def reset_read_only_session(conn, config: ConnectionConfig) -> None:
    # query_only outlives the transaction and the connection is pooled
    if read_only_block(config) and config.type == 'sqlite':
        conn.exec_driver_sql("PRAGMA query_only = OFF")


READ_ONLY_ERROR = "This connection is marked read-only. Turn off read-only mode on the connection to run mutating statements."


def read_only_block(config: ConnectionConfig) -> bool:
    """True if this config is flagged read-only. Kept as a tiny wrapper
    (rather than inlining `config.read_only`) so every call site reads the
    same way and is easy to grep for."""
    return bool(getattr(config, "read_only", False))

# --- SSH TUNNEL MANAGER ---

class TunnelManager:
    def __init__(self):
        self.tunnels = {}
        self._fingerprints = {}

    def get_tunnel(self, config: ConnectionConfig):
        if not config.ssh or not config.ssh.enabled:
            return None
        
        fingerprint = hashlib.sha256(
            f"{config.ssh.model_dump_json()}|{config.host}|{config.port}".encode("utf-8")
        ).hexdigest()
        # Unsaved connections have no id: key them by what they connect to
        tunnel_id = f"{config.id or fingerprint}_tunnel"

        # Reuse only an active tunnel that still matches this configuration
        if tunnel_id in self.tunnels:
            tunnel = self.tunnels[tunnel_id]
            if tunnel.is_active and self._fingerprints.get(tunnel_id) == fingerprint:
                return tunnel
            tunnel.stop()
        
        # Create new tunnel
        ssh_config = config.ssh
        
        pkey = ssh_config.private_key_path if ssh_config.private_key_path else None
        password = ssh_config.password if ssh_config.password else None
        
        # Determine remote bind address
        # For a standard DB connection string host:port, that is where the SSH server should forward to.
        remote_bind_address = (config.host, config.port)
        
        try:
            tunnel = SSHTunnelForwarder(
                (ssh_config.host, ssh_config.port),
                ssh_username=ssh_config.username,
                ssh_password=password,
                ssh_pkey=pkey,
                remote_bind_address=remote_bind_address
            )
            tunnel.start()
            self.tunnels[tunnel_id] = tunnel
            self._fingerprints[tunnel_id] = fingerprint
            return tunnel
        except Exception as e:
            print(f"Failed to start SSH tunnel: {e}")
            raise e

    def stop_tunnel(self, conn_id: str):
        tunnel = self.tunnels.pop(f"{conn_id}_tunnel", None)
        if tunnel:
            try:
                tunnel.stop()
            except Exception:
                pass

    def stop_all(self):
        for tunnel_id in list(self.tunnels):
            self.stop_tunnel(tunnel_id.removesuffix("_tunnel"))

tunnel_manager = TunnelManager()

# --- SQL HANDLING ---

# --- TLS ---

def ssl_enabled(config: ConnectionConfig) -> bool:
    return bool(config.ssl and config.ssl.enabled)


def _check_ssl(config: ConnectionConfig) -> None:
    """Rejects combinations that could not honour the requested mode."""
    if config.ssl.mode == 'verify-full' and config.ssh and config.ssh.enabled:
        raise ValueError("SSL mode 'verify-full' can't check the host name through an SSH tunnel. Use 'verify-ca'.")
    if config.ssl.key_path and not config.ssl.cert_path:
        raise ValueError("An SSL client key needs a client certificate.")


def _ssl_context(config: ConnectionConfig) -> ssl.SSLContext:
    _check_ssl(config)
    context = ssl.create_default_context(cafile=config.ssl.ca_path or None)
    if config.ssl.mode != 'verify-full':
        context.check_hostname = False
    if config.ssl.mode == 'require':
        context.verify_mode = ssl.CERT_NONE
    if config.ssl.cert_path:
        context.load_cert_chain(config.ssl.cert_path, config.ssl.key_path or None)
    return context


REDIS_TLS_TIMEOUT = 10


def redis_tls(config: ConnectionConfig) -> Dict[str, Any]:
    """Extra redis.Redis() keyword arguments for this connection."""
    if not ssl_enabled(config):
        return {}
    _check_ssl(config)
    options: Dict[str, Any] = {
        "ssl": True,
        # The handshake runs under socket_timeout: without one, a server that
        # doesn't speak TLS never answers and the call hangs forever.
        "socket_timeout": REDIS_TLS_TIMEOUT,
        "retry": Retry(NoBackoff(), 0),  # or the wait above is repeated on each attempt
        "ssl_cert_reqs": "none" if config.ssl.mode == 'require' else "required",
        "ssl_check_hostname": config.ssl.mode == 'verify-full',
    }
    for key, value in (("ssl_ca_certs", config.ssl.ca_path), ("ssl_certfile", config.ssl.cert_path),
                       ("ssl_keyfile", config.ssl.key_path)):
        if value:
            options[key] = value
    return options


def mongo_tls(config: ConnectionConfig) -> Dict[str, Any]:
    """Extra MongoClient() keyword arguments for this connection."""
    if not ssl_enabled(config):
        return {}
    _check_ssl(config)
    if config.ssl.key_path and config.ssl.key_path != config.ssl.cert_path:
        raise ValueError("MongoDB needs the client certificate and key in one PEM file: set only the certificate path.")
    options: Dict[str, Any] = {"tls": True}
    if config.ssl.mode == 'require':
        options["tlsAllowInvalidCertificates"] = True
    if config.ssl.mode != 'verify-full':
        options["tlsAllowInvalidHostnames"] = True
    if config.ssl.ca_path:
        options["tlsCAFile"] = config.ssl.ca_path
    if config.ssl.cert_path:
        options["tlsCertificateKeyFile"] = config.ssl.cert_path
    return options


def sql_connect_args(config: ConnectionConfig, local_port: int = None) -> Dict[str, Any]:
    args: Dict[str, Any] = {}
    if config.type in ('postgresql', 'mysql'):
        args["connect_timeout"] = 5
    if not ssl_enabled(config):
        return args
    _check_ssl(config)
    if config.type == 'postgresql':
        args["sslmode"] = config.ssl.mode
        # libpq silently upgrades 'require' to 'verify-ca' when given a root
        # certificate, unlike every other engine here.
        ca_path = None if config.ssl.mode == 'require' else config.ssl.ca_path
        for key, value in (("sslrootcert", ca_path), ("sslcert", config.ssl.cert_path),
                           ("sslkey", config.ssl.key_path)):
            if value:
                args[key] = value
    elif config.type == 'mysql':
        args["ssl"] = _ssl_context(config)
    elif config.type == 'mssql':
        if config.ssl.cert_path:
            raise ValueError("SQL Server connections don't support SSL client certificates.")
        if config.ssl.mode != 'require':
            _check_freetds_ca(config)
        args["encryption"] = "require"
    elif config.type == 'oracle':
        host = "127.0.0.1" if local_port else config.host
        args["dsn"] = f"tcps://{host}:{local_port or config.port}/{config.database}"
        args["ssl_context"] = _ssl_context(config)
        args["ssl_server_dn_match"] = config.ssl.mode == 'verify-full'
    else:
        raise ValueError(f"SSL is not supported for {config.type} connections.")
    return args


# pymssql has no parameter for a CA file: FreeTDS only takes it from a
# freetds.conf section, selected by using the section name as the server name.
_freetds_lock = threading.Lock()
_freetds_sections: Dict[str, str] = {}


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _check_freetds_ca(config: ConnectionConfig) -> None:
    path = config.ssl.ca_path
    if not path:
        raise ValueError(f"SQL Server needs a CA certificate file for SSL mode '{config.ssl.mode}'.")
    if not os.path.isfile(path):
        raise ValueError(f"CA certificate file not found: {path}")


def _freetds_alias(config: ConnectionConfig, host: str, port: int) -> str:
    """Writes the FreeTDS section that makes this connection verify the server
    certificate and returns its name."""
    _check_ssl(config)
    _check_freetds_ca(config)
    check_name = "yes" if config.ssl.mode == 'verify-full' else "no"
    for value in (host, config.ssl.ca_path):
        if not value or any(c in value for c in "\r\n[];#"):
            raise ValueError("The host or CA path has characters that can't be used with SQL Server SSL.")
    body = (f"\thost = {host}\n\tport = {int(port)}\n\ttds version = 7.4\n\tencryption = require\n"
            f"\tca file = {config.ssl.ca_path}\n\tcheck certificate hostname = {check_name}\n")
    # Named after its content, so edited or concurrent connections never share a section
    alias = "sqlforge_" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]

    # Imported here: internal_db resolves the data directory on import.
    from internal_db import get_data_dir
    # One file per process, so two running instances don't overwrite each other
    path = os.path.join(get_data_dir(), f"freetds-{os.getpid()}.conf")
    with _freetds_lock:
        if not _freetds_sections:
            atexit.register(_remove_quietly, path)
        if alias not in _freetds_sections or not os.path.exists(path):
            _freetds_sections[alias] = f"[{alias}]\n{body}"
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                f.write("".join(_freetds_sections.values()))
            os.replace(path + ".tmp", path)  # a concurrent login sees old or new, never half
        os.environ["FREETDSCONF"] = path
    return alias


class _TLSMySQLConnection(pymysql.connections.Connection):
    """PyMySQL silently continues in plain text when the server offers no TLS."""

    def _request_authentication(self):
        if not self.server_capabilities & CLIENT.SSL:
            raise pymysql.err.OperationalError(2026, "SSL is required but the server does not support it")
        super()._request_authentication()


def _create_sql_engine(config: ConnectionConfig, local_port: int = None, **kwargs) -> Engine:
    engine = create_engine(get_connection_url(config, local_port),
                           connect_args=sql_connect_args(config, local_port), pool_pre_ping=True, **kwargs)
    if config.type == 'mysql' and ssl_enabled(config):
        @event.listens_for(engine, "do_connect")
        def connect_with_tls(dialect, record, cargs, cparams):
            return _TLSMySQLConnection(*cargs, **cparams)
    return engine


# --- IDENTIFIER QUOTING ---
# Names are always validated first; quoting only makes reserved words and
# mixed-case names work.

def _is_reserved(preparer, name: str) -> bool:
    return name.lower() in preparer.reserved_words


def quote_name(engine: Engine, name: str) -> str:
    """Quotes an existing identifier exactly as the database reports it."""
    if name == name.lower() and not _is_reserved(engine.dialect.identifier_preparer, name):
        return name  # validated, lower-case and not a keyword: nothing to protect
    if engine.dialect.name == 'oracle' and name.islower():
        # SQLAlchemy lower-cases Oracle's case-insensitive names
        name = name.upper()
    return engine.dialect.identifier_preparer.quote(name)


def quote_new_name(engine: Engine, name: str) -> str:
    """For names being created: quote reserved words only, so ordinary names
    keep the server's usual case folding."""
    return quote_name(engine, name) if _is_reserved(engine.dialect.identifier_preparer, name) else name


def quote_table(engine: Engine, name: str) -> str:
    """Like quote_name, but a mixed-case name typed by the user is only quoted
    when a table or view with exactly that name exists."""
    if name != name.lower() and not _is_reserved(engine.dialect.identifier_preparer, name):
        inspector = inspect(engine)
        if name not in inspector.get_table_names() + inspector.get_view_names():
            return name
    return quote_name(engine, name)


def get_connection_url(config: ConnectionConfig, local_port: int = None) -> str:
    host = "127.0.0.1" if local_port else config.host
    port = local_port if local_port else config.port

    user = quote(config.username or "", safe="")
    password = quote(config.password or "", safe="")

    if config.type == 'sqlite':
        return f"sqlite:///{config.filepath}"
    elif config.type == 'postgresql':
        return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{config.database}"
    elif config.type == 'mysql':
        return f"mysql+pymysql://{user}:{password}@{host}:{port}/{config.database}"
    elif config.type == 'mssql':
        if ssl_enabled(config) and config.ssl.mode != 'require':
            # The port has to stay in the server name, or pymssql appends 1433
            host = _freetds_alias(config, host, port or 1433)
            port = port or 1433
        return f"mssql+pymssql://{user}:{password}@{host}:{port}/{config.database}"
    elif config.type == 'oracle':
        return f"oracle+oracledb://{user}:{password}@{host}:{port}/?service_name={quote(config.database or '', safe='')}"
    return ""

def mongo_url(config: ConnectionConfig, host: str, port: int) -> str:
    if not config.username:
        return f"mongodb://{host}:{port}/"
    return f"mongodb://{quote(config.username, safe='')}:{quote(config.password or '', safe='')}@{host}:{port}/"

# get_engine() used to call create_engine() on every single query, which
# throws away the connection pool immediately after using it once - under
# any real load that means a brand new TCP + auth handshake per query and
# rapid exhaustion of the target DB's max_connections. Engines are now
# cached and reused; see dispose_engine()/dispose_all_engines() for how the
# cache is invalidated when a connection is edited or removed.
_engine_cache_lock = threading.Lock()
_engine_cache: Dict[str, Engine] = {}
_engine_cache_keys_by_conn_id: Dict[str, Set[str]] = {}


def _engine_cache_key(config: ConnectionConfig, local_port: int = None) -> str:
    # Includes every field that changes the resulting connection URL/pool so
    # editing a connection (new password, new host, ...) transparently misses
    # the cache and builds a fresh engine, rather than reusing stale creds.
    parts = [
        config.type, config.host or "", str(config.port or ""),
        config.username or "", config.password or "", config.database or "",
        config.filepath or "", str(local_port or ""),
        config.ssl.model_dump_json() if config.ssl else "",
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def get_engine(config: ConnectionConfig, **kwargs) -> Engine:
    local_port = None

    # Handle SSH Tunnel
    if config.ssh and config.ssh.enabled:
        tunnel = tunnel_manager.get_tunnel(config)
        if tunnel:
            local_port = tunnel.local_bind_port
            print(f"Using SSH Tunnel: 127.0.0.1:{local_port} -> {config.host}:{config.port}")

    # Callers that pass extra create_engine kwargs (e.g. a one-off isolation
    # level) want a dedicated engine, not a shared cached one.
    if kwargs:
        return _create_sql_engine(config, local_port, **kwargs)

    cache_key = _engine_cache_key(config, local_port)
    with _engine_cache_lock:
        cached = _engine_cache.get(cache_key)
        if cached is not None:
            return cached

    engine = _create_sql_engine(config, local_port)

    with _engine_cache_lock:
        # Guard against a concurrent request having built the same engine
        # while we were connecting; keep whichever landed first so we never
        # leak a duplicate pool.
        existing = _engine_cache.get(cache_key)
        if existing is not None:
            engine.dispose()
            return existing
        _engine_cache[cache_key] = engine
        if config.id:
            _engine_cache_keys_by_conn_id.setdefault(config.id, set()).add(cache_key)

    return engine


def dispose_engine(conn_id: str) -> None:
    """Disposes and drops any cached engine(s) associated with a connection
    id. Call this whenever a connection's config is edited or deleted so a
    stale engine (old password, old host, ...) can't be reused."""
    if not conn_id:
        return
    with _engine_cache_lock:
        keys = _engine_cache_keys_by_conn_id.pop(conn_id, set())
        engines = [_engine_cache.pop(k, None) for k in keys]
    for engine in engines:
        if engine is not None:
            try:
                engine.dispose()
            except Exception:
                pass


def dispose_all_engines() -> None:
    with _engine_cache_lock:
        engines = list(_engine_cache.values())
        _engine_cache.clear()
        _engine_cache_keys_by_conn_id.clear()
    for engine in engines:
        try:
            engine.dispose()
        except Exception:
            pass

def get_schema_context(config: ConnectionConfig) -> str:
    if config.type == 'redis':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, decode_responses=True, **redis_tls(config))
            keys = r.keys("*")[:20] # Sample 20 keys
            context = ["Redis Database", f"Total Keys: {len(r.keys('*'))}", "Sample Keys:"]
            for k in keys:
                context.append(f"- {k} ({r.type(k)})")
            return "\n".join(context)
        except:
            return "Redis Database (Metadata unavailable)"
            
    if config.type == 'mongodb':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), serverSelectionTimeoutMS=2000, **mongo_tls(config))
            db = client[config.database]
            collections = db.list_collection_names()
            context = ["MongoDB Database", f"Database: {config.database}", "Collections:"]
            for col in collections:
                sample = db[col].find_one()
                fields = list(sample.keys()) if sample else []
                context.append(f"- {col} (Fields: {', '.join(fields)})")
            return "\n".join(context)
        except:
            return "MongoDB Database (Metadata unavailable)"

    try:
        engine = get_engine(config)
        inspector = inspect(engine)
        schema_lines = []

        for table_name in inspector.get_table_names():
            try:
                columns = inspector.get_columns(table_name)
                col_strings = [f"{col['name']} ({col['type']})" for col in columns]
                schema_lines.append(f"Table: {table_name}")
                schema_lines.append(f"Columns: {', '.join(col_strings)}")
            except:
                continue
        return "\n".join(schema_lines)
    except:
        return ""

# --- GENERIC INTERFACE ---

def test_connection(config: ConnectionConfig):
    try:
        # Tunnel Setup for Test
        host = config.host
        port = config.port
        
        if config.ssh and config.ssh.enabled:
            tunnel = tunnel_manager.get_tunnel(config)
            host = "127.0.0.1"
            port = tunnel.local_bind_port

        if config.type == 'redis':
            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, socket_connect_timeout=5, **redis_tls(config))
            r.ping()
            return True, "Connected to Redis successfully"
        elif config.type == 'mongodb':
            client = MongoClient(mongo_url(config, host, port), serverSelectionTimeoutMS=5000, **mongo_tls(config))
            client.admin.command('ping')
            return True, "Connected to MongoDB successfully"
        else:
            # SQL
            engine = get_engine(config) # get_engine handles tunnel logic internally now
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True, "Connected successfully"
    except Exception as e:
        return False, str(e)

def get_tables(config: ConnectionConfig) -> list[TableInfo]:
    if config.type == 'redis':
        # ... (Keep existing Redis implementation)
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, **redis_tls(config))
            try:
                dbs_count = int(r.config_get("databases")["databases"])
            except:
                dbs_count = 16 
            
            items = []
            for i in range(dbs_count):
                r_db = redis.Redis(host=host, port=port, password=config.password or None, db=i, **redis_tls(config))
                if i == 0 or r_db.dbsize() > 0:
                    items.append(TableInfo(name=f"DB{i}", type="kv"))
            return items
        except:
            return [TableInfo(name="DB0", type="kv")]
    
    if config.type == 'mongodb':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), serverSelectionTimeoutMS=2000, **mongo_tls(config))
            
            # If database is "default" or empty, list all user databases
            if config.database in ["default", "", "admin", "local", "config"]:
                dbs = client.list_database_names()
                return [TableInfo(name=db, type="collection") for db in dbs if db not in ["admin", "local", "config"]]
            
            db = client[config.database]
            return [TableInfo(name=col, type="collection") for col in db.list_collection_names()]
        except:
            return []

    # SQL
    engine = get_engine(config)
    inspector = inspect(engine)
    items = []
    try:
        # Standard SQLAlchemy support
        for table_name in inspector.get_table_names():
            items.append(TableInfo(name=table_name, type="table"))
        for view_name in inspector.get_view_names():
            items.append(TableInfo(name=view_name, type="view"))
        
        # Dialect specific (Triggers, Functions, Procedures)
        with engine.connect() as conn:
            if config.type == 'sqlite':
                # SQLite Triggers
                res = conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'"))
                for row in res:
                    items.append(TableInfo(name=row[0], type="trigger"))
            
            elif config.type == 'postgresql':
                # Postgres Triggers
                res = conn.execute(text("SELECT tgname FROM pg_trigger WHERE tgisinternal = false"))
                for row in res:
                    items.append(TableInfo(name=row[0], type="trigger"))
                
                # Postgres Functions & Procedures
                # prokind: 'f' for function, 'p' for procedure
                res = conn.execute(text("""
                    SELECT proname, prokind 
                    FROM pg_proc p 
                    JOIN pg_namespace n ON p.pronamespace = n.oid 
                    WHERE n.nspname = 'public'
                """))
                for row in res:
                    item_type = "procedure" if row[1] == 'p' else "function"
                    items.append(TableInfo(name=row[0], type=item_type))

            elif config.type == 'mysql':
                # MySQL Procedures
                res = conn.execute(text("SHOW PROCEDURE STATUS WHERE Db = :db"), {"db": config.database})
                for row in res:
                    items.append(TableInfo(name=row[1], type="procedure"))
                
                # MySQL Functions
                res = conn.execute(text("SHOW FUNCTION STATUS WHERE Db = :db"), {"db": config.database})
                for row in res:
                    items.append(TableInfo(name=row[1], type="function"))

            elif config.type == 'mssql':
                # MSSQL Procedures
                res = conn.execute(text("SELECT name FROM sys.objects WHERE type = 'P'"))
                for row in res:
                    items.append(TableInfo(name=row[0], type="procedure"))
                
                # MSSQL Functions
                res = conn.execute(text("SELECT name FROM sys.objects WHERE type IN ('FN', 'IF', 'TF')"))
                for row in res:
                    items.append(TableInfo(name=row[0], type="function"))

    except Exception as e:
        print(f"Error inspecting metadata: {e}")
    
    return items

def get_schema_details(config: ConnectionConfig) -> list[TableSchema]:
    if config.type == 'redis':
        return []

    if config.type == 'mongodb':
        try:
            client = MongoClient(mongo_url(config, config.host, config.port), serverSelectionTimeoutMS=2000, **mongo_tls(config))
            db = client[config.database]
            schemas = []
            for col_name in db.list_collection_names():
                # Sample a document to infer "columns"
                sample = db[col_name].find_one()
                columns = []
                if sample:
                    for key, val in sample.items():
                        columns.append(ColumnInfo(
                            name=key,
                            type=type(val).__name__,
                            nullable=True,
                            primary_key=(key == "_id")
                        ))
                schemas.append(TableSchema(
                    name=col_name,
                    columns=columns,
                    foreign_keys=[]
                ))
            return schemas
        except Exception as e:
            print(f"Error inspecting MongoDB schema: {e}")
            return []

    engine = get_engine(config)
    inspector = inspect(engine)
    schemas = []

    try:
        for table_name in inspector.get_table_names():
            # Get Columns
            columns = []
            try:
                # Get PKs
                pks = inspector.get_pk_constraint(table_name).get('constrained_columns', [])
                
                for col in inspector.get_columns(table_name):
                    columns.append(ColumnInfo(
                        name=col['name'],
                        type=str(col['type']),
                        nullable=col.get('nullable', True),
                        primary_key=col['name'] in pks
                    ))
            except Exception as e:
                print(f"Error reading columns for {table_name}: {e}")
                continue

            # Get FKs
            fks = []
            try:
                for fk in inspector.get_foreign_keys(table_name):
                    # SQLAlchemy returns constrained_columns as a list, usually one for simple FKs
                    # We'll take the first one for simplicity in this visualization or iterate
                    if fk['constrained_columns'] and fk['referred_columns']:
                        fks.append(ForeignKeyInfo(
                            constrained_column=fk['constrained_columns'][0],
                            referred_table=fk['referred_table'],
                            referred_column=fk['referred_columns'][0]
                        ))
            except Exception as e:
                print(f"Error reading FKs for {table_name}: {e}")

            # Get Indexes
            indexes = []
            try:
                for idx in inspector.get_indexes(table_name):
                    indexes.append(IndexInfo(
                        name=idx['name'],
                        columns=idx['column_names'],
                        unique=idx['unique']
                    ))
            except Exception as e:
                print(f"Error reading indexes for {table_name}: {e}")

            schemas.append(TableSchema(
                name=table_name,
                columns=columns,
                foreign_keys=fks,
                indexes=indexes
            ))
            
    except Exception as e:
        print(f"Error inspecting schema: {e}")
        
    return schemas

def drop_object(config: ConnectionConfig, object_name: str, object_type: str):
    if read_only_block(config):
        return {"success": False, "error": READ_ONLY_ERROR}
    try:
        if config.type == 'redis':
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port
            
            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, **redis_tls(config))
            if object_name.upper() == 'FLUSHDB':
                r.flushdb()
                return {"success": True, "error": None}
            r.delete(object_name)
            return {"success": True, "error": None}

        if config.type == 'mongodb':
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), **mongo_tls(config))
            db = client[config.database]
            if object_type == 'collection':
                db.drop_collection(object_name)
                return {"success": True, "error": None}
            return {"success": False, "error": f"Drop not supported for object type: {object_type}"}
    except Exception as e:
        return {"success": False, "error": str(e)}
    
    engine = get_engine(config)
    # Map UI types to SQL keywords
    sql_type = object_type.upper()
    if sql_type == 'COLLECTION': sql_type = 'TABLE' # Should not happen for SQL dialects

    try:
        sql_type = validate_drop_type(sql_type)
        object_name = validate_identifier(object_name, "object name")
        if sql_type in ('TABLE', 'VIEW'):
            object_name = quote_table(engine, object_name)
        else:
            object_name = quote_new_name(engine, object_name)
        with engine.begin() as conn:
            stmt = text(f"DROP {sql_type} {object_name}")
            conn.execute(stmt)
            return {"success": True, "error": None}
    except Exception as e:
        return {"success": False, "error": str(e)}

def execute_batch_mutations(config: ConnectionConfig, operations: list[dict]):
    if read_only_block(config):
        return [{"success": False, "error": READ_ONLY_ERROR}]
    if config.type == 'redis':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, **redis_tls(config))
            pipe = r.pipeline()
            for op in operations:
                if op['type'] == 'update':
                    # For Redis, update is just SET. If we have multiple fields, we might use HSET
                    # but since the UI sends table-like updates, we assume key-value or JSON
                    key = op['where'].get('key')
                    if key:
                        pipe.set(key, json.dumps(op['data']))
                elif op['type'] == 'delete':
                    key = op['where'].get('key')
                    if key:
                        pipe.delete(key)
            pipe.execute()
            return [{"success": True, "error": None}] * len(operations)
        except Exception as e:
            return [{"success": False, "error": str(e)}]

    if config.type == 'mongodb':
        try:
            from pymongo import UpdateOne, DeleteOne
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port
            
            client = MongoClient(mongo_url(config, host, port), **mongo_tls(config))
            db = client[config.database]
            
            bulk_ops = []
            for op in operations:
                col = op['table']
                if op['type'] == 'update':
                    bulk_ops.append(UpdateOne(op['where'], {"$set": op['data']}))
                elif op['type'] == 'delete':
                    bulk_ops.append(DeleteOne(op['where']))
            
            if bulk_ops:
                # Group by collection since bulk_write is per collection
                from collections import defaultdict
                col_ops = defaultdict(list)
                # Need to know which op belongs to which collection... 
                # actually 'operations' usually target one table in the UI flow.
                # We'll assume the first op's table for now or group them.
                for op, b_op in zip(operations, bulk_ops):
                    col_ops[op['table']].append(b_op)
                
                for col, ops in col_ops.items():
                    db[col].bulk_write(ops)
                    
            return [{"success": True, "error": None}] * len(operations)
        except Exception as e:
            return [{"success": False, "error": str(e)}]

    engine = get_engine(config)
    results = []
    
    try:
        with engine.begin() as conn: # Automatically starts and commits/rolls back a transaction
            for op in operations:
                op_type = op.get("type") # 'update' or 'delete'
                table = validate_identifier(op.get("table"), "table name")
                data = op.get("data", {}) # New values for update
                where = op.get("where", {}) # Conditions
                for col in data.keys():
                    validate_identifier(col, "column name")
                for col in where.keys():
                    validate_identifier(col, "column name")

                table = quote_table(engine, table)
                col_sql = {col: quote_name(engine, col) for col in [*data, *where]}

                if op_type == 'insert':
                    columns = list(data.keys())
                    placeholders = ", ".join([f":{col}" for col in columns])
                    stmt = text(f"INSERT INTO {table} ({', '.join(col_sql[c] for c in columns)}) VALUES ({placeholders})")
                    conn.execute(stmt, data)
                elif op_type == 'update':
                    set_clause = ", ".join([f"{col_sql[col]} = :{col}_val" for col in data.keys()])
                    where_clause = " AND ".join([
                        f"{col_sql[col]} IS NULL" if val is None else f"{col_sql[col]} = :{col}_where"
                        for col, val in where.items()
                    ])

                    params = {f"{k}_val": v for k, v in data.items()}
                    params.update({f"{k}_where": v for k, v in where.items() if v is not None})

                    stmt = text(f"UPDATE {table} SET {set_clause} WHERE {where_clause}")
                    res = conn.execute(stmt, params)
                    if res.rowcount == 0:
                        raise Exception(f"Update failed: Row in {table} was modified or deleted by another user.")

                elif op_type == 'delete':
                    where_clause = " AND ".join([
                        f"{col_sql[col]} IS NULL" if val is None else f"{col_sql[col]} = :{col}_where"
                        for col, val in where.items()
                    ])
                    params = {f"{k}_where": v for k, v in where.items() if v is not None}

                    stmt = text(f"DELETE FROM {table} WHERE {where_clause}")
                    res = conn.execute(stmt, params)
                    if res.rowcount == 0:
                        raise Exception(f"Delete failed: Row in {table} no longer exists or was modified.")
                
                results.append({"success": True, "error": None})
        return results
    except Exception as e:
        # If any operation fails, the 'with engine.begin()' block rolls back EVERYTHING
        return [{"success": False, "error": str(e)}]

MONGO_FIND_LIMIT = 50


def parse_mongo_args(args_str: str) -> list:
    """Parses the text between a MongoDB method's parentheses into its
    positional arguments. Raises instead of guessing: an unreadable filter
    must never turn into "match everything"."""
    if not args_str.strip():
        return []
    for parse, source in ((json.loads, f"[{args_str}]"), (ast.literal_eval, f"[{args_str}]")):
        try:
            return parse(source)
        except (ValueError, SyntaxError, TypeError):
            continue
    raise ValueError('Could not parse the arguments. Use JSON with quoted keys, e.g. find({"name": "ana"})')


def execute_query(config: ConnectionConfig, query_str: str, max_rows: int = None, query_id: str = None, timeout_seconds: float = None, params: Dict[str, Any] = None):
    limit = max_rows if max_rows and max_rows > 0 else DEFAULT_MAX_QUERY_ROWS

    if params:
        if config.type in ('redis', 'mongodb'):
            return {"columns": [], "rows": [], "error": f"Query parameters are not supported for {config.type}"}
        if any(not isinstance(v, (str, int, float, bool, type(None))) for v in params.values()):
            return {"columns": [], "rows": [], "error": "Query parameters must be text, numbers, booleans or null"}


    if config.type == 'redis':
        try:
            # Handle DB selection from query string if it matches DB[0-9]+
            db_id = 0
            actual_query = query_str.strip()
            if actual_query.startswith("DB") and actual_query[2:].isdigit():
                db_id = int(actual_query[2:])
                actual_query = "KEYS *" # Default action for DB selection
            
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            r = redis.Redis(host=host, port=port, password=config.password or None, db=db_id, decode_responses=True, **redis_tls(config))
            
            # Intercept SQL-like select for Redis
            if actual_query.upper().startswith("SELECT"):
                keys = r.keys("*")
                rows = [{"key": k, "type": r.type(k)} for k in keys]
                return {"columns": ["key", "type"], "rows": rows, "error": None}

            # Smart Fetch: If it's a single word and matches a key, get its content based on type
            if " " not in actual_query and actual_query not in ["KEYS", "FLUSHDB"]:
                key_type = r.type(actual_query)
                if key_type == "string":
                    val = r.get(actual_query)
                    return {"columns": ["value"], "rows": [{"value": val}], "error": None}
                elif key_type == "hash":
                    val = r.hgetall(actual_query)
                    rows = [{"field": k, "value": str(v)} for k, v in val.items()]
                    return {"columns": ["field", "value"], "rows": rows, "error": None}
                elif key_type == "list":
                    val = r.lrange(actual_query, 0, -1)
                    rows = [{"index": i, "value": v} for i, v in enumerate(val)]
                    return {"columns": ["index", "value"], "rows": rows, "error": None}
                elif key_type == "set":
                    val = r.smembers(actual_query)
                    rows = [{"value": v} for v in val]
                    return {"columns": ["value"], "rows": rows, "error": None}
                elif key_type == "zset":
                    val = r.zrange(actual_query, 0, -1, withscores=True)
                    rows = [{"value": v, "score": s} for v, s in val]
                    return {"columns": ["value", "score"], "rows": rows, "error": None}

            try:
                parts = shlex.split(actual_query)
            except ValueError:
                parts = actual_query.split()

            if not parts:
                return {"columns": [], "rows": [], "error": "Empty query"}
            
            cmd = parts[0].upper()
            if cmd == "KEYS":
                pattern = parts[1] if len(parts) > 1 else "*"
                keys = r.keys(pattern)
                rows = [{"key": k, "type": r.type(k)} for k in keys]
                return {"columns": ["key", "type"], "rows": rows, "error": None}

            # Support generic Redis commands - but not on a read-only
            # connection, since we can't enumerate every Redis write command
            # (SET/DEL/FLUSHDB/EXPIRE/...) to selectively allow only reads
            # the way the SQL branch below can via its leading-keyword check.
            if read_only_block(config):
                return {"columns": [], "rows": [], "error": READ_ONLY_ERROR}

            res = r.execute_command(*parts)
            
            # Format result for the grid
            if isinstance(res, list):
                rows = [{"item": str(i)} for i in res]
                return {"columns": ["item"], "rows": rows, "error": None}
            elif isinstance(res, dict):
                rows = [{"key": k, "value": str(v)} for k, v in res.items()]
                return {"columns": ["key", "value"], "rows": rows, "error": None}
            else:
                return {"columns": ["result"], "rows": [{"result": str(res)}], "error": None}
        except Exception as e:
            return {"columns": [], "rows": [], "error": str(e)}

    if config.type == 'mongodb':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), serverSelectionTimeoutMS=2000, **mongo_tls(config))
            
            query_str = query_str.strip()
            
            # Smart Discovery: If the query matches a database name, list its collections
            all_dbs = client.list_database_names()
            if query_str in all_dbs:
                db = client[query_str]
                cols = db.list_collection_names()
                # Return db.collection format so context is preserved on next click
                rows = [{"collection": f"{query_str}.{c}"} for c in cols]
                return {"columns": ["collection"], "rows": rows, "error": None}

            # Parse query parts: db.collection.method(args)
            parts = query_str.split('.')
            
            # Default to config database
            db_name = config.database if config.database not in ["default", ""] else "admin"
            col_name = ""
            method = "find"
            args_str = "{}"

            if len(parts) == 1:
                # Just collection name
                col_name = parts[0]
            elif len(parts) >= 2:
                # Check if first part is a database
                if parts[0] in all_dbs:
                    db_name = parts[0]
                    col_name = parts[1]
                    if len(parts) > 2:
                        method_part = ".".join(parts[2:])
                else:
                    # First part is collection, second is method
                    col_name = parts[0]
                    method_part = ".".join(parts[1:])
            
            db = client[db_name]
            
            # Handle method and args if present (e.g. find({...}))
            if "." in query_str and "(" in query_str:
                # Extract method and args from the full string after the collection name
                # find the first dot after col_name
                col_index = query_str.find(col_name)
                method_area = query_str[col_index + len(col_name) + 1:]
                if "(" in method_area:
                    method = method_area.split('(')[0]
                    args_str = method_area[method_area.find('(')+1:method_area.rfind(')')]

            try:
                positional = parse_mongo_args(args_str)
            except ValueError as e:
                return {"columns": [], "rows": [], "error": str(e)}
            args = positional[0] if positional else {}

            if method not in ("find", "aggregate", "count", "countDocuments"):
                return {"columns": [], "rows": [], "error": f"Unsupported MongoDB method: {method}"}

            if method == "aggregate" and read_only_block(config):
                stages = args if isinstance(args, list) else [args]
                # Unparsable arguments become {}, so check the raw text too
                if "$out" in args_str or "$merge" in args_str or any(
                    isinstance(stage, dict) and ("$out" in stage or "$merge" in stage) for stage in stages
                ):
                    return {"columns": [], "rows": [], "error": READ_ONLY_ERROR}

            row_cap = limit
            if method == "aggregate":
                cursor = db[col_name].aggregate(args if isinstance(args, list) else positional or [{}])
            elif method in ("count", "countDocuments"):
                count = db[col_name].count_documents(args)
                return {"columns": ["count"], "rows": [{"count": count}], "error": None}
            else:
                row_cap = min(MONGO_FIND_LIMIT, limit)
                # one extra document tells us whether there were more
                cursor = db[col_name].find(*(positional[:2] or [{}])).limit(row_cap + 1)

            rows = []
            truncated = False
            for i, doc in enumerate(cursor):
                if i >= row_cap:
                    truncated = True
                    break
                if '_id' in doc:
                    doc['_id'] = str(doc['_id'])
                rows.append(doc)

            if not rows:
                return {"columns": [], "rows": [], "error": f"No documents found in {db_name}.{col_name}"}

            columns = list(dict.fromkeys(key for row in rows for key in row))
            return {"columns": columns, "rows": rows, "error": None, "truncated": truncated, "row_limit": row_cap}
        except Exception as e:
             return {"columns": [], "rows": [], "error": str(e)}

    # SQL
    if read_only_block(config) and is_mutating_sql(query_str, config.type):
        return {"columns": [], "rows": [], "error": READ_ONLY_ERROR}

    engine = get_engine(config)
    timeout = timeout_seconds if timeout_seconds and timeout_seconds > 0 else DEFAULT_QUERY_TIMEOUT_SECONDS
    conn = engine.connect()
    worker = None
    aborted = False
    try:
        apply_read_only_session(conn, config)
        canceller = _make_canceller(config, engine, conn.connection)
        register_active_connection(query_id, conn.connection, canceller)
        outcome: Dict[str, Any] = {}

        def _run():
            try:
                result = conn.execute(text(query_str), params) if params else conn.execute(text(query_str))
                outcome["result"] = result
                if result.returns_rows:
                    # Fetch one extra row beyond the cap so we can tell whether
                    # the result set was actually truncated, without ever
                    # materializing more than `limit + 1` rows in memory.
                    outcome["rows"] = result.fetchmany(limit + 1)
            except Exception as e:
                outcome["error"] = e

        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        worker.join(timeout)

        if worker.is_alive():
            aborted = True
            stopped = canceller()
            worker.join(2)
            outcome_text = "could not be stopped on the server" if stopped is False else "was cancelled"
            return {"columns": [], "rows": [], "error": f"Query timed out after {timeout:g}s and {outcome_text}", "truncated": False}

        if "error" in outcome:
            raise outcome["error"]

        result = outcome["result"]
        if result.returns_rows:
            columns = list(result.keys())
            fetched = outcome["rows"]
            truncated = len(fetched) > limit
            if truncated:
                fetched = fetched[:limit]
            rows = [dict(row._mapping) for row in fetched]
            # DML with RETURNING/OUTPUT also yields rows and must be committed.
            # Read-only connections keep the implicit rollback.
            result.close()
            if not read_only_block(config):
                conn.commit()
            return {"columns": list(columns), "rows": rows, "error": None, "truncated": truncated, "row_limit": limit}
        else:
            # SQL Server has no read-only session: never committing is the backstop
            if not read_only_block(config):
                conn.commit()
            return {"columns": [], "rows": [], "error": "Query executed successfully (no rows returned)"}
    except Exception as e:
        if query_id and is_query_cancelled(query_id):
            return {"columns": [], "rows": [], "error": "Query was cancelled"}
        return {"columns": [], "rows": [], "error": str(e)}
    finally:
        aborted = aborted or bool(query_id and is_query_cancelled(query_id))
        unregister_active_connection(query_id)
        _release_query_connection(conn, config, worker, aborted)

def _release_query_connection(conn, config: ConnectionConfig, worker, aborted: bool) -> None:
    def release():
        try:
            if worker is not None:
                worker.join()
            # Never hand an aborted connection back to the pool
            if aborted:
                conn.invalidate()
            else:
                reset_read_only_session(conn, config)
        except Exception:
            try:
                conn.invalidate()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass

    if worker is not None and worker.is_alive():
        # The driver is still busy on it: clean up once it lets go
        threading.Thread(target=release, daemon=True).start()
    else:
        release()

def import_data(config: ConnectionConfig, table_name: str, file_contents: bytes, file_format: str, mode: str = 'append'):
    if read_only_block(config):
        return {"success": False, "error": READ_ONLY_ERROR}

    def get_rows():
        if file_format == 'csv' or file_format == 'txt':
            content_str = file_contents.decode('utf-8')
            csv_reader = csv.DictReader(io.StringIO(content_str))
            for row in csv_reader:
                yield {k: (None if v == '' else v) for k, v in row.items()}
        elif file_format == 'json':
            content_str = file_contents.decode('utf-8')
            data = json.loads(content_str)
            if isinstance(data, list):
                for row in data:
                    yield row
            else:
                yield data
        elif file_format in ['xml', 'excel', 'xlsx', 'xls']:
            import pandas as pd
            reader = pd.read_xml if file_format == 'xml' else pd.read_excel
            df = reader(io.BytesIO(file_contents))
            # astype(object) yields native Python values and lets NaN become None
            yield from df.astype(object).where(df.notna(), None).to_dict('records')
        elif file_format == 'dbf':
            from dbfread import DBF
            # dbfread only reads from a path
            with tempfile.NamedTemporaryFile(suffix='.dbf', delete=False) as f:
                f.write(file_contents)
            try:
                for record in DBF(f.name):
                    yield dict(record)
            finally:
                os.unlink(f.name)
        elif file_format == 'access':
             # MS Access requires pyodbc and a driver (e.g. MDBTools or ACE)
             # This is highly environment dependent.
             raise Exception("Direct MS Access import requires server-side ODBC drivers.")
        else:
            raise Exception(f"Unsupported import format: {file_format}")

    try:
        rows = list(get_rows())
        if not all(isinstance(row, dict) for row in rows):
            raise Exception("Expected a list of objects.")
    except Exception as e:
        return {"success": False, "error": f"Could not read file: {str(e)}"}

    if mode == 'truncate' and not rows:
        return {"success": False, "error": "The file has no rows, so nothing was deleted."}

    if config.type == 'redis':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, **redis_tls(config))
            if mode == 'truncate':
                r.flushdb()
            
            pipe = r.pipeline()
            total = 0
            for row in rows:
                key = row.get('key') or row.get('id') or f"imported:{total}"
                pipe.set(key, json.dumps(row) if len(row) > 2 or 'value' not in row else row.get('value', ''))
                total += 1
                if total % 1000 == 0:
                    pipe.execute()
                    pipe = r.pipeline()
            pipe.execute()
            return {"success": True, "message": f"Imported {total} keys into Redis"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    if config.type == 'mongodb':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), **mongo_tls(config))
            db = client[config.database]
            if mode == 'truncate':
                db[table_name].delete_many({})
            
            batch = []
            total = 0
            for row in rows:
                batch.append(row)
                if len(batch) >= 1000:
                    db[table_name].insert_many(batch)
                    total += len(batch)
                    batch = []
            if batch:
                db[table_name].insert_many(batch)
                total += len(batch)
            return {"success": True, "message": f"Imported {total} documents into {table_name}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    engine = get_engine(config)
    batch_size = 1000
    
    try:
        row_gen = iter(rows)
        total_imported = 0
        
        table_name = quote_table(engine, validate_identifier(table_name, "table name"))

        with engine.begin() as conn:
            if mode == 'truncate':
                conn.execute(text(f"DELETE FROM {table_name}"))

            while True:
                batch = []
                try:
                    for _ in range(batch_size):
                        batch.append(next(row_gen))
                except StopIteration:
                    pass

                if not batch:
                    break

                columns = list(batch[0].keys())
                for col in columns:
                    validate_identifier(col, "column name")
                placeholders = ", ".join([f":{col}" for col in columns])
                column_list = ', '.join(quote_name(engine, col) for col in columns)
                stmt = text(f"INSERT INTO {table_name} ({column_list}) VALUES ({placeholders})")
                conn.execute(stmt, batch)
                total_imported += len(batch)
                
        return {"success": True, "message": f"Successfully imported {total_imported} rows into {table_name}"}
            
    except Exception as e:
        return {"success": False, "error": f"Database error: {str(e)}"}

def _sql_literal(value, db_type: str) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        if db_type in ('mssql', 'oracle'):
            return "1" if value else "0"
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, Decimal)):
        return str(value) if math.isfinite(value) else "NULL"
    if isinstance(value, (bytes, bytearray, memoryview)):
        hex_value = bytes(value).hex()
        if db_type == 'postgresql':
            return f"'\\x{hex_value}'"
        if db_type == 'mssql':
            return f"0x{hex_value}"
        return f"X'{hex_value}'"
    if isinstance(value, (dict, list)):
        value = json.dumps(value)
    result = str(value).replace("'", "''")
    if db_type == 'mysql':
        result = result.replace("\\", "\\\\")
    return f"'{result}'"

def _dbf_field(values: list) -> tuple[str, Any]:
    """Picks a DBF field type for a column; returns (spec, converter)."""
    present = [v for v in values if v is not None]
    if present and all(isinstance(v, bool) for v in present):
        return "L", bool
    if present and all(isinstance(v, int) for v in present) and max(len(str(v)) for v in present) <= 19:
        return "N(19,0)", int
    if present and all(isinstance(v, (int, float, Decimal)) for v in present):
        if all(abs(v) < 10 ** 12 for v in present):
            return "N(20,6)", float
    if present and all(type(v) is date for v in present):
        return "D", lambda v: v
    width = max((len(str(v)) for v in present), default=1)
    if width > 254:
        raise ValueError("DBF can't hold text longer than 254 characters. Export to CSV or Excel instead.")
    return f"C({max(width, 1)})", str


def build_dbf(columns: list, records: list) -> bytes:
    names = []
    for column in columns:
        # DBF field names are at most 10 characters and must be unique
        base = re.sub(r"[^A-Za-z0-9_]", "_", column)[:10] or "col"
        if not base[0].isalpha():
            base = f"f{base}"[:10]
        name, n = base, 1
        while name.upper() in (x.upper() for x in names):
            name, n = f"{base[:10 - len(str(n))]}{n}", n + 1
        names.append(name)

    fields = [_dbf_field([row[i] for row in records]) for i in range(len(columns))]
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "export.dbf")
        table = dbf.Table(path, "; ".join(f"{n} {spec}" for n, (spec, _) in zip(names, fields)), codepage="cp1252")
        table.open(mode=dbf.READ_WRITE)
        try:
            for row in records:
                table.append(tuple(None if v is None else convert(v) for v, (_, convert) in zip(row, fields)))
        except UnicodeEncodeError:
            raise ValueError("DBF export only supports Latin (cp1252) text. Export to CSV or Excel instead.")
        finally:
            table.close()
        with open(path, "rb") as f:
            return f.read()


def stream_export_data(config: ConnectionConfig, table_name: str, file_format: str, mask_pii: bool = False, where_clause: str = None):
    # Rejected before streaming starts, so the caller gets an error instead of a broken file
    if config.type in ('redis', 'mongodb'):
        supported = ('csv', 'json')
    else:
        supported = ('csv', 'txt', 'json', 'xml', 'excel', 'xlsx', 'sql', 'dbf')
    if file_format not in supported:
        raise ValueError(f"Export to '{file_format}' is not supported for {config.type}. Supported formats: {', '.join(supported)}.")

    if config.type == 'redis':
        def generate_redis():
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port
            
            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, decode_responses=True, **redis_tls(config))
            keys = r.scan_iter("*")
            if file_format == 'csv':
                yield "key,value\n"
                for k in keys:
                    v = r.get(k)
                    if mask_pii:
                        k = masking.mask_value(k, 'key')
                        v = masking.mask_value(v, 'value')
                    yield f'"{k}","{str(v).replace(chr(34), chr(34)+chr(34))}"\n'
            else: # JSON
                yield "[\n"
                first = True
                for k in keys:
                    if not first: yield ",\n"
                    v = r.get(k)
                    if mask_pii:
                        k = masking.mask_value(k, 'key')
                        v = masking.mask_value(v, 'value')
                    yield json.dumps({"key": k, "value": v})
                    first = False
                yield "\n]"
        return generate_redis()

    if config.type == 'mongodb':
        def generate_mongo():
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), **mongo_tls(config))
            db = client[config.database]
            
            # Simple query for mongo
            mongo_query = {}
            if where_clause:
                # Basic heuristic: if it looks like JSON, parse it
                try:
                    mongo_query = json.loads(where_clause)
                except:
                    pass

            cursor = db[table_name].find(mongo_query)
            
            # ...
            
            # Pre-detect PII if masking is on
            mask_map = {}
            first_doc = db[table_name].find_one()
            if mask_pii and first_doc:
                mask_map = masking.get_masking_map(list(first_doc.keys()))

            if file_format == 'csv':
                if not first_doc: return
                columns = list(first_doc.keys())
                yield ",".join(columns) + "\n"
                for doc in cursor:
                    doc['_id'] = str(doc['_id'])
                    row_values = []
                    for c in columns:
                        val = doc.get(c, "")
                        if mask_pii and mask_map.get(c):
                            val = masking.mask_value(val, c)
                        row_values.append(f'"{str(val).replace(chr(34), chr(34)+chr(34))}"')
                    yield ",".join(row_values) + "\n"
            else: # JSON
                yield "[\n"
                first = True
                for doc in cursor:
                    if not first: yield ",\n"
                    doc['_id'] = str(doc['_id'])
                    if mask_pii:
                        for c, should_mask in mask_map.items():
                            if should_mask and c in doc:
                                doc[c] = masking.mask_value(doc[c], c)
                    yield json.dumps(doc)
                    first = False
                yield "\n]"
        return generate_mongo()

    # Validated eagerly (outside the generator below) so a hostile table
    # name fails fast with a clean error instead of surfacing mid-stream
    # after the StreamingResponse has already started sending bytes.
    table_name = validate_identifier(table_name, "table name")
    engine = get_engine(config)
    quoted_table = quote_table(engine, table_name)

    if file_format == 'dbf':
        # Built up front so an unsupported value is reported as an error
        # instead of cutting a download short.
        query = f"SELECT * FROM {quoted_table}"
        if where_clause:
            query += f" WHERE {where_clause}"
        with engine.connect() as conn:
            result = conn.execute(text(query))
            columns = list(result.keys())
            records = [list(row) for row in result]
        if mask_pii:
            mask_map = masking.get_masking_map(columns)
            records = [[masking.mask_value(v, c) if mask_map.get(c) else v for c, v in zip(columns, row)]
                       for row in records]
        return iter([build_dbf(columns, records)])

    def generate():
        with engine.connect() as conn:
            # For massive tables, we should use stream_results=True if supported by dialect
            query = f"SELECT * FROM {quoted_table}"
            if where_clause:
                # NOTE: where_clause is an arbitrary caller-supplied SQL
                # predicate fragment by design (row filtering for export),
                # not an identifier, so validate_identifier doesn't apply
                # here. It is a separate, pre-existing risk surface;
                # narrowing it would require parsing it as a boolean
                # expression and is out of scope for identifier validation.
                query += f" WHERE {where_clause}"
            
            result = conn.execution_options(stream_results=True).execute(text(query))
            columns = list(result.keys())
            
            mask_map = {}
            if mask_pii:
                mask_map = masking.get_masking_map(columns)
            
            if file_format == 'csv' or file_format == 'txt':
                # Header
                yield ",".join(columns) + "\n"
                for row in result:
                    # Very basic CSV quoting
                    values = []
                    for i, val in enumerate(row):
                        col_name = columns[i]
                        if mask_pii and mask_map.get(col_name):
                            val = masking.mask_value(val, col_name)
                        
                        s = str(val) if val is not None else ""
                        if "," in s or '"' in s or "\n" in s:
                            s = '"' + s.replace('"', '""') + '"'
                        values.append(s)
                    yield ",".join(values) + "\n"
            
            elif file_format == 'json':
                yield "[\n"
                first = True
                for row in result:
                    if not first:
                        yield ",\n"
                    # Create dict for JSON
                    row_dict = dict(row._mapping)
                    # Convert non-serializable objects (dates, etc)
                    for k, v in row_dict.items():
                        if mask_pii and mask_map.get(k):
                            v = masking.mask_value(v, k)
                            row_dict[k] = v
                        
                        if hasattr(v, 'isoformat'):
                            row_dict[k] = v.isoformat()
                    
                    yield json.dumps(row_dict)
                    first = False
                yield "\n]"
            
            elif file_format == 'xml':
                import pandas as pd
                df = pd.DataFrame([dict(r._mapping) for r in result])
                if mask_pii:
                    for col in columns:
                        if mask_map.get(col):
                            df[col] = df[col].apply(lambda x: masking.mask_value(x, col))
                yield df.to_xml(index=False)

            elif file_format in ['excel', 'xlsx']:
                import pandas as pd
                df = pd.DataFrame([dict(r._mapping) for r in result])
                if mask_pii:
                    for col in columns:
                        if mask_map.get(col):
                            df[col] = df[col].apply(lambda x: masking.mask_value(x, col))
                
                output = io.BytesIO()
                with pd.ExcelWriter(output, engine='openpyxl') as writer:
                    df.to_excel(writer, index=False)
                yield output.getvalue()

            elif file_format == 'sql':
                for col in columns:
                    validate_identifier(col, "column name")
                column_list = ', '.join(quote_name(engine, col) for col in columns)
                prefix = f"INSERT INTO {quoted_table} ({column_list}) VALUES"
                yield f"-- Data export of {table_name}\n"
                for row in result:
                    values = []
                    for col, val in zip(columns, row):
                        if mask_map.get(col):
                            val = masking.mask_value(val, col)
                        values.append(_sql_literal(val, config.type))
                    yield f"{prefix} ({', '.join(values)});\n"


    return generate()

_COLUMN_TYPE_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9_]*(?: (?:PRECISION|VARYING))?"
    r"(?:\s*\(\s*(?:\d+|MAX)\s*(?:,\s*\d+\s*)?\))?"
    r"(?: UNSIGNED| (?:WITH|WITHOUT) TIME ZONE)?(?:\[\])?$",
    re.IGNORECASE,
)
_COLUMN_DEFAULT_RE = re.compile(
    r"^(?:NULL|TRUE|FALSE|CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME|SYSDATE|"
    r"(?:NOW|GETDATE|UUID|GEN_RANDOM_UUID)\(\)|-?\d+(?:\.\d+)?|'(?:[^'\\]|'')*')$",
    re.IGNORECASE,
)


def validate_column_type(value: str) -> str:
    value = (value or "").strip()
    if not _COLUMN_TYPE_RE.match(value):
        raise ValueError(f"Invalid column type: {value!r}")
    return value.upper()


def validate_column_default(value: str) -> str:
    value = value.strip()
    if not _COLUMN_DEFAULT_RE.match(value):
        raise ValueError(f"Invalid default value: {value!r}. Use a number, a quoted 'string', NULL, TRUE/FALSE or CURRENT_TIMESTAMP.")
    return value


def alter_table(config: ConnectionConfig, request: AlterTableRequest):
    if read_only_block(config):
        return {"success": False, "error": READ_ONLY_ERROR}
    if config.type == 'redis':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            r = redis.Redis(host=host, port=port, password=config.password or None, db=0, **redis_tls(config))
            if request.action == 'rename_table': # We map 'rename_table' to rename key for Redis
                r.rename(request.table_name, request.new_table_name)
                return {"success": True, "message": f"Renamed key {request.table_name} to {request.new_table_name}"}
            return {"success": False, "error": f"Action {request.action} not supported for Redis"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    if config.type == 'mongodb':
        try:
            host = config.host
            port = config.port
            if config.ssh and config.ssh.enabled:
                tunnel = tunnel_manager.get_tunnel(config)
                host = "127.0.0.1"
                port = tunnel.local_bind_port

            client = MongoClient(mongo_url(config, host, port), **mongo_tls(config))
            db = client[config.database]
            if request.action == 'rename_table':
                db[request.table_name].rename(request.new_table_name)
                return {"success": True, "message": f"Renamed collection {request.table_name} to {request.new_table_name}"}
            return {"success": False, "error": f"Action {request.action} not supported for MongoDB"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    if config.type in ['redis', 'mongodb']:
        return {"success": False, "error": f"Schema modification not supported for {config.type}"}

    engine = get_engine(config)
    
    try:
        with engine.begin() as conn:
            table = quote_table(engine, validate_identifier(request.table_name, "table name"))
            action = request.action

            # Basic sanitization (very rudimentary, relies on internal use)
            # In a real app, use SQLAlchemy's schema manipulation tools (Alembic) or robust quoting.

            if action == 'add_column':
                col_def = request.column_def
                if not col_def:
                    raise Exception("Missing column definition for add_column")

                col_name = quote_new_name(engine, validate_identifier(col_def.name, "column name"))
                type_str = validate_column_type(col_def.type)
                nullable_str = "NULL" if col_def.nullable else "NOT NULL"
                default_str = f"DEFAULT {validate_column_default(col_def.default)}" if col_def.default else ""

                sql = f"ALTER TABLE {table} ADD COLUMN {col_name} {type_str} {nullable_str} {default_str}"
                conn.execute(text(sql))

            elif action == 'drop_column':
                if not request.column_name:
                    raise Exception("Missing column name for drop_column")

                col_name = quote_name(engine, validate_identifier(request.column_name, "column name"))
                # SQLite does not support DROP COLUMN in older versions, but modern ones (3.35+) do.
                # Assuming modern SQLite or standard SQL DBs.
                sql = f"ALTER TABLE {table} DROP COLUMN {col_name}"
                conn.execute(text(sql))

            elif action == 'rename_column':
                if not request.column_name or not request.new_column_name:
                    raise Exception("Missing column names for rename_column")

                col_name = quote_name(engine, validate_identifier(request.column_name, "column name"))
                new_col_name = quote_new_name(engine, validate_identifier(request.new_column_name, "new column name"))
                sql = f"ALTER TABLE {table} RENAME COLUMN {col_name} TO {new_col_name}"
                conn.execute(text(sql))
                
            # 'alter_column' is complex across dialects (modifying type/constraints).
            # We'll skip deep support for now or implement a basic "modify type" if dialect permits.
            elif action == 'alter_column':
                col_def = request.column_def
                if not col_def or not request.column_name:
                    raise Exception("Missing data for alter_column")

                col_name = quote_name(engine, validate_identifier(request.column_name, "column name"))
                type_str = validate_column_type(col_def.type)
                nullable_str = "NULL" if col_def.nullable else "NOT NULL"

                if config.type == 'postgresql':
                    # Postgres uses ALTER COLUMN ... TYPE ... and SET/DROP NOT NULL
                    sql_type = f"ALTER TABLE {table} ALTER COLUMN {col_name} TYPE {type_str}"
                    conn.execute(text(sql_type))

                    null_action = "DROP NOT NULL" if col_def.nullable else "SET NOT NULL"
                    sql_null = f"ALTER TABLE {table} ALTER COLUMN {col_name} {null_action}"
                    conn.execute(text(sql_null))

                elif config.type == 'mysql':
                    # MySQL uses MODIFY COLUMN
                    sql = f"ALTER TABLE {table} MODIFY COLUMN {col_name} {type_str} {nullable_str}"
                    conn.execute(text(sql))

                else:
                    # Generic fallback or warning for SQLite
                    if config.type == 'sqlite':
                        raise Exception("SQLite does not support altering column types directly. Table recreation is required.")

                    sql = f"ALTER TABLE {table} ALTER COLUMN {col_name} {type_str} {nullable_str}"
                    conn.execute(text(sql))
            
            else:
                 return {"success": False, "error": f"Unknown action: {action}"}
                 
        return {"success": True, "message": f"Schema change '{action}' applied successfully."}
            
    except Exception as e:
        return {"success": False, "error": str(e)}

def get_execution_plan(config: ConnectionConfig, query_str: str, analyze: bool = False):
    """
    Runs EXPLAIN (JSON) for the given query and returns the raw plan data.
    """
    explain = "EXPLAIN ANALYZE " if analyze else "EXPLAIN "
    if read_only_block(config) and is_mutating_sql(explain + query_str, config.type):
        return {"plan": None, "dialect": config.type, "error": READ_ONLY_ERROR}

    engine = get_engine(config)
    
    try:
        with engine.connect() as conn:
            apply_read_only_session(conn, config)
            if config.type == 'postgresql':
                # Postgres: EXPLAIN (FORMAT JSON) or EXPLAIN (ANALYZE, FORMAT JSON)
                prefix = "EXPLAIN (ANALYZE, FORMAT JSON)" if analyze else "EXPLAIN (FORMAT JSON)"
                stmt = text(f"{prefix} {query_str}")
                result = conn.execute(stmt)
                # Postgres returns a list of rows, the first row contains the JSON
                plan_json = result.scalar() 
                return {"plan": plan_json, "dialect": "postgresql", "error": None}
                
            elif config.type == 'mysql':
                # MySQL: EXPLAIN FORMAT=JSON ... (ANALYZE introduced in 8.0.18, standard EXPLAIN works too)
                prefix = "EXPLAIN ANALYZE" if analyze else "EXPLAIN FORMAT=JSON"
                # Note: EXPLAIN ANALYZE in MySQL 8.0+ returns TREE format, not JSON.
                # Standard EXPLAIN FORMAT=JSON returns JSON with cost estimates.
                # If analyze is requested for MySQL, we might get a text-based tree, which is hard to parse for now.
                # We will stick to FORMAT=JSON for visualization compatibility unless we implement a Tree parser.
                # Let's keep it simple: Use JSON format for visualization.
                if analyze:
                     # Fallback for now or warning? Let's just use standard JSON for visualization safety
                     pass
                     
                stmt = text(f"EXPLAIN FORMAT=JSON {query_str}")
                result = conn.execute(stmt)
                # MySQL returns a single string in the 'EXPLAIN' column
                row = result.fetchone()
                plan_json = row[0] if row else "{}"
                if isinstance(plan_json, str):
                    try:
                        plan_json = json.loads(plan_json)
                    except:
                        pass
                return {"plan": plan_json, "dialect": "mysql", "error": None}
                
            elif config.type == 'sqlite':
                # SQLite: EXPLAIN QUERY PLAN ...
                stmt = text(f"EXPLAIN QUERY PLAN {query_str}")
                result = conn.execute(stmt)
                rows = [dict(row._mapping) for row in result]
                reset_read_only_session(conn, config)
                return {"plan": rows, "dialect": "sqlite", "error": None}
            
            else:
                return {"plan": None, "dialect": config.type, "error": f"Visual Explain not supported for {config.type}"}
                
    except Exception as e:
        return {"plan": None, "dialect": config.type, "error": str(e)}