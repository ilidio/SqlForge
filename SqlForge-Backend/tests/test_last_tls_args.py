import os

import pytest

import database
from models import ConnectionConfig
from pro import backup


def config(db_type, mode):
    return ConnectionConfig(name="x", type=db_type, host="db", port=1, database="d",
                            ssl={"enabled": True, "mode": mode, "ca_path": "/ca.pem"})


def test_postgres_require_does_not_pass_a_root_certificate():
    assert "sslrootcert" not in database.sql_connect_args(config("postgresql", "require"))
    assert database.sql_connect_args(config("postgresql", "verify-ca"))["sslrootcert"] == "/ca.pem"


def test_redis_tls_bounds_the_handshake():
    assert database.redis_tls(config("redis", "require"))["socket_timeout"] > 0


def test_pg_tools_require_does_not_pass_a_root_certificate(monkeypatch):
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)

    assert "PGSSLROOTCERT" not in backup._pg_env(config("postgresql", "require"))
    assert backup._pg_env(config("postgresql", "verify-ca"))["PGSSLROOTCERT"]


def test_mssql_verify_modes_write_a_freetds_section(tmp_path, monkeypatch):
    monkeypatch.setenv("FREETDSCONF", "")
    ca = tmp_path / "ca.pem"
    ca.write_text("x")
    urls = {}
    for mode in ("verify-ca", "verify-full"):
        cfg = config("mssql", mode)
        cfg.ssl.ca_path = str(ca)
        urls[mode] = database.get_connection_url(cfg)

    assert urls["verify-ca"] != urls["verify-full"]
    with open(os.environ["FREETDSCONF"], encoding="utf-8") as f:
        sections = f.read()
    assert f"ca file = {ca}" in sections
    assert "check certificate hostname = yes" in sections and "check certificate hostname = no" in sections


def test_mssql_verify_without_a_usable_ca_fails_closed(tmp_path):
    cfg = config("mssql", "verify-full")
    cfg.ssl.ca_path = str(tmp_path / "missing.pem")

    with pytest.raises(ValueError):
        database.sql_connect_args(cfg)
