from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class MessageRole(str, Enum):
    user = "user"
    assistant = "assistant"
    tool = "tool"


class ToolCall(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    result_summary: str | None = None


class Conversation(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str = "New Conversation"
    model_used: str | None = None
    folder: str | None = None
    tags: str | None = None  # comma-separated
    pinned: bool = False
    archived: bool = False
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)


class Message(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    conversation_id: str
    role: MessageRole
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    created_at: datetime = Field(default_factory=datetime.now)


class Connection(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    dialect: str
    connection_string: str
    is_active: bool = True
    schema_snapshot: Any = None
    last_connected_at: datetime | None = None


class ChartGallery(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    conversation_id: str
    title: str | None = None
    plotly_json: str | None = None
    source_sql: str | None = None
    widget_type: Literal["chart", "kpi", "table_summary"] = "chart"
    grid_col_span: int = 6
    row_order: int = 0
    metric_value: str | None = None
    metric_delta: str | None = None
    created_at: datetime = Field(default_factory=datetime.now)



class DBConnectionConfig(BaseModel):
    name: str
    dialect: str
    connection_string: str


class LLMProviderConfig(BaseModel):
    provider_type: str = "ollama"
    api_key: str | None = None
    base_url: str | None = None
    model: str = "llama3.2"
    temperature: float = 0.3
    max_tokens: int = 4096  # task ⑦ fix 6: matches LLMModel/db.py registry default


class LLMModel(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    provider_type: str = "ollama"
    api_key: str | None = None
    base_url: str | None = None
    model: str = ""
    temperature: float = 0.3
    max_tokens: int = 4096
    is_active: bool = False
    created_at: datetime = Field(default_factory=datetime.now)
    last_used_at: datetime | None = None


class JobConfig(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    job_type: str
    schedule: str
    connection_name: str | None = None
    sql: str | None = None
    target_table: str | None = None
    rest_url: str | None = None
    enabled: bool = True


class PlatformConnection(BaseModel):
    """A registered connection to a non-SQL platform (Salesforce, HubSpot, etc.).

    Tokens are stored in the OS keyring under `secret_key` and never persisted
    in DuckDB. `extra` holds platform-specific config (e.g. Zendesk subdomain).

    For OAuth connections (Phase 2): `oauth_client_id` and `oauth_client_secret`
    live in `extra` (the secret kept in keyring via `secret_key`); `extra` also
    holds `oauth_refresh_token`, `oauth_access_token_expires_at`,
    `oauth_scopes`, and `oauth_instance_url` (Salesforce returns the instance
    URL as part of the token-exchange response).
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str                                  # user-chosen, unique
    platform: str                              # "salesforce" | "hubspot" | "zendesk" | ...
    instance_url: str | None = None            # Salesforce: https://myorg.my.salesforce.com
    api_version: str | None = None             # e.g. "v60.0"
    auth_kind: Literal[
        "access_token", "api_key", "bearer", "basic", "oauth2"
    ] = "access_token"
    extra: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
    secret_key: str = ""                       # keyring key (set on save)
