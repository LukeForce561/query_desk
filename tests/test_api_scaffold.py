"""FastAPI scaffold tests — health, connection, schema, guarded query."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from query_desk.api.main import app

client = TestClient(app)


@pytest.fixture(scope="module")
def demo_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("api") / "demo.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sales (id INTEGER, region TEXT, amount REAL)")
    conn.executemany(
        "INSERT INTO sales VALUES (?, ?, ?)",
        [(i, "east" if i % 2 else "west", float(i)) for i in range(60)],
    )
    conn.commit()
    conn.close()
    resp = client.post(
        "/connections",
        json={"name": "demo", "connection_string": str(path), "dialect": "sqlite"},
    )
    assert resp.status_code == 200
    return path


def test_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_connections_never_echo_connection_string(demo_db):
    resp = client.get("/connections")
    assert resp.status_code == 200
    assert str(demo_db) not in resp.text


def test_schema(demo_db):
    resp = client.get("/connections/demo/schema")
    assert resp.status_code == 200
    tables = resp.json()["tables"]
    assert any(t["table"] == "sales" for t in tables)


def test_query_preview_capped_row_count_full(demo_db):
    resp = client.post("/query", json={"connection": "demo", "sql": "SELECT * FROM sales"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["row_count"] == 60
    assert body["preview"] == 50
    assert len(body["rows"]) == 50


def test_query_write_blocked(demo_db):
    resp = client.post(
        "/query", json={"connection": "demo", "sql": "DELETE FROM sales"}
    )
    assert resp.status_code == 400


def test_query_unknown_connection():
    resp = client.post("/query", json={"connection": "nope", "sql": "SELECT 1"})
    assert resp.status_code == 404


def test_tools_listed():
    resp = client.get("/tools")
    assert resp.status_code == 200
    assert len(resp.json()["tools"]) > 0
