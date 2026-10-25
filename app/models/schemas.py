"""Pydantic request/response models. Every response is typed so nothing extra leaks out."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.security import ID_PATTERN, TASK_ASSIGNEE_MAX, TASK_DETAILS_MAX, TASK_TITLE_MAX, clean_text

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
DocumentId = Annotated[str, StringConstraints(pattern=ID_PATTERN)]


class RequestModel(BaseModel):
    """Request bodies refuse unknown fields, so a typo such as document_id fails loudly."""

    model_config = ConfigDict(extra="forbid")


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


class SetProviderIn(RequestModel):
    provider: Literal["groq", "ollama"]


# Workspaces


class WorkspaceIn(RequestModel):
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
    ocr_pages: int = 0  # pages read with OCR; their highlights come from the OCR line boxes
    created_at: str
    summary: str | None = None
    questions: list[str] = []
    summary_status: Literal["pending", "ready", "failed", "skipped"]


class DocumentList(BaseModel):
    documents: list[DocumentOut]


class UrlIn(RequestModel):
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


class ConversationIn(RequestModel):
    title: Title | None = None


class ConversationRename(RequestModel):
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


class FeedbackIn(RequestModel):
    rating: Literal["up", "down"] | None


class FeedbackOut(BaseModel):
    message_id: int
    rating: Literal["up", "down"] | None


class MessageIn(RequestModel):
    query: str = Field(..., max_length=4000)
    document_ids: list[DocumentId] | None = Field(default=None, max_length=500)


# Tasks

TASK_FOCUS_MAX = 300
MAX_REVIEW_ITEMS = 2000  # as many as a workspace can hold, so "Discard all" always works
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _text(limit: int, *, required: bool = False, multiline: bool = False):
    """A str type that is cleaned (see security.clean_text), then checked for length."""

    def check(value: str) -> str:
        text = clean_text(value, multiline=multiline)
        if required and not text:
            raise ValueError("must not be empty")
        if len(text) > limit:
            raise ValueError(f"must be at most {limit} characters")
        return text

    # The raw cap stops oversized input before any work is done on it.
    return Annotated[str, StringConstraints(max_length=limit * 4), AfterValidator(check)]


def _iso_date(value: str) -> str:
    if not _ISO_DATE.match(value):
        raise ValueError("must be a date written as YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("is not a real date") from exc
    return value


TaskTitle = _text(TASK_TITLE_MAX, required=True)
TaskDetails = _text(TASK_DETAILS_MAX, multiline=True)
Assignee = _text(TASK_ASSIGNEE_MAX)
DueDate = Annotated[str, StringConstraints(max_length=10), AfterValidator(_iso_date)]
Focus = _text(TASK_FOCUS_MAX)
TaskIdStr = Annotated[str, StringConstraints(pattern=ID_PATTERN)]
OpenStatus = Literal["todo", "doing", "done"]


class TaskCreate(RequestModel):
    title: TaskTitle
    details: TaskDetails = ""
    assignee: Assignee = ""
    due_date: DueDate | None = None
    status: OpenStatus = "todo"


class TaskUpdate(RequestModel):
    """Only the fields sent are changed; due_date may be null to clear it."""

    title: TaskTitle | None = None
    details: TaskDetails | None = None
    assignee: Assignee | None = None
    due_date: DueDate | None = None
    status: OpenStatus | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> "TaskUpdate":
        for name in ("title", "details", "assignee", "status"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        return self


class TaskEdit(RequestModel):
    """A draft as approved: its id, with every field as the reviewer left it.

    All fields are required (due_date may be null), so leaving one out can't erase it.
    """

    id: TaskIdStr
    title: TaskTitle
    details: TaskDetails
    assignee: Assignee
    due_date: DueDate | None


class ReviewIn(RequestModel):
    approve: list[TaskEdit] = Field(default_factory=list, max_length=MAX_REVIEW_ITEMS)
    discard: list[TaskIdStr] = Field(default_factory=list, max_length=MAX_REVIEW_ITEMS)


class DraftIn(RequestModel):
    """`focus` drafts from the passages that match it; `start` continues a long document."""

    focus: Focus | None = None
    start: int = Field(default=0, ge=0, le=1_000_000)  # the passage to read from (next_start)


class TaskSourceOut(BaseModel):
    document_id: str
    filename: str
    kind: str
    page: int | None = None
    chunk_index: int


class TaskOut(BaseModel):
    id: str
    workspace_id: str
    title: str
    details: str
    assignee: str
    due_date: str | None = None
    status: Literal["draft", "todo", "doing", "done"]
    source: TaskSourceOut | None = None
    excerpt: str = ""  # the sentence of the cited passage the task came from
    flagged: bool = False  # that sentence speaks to an AI: a possible prompt injection
    created_at: str
    updated_at: str


class TaskList(BaseModel):
    tasks: list[TaskOut]


class DraftOut(BaseModel):
    tasks: list[TaskOut]  # the new drafts
    passages: int  # passages the model read
    partial: bool  # the document goes on after what was read
    next_start: int | None = None  # pass as `start` to draft the next part
    last_page: int | None = None  # page of the last passage read, for PDFs
    capped: bool = False  # the model listed more tasks than one draft keeps
    truncated: bool = False  # the reply was cut off; the complete tasks were kept
    skipped: int = 0  # tasks left out because they repeat ones already drafted or on the board
    waiting: int = 0  # this document's drafts now waiting for review
    instructions_found: bool = False  # a passage read speaks to an AI (see TaskOut.flagged)
