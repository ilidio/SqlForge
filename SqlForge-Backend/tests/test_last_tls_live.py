"""SSL modes against real TLS servers. Skipped unless SQLFORGE_TLS_DIR points at
the CA/certificates and the sf-tls-* containers are listening."""
import os
import socket
import uuid

import pytest

import database
from models import ConnectionConfig

CERTS = os.environ.get("SQLFORGE_TLS_DIR", "")
TEST_FUNCTION = "test_connection"
pytestmark = pytest.mark.skipif(not CERTS, reason="SQLFORGE_TLS_DIR not set")

#        type        tls    plain  username    password database
SERVERS = {
    "postgresql": (25432, 25433, "postgres", "pw", "postgres"),
    "mysql": (23306, 23307, "root", "pw", "testdb"),
    "redis": (26379, 26380, None, None, "0"),
    "mongodb": (27018, 27019, None, None, "testdb"),
}


def cert(name):
    return os.path.join(CERTS, name)


def connect(db_type, mode=None, ca="ca.pem", host="localhost", port=None, **ssl_extra):
    tls_port, _, user, password, name = SERVERS[db_type]
    ssl = None
    if mode:
        ssl = {"enabled": True, "mode": mode, "ca_path": cert(ca) if ca else None, **ssl_extra}
    config = ConnectionConfig(id=str(uuid.uuid4()), name="tls", type=db_type, host=host,
                              port=port or tls_port, username=user, password=password,
                              database=name, ssl=ssl)
    finder = getattr(database, TEST_FUNCTION)
    try:
        return finder(config)
    finally:
        database.dispose_engine(config.id)


@pytest.fixture(params=sorted(SERVERS))
def db_type(request):
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", SERVERS[request.param][0])):
            pytest.skip("TLS container not running")
    return request.param


@pytest.mark.parametrize("mode,ca,host", [
    ("require", "ca.pem", "localhost"),
    ("require", None, "127.0.0.1"),
    ("require", "wrongca.pem", "127.0.0.1"),
    ("verify-ca", "ca.pem", "localhost"),
    ("verify-ca", "ca.pem", "127.0.0.1"),
    ("verify-full", "ca.pem", "localhost"),
])
def test_accepted(db_type, mode, ca, host):
    ok, message = connect(db_type, mode, ca, host)
    assert ok, message


@pytest.mark.parametrize("mode,ca,host", [
    ("verify-ca", "wrongca.pem", "localhost"),
    ("verify-full", "wrongca.pem", "localhost"),
    ("verify-ca", None, "localhost"),
    ("verify-full", None, "localhost"),
    ("verify-full", "ca.pem", "127.0.0.1"),  # certificate only names "localhost"
])
def test_rejected(db_type, mode, ca, host):
    ok, message = connect(db_type, mode, ca, host)
    assert not ok, message


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_never_falls_back_to_plain_text(db_type, mode):
    ok, message = connect(db_type, mode, port=SERVERS[db_type][1])
    assert not ok, message


def test_plain_text_server_is_reachable_without_ssl(db_type):
    ok, message = connect(db_type, port=SERVERS[db_type][1])
    assert ok, message


@pytest.mark.parametrize("db_type,extra", [
    ("postgresql", {"cert_path": "client.pem", "key_path": "client.key"}),
    ("mysql", {"cert_path": "client.pem", "key_path": "client.key"}),
    ("redis", {"cert_path": "client.pem", "key_path": "client.key"}),
    ("mongodb", {"cert_path": "client-combined.pem"}),
])
def test_client_certificate_loads(db_type, extra, tmp_path):
    # libpq refuses a private key that others can read
    if db_type == "postgresql":
        key = tmp_path / "client.key"
        key.write_bytes(open(cert("client.key"), "rb").read())
        key.chmod(0o600)
        extra = {**extra, "key_path": str(key)}
    ok, message = connect(db_type, "verify-full", **{k: cert(v) for k, v in extra.items()})
    assert ok, message


def test_redis_server_requiring_a_client_certificate():
    assert not connect("redis", "verify-full", port=26381)[0]
    ok, message = connect("redis", "verify-full", port=26381,
                          cert_path=cert("client.pem"), key_path=cert("client.key"))
    assert ok, message


@pytest.mark.parametrize("db_type,query", [
    ("postgresql", "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()"),
    ("mysql", "SHOW SESSION STATUS LIKE 'Ssl_cipher'"),
])
def test_queries_run_over_an_encrypted_session(db_type, query):
    tls_port, _, user, password, name = SERVERS[db_type]
    config = ConnectionConfig(id=str(uuid.uuid4()), name="tls", type=db_type, host="localhost",
                              port=tls_port, username=user, password=password, database=name,
                              ssl={"enabled": True, "mode": "verify-full", "ca_path": cert("ca.pem")})
    result = database.execute_query(config, query)
    database.dispose_engine(config.id)

    assert not result["error"], result["error"]
    value = list(result["rows"][0].values())[-1]
    assert value not in (False, "", None)
