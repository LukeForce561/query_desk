from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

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
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)


class Message(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    conversation_id: str
    role: MessageRole
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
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
