"""DuckDB-backed conversation store.

Provides CRUD across 11 tables: conversations, messages, connections,
chart_gallery, job_configs, llm_models, query_audit, query_history,
last_results, saved_queries, job_runs.

Thread safety: a single ``threading.Lock`` guards every read and write.
DuckDB does NOT support concurrent reads + writes on a single connection,
so serialization is the simplest correct invariant for a local-first
desktop app. Concurrent writers do not corrupt (lock guarantees that).
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import date, datetime
from decimal import Decimal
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
    PlatformConnection,
    ToolCall,
)
from query_desk.utils.secrets import delete_credential, get_credential, set_credential

PLATFORM_KEYRING_SERVICE = "querydesk/platforms"

logger = logging.getLogger(__name__)


class _JSONEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, (datetime, date)):
            return obj.isoformat()
        if isinstance(obj, Decimal):
            return float(obj)
        if isinstance(obj, bytes):
            return obj.decode("utf-8", errors="replace")
        return super().default(obj)


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, cls=_JSONEncoder)


def _json_loads(s: str | None) -> Any:
    if s is None:
        return None
    try:
        return json.loads(s)
    except Exception:
        return None


def _platform_keyring_available() -> bool:
    try:
        import keyring  # noqa: F401

        return True
    except Exception:
        return False


def _platform_keyring_set(key: str, value: str) -> bool:
    """Store a platform token. Returns False if keyring unavailable (caller should
    fall back to storing in extra["token"]).
    """
    if not _platform_keyring_available():
        return False
    try:
        import keyring

        if value:
            keyring.set_password(PLATFORM_KEYRING_SERVICE, key, value)
        return True
    except Exception as e:
        logger.warning("platform keyring set failed for %s: %s", key, e)
        return False


def _platform_keyring_get(key: str) -> str | None:
    if not key or not _platform_keyring_available():
        return None
    try:
        import keyring

        return keyring.get_password(PLATFORM_KEYRING_SERVICE, key)
    except Exception as e:
        logger.warning("platform keyring get failed for %s: %s", key, e)
        return None


def _platform_keyring_delete(key: str) -> bool:
    if not key or not _platform_keyring_available():
        return False
    try:
        import keyring

        keyring.delete_password(PLATFORM_KEYRING_SERVICE, key)
        return True
    except Exception as e:
        logger.warning("platform keyring delete failed for %s: %s", key, e)
        return False


DEFAULT_DB_DIR = Path.home() / ".querydesk"


class ConversationStore:
    def __init__(self, db_path: str | None = None):
        if db_path is None:
            DEFAULT_DB_DIR.mkdir(parents=True, exist_ok=True)
            db_path = str(DEFAULT_DB_DIR / "store.duckdb")
        self.db_path = db_path
        self._conn = duckdb.connect(db_path)
        # Single lock guards every read AND write. DuckDB does not support
        # concurrent reads + writes on a single connection; serializing at
        # this layer keeps correctness simple.
        self._write_lock = threading.Lock()
        self._init_schema()

    def _init_schema(self):
        with self._write_lock:
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    model_used TEXT,
                    folder TEXT,
                    tags TEXT,
                    pinned BOOLEAN DEFAULT false,
                    archived BOOLEAN DEFAULT false,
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
                    tool_call_id TEXT,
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
                    widget_type TEXT DEFAULT 'chart',
                    grid_col_span INTEGER DEFAULT 6,
                    row_order INTEGER DEFAULT 0,
                    metric_value TEXT,
                    metric_delta TEXT,
                    created_at TIMESTAMP DEFAULT now()
                )
            """)
            for col, col_type in [
                ("widget_type", "TEXT DEFAULT 'chart'"),
                ("grid_col_span", "INTEGER DEFAULT 6"),
                ("row_order", "INTEGER DEFAULT 0"),
                ("metric_value", "TEXT"),
                ("metric_delta", "TEXT"),
            ]:
                try:
                    self._conn.execute(f"ALTER TABLE chart_gallery ADD COLUMN {col} {col_type}")
                except Exception:
                    pass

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
            self._migrate_plaintext_api_keys()
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS query_audit (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    connection TEXT NOT NULL,
                    sql TEXT NOT NULL,
                    source TEXT NOT NULL,
                    row_count INTEGER DEFAULT 0,
                    duration_ms INTEGER DEFAULT 0,
                    success BOOLEAN DEFAULT true,
                    error TEXT,
                    ran_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS query_history (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    sql TEXT NOT NULL,
                    ran_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS last_results (
                    conversation_id TEXT PRIMARY KEY,
                    sql TEXT,
                    result_path TEXT,
                    columns TEXT,
                    row_count INTEGER DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS saved_queries (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    name TEXT NOT NULL,
                    sql TEXT NOT NULL,
                    connection TEXT,
                    tags TEXT,
                    created_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS job_runs (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    job_name TEXT,
                    success BOOLEAN DEFAULT true,
                    error TEXT,
                    rows INTEGER DEFAULT 0,
                    duration_ms INTEGER DEFAULT 0,
                    retry_count INTEGER DEFAULT 0,
                    ran_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS platform_connections (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    platform TEXT NOT NULL,
                    instance_url TEXT,
                    api_version TEXT,
                    auth_kind TEXT DEFAULT 'access_token',
                    extra TEXT,
                    created_at TIMESTAMP DEFAULT now(),
                    updated_at TIMESTAMP DEFAULT now(),
                    secret_key TEXT NOT NULL
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS plugin_settings (
                    name TEXT PRIMARY KEY,
                    enabled BOOLEAN NOT NULL,
                    updated_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS plugin_approval_decisions (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    plugin_name TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    always_allow BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT now()
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_plugin_approval_conv "
                "ON plugin_approval_decisions(conversation_id, plugin_name)"
            )

    def _migrate_plaintext_api_keys(self):
        """Move any plaintext api_key values from the DB into the OS keyring."""
        rows = self._conn.execute(
            "SELECT id, api_key FROM llm_models WHERE api_key IS NOT NULL AND api_key <> ''"
        ).fetchall()
        for model_id, key in rows:
            if set_credential(model_id, key):
                self._conn.execute(
                    "UPDATE llm_models SET api_key = '' WHERE id = ?", (model_id,)
                )

    # --- Conversation CRUD ---

    def create_conversation(
        self,
        title: str = "New Conversation",
        model_used: str | None = None,
        folder: str | None = None,
        tags: str | None = None,
        pinned: bool = False,
        archived: bool = False,
        fixed_id: str | None = None,
    ) -> Conversation:
        with self._write_lock:
            conv = Conversation(
                id=fixed_id or uuid.uuid4().hex,
                title=title, model_used=model_used, folder=folder,
                tags=tags, pinned=pinned, archived=archived,
            )
            self._conn.execute(
                "INSERT INTO conversations (id, title, model_used, folder, tags, pinned, archived, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (conv.id, conv.title, conv.model_used, conv.folder, conv.tags,
                 conv.pinned, conv.archived, conv.created_at, conv.updated_at),
            )
            return conv

    def get_conversation(self, conv_id: str) -> Conversation | None:
        with self._write_lock:
            row = self._conn.execute(
                "SELECT id, title, model_used, folder, tags, pinned, archived, created_at, updated_at FROM conversations WHERE id = ?",
                (conv_id,),
            ).fetchone()
            if row is None:
                return None
            return Conversation(
                id=row[0], title=row[1], model_used=row[2],
                folder=row[3], tags=row[4], pinned=bool(row[5]),
                archived=bool(row[6]), created_at=row[7], updated_at=row[8],
            )

    def list_conversations(
        self,
        include_archived: bool = False,
        folder: str | None = None,
        tag: str | None = None,
    ) -> list[Conversation]:
        with self._write_lock:
            where = []
            params: list[Any] = []
            if not include_archived:
                where.append("archived = false")
            if folder:
                where.append("folder = ?")
                params.append(folder)
            if tag:
                where.append("tags LIKE ?")
                params.append(f"%{tag}%")
            sql = "SELECT id, title, model_used, folder, tags, pinned, archived, created_at, updated_at FROM conversations"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY pinned DESC, updated_at DESC"
            rows = self._conn.execute(sql, params).fetchall()
            return [
                Conversation(
                    id=r[0], title=r[1], model_used=r[2],
                    folder=r[3], tags=r[4], pinned=bool(r[5]),
                    archived=bool(r[6]), created_at=r[7], updated_at=r[8],
                )
                for r in rows
            ]

    def update_conversation_title(self, conv_id: str, title: str):
        with self._write_lock:
            self._conn.execute(
                "UPDATE conversations SET title = ?, updated_at = now() WHERE id = ?",
                (title, conv_id),
            )

    def update_conversation_metadata(
        self,
        conv_id: str,
        *,
        folder: str | None = None,
        tags: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
    ):
        with self._write_lock:
            fields = []
            params: list[Any] = []
            if folder is not None:
                fields.append("folder = ?")
                params.append(folder)
            if tags is not None:
                fields.append("tags = ?")
                params.append(tags)
            if pinned is not None:
                fields.append("pinned = ?")
                params.append(pinned)
            if archived is not None:
                fields.append("archived = ?")
                params.append(archived)
            if not fields:
                return
            params.append(conv_id)
            self._conn.execute(
                f"UPDATE conversations SET {', '.join(fields)}, updated_at = now() WHERE id = ?",
                params,
            )

    # --- Conversation Summary + Bulk ops (sidebar overhaul) ---

    def list_conversations_summary(
        self,
        include_archived: bool = False,
        folder: str | None = None,
        tag: str | None = None,
    ) -> list[dict[str, Any]]:
        """Like list_conversations() but enriched with msg_count, last_snippet
        (last *user* message), and last_activity_at in one query (no N+1)."""
        with self._write_lock:
            where = []
            params: list[Any] = []
            if not include_archived:
                where.append("c.archived = false")
            if folder:
                where.append("c.folder = ?")
                params.append(folder)
            if tag:
                where.append("c.tags LIKE ?")
                params.append(f"%{tag}%")
            sql = (
                "SELECT c.id, c.title, c.model_used, c.folder, c.tags, c.pinned, "
                "c.archived, c.created_at, c.updated_at, "
                "COALESCE((SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id), 0) AS msg_count, "
                "(SELECT m.content FROM messages m WHERE m.conversation_id = c.id AND m.role = 'user' "
                "ORDER BY m.created_at DESC LIMIT 1) AS last_snippet, "
                "(SELECT MAX(m.created_at) FROM messages m WHERE m.conversation_id = c.id) AS last_activity_at "
                "FROM conversations c"
            )
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY c.pinned DESC, c.updated_at DESC"
            rows = self._conn.execute(sql, params).fetchall()
            return [
                dict(zip(
                    ["id", "title", "model_used", "folder", "tags", "pinned",
                     "archived", "created_at", "updated_at", "msg_count",
                     "last_snippet", "last_activity_at"],
                    r
                ))
                for r in rows
            ]

    def search_conversations(
        self, query: str, *, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        """Full-text-ish search across title, tags, and message content.
        DuckDB supports ILIKE. Returns ConversationSummary dicts (deduped)."""
        q = (query or "").strip()
        if not q:
            return self.list_conversations_summary(include_archived=include_archived)
        pat = f"%{q}%"
        with self._write_lock:
            arch_clause = "" if include_archived else "AND c.archived = false"
            sql = f"""
                SELECT DISTINCT c.id
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                WHERE (c.title ILIKE ? OR c.tags ILIKE ? OR m.content ILIKE ?)
                {arch_clause}
                ORDER BY c.pinned DESC, c.updated_at DESC
            """
            ids = [
                r[0] for r in self._conn.execute(sql, (pat, pat, pat)).fetchall()
            ]
        if not ids:
            return []
        all_sums = self.list_conversations_summary(include_archived=True)
        id_set = set(ids)
        order = {cid: i for i, cid in enumerate(ids)}
        result = [s for s in all_sums if s["id"] in id_set]
        result.sort(key=lambda s: order.get(s["id"], 1_000_000))
        return result

    def bulk_update_conversations(
        self, ids: list[str], *, archived: bool | None = None,
        folder: str | None = None, pinned: bool | None = None,
    ) -> int:
        if not ids:
            return 0
        fields: list[str] = []
        params: list[Any] = []
        if archived is not None:
            fields.append("archived = ?"); params.append(archived)
        if folder is not None:
            fields.append("folder = ?"); params.append(folder)
        if pinned is not None:
            fields.append("pinned = ?"); params.append(pinned)
        if not fields:
            return 0
        with self._write_lock:
            placeholders = ", ".join("?" * len(ids))
            params.extend(ids)
            self._conn.execute(
                f"UPDATE conversations SET {', '.join(fields)}, updated_at = now() "
                f"WHERE id IN ({placeholders})",
                params,
            )
        return len(ids)

    def bulk_delete_conversations(self, ids: list[str]) -> int:
        if not ids:
            return 0
        with self._write_lock:
            for cid in ids:
                self._unlink_last_result_parquet(cid)
            placeholders = ", ".join("?" * len(ids))
            for tbl in ("messages", "query_history", "chart_gallery",
                        "last_results", "saved_queries"):
                self._conn.execute(
                    f"DELETE FROM {tbl} WHERE conversation_id IN ({placeholders})", ids
                )
            self._conn.execute(
                f"DELETE FROM conversations WHERE id IN ({placeholders})", ids
            )
        return len(ids)

    def delete_conversation(self, conv_id: str):
        with self._write_lock:
            # Unlink any Parquet file BEFORE deleting the DB row.
            self._unlink_last_result_parquet(conv_id)
            self._conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
            self._conn.execute("DELETE FROM query_history WHERE conversation_id = ?", (conv_id,))
            self._conn.execute("DELETE FROM chart_gallery WHERE conversation_id = ?", (conv_id,))
            self._conn.execute("DELETE FROM last_results WHERE conversation_id = ?", (conv_id,))
            self._conn.execute("DELETE FROM saved_queries WHERE conversation_id = ?", (conv_id,))
            self._conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))

    # --- Message CRUD ---

    def add_message(self, message: Message):
        with self._write_lock:
            tc_json = json.dumps([m.model_dump() for m in message.tool_calls]) if message.tool_calls else None
            self._conn.execute(
                "INSERT INTO messages (id, conversation_id, role, content, tool_calls, tool_call_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (message.id, message.conversation_id, message.role.value,
                 message.content, tc_json, message.tool_call_id, message.created_at),
            )
            self._conn.execute(
                "UPDATE conversations SET updated_at = now() WHERE id = ?",
                (message.conversation_id,),
            )

    def get_messages(self, conv_id: str) -> list[Message]:
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, conversation_id, role, content, tool_calls, tool_call_id, created_at FROM messages WHERE conversation_id = ? ORDER BY created_at ASC",
                (conv_id,),
            ).fetchall()
            messages = []
            for r in rows:
                tc = None
                if r[4]:
                    try:
                        tc = [ToolCall(**t) for t in json.loads(r[4])]
                    except Exception:
                        tc = None
                messages.append(
                    Message(
                        id=r[0], conversation_id=r[1], role=MessageRole(r[2]),
                        content=r[3], tool_calls=tc, tool_call_id=r[5],
                        created_at=r[6],
                    )
                )
            return messages

    def delete_messages(self, conv_id: str):
        with self._write_lock:
            self._conn.execute(
                "DELETE FROM messages WHERE conversation_id = ?", (conv_id,)
            )

    # --- Connection CRUD ---

    def add_connection(self, conn: Connection):
        with self._write_lock:
            schema_json = _json_dumps(conn.schema_snapshot) if conn.schema_snapshot else None
            try:
                self._conn.execute(
                    "INSERT INTO connections (id, name, dialect, connection_string, is_active, schema_snapshot, last_connected_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (conn.id, conn.name, conn.dialect, conn.connection_string,
                     conn.is_active, schema_json, conn.last_connected_at),
                )
            except duckdb.ConstraintException:
                self._conn.execute(
                    "UPDATE connections SET dialect=?, connection_string=?, is_active=?, schema_snapshot=?, last_connected_at=? WHERE name=?",
                    (conn.dialect, conn.connection_string, conn.is_active,
                     schema_json, conn.last_connected_at, conn.name),
                )

    def get_connection(self, name: str) -> Connection | None:
        with self._write_lock:
            row = self._conn.execute(
                "SELECT id, name, dialect, connection_string, is_active, schema_snapshot, last_connected_at FROM connections WHERE name = ?",
                (name,),
            ).fetchone()
            if row is None:
                return None
            return Connection(
                id=row[0], name=row[1], dialect=row[2],
                connection_string=row[3], is_active=bool(row[4]),
                schema_snapshot=_json_loads(row[5]) if row[5] else None,
                last_connected_at=row[6],
            )

    def list_connections(self) -> list[Connection]:
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, name, dialect, connection_string, is_active, schema_snapshot, last_connected_at FROM connections ORDER BY name"
            ).fetchall()
            return [
                Connection(
                    id=r[0], name=r[1], dialect=r[2],
                    connection_string=r[3], is_active=bool(r[4]),
                    schema_snapshot=_json_loads(r[5]) if r[5] else None,
                    last_connected_at=r[6],
                )
                for r in rows
            ]

    def delete_connection(self, name: str):
        with self._write_lock:
            self._conn.execute(
                "DELETE FROM connections WHERE name = ?", (name,)
            )

    # --- Chart CRUD ---

    def save_chart(self, chart: ChartGallery):
        with self._write_lock:
            self._conn.execute(
                """INSERT INTO chart_gallery 
                (id, conversation_id, title, plotly_json, source_sql, widget_type, grid_col_span, row_order, metric_value, metric_delta, created_at) 
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    chart.id,
                    chart.conversation_id,
                    chart.title,
                    chart.plotly_json,
                    chart.source_sql,
                    chart.widget_type,
                    chart.grid_col_span,
                    chart.row_order,
                    chart.metric_value,
                    chart.metric_delta,
                    chart.created_at,
                ),
            )

    def list_charts(self, conv_id: str) -> list[ChartGallery]:
        with self._write_lock:
            rows = self._conn.execute(
                """SELECT id, conversation_id, title, plotly_json, source_sql, 
                          widget_type, grid_col_span, row_order, metric_value, metric_delta, created_at 
                   FROM chart_gallery WHERE conversation_id = ? ORDER BY row_order ASC, created_at DESC""",
                (conv_id,),
            ).fetchall()
            return [
                ChartGallery(
                    id=r[0], conversation_id=r[1], title=r[2],
                    plotly_json=r[3], source_sql=r[4],
                    widget_type=r[5] or "chart", grid_col_span=r[6] or 6,
                    row_order=r[7] or 0, metric_value=r[8], metric_delta=r[9],
                    created_at=r[10],
                )
                for r in rows
            ]

    def delete_chart(self, chart_id: str):
        with self._write_lock:
            self._conn.execute(
                "DELETE FROM chart_gallery WHERE id = ?", (chart_id,)
            )

    def list_all_charts(self, limit: int = 100) -> list[ChartGallery]:
        with self._write_lock:
            rows = self._conn.execute(
                """SELECT id, conversation_id, title, plotly_json, source_sql, 
                          widget_type, grid_col_span, row_order, metric_value, metric_delta, created_at 
                   FROM chart_gallery ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
            return [
                ChartGallery(
                    id=r[0], conversation_id=r[1], title=r[2],
                    plotly_json=r[3], source_sql=r[4],
                    widget_type=r[5] or "chart", grid_col_span=r[6] or 6,
                    row_order=r[7] or 0, metric_value=r[8], metric_delta=r[9],
                    created_at=r[10],
                )
                for r in rows
            ]


    # --- Query History ---

    def add_query_history(self, conversation_id: str, sql: str):
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO query_history (id, conversation_id, sql, ran_at) VALUES (?, ?, ?, ?)",
                (str(uuid.uuid4()), conversation_id, sql, datetime.now()),
            )

    def list_query_history(self, conversation_id: str, limit: int = 25) -> list[dict[str, Any]]:
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, sql, ran_at FROM query_history WHERE conversation_id = ? ORDER BY ran_at DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
            return [{"id": r[0], "sql": r[1], "ran_at": r[2]} for r in rows]

    # --- Last Results ---

    def save_last_result(self, conversation_id: str, sql: str, df) -> str | None:
        """Persist the last query result for a conversation as Parquet."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        results_dir = DEFAULT_DB_DIR / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        path = str(results_dir / f"{conversation_id}.parquet")
        try:
            table = pa.Table.from_pandas(df)
            pq.write_table(table, path)
        except Exception:
            return None
        cols_json = json.dumps(list(df.columns))
        row_count = len(df)
        with self._write_lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO last_results (conversation_id, sql, result_path, columns, row_count, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, sql, path, cols_json, row_count, datetime.now()),
            )
        return path

    def get_last_result(self, conversation_id: str):
        with self._write_lock:
            row = self._conn.execute(
                "SELECT sql, result_path FROM last_results WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row is None:
                return None
            sql, path = row[0], row[1]
            if not path:
                return None
            try:
                import pyarrow.parquet as pq
                table = pq.read_table(path)
                return table.to_pandas(), sql
            except Exception:
                return None

    def delete_last_result(self, conversation_id: str):
        with self._write_lock:
            self._unlink_last_result_parquet(conversation_id)
            self._conn.execute(
                "DELETE FROM last_results WHERE conversation_id = ?", (conversation_id,)
            )

    def _unlink_last_result_parquet(self, conversation_id: str):
        """Unlink the Parquet file on disk for a conversation's last result."""
        row = self._conn.execute(
            "SELECT result_path FROM last_results WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row and row[0]:
            try:
                Path(row[0]).unlink(missing_ok=True)
            except Exception:
                pass

    # --- Saved Queries ---

    def add_saved_query(
        self,
        query_id: str,
        conversation_id: str | None,
        name: str,
        sql: str,
        connection: str | None = None,
        tags: str | None = None,
    ):
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO saved_queries (id, conversation_id, name, sql, connection, tags, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (query_id, conversation_id, name, sql, connection, tags, datetime.now()),
            )

    def list_saved_queries(
        self, conversation_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self._write_lock:
            if conversation_id:
                rows = self._conn.execute(
                    "SELECT id, conversation_id, name, sql, connection, tags, created_at "
                    "FROM saved_queries WHERE conversation_id = ? ORDER BY created_at DESC LIMIT ?",
                    (conversation_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, conversation_id, name, sql, connection, tags, created_at "
                    "FROM saved_queries ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            cols = ["id", "conversation_id", "name", "sql", "connection", "tags", "created_at"]
            return [dict(zip(cols, r)) for r in rows]

    def delete_saved_query(self, query_id: str):
        with self._write_lock:
            self._conn.execute(
                "DELETE FROM saved_queries WHERE id = ?", (query_id,)
            )

    # --- Job Config CRUD ---

    def save_job_config(
        self,
        job_id: str,
        name: str,
        job_type: str,
        schedule: str | None = None,
        connection_name: str | None = None,
        sql: str | None = None,
        target_table: str | None = None,
        rest_url: str | None = None,
    ):
        with self._write_lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO job_configs (id, name, job_type, schedule, connection_name, sql, target_table, rest_url) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, name, job_type, schedule, connection_name, sql, target_table, rest_url),
            )

    def list_job_configs(self) -> list[dict[str, Any]]:
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, name, job_type, schedule, connection_name, sql, target_table, rest_url, enabled, created_at "
                "FROM job_configs ORDER BY name"
            ).fetchall()
            cols = ["id", "name", "job_type", "schedule", "connection_name",
                    "sql", "target_table", "rest_url", "enabled", "created_at"]
            return [dict(zip(cols, r)) for r in rows]

    def delete_job_config(self, job_id: str):
        with self._write_lock:
            self._conn.execute(
                "DELETE FROM job_configs WHERE id = ?", (job_id,)
            )

    # --- Job Run History ---

    def record_job_run(
        self,
        run_id: str,
        job_id: str,
        job_name: str,
        *,
        success: bool,
        error: str | None = None,
        rows: int = 0,
        duration_ms: int = 0,
        retry_count: int = 0,
    ):
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO job_runs (id, job_id, job_name, success, error, rows, duration_ms, retry_count, ran_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, now())",
                (run_id, job_id, job_name, success, error, rows, duration_ms, retry_count),
            )

    def list_job_runs(self, job_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._write_lock:
            if job_id:
                rows = self._conn.execute(
                    "SELECT id, job_id, job_name, success, error, rows, duration_ms, retry_count, ran_at "
                    "FROM job_runs WHERE job_id = ? ORDER BY ran_at DESC LIMIT ?",
                    (job_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, job_id, job_name, success, error, rows, duration_ms, retry_count, ran_at "
                    "FROM job_runs ORDER BY ran_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            cols = ["id", "job_id", "job_name", "success", "error",
                    "rows", "duration_ms", "retry_count", "ran_at"]
            return [dict(zip(cols, r)) for r in rows]

    def count_recent_job_failures(self, job_id: str, minutes: int = 60) -> int:
        with self._write_lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM job_runs WHERE job_id = ? AND success = false "
                "AND ran_at > now() - INTERVAL (?) MINUTE",
                (job_id, minutes),
            ).fetchone()[0]

    # --- LLM Model CRUD ---

    def add_llm_model(self, m: LLMModel):
        stored_in_keyring = set_credential(m.id, m.api_key)
        db_key = "" if stored_in_keyring else (m.api_key or "")
        with self._write_lock:
            try:
                self._conn.execute(
                    "INSERT INTO llm_models (id, name, provider_type, api_key, base_url, model, temperature, max_tokens, is_active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (m.id, m.name, m.provider_type, db_key, m.base_url,
                     m.model, m.temperature, m.max_tokens, m.is_active, m.created_at),
                )
            except duckdb.ConstraintException:
                existing = next((x for x in self.list_llm_models() if x.name == m.name), None)
                keep_active = existing.is_active if existing else m.is_active
                self._conn.execute(
                    "UPDATE llm_models SET provider_type=?, api_key=?, base_url=?, model=?, temperature=?, max_tokens=?, is_active=? WHERE name=?",
                    (m.provider_type, db_key, m.base_url, m.model,
                     m.temperature, m.max_tokens, keep_active, m.name),
                )

    def update_llm_model(self, m: LLMModel):
        existing = self.get_llm_model(m.id)
        keep_active = existing.is_active if existing else m.is_active
        stored_in_keyring = False
        if m.api_key:
            stored_in_keyring = set_credential(m.id, m.api_key)
        db_key = "" if stored_in_keyring else (m.api_key or "")
        with self._write_lock:
            self._conn.execute(
                "UPDATE llm_models SET name=?, provider_type=?, api_key=?, base_url=?, model=?, temperature=?, max_tokens=?, is_active=? WHERE id=?",
                (m.name, m.provider_type, db_key, m.base_url, m.model,
                 m.temperature, m.max_tokens, keep_active, m.id),
            )

    def get_llm_model(self, model_id: str) -> LLMModel | None:
        with self._write_lock:
            row = self._conn.execute(
                "SELECT id, name, provider_type, api_key, base_url, model, temperature, max_tokens, is_active, created_at, last_used_at "
                "FROM llm_models WHERE id = ?",
                (model_id,),
            ).fetchone()
            if row is None:
                return None
            return self._row_to_llm_model(row)

    def list_llm_models(self) -> list[LLMModel]:
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, name, provider_type, api_key, base_url, model, temperature, max_tokens, is_active, created_at, last_used_at "
                "FROM llm_models ORDER BY is_active DESC, name ASC"
            ).fetchall()
            return [self._row_to_llm_model(r) for r in rows]

    def get_active_llm_model(self) -> LLMModel | None:
        with self._write_lock:
            row = self._conn.execute(
                "SELECT id, name, provider_type, api_key, base_url, model, temperature, max_tokens, is_active, created_at, last_used_at "
                "FROM llm_models WHERE is_active = true "
                "ORDER BY last_used_at DESC NULLS LAST LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            return self._row_to_llm_model(row)

    def set_active_llm_model(self, model_id: str):
        with self._write_lock:
            self._conn.execute("UPDATE llm_models SET is_active = false")
            self._conn.execute(
                "UPDATE llm_models SET is_active = true, last_used_at = now() WHERE id = ?",
                (model_id,),
            )

    def touch_llm_model(self, model_id: str) -> None:
        """Stamp last_used_at to 'now' without changing is_active.
        Call on actual model use (not just selection)."""
        with self._write_lock:
            self._conn.execute(
                "UPDATE llm_models SET last_used_at = now() WHERE id = ?", (model_id,)
            )

    def duplicate_llm_model(self, model_id: str, new_name: str) -> LLMModel | None:
        src = self.get_llm_model(model_id)
        if src is None:
            return None
        dup = LLMModel(
            name=new_name,
            provider_type=src.provider_type,
            api_key=src.api_key,
            base_url=src.base_url,
            model=src.model,
            temperature=src.temperature,
            max_tokens=src.max_tokens,
            is_active=False,
        )
        self.add_llm_model(dup)
        return dup

    def delete_llm_model(self, model_id: str):
        delete_credential(model_id)
        with self._write_lock:
            self._conn.execute(
                "DELETE FROM llm_models WHERE id = ?", (model_id,)
            )

    def _row_to_llm_model(self, row) -> LLMModel:
        model_id = row[0]
        db_key = row[3]
        kr_key = get_credential(model_id)
        api_key = kr_key if kr_key else db_key

        return LLMModel(
            id=model_id,
            name=row[1],
            provider_type=row[2],
            api_key=api_key,
            base_url=row[4],
            model=row[5],
            temperature=row[6] or 0.3,
            max_tokens=row[7] or 4096,
            is_active=bool(row[8]),
            created_at=row[9],
            last_used_at=row[10],
        )

    # --- PlatformConnection CRUD (Salesforce, HubSpot, Zendesk, ...) ---

    def save_platform_connection(self, conn: PlatformConnection, token: str | None = None) -> PlatformConnection:
        """Persist a PlatformConnection. If `token` is provided, also store it
        in the OS keyring under a freshly assigned `secret_key` (id-based).

        Returns the saved model (with `secret_key` populated).
        """
        if token:
            # Assign secret_key = platform_name/id so each conn has its own keyring entry
            secret_key = f"platforms/{conn.platform}/{conn.id}"
            if not _platform_keyring_set(secret_key, token):
                # Fall back to storing in extra["token"] so the connection still works
                # (headless / keyring-unavailable environments).
                conn.extra = dict(conn.extra)
                conn.extra["token"] = token
                secret_key = ""
            conn.secret_key = secret_key
        with self._write_lock:
            extra_json = _json_dumps(conn.extra)
            try:
                self._conn.execute(
                    "INSERT INTO platform_connections (id, name, platform, instance_url, "
                    "api_version, auth_kind, extra, created_at, updated_at, secret_key) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (conn.id, conn.name, conn.platform, conn.instance_url,
                     conn.api_version, conn.auth_kind, extra_json,
                     conn.created_at, conn.updated_at, conn.secret_key),
                )
            except duckdb.ConstraintException:
                # Name conflict — update in place; preserve secret_key unless caller passed a new token
                existing = self._get_platform_by_name(conn.name)
                if existing is None:
                    raise
                if not token and not conn.extra.get("token"):
                    # No new token provided — keep existing secret_key
                    conn.secret_key = existing.secret_key
                self._conn.execute(
                    "UPDATE platform_connections SET platform=?, instance_url=?, api_version=?, "
                    "auth_kind=?, extra=?, updated_at=?, secret_key=? WHERE name=?",
                    (conn.platform, conn.instance_url, conn.api_version,
                     conn.auth_kind, extra_json, conn.updated_at, conn.secret_key, conn.name),
                )
        return conn

    def get_platform_connection(self, name: str) -> PlatformConnection | None:
        with self._write_lock:
            return self._get_platform_by_name(name)

    def _get_platform_by_name(self, name: str) -> PlatformConnection | None:
        row = self._conn.execute(
            "SELECT id, name, platform, instance_url, api_version, auth_kind, extra, "
            "created_at, updated_at, secret_key FROM platform_connections WHERE name = ?",
            (name,),
        ).fetchone()
        if row is None:
            return None
        return PlatformConnection(
            id=row[0], name=row[1], platform=row[2],
            instance_url=row[3], api_version=row[4],
            auth_kind=row[5], extra=_json_loads(row[6]) or {},
            created_at=row[7], updated_at=row[8],
            secret_key=row[9] or "",
        )

    def get_platform_connection_by_id(self, conn_id: str) -> PlatformConnection | None:
        with self._write_lock:
            row = self._conn.execute(
                "SELECT id, name, platform, instance_url, api_version, auth_kind, extra, "
                "created_at, updated_at, secret_key FROM platform_connections WHERE id = ?",
                (conn_id,),
            ).fetchone()
            if row is None:
                return None
            return PlatformConnection(
                id=row[0], name=row[1], platform=row[2],
                instance_url=row[3], api_version=row[4],
                auth_kind=row[5], extra=_json_loads(row[6]) or {},
                created_at=row[7], updated_at=row[8],
                secret_key=row[9] or "",
            )

    def list_platform_connections(self) -> list[PlatformConnection]:
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, name, platform, instance_url, api_version, auth_kind, extra, "
                "created_at, updated_at, secret_key FROM platform_connections ORDER BY platform, name"
            ).fetchall()
            return [
                PlatformConnection(
                    id=r[0], name=r[1], platform=r[2],
                    instance_url=r[3], api_version=r[4],
                    auth_kind=r[5], extra=_json_loads(r[6]) or {},
                    created_at=r[7], updated_at=r[8],
                    secret_key=r[9] or "",
                )
                for r in rows
            ]

    def delete_platform_connection(self, conn_id: str) -> bool:
        """Delete by id; also clears the keyring entry."""
        with self._write_lock:
            row = self._conn.execute(
                "SELECT secret_key FROM platform_connections WHERE id = ?", (conn_id,)
            ).fetchone()
            if row is None:
                return False
            secret_key = row[0] or ""
            self._conn.execute(
                "DELETE FROM platform_connections WHERE id = ?", (conn_id,)
            )
        if secret_key:
            _platform_keyring_delete(secret_key)
        return True

    # --- Plugin access settings (global enable/disable) ---

    def get_plugin_settings(self) -> dict[str, bool]:
        """Return all plugin enable/disable settings as {name: enabled}.

        Missing rows (new plugins) are not represented — callers fall back
        to the in-memory default (enabled).
        """
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT name, enabled FROM plugin_settings"
            ).fetchall()
            return {r[0]: bool(r[1]) for r in rows}

    def set_plugin_enabled(self, name: str, enabled: bool) -> None:
        """Upsert: set the global enabled/disabled state of a plugin."""
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO plugin_settings (name, enabled, updated_at) "
                "VALUES (?, ?, now()) "
                "ON CONFLICT (name) DO UPDATE SET enabled = excluded.enabled, "
                "updated_at = now()",
                (name, bool(enabled)),
            )

    def reset_plugin_settings(self) -> None:
        """Clear all stored settings (every plugin reverts to default-on)."""
        with self._write_lock:
            self._conn.execute("DELETE FROM plugin_settings")

    # --- Plugin Approval Decisions ---

    def log_plugin_decision(
        self,
        conversation_id: str | None,
        plugin_name: str,
        decision: str,
        always_allow: bool = False,
    ) -> None:
        """Record an approve/reject decision for a supervised plugin call."""
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO plugin_approval_decisions "
                "(id, conversation_id, plugin_name, decision, always_allow, created_at) "
                "VALUES (?, ?, ?, ?, ?, now())",
                (str(uuid.uuid4()), conversation_id, plugin_name, decision, bool(always_allow)),
            )

    def get_always_allowed_plugins(self, conversation_id: str | None) -> dict[str, bool]:
        """Return ``{plugin_name: True}`` for plugins the user marked as always-allowed.

        The most recent decision wins; we aggregate by max-always-allow per
        plugin so a later "approve with always" promotes a previous reject.
        """
        if not conversation_id:
            return {}
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT plugin_name, MAX(CAST(always_allow AS INT)) "
                "FROM plugin_approval_decisions WHERE conversation_id = ? "
                "GROUP BY plugin_name",
                (conversation_id,),
            ).fetchall()
        return {name: bool(flag) for name, flag in rows if flag}

    def get_recent_plugin_decisions(self, conversation_id: str, limit: int = 25) -> list[dict]:
        """Return the most recent approve/reject decisions for the conversation."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, plugin_name, decision, always_allow, created_at "
                "FROM plugin_approval_decisions WHERE conversation_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        cols = ["id", "plugin_name", "decision", "always_allow", "created_at"]
        return [dict(zip(cols, r)) for r in rows]

    def close(self):
        self._conn.close()

    # --- Conversation Export ---

    def export_conversation(self, conv_id: str) -> dict[str, Any]:
        conv = self.get_conversation(conv_id)
        if conv is None:
            return {"error": "Conversation not found"}
        messages = self.get_messages(conv_id)
        history = self.list_query_history(conv_id)
        last = self.get_last_result(conv_id)
        charts = self.list_charts(conv_id)
        return {
            "version": 1,
            "exported_at": datetime.now().isoformat(),
            "conversation": conv.model_dump(mode="json"),
            "messages": [m.model_dump(mode="json") for m in messages],
            "query_history": history,
            "last_result": {
                "sql": last[1] if last else None,
                "columns": list(last[0].columns) if last else None,
                "row_count": len(last[0]) if last else 0,
                "preview": last[0].head(20).to_dict(orient="records") if last else None,
            },
            "charts": [c.model_dump() for c in charts],
        }

    # --- Settings Backup / Restore ---

    def export_settings(self, include_api_keys: bool = False) -> dict[str, Any]:
        connections = []
        for c in self.list_connections():
            if c.name == "_local":
                continue
            connections.append({
                "name": c.name, "dialect": c.dialect,
                "connection_string": c.connection_string, "is_active": c.is_active,
            })
        models = []
        for m in self.list_llm_models():
            api_key = m.api_key if include_api_keys else ""
            models.append({
                "name": m.name, "provider_type": m.provider_type,
                "api_key": api_key, "base_url": m.base_url,
                "model": m.model, "temperature": m.temperature,
                "max_tokens": m.max_tokens, "is_active": m.is_active,
            })
        return {
            "version": 1,
            "exported_at": datetime.now().isoformat(),
            "connections": connections,
            "models": models,
        }

    def import_settings(
        self, data: dict[str, Any], *, skip_existing: bool = True
    ) -> tuple[int, int]:
        """Import connections and models from a backup dict. Returns (connections_added, models_added)."""
        conn_count = 0
        model_count = 0
        existing_conns = {c.name: c for c in self.list_connections()}
        existing_models = {m.name: m for m in self.list_llm_models()}

        for c in data.get("connections", []):
            name = c.get("name")
            if not name or name == "_local":
                continue
            if skip_existing and name in existing_conns:
                continue
            conn = Connection(
                name=name,
                dialect=c.get("dialect", "duckdb"),
                connection_string=c.get("connection_string", ""),
                is_active=c.get("is_active", True),
            )
            self.add_connection(conn)
            conn_count += 1

        for m in data.get("models", []):
            name = m.get("name")
            if not name:
                continue
            if skip_existing and name in existing_models:
                continue
            model = LLMModel(
                name=name,
                provider_type=m.get("provider_type", "openai_compatible"),
                api_key=m.get("api_key") or "",
                base_url=m.get("base_url"),
                model=m.get("model", ""),
                temperature=m.get("temperature", 0.3),
                max_tokens=m.get("max_tokens", 4096),
                is_active=m.get("is_active", False),
            )
            self.add_llm_model(model)
            model_count += 1

        return conn_count, model_count

    # --- Query Audit Log ---

    def log_query(
        self,
        connection: str,
        sql: str,
        conversation_id: str | None = None,
        source: str = "interactive",
        row_count: int = 0,
        duration_ms: int = 0,
        success: bool = True,
        error: str | None = None,
    ):
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO query_audit (id, conversation_id, connection, sql, source, row_count, duration_ms, success, error, ran_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), conversation_id, connection, sql, source,
                 row_count, duration_ms, success, error, datetime.now()),
            )

    def list_query_audit(
        self, limit: int = 100, connection: str | None = None
    ) -> list[dict[str, Any]]:
        with self._write_lock:
            if connection:
                rows = self._conn.execute(
                    "SELECT id, conversation_id, connection, sql, source, row_count, duration_ms, success, error, ran_at "
                    "FROM query_audit WHERE connection = ? ORDER BY ran_at DESC LIMIT ?",
                    (connection, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, conversation_id, connection, sql, source, row_count, duration_ms, success, error, ran_at "
                    "FROM query_audit ORDER BY ran_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            cols = ["id", "conversation_id", "connection", "sql", "source",
                    "row_count", "duration_ms", "success", "error", "ran_at"]
            return [dict(zip(cols, r)) for r in rows]

    def clear_query_audit(self):
        with self._write_lock:
            self._conn.execute("DELETE FROM query_audit")
