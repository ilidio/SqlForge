"""Process listing and termination for the non-SQL engines."""
import redis
from pymongo import MongoClient
import database
from models import ConnectionConfig


def _address(config: ConnectionConfig) -> tuple:
    if config.ssh and config.ssh.enabled:
        return "127.0.0.1", database.tunnel_manager.get_tunnel(config).local_bind_port
    return config.host, config.port


def _mongo(config: ConnectionConfig):
    return MongoClient(database.mongo_url(config, *_address(config)), serverSelectionTimeoutMS=2000, **database.mongo_tls(config))


def _redis(config: ConnectionConfig):
    host, port = _address(config)
    return redis.Redis(host=host, port=port, password=config.password or None, decode_responses=True, **database.redis_tls(config))


def mongo_processes(config: ConnectionConfig) -> list:
    with _mongo(config) as client:
        operations = client.admin.command("currentOp", **{"$all": False}).get("inprog", [])
    return [{
        "pid": str(op.get("opid")),
        "user": ", ".join(u.get("user", "") for u in op.get("effectiveUsers", [])),
        "query": f"{op.get('op', '')} {op.get('ns', '')} {op.get('command', '')}".strip(),
        "duration": f"{op.get('secs_running', 0)}s",
        "state": "waiting" if op.get("waitingForLock") else "active",
    } for op in operations]


def mongo_kill(config: ConnectionConfig, opid: str):
    with _mongo(config) as client:
        # Sharded clusters use "shard:number" strings
        client.admin.command("killOp", op=int(opid) if str(opid).isdigit() else str(opid))


def redis_processes(config: ConnectionConfig) -> list:
    client = _redis(config)
    own = client.client_id()
    return [{
        "pid": c.get("id"),
        "user": c.get("user") or c.get("addr"),
        "query": c.get("cmd"),
        "duration": f"{c.get('idle', 0)}s idle",
        "state": c.get("addr"),
    } for c in client.client_list() if str(c.get("id")) != str(own)]


def redis_kill(config: ConnectionConfig, client_id: str) -> bool:
    return bool(_redis(config).client_kill_filter(_id=int(client_id)))
