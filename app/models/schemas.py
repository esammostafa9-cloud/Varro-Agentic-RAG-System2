"""Pydantic request/response models. Every response is typed so nothing extra leaks out."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.security import ID_PATTERN

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
DocumentId = Annotated[str, StringConstraints(pattern=ID_PATTERN)]


# Health and models


class LLMInfo(BaseModel):
    provider: str
    model: str
    configured: bool


class HealthOut(BaseModel):
    status: str
    version: str
    environment: str
    llm: LLMInfo
    embedding_model: str
    max_upload_mb: int


class ProviderOut(BaseModel):
    id: str
    label: str
    model: str
    available: bool
    reason: str


class ModelsOut(BaseModel):
    active: str
    providers: list[ProviderOut]


class SetProviderIn(BaseModel):
    provider: Literal["groq", "ollama"]


# Workspaces


class WorkspaceIn(BaseModel):
    name: Name


class WorkspaceOut(BaseModel):
    id: str
    name: str
    created_at: str
    document_count: int


class WorkspaceList(BaseModel):
    workspaces: list[WorkspaceOut]


# Documents


class DocumentOut(BaseModel):
    id: str
    workspace_id: str
    filename: str
    kind: Literal["pdf", "docx", "txt", "md", "url"]
    source_url: str | None = None
    page_count: int | None = None
    chunk_count: int
    size_bytes: int
    created_at: str
    summary: str | None = None
    questions: list[str] = []
    summary_status: Literal["pending", "ready", "failed", "skipped"]


class DocumentList(BaseModel):
    documents: list[DocumentOut]


class UrlIn(BaseModel):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=2000)]


class HighlightOut(BaseModel):
    x: float
    y: float
    w: float
    h: float


class ChunkOut(BaseModel):
    document_id: str
    chunk_index: int
    page: int | None
    text: str
    highlights: list[HighlightOut]


# Conversations


class ConversationIn(BaseModel):
    title: Title | None = None


class ConversationRename(BaseModel):
    title: Title


class ConversationOut(BaseModel):
    id: str
    workspace_id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int


class ConversationList(BaseModel):
    conversations: list[ConversationOut]


class SourceOut(BaseModel):
    n: int
    document_id: str
    filename: str
    kind: str
    page: int | None = None
    chunk_index: int
    snippet: str
    cited: bool = False


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    sources: list[SourceOut]
    feedback: Literal["up", "down"] | None = None
    created_at: str


class MessageList(BaseModel):
    messages: list[MessageOut]


class FeedbackIn(BaseModel):
    rating: Literal["up", "down"] | None


class FeedbackOut(BaseModel):
    message_id: int
    rating: Literal["up", "down"] | None


class MessageIn(BaseModel):
    query: str = Field(..., max_length=4000)
    document_ids: list[DocumentId] | None = Field(default=None, max_length=500)
