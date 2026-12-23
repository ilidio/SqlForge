"""Runs only against a TLS-enabled SQL Server: set SQLFORGE_MSSQL_TLS_DIR to a
folder with ca.pem and wrongca.pem (server certificate valid for `localhost`)
and SQLFORGE_MSSQL_TLS_PORT to the server's port."""
import os

import pytest
from sqlalchemy import text

import database
from models import ConnectionConfig, SSLConfig

CERTS = os.environ.get("SQLFORGE_MSSQL_TLS_DIR")
pytestmark = pytest.mark.skipif(not CERTS, reason="no TLS SQL Server (SQLFORGE_MSSQL_TLS_DIR)")


def encrypted(mode, host="localhost", ca="ca.pem"):
    config = ConnectionConfig(
        name="tls", type="mssql", host=host, port=int(os.environ.get("SQLFORGE_MSSQL_TLS_PORT", "14333")),
        username="sa", password="Password123!", database="master",
        ssl=SSLConfig(enabled=True, mode=mode, ca_path=os.path.join(CERTS, ca) if ca else None))
    engine = database.get_engine(config, pool_size=1)
    try:
        with engine.connect() as conn:
            return conn.execute(text(
                "SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id = @@SPID")).scalar()
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode,host", [("require", "localhost"), ("verify-ca", "localhost"),
                                       ("verify-ca", "127.0.0.1"), ("verify-full", "localhost")])
def test_accepts_a_matching_server(mode, host):
    assert encrypted(mode, host) == "TRUE"


@pytest.mark.parametrize("mode,host,ca", [("verify-ca", "localhost", "wrongca.pem"),
                                          ("verify-full", "localhost", "wrongca.pem"),
                                          ("verify-full", "127.0.0.1", "ca.pem")])
def test_rejects_an_untrusted_server(mode, host, ca):
    with pytest.raises(Exception, match="connection failed|Unable to connect"):
        encrypted(mode, host, ca)
