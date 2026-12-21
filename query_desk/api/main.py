"""QueryDesk FastAPI backend (scaffold).

Endpoints wrap the existing core modules directly — no logic is duplicated:
- sql_guard.validate_read_only for read-only enforcement
- schema_discovery.discover_schema for introspection
- SQLExecutor for capped, cancellable execution
- AgentRouter for tool definitions

Run: uvicorn query_desk.api.main:app --host 127.0.0.1 --port 8000
Local-first: bind localhost only, same posture as the Streamlit app.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from query_desk.api.providers import router as providers_router
from query_desk.tools.agent_router import AgentRouter
from query_desk.tools.schema_discovery import discover_schema
from query_desk.tools.sql_executor import SQLExecutor
from query_desk.tools.sql_guard import validate_read_only

app = FastAPI(title="QueryDesk API", version="0.2.0-ui-slices-1-2")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)

app.include_router(providers_router)

executor = SQLExecutor()
router = AgentRouter(executor)
_connections: dict[str, dict[str, str]] = {}


class ConnectionIn(BaseModel):
    name: str
    connection_string: str
    dialect: str = "postgresql"


class QueryIn(BaseModel):
    connection: str
    sql: str


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": "querydesk-api", "connections": sorted(_connections)}


@app.post("/connections")
def register_connection(body: ConnectionIn) -> dict[str, Any]:
    executor.register_engine(body.name, body.connection_string, dialect=body.dialect)
    _connections[body.name] = {
        "connection_string": body.connection_string,
        "dialect": body.dialect,
    }
    return {"registered": body.name, "dialect": body.dialect}


@app.get("/connections")
def list_connections() -> dict[str, Any]:
    # Never echo connection strings (may contain credentials).
    return {
        "connections": [
            {"name": name, "dialect": cfg["dialect"]}
            for name, cfg in sorted(_connections.items())
        ]
    }


@app.get("/connections/{name}/schema")
def connection_schema(name: str) -> dict[str, Any]:
    cfg = _connections.get(name)
    if cfg is None:
        raise HTTPException(status_code=404, detail=f"unknown connection: {name}")
    url = cfg["connection_string"]
    if cfg["dialect"] == "sqlite" and not url.startswith("sqlite://"):
        url = f"sqlite:///{url}"
    tables = discover_schema(url, dialect=cfg["dialect"])
    return {"connection": name, "tables": tables}


@app.post("/query")
def run_query(body: QueryIn) -> dict[str, Any]:
    if body.connection not in _connections:
        raise HTTPException(status_code=404, detail=f"unknown connection: {body.connection}")
    ok, reason = validate_read_only(body.sql)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Blocked: {reason}")
    df = executor.execute_to_df(body.connection, body.sql)
    preview = df.head(50)
    return {
        "columns": [str(c) for c in df.columns],
        "rows": preview.astype(object).where(preview.notna(), None).values.tolist(),
        "row_count": int(len(df)),
        "preview": int(len(preview)),
    }


@app.get("/tools")
def list_tools() -> dict[str, Any]:
    return {"tools": router.get_tool_definitions()}
