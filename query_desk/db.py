from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

from query_desk.models import (
    ChartGallery,
    Connection,
    Conversation,
    LLMModel,
    Message,
    MessageRole,
    ToolCall,
)

DEFAULT_DB_DIR = Path.home() / ".querydesk"


class ConversationStore:
    def __init__(self, db_path: str | None = None):
        if db_path is None:
            DEFAULT_DB_DIR.mkdir(parents=True, exist_ok=True)
            db_path = str(DEFAULT_DB_DIR / "store.duckdb")
        self.db_path = db_path
        self._conn = duckdb.connect(db_path)
        self._init_schema()

    def _init_schema(self):
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                model_used TEXT,
                created_at TIMESTAMP DEFAULT now(),
                updated_at TIMESTAMP DEFAULT now()
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT REFERENCES conversations(id),
                role TEXT CHECK (role IN ('user', 'assistant', 'tool')),
                content TEXT,
                tool_calls TEXT,
                created_at TIMESTAMP DEFAULT now()
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS connections (
                id TEXT PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                dialect TEXT NOT NULL,
                connection_string TEXT NOT NULL,
                is_active BOOLEAN DEFAULT true,
                schema_snapshot TEXT,
                last_connected_at TIMESTAMP
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS chart_gallery (
                id TEXT PRIMARY KEY,
                conversation_id TEXT,
                title TEXT,
                plotly_json TEXT,
                source_sql TEXT,
                created_at TIMESTAMP DEFAULT now()
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS job_configs (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                job_type TEXT NOT NULL,
                schedule TEXT,
                connection_name TEXT,
                sql TEXT,
                target_table TEXT,
                rest_url TEXT,
                enabled BOOLEAN DEFAULT true,
                created_at TIMESTAMP DEFAULT now()
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS llm_models (
                id TEXT PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                provider_type TEXT NOT NULL,
                api_key TEXT,
                base_url TEXT,
                model TEXT NOT NULL,
                temperature DOUBLE DEFAULT 0.3,
                max_tokens INTEGER DEFAULT 4096,
                is_active BOOLEAN DEFAULT false,
                created_at TIMESTAMP DEFAULT now(),
                last_used_at TIMESTAMP
            )
        """)

    # --- Conversation CRUD ---

    def create_conversation(self, title: str = "New Conversation", model_used: str | None = None) -> Conversation:
        conv = Conversation(title=title, model_used=model_used)
        self._conn.execute(
            "INSERT INTO conversations (id, title, model_used, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (conv.id, conv.title, conv.model_used, conv.created_at, conv.updated_at),
        )
        return conv

    def get_conversation(self, conv_id: str) -> Conversation | None:
        row = self._conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        if row is None:
            return None
        return Conversation(id=row[0], title=row[1], model_used=row[2], created_at=row[3], updated_at=row[4])

    def list_conversations(self) -> list[Conversation]:
        rows = self._conn.execute("SELECT * FROM conversations ORDER BY updated_at DESC").fetchall()
        return [Conversation(id=r[0], title=r[1], model_used=r[2], created_at=r[3], updated_at=r[4]) for r in rows]

    def update_conversation_title(self, conv_id: str, title: str):
        self._conn.execute(
            "UPDATE conversations SET title = ?, updated_at = now() WHERE id = ?",
            (title, conv_id),
        )

    def delete_conversation(self, conv_id: str):
        self._conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
        self._conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))

    # --- Message CRUD ---

    def add_message(self, message: Message):
        tc_json = json.dumps([m.model_dump() for m in message.tool_calls]) if message.tool_calls else None
        self._conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, tool_calls, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (message.id, message.conversation_id, message.role.value, message.content, tc_json, message.created_at),
        )
        self._conn.execute("UPDATE conversations SET updated_at = now() WHERE id = ?", (message.conversation_id,))

    def get_messages(self, conv_id: str) -> list[Message]:
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC", (conv_id,)
        ).fetchall()
        messages = []
        for r in rows:
            tc = None
            if r[4]:
                tc = [ToolCall(**t) for t in json.loads(r[4])]
            messages.append(
                Message(id=r[0], conversation_id=r[1], role=MessageRole(r[2]), content=r[3], tool_calls=tc, created_at=r[5])
            )
        return messages

    def delete_messages(self, conv_id: str):
        self._conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))

    # --- Connection CRUD ---

    def add_connection(self, conn: Connection):
        schema_json = json.dumps(conn.schema_snapshot) if conn.schema_snapshot else None
        try:
            self._conn.execute(
                "INSERT INTO connections (id, name, dialect, connection_string, is_active, schema_snapshot, last_connected_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conn.id, conn.name, conn.dialect, conn.connection_string, conn.is_active, schema_json, conn.last_connected_at),
            )
        except duckdb.ConstraintException:
            self._conn.execute(
                "UPDATE connections SET dialect=?, connection_string=?, is_active=?, schema_snapshot=?, last_connected_at=? WHERE name=?",
                (conn.dialect, conn.connection_string, conn.is_active, schema_json, conn.last_connected_at, conn.name),
            )

    def get_connection(self, name: str) -> Connection | None:
        row = self._conn.execute("SELECT * FROM connections WHERE name = ?", (name,)).fetchone()
        if row is None:
            return None
        return Connection(
            id=row[0], name=row[1], dialect=row[2], connection_string=row[3],
            is_active=row[4], schema_snapshot=json.loads(row[5]) if row[5] else None,
            last_connected_at=row[6],
        )

    def list_connections(self) -> list[Connection]:
        rows = self._conn.execute("SELECT * FROM connections ORDER BY name").fetchall()
        return [
            Connection(
                id=r[0], name=r[1], dialect=r[2], connection_string=r[3],
                is_active=r[4], schema_snapshot=json.loads(r[5]) if r[5] else None,
                last_connected_at=r[6],
            )
            for r in rows
        ]

    def delete_connection(self, name: str):
        self._conn.execute("DELETE FROM connections WHERE name = ?", (name,))

    # --- Chart CRUD ---

    def save_chart(self, chart: ChartGallery):
        self._conn.execute(
            "INSERT INTO chart_gallery (id, conversation_id, title, plotly_json, source_sql, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (chart.id, chart.conversation_id, chart.title, chart.plotly_json, chart.source_sql, chart.created_at),
        )

    def list_charts(self, conv_id: str) -> list[ChartGallery]:
        rows = self._conn.execute(
            "SELECT * FROM chart_gallery WHERE conversation_id = ? ORDER BY created_at DESC", (conv_id,)
        ).fetchall()
        return [ChartGallery(id=r[0], conversation_id=r[1], title=r[2], plotly_json=r[3], source_sql=r[4], created_at=r[5]) for r in rows]

    # --- Job Config CRUD ---

    def save_job_config(self, job_id: str, name: str, job_type: str, schedule: str | None = None,
                        connection_name: str | None = None, sql: str | None = None,
                        target_table: str | None = None, rest_url: str | None = None):
        self._conn.execute(
            "INSERT OR REPLACE INTO job_configs (id, name, job_type, schedule, connection_name, sql, target_table, rest_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, name, job_type, schedule, connection_name, sql, target_table, rest_url),
        )

    def list_job_configs(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM job_configs ORDER BY name").fetchall()
        cols = ["id", "name", "job_type", "schedule", "connection_name", "sql", "target_table", "rest_url", "enabled", "created_at"]
        return [dict(zip(cols, r)) for r in rows]

    def delete_job_config(self, job_id: str):
        self._conn.execute("DELETE FROM job_configs WHERE id = ?", (job_id,))

    # --- LLM Model CRUD ---

    def add_llm_model(self, m: LLMModel):
        try:
            self._conn.execute(
                "INSERT INTO llm_models (id, name, provider_type, api_key, base_url, model, temperature, max_tokens, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (m.id, m.name, m.provider_type, m.api_key, m.base_url, m.model, m.temperature, m.max_tokens, m.is_active, m.created_at),
            )
        except duckdb.ConstraintException:
            existing = next((x for x in self.list_llm_models() if x.name == m.name), None)
            keep_active = existing.is_active if existing else m.is_active
            self._conn.execute(
                "UPDATE llm_models SET provider_type=?, api_key=?, base_url=?, model=?, temperature=?, max_tokens=?, is_active=? WHERE name=?",
                (m.provider_type, m.api_key, m.base_url, m.model, m.temperature, m.max_tokens, keep_active, m.name),
            )

    def update_llm_model(self, m: LLMModel):
        existing = self.get_llm_model(m.id)
        keep_active = existing.is_active if existing else m.is_active
        self._conn.execute(
            "UPDATE llm_models SET name=?, provider_type=?, api_key=?, base_url=?, model=?, temperature=?, max_tokens=?, is_active=? WHERE id=?",
            (m.name, m.provider_type, m.api_key, m.base_url, m.model, m.temperature, m.max_tokens, keep_active, m.id),
        )

    def get_llm_model(self, model_id: str) -> LLMModel | None:
        row = self._conn.execute("SELECT * FROM llm_models WHERE id = ?", (model_id,)).fetchone()
        if row is None:
            return None
        return self._row_to_llm_model(row)

    def list_llm_models(self) -> list[LLMModel]:
        rows = self._conn.execute("SELECT * FROM llm_models ORDER BY is_active DESC, name ASC").fetchall()
        return [self._row_to_llm_model(r) for r in rows]

    def get_active_llm_model(self) -> LLMModel | None:
        row = self._conn.execute(
            "SELECT * FROM llm_models WHERE is_active = true ORDER BY last_used_at DESC NULLS LAST LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return self._row_to_llm_model(row)

    def set_active_llm_model(self, model_id: str):
        self._conn.execute("UPDATE llm_models SET is_active = false")
        self._conn.execute("UPDATE llm_models SET is_active = true, last_used_at = now() WHERE id = ?", (model_id,))

    def delete_llm_model(self, model_id: str):
        self._conn.execute("DELETE FROM llm_models WHERE id = ?", (model_id,))

    def _row_to_llm_model(self, row) -> LLMModel:
        return LLMModel(
            id=row[0],
            name=row[1],
            provider_type=row[2],
            api_key=row[3],
            base_url=row[4],
            model=row[5],
            temperature=row[6] or 0.3,
            max_tokens=row[7] or 4096,
            is_active=bool(row[8]),
            created_at=row[9],
            last_used_at=row[10],
        )

    def close(self):
        self._conn.close()
