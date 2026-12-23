import pytest

from models import ConnectionConfig
from pro import backup


def config(db_type, mode=None):
    ssl = {"enabled": True, "mode": mode, "ca_path": "/ca.pem"} if mode else None
    return ConnectionConfig(name="x", type=db_type, host="db", port=1, database="d", ssl=ssl)


@pytest.mark.parametrize("db_type", ["mysql", "mongodb", "redis"])
def test_native_tools_get_tls_flags(db_type):
    assert backup._tls_args(config(db_type)) == []
    assert any(a.startswith(("--tls", "--ssl")) for a in backup._tls_args(config(db_type, "verify-full")))


def test_postgres_tools_get_ssl_mode():
    env = backup._pg_env(config("postgresql", "verify-ca"))

    assert env["PGSSLMODE"] == "verify-ca"
    assert env["PGSSLROOTCERT"] == "/ca.pem"
