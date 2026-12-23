import asyncio
import time
from typing import List, Dict, Any
from database import get_engine
from sqlalchemy import text
from monitor import native

SQL_PROCESS_QUERIES = {
    'postgresql': "SELECT pid, usename as user, query, now() - query_start as duration, state FROM pg_stat_activity WHERE state != 'idle' AND pid <> pg_backend_pid()",
    'mysql': "SELECT ID as pid, USER as user, INFO as query, TIME as duration, STATE as state FROM INFORMATION_SCHEMA.PROCESSLIST WHERE COMMAND != 'Sleep' AND ID <> CONNECTION_ID()",
    'mssql': """SELECT r.session_id AS pid, s.login_name AS [user], t.text AS query,
                       CONCAT(r.total_elapsed_time / 1000, 's') AS duration, r.status AS state
                FROM sys.dm_exec_requests r
                JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
                OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t
                WHERE s.is_user_process = 1 AND r.session_id <> @@SPID""",
    'oracle': """SELECT s.sid || ',' || s.serial# AS "pid", s.username AS "user", q.sql_text AS "query",
                        s.last_call_et || 's' AS "duration", s.status AS "state"
                 FROM v$session s
                 LEFT JOIN v$sql q ON q.sql_id = s.sql_id AND q.child_number = s.sql_child_number
                 WHERE s.type = 'USER' AND s.status = 'ACTIVE' AND s.sid <> SYS_CONTEXT('USERENV', 'SID')""",
}

SAMPLE_SECONDS = 1.0

# "transactions" is a running total, turned into a rate by sampling it twice
SQL_METRICS = {
    'postgresql': {
        "connections": "SELECT count(*) FROM pg_stat_activity WHERE datname IS NOT NULL",
        "transactions": "SELECT sum(xact_commit + xact_rollback) FROM pg_stat_database",
    },
    'mysql': {
        "connections": "SELECT VARIABLE_VALUE FROM performance_schema.global_status WHERE VARIABLE_NAME = 'Threads_connected'",
        "transactions": "SELECT SUM(VARIABLE_VALUE) FROM performance_schema.global_status WHERE VARIABLE_NAME IN ('Com_commit', 'Com_rollback', 'Questions')",
    },
    'mssql': {
        "connections": "SELECT COUNT(*) FROM sys.dm_exec_sessions WHERE is_user_process = 1",
        "transactions": "SELECT cntr_value FROM sys.dm_os_performance_counters WHERE counter_name = 'Transactions/sec' AND instance_name = '_Total'",
        "cpu": """SELECT TOP 1 CONVERT(xml, record).value('(//SystemHealth/ProcessUtilization)[1]', 'int')
                  FROM sys.dm_os_ring_buffers
                  WHERE ring_buffer_type = 'RING_BUFFER_SCHEDULER_MONITOR' AND record LIKE '%<SystemHealth>%'
                  ORDER BY [timestamp] DESC""",
    },
    'oracle': {
        "connections": "SELECT COUNT(*) FROM v$session WHERE type = 'USER'",
        "transactions": "SELECT SUM(value) FROM v$sysstat WHERE name IN ('user commits', 'user rollbacks')",
        "cpu": "SELECT ROUND(MAX(value), 1) FROM v$sysmetric WHERE metric_name = 'Host CPU Utilization (%)'",
    },
}


def _sql_metrics(config, metrics):
    queries = SQL_METRICS[config.type]
    engine = get_engine(config)

    def scalar(name):
        query = queries.get(name)
        if not query:
            return None
        try:
            # A fresh connection each time: statistics are cached per transaction
            with engine.connect() as conn:
                if config.type == 'mssql':
                    value = conn.exec_driver_sql(query.replace('%', '%%')).scalar()
                else:
                    value = conn.execute(text(query)).scalar()
            return None if value is None else float(value)
        except Exception as e:
            metrics["error"] = str(e)
            return None

    with engine.connect():
        pass  # an unreachable server is reported once, not once per metric

    connections = scalar("connections")
    metrics["connections"] = None if connections is None else int(connections)
    metrics["cpu"] = scalar("cpu")
    first, started = scalar("transactions"), time.monotonic()
    if first is None:
        return
    time.sleep(SAMPLE_SECONDS)
    second = scalar("transactions")
    if second is not None:
        metrics["tps"] = round(max(second - first, 0) / (time.monotonic() - started), 1)


def _mongo_metrics(config, metrics):
    client = native._mongo(config)
    try:
        def sample():
            status = client.admin.command("serverStatus")
            return status, sum(status["opcounters"].values()), time.monotonic()

        status, first, started = sample()
        metrics["connections"] = status["connections"]["current"]
        time.sleep(SAMPLE_SECONDS)
        _, second, ended = sample()
        metrics["tps"] = round(max(second - first, 0) / (ended - started), 1)
    finally:
        client.close()


def _redis_metrics(config, metrics):
    client = native._redis(config)
    try:
        def cpu_seconds(info):
            return info["used_cpu_sys"] + info["used_cpu_user"]

        first, started = client.info(), time.monotonic()
        time.sleep(SAMPLE_SECONDS)
        second = client.info()
        metrics["connections"] = second["connected_clients"]
        metrics["tps"] = second["instantaneous_ops_per_sec"]
        # Share of one core used by the server process
        metrics["cpu"] = round((cpu_seconds(second) - cpu_seconds(first)) / (time.monotonic() - started) * 100, 1)
    finally:
        client.close()


class MonitorManager:
    @staticmethod
    async def get_active_processes(config) -> List[Dict[str, Any]]:
        """
        Fetches active processes from the database based on its type.
        """
        # Drivers block, so stay off the event loop
        return await asyncio.to_thread(MonitorManager._list_processes, config)

    @staticmethod
    def _list_processes(config) -> List[Dict[str, Any]]:
        try:
            if config.type == 'mongodb':
                return native.mongo_processes(config)
            if config.type == 'redis':
                return native.redis_processes(config)
            query = SQL_PROCESS_QUERIES.get(config.type)
            if not query:
                return [{"pid": 0, "user": "-", "query": f"-- Process monitoring is not supported for {config.type}", "duration": "-", "state": "n/a"}]
            with get_engine(config).connect() as conn:
                res = conn.execute(text(query))
                return [dict(row._mapping) for row in res]
        except Exception as e:
            if config.type == 'oracle' and 'ORA-00942' in str(e):
                e = "This user can't read the session views. Ask a DBA to grant SELECT_CATALOG_ROLE to list processes."
            return [{"pid": 0, "user": "error", "query": str(e), "duration": "0s", "state": "error"}]

    @staticmethod
    def get_realtime_metrics(config):
        """
        {"tps", "cpu", "connections"}; a value is None when the engine (or this
        user's privileges) can't provide it. "cpu" is a percentage.
        """
        metrics = {"tps": None, "cpu": None, "connections": None}
        try:
            collect = {'mongodb': _mongo_metrics, 'redis': _redis_metrics}.get(config.type)
            if collect:
                collect(config, metrics)
            elif config.type in SQL_METRICS:
                _sql_metrics(config, metrics)
        except Exception as e:
            metrics["error"] = str(e)
        return metrics
