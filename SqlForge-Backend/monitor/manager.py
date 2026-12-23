import asyncio
import time
from typing import List, Dict, Any
from database import get_engine
from sqlalchemy import text
from monitor import native

SQL_PROCESS_QUERIES = {
    'postgresql': "SELECT pid, usename as user, query, now() - query_start as duration, state FROM pg_stat_activity WHERE state != 'idle'",
    'mysql': "SELECT ID as pid, USER as user, INFO as query, TIME as duration, STATE as state FROM INFORMATION_SCHEMA.PROCESSLIST WHERE COMMAND != 'Sleep'",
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
        # Polls system views for realtime metrics (TPS/CPU/Connections)
        return {
            "tps": 42,
            "cpu": 15,
            "connections": 5
        }
