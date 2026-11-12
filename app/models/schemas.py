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


ProviderId = Literal["groq", "ollama"]


class ProviderOut(BaseModel):
    id: str
    label: str
    model: str
    available: bool
    reason: str
    planned: bool = False  # listed so people know it is coming, not usable yet
    # Never the key itself: whether there is one, where it came from, and its last characters.
    has_key: bool = False
    key_source: Literal["saved", "environment"] | None = None
    key_hint: str | None = None
    base_url: str | None = None  # None for Groq, whose address is fixed


class ModelsOut(BaseModel):
    active: str  # the default an admin chose
    providers: list[ProviderOut]
    mine: str | None = None  # the person asking's own choice, when they made one
    choosable: bool = True  # people may choose their own (an admin can turn this off)
    answering: str | None = None  # what answers them now: their choice while it works, else the default


class MyModelIn(RequestModel):
    provider: ProviderId | None = None  # null goes back to the default


class SetProviderIn(RequestModel):
    provider: ProviderId


ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProviderIn(RequestModel):
    """Fields left out keep their current value. The key is write-only."""

    api_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=500)] | None = (
        None
    )
    model: ModelName | None = None
    base_url: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=300)] | None
    ) = None
    activate: bool = False


class ProviderModelsOut(BaseModel):
    models: list[str]


class RuntimeSettingsOut(BaseModel):
    retrieval_mode: str
    retrieval_k: int
    rerank: bool
    query_planning: bool
    research: bool
    history_turns: int
    llm_temperature: float
    auto_summaries: bool
    people_choose_models: bool


class IngestionSettingsOut(BaseModel):
    embedding_model: str
    chunk_size: int
    chunk_overlap: int
    max_upload_mb: int
    ocr_available: bool
    max_ocr_pages: int


class SettingsOut(BaseModel):
    """How the server is configured, for the settings page. Never carries a secret: the API key
    and the password are reported only as present or not."""

    version: str
    environment: str
    password_protected: bool
    rerank_model: str
    runtime: RuntimeSettingsOut  # changeable from the settings page
    defaults: RuntimeSettingsOut  # what the environment sets, for "Reset to defaults"
    ingestion: IngestionSettingsOut


# Workspaces


class WorkspaceIn(RequestModel):
    name: Name


class WorkspaceOut(BaseModel):
    id: str
    name: str
    created_at: str
    document_count: int
    # What the person asking may do here: admin, manager, member or viewer (see access).
    role: Literal["admin", "manager", "member", "viewer"] | None = None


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
    # Read in the background: queued, processing, then ready (searchable) or failed (with why).
    origin: Literal["upload", "note"] = "upload"  # a note is one the agent wrote and a person saved
    can_remove: bool = True  # the person asking may remove it (managers, or whoever added it)
    replaces: str | None = None  # being read as the new version of this document
    status: Literal["queued", "processing", "ready", "failed"] = "ready"
    progress: str = ""
    error: str | None = None


class DocumentProgressOut(BaseModel):
    id: str
    status: Literal["queued", "processing", "ready", "failed"]
    progress: str = ""
    error: str | None = None
    summary_status: Literal["pending", "ready", "failed", "skipped"]


class DocumentProgressList(BaseModel):
    documents: list[DocumentProgressOut]


class DocumentList(BaseModel):
    documents: list[DocumentOut]


class CitedPassageOut(BaseModel):
    chunk_index: int
    page: int | None
    count: int
    snippet: str


class DocumentUsageOut(BaseModel):
    document_id: str
    citations: int  # cited passages across all saved answers
    answers: int  # answers that cite the document at least once
    last_cited_at: str | None
    open_tasks: int
    drafts: int
    top_passages: list[CitedPassageOut]


class GraphNodeOut(BaseModel):
    id: str  # "d:", "c:", "t:" or "p:" and the item's id ("p:agent" for the Varro agent)
    kind: Literal["document", "note", "conversation", "task", "person"]
    ref: str
    label: str
    doc_kind: str | None = None
    status: str | None = None


class GraphEdgeOut(BaseModel):
    source: str
    target: str
    kind: Literal["cited", "task", "related", "drafted", "assigned", "similar", "source"]
    weight: float


class GraphOut(BaseModel):
    nodes: list[GraphNodeOut]
    edges: list[GraphEdgeOut]
    documents_shown: int = 0  # at most graph.MAX_DOCUMENTS, the newest
    documents_total: int = 0  # every document that has been read


class DocumentUsageList(BaseModel):
    documents: list[DocumentUsageOut]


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
    flagged: bool = False  # the passage speaks to an AI: a possible prompt injection


class ProposalSourceOut(BaseModel):
    document_id: str
    chunk_index: int | None = None
    page: int | None = None


class ProposalOut(BaseModel):
    """A change the assistant proposed. Nothing happened until the person applied it."""

    id: str
    message_id: int | None = None
    kind: Literal["create_task", "update_task", "save_note", "add_steps", "comment"]
    task_id: str | None = None
    current_title: str | None = None  # for an update: the task's title when it was proposed
    changes: dict  # the task's fields (title, details, assignee, due_date, status)
    assignee_known: bool = True  # the assignee is someone who works in the workspace
    source: ProposalSourceOut | None = None
    excerpt: str = ""
    flagged: bool = False  # its passage speaks to an AI: a possible prompt injection
    status: Literal["pending", "applied", "dismissed", "failed"]
    result_task_id: str | None = None


class AnswerUsage(BaseModel):
    calls: int
    input_tokens: int
    output_tokens: int


class UsageDay(AnswerUsage):
    day: str


class UsageModel(AnswerUsage):
    provider: str
    model: str


class UsageOut(BaseModel):
    today: UsageDay
    days: list[UsageDay]
    models: list[UsageModel]


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    sources: list[SourceOut]
    feedback: Literal["up", "down"] | None = None
    usage: AnswerUsage | None = None  # the model calls and tokens behind an answer
    created_at: str
    proposals: list[ProposalOut] = []
    drafts: list["TaskOut"] = []  # tasks the agent put on the board in this answer


class MessageList(BaseModel):
    messages: list[MessageOut]


class FeedbackIn(RequestModel):
    rating: Literal["up", "down"] | None


class FeedbackOut(BaseModel):
    message_id: int
    rating: Literal["up", "down"] | None


AnswerStyle = Literal["concise", "balanced", "detailed"]
# Answers are in English only (docs/DECISIONS.md). Accepted from pages and clients that still send
# it; both values mean English.
AnswerLanguage = Literal["auto", "English"]


class MessageIn(RequestModel):
    """Which documents to search: `document_ids` (only these) or `exclude_document_ids` (all but
    these, shorter when a few are left out of thousands); neither means all."""

    query: str = Field(..., max_length=4000)
    document_ids: list[DocumentId] | None = Field(default=None, max_length=10_000)
    exclude_document_ids: list[DocumentId] | None = Field(default=None, max_length=10_000)
    # Chosen from a fixed list, never free text: it reaches the model's instructions.
    style: AnswerStyle = "balanced"
    language: AnswerLanguage = "auto"  # not used: answers are in English
    # Agent mode only: the task the question is about ("Ask about this task").
    task_id: Annotated[str, StringConstraints(pattern=ID_PATTERN)] | None = None

    @model_validator(mode="after")
    def _one_scope(self) -> "MessageIn":
        if self.document_ids and self.exclude_document_ids:
            raise ValueError("send document_ids or exclude_document_ids, not both")
        return self

    def scope(self):
        """The documents to search, as the search functions take them."""
        from app.rag.vectorstore import Excluding

        if self.exclude_document_ids:
            return Excluding(self.exclude_document_ids)
        return self.document_ids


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
# blocked: waiting on someone or something; review: done by the agent, to be checked.
OpenStatus = Literal["todo", "doing", "blocked", "review", "done"]
TaskStatus = Literal["draft", "todo", "doing", "blocked", "review", "done"]
WorkspaceRole = Literal["viewer", "member", "manager"]


NOTE_TITLE_MAX = 120
NOTE_CONTENT_MAX = 20_000
NoteTitle = _text(NOTE_TITLE_MAX, required=True)
NoteContent = _text(NOTE_CONTENT_MAX, multiline=True, required=True)


class NoteIn(RequestModel):
    """A note the agent wrote, to be saved as a document once a person agrees."""

    title: NoteTitle
    content: NoteContent


class TaskCreate(RequestModel):
    """`assignee_id` picks a person here; otherwise `assignee` is a name (matched to a person
    here when it is one)."""

    title: TaskTitle
    details: TaskDetails = ""
    assignee: Assignee = ""
    assignee_id: TaskIdStr | None = None
    due_date: DueDate | None = None
    status: OpenStatus = "todo"


class TaskUpdate(RequestModel):
    """Only the fields sent are changed; due_date may be null to clear it."""

    title: TaskTitle | None = None
    details: TaskDetails | None = None
    assignee: Assignee | None = None
    assignee_id: TaskIdStr | None = None  # null leaves the name to say who (or nobody)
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
    assignee_id: TaskIdStr | None = None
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
    assignee_id: str | None = None  # the person it is assigned to, when they have an account here
    due_date: str | None = None
    status: TaskStatus
    source: TaskSourceOut | None = None
    excerpt: str = ""  # the sentence of the cited passage the task came from
    flagged: bool = False  # that sentence speaks to an AI: a possible prompt injection
    origin: Literal["manual", "document", "agent"] = "manual"
    conversation_id: str | None = None  # the conversation the agent drafted it in
    message_id: int | None = None  # the answer it was drafted in
    created_by: str | None = None
    created_by_name: str | None = None
    approved_by_name: str | None = None
    approved_at: str | None = None
    can: Literal["all", "progress", "read"] = "read"  # what the person asking may change
    agent_assigned: bool = False  # given to the Varro agent, which can run it
    source_changed: bool = False  # a new version of its document says something else now
    new_excerpt: str = ""  # what it says now (empty when the passage is gone)
    created_at: str
    updated_at: str


class TaskList(BaseModel):
    tasks: list[TaskOut]


MessageOut.model_rebuild()  # it lists the agent's drafts, which are tasks (defined above)

COMMENT_MAX = 2000
STEP_MAX = 200
CommentText = _text(COMMENT_MAX, multiline=True, required=True)
StepText = _text(STEP_MAX, required=True)


class CommentIn(RequestModel):
    body: CommentText


class StepsIn(RequestModel):
    steps: list[StepText] = Field(min_length=1, max_length=20)


class StepUpdate(RequestModel):
    """Tick or untick a step, or reword it."""

    done: bool | None = None
    text: StepText | None = None

    @model_validator(mode="after")
    def _something(self) -> "StepUpdate":
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError("send done or text")
        return self


class StepOut(BaseModel):
    id: str
    text: str
    done: bool
    done_at: str | None = None
    done_by_name: str | None = None


class StepList(BaseModel):
    steps: list[StepOut]


class TaskEventOut(BaseModel):
    """Something that happened to a task. `body` is a comment's text; `detail` has fixed keys."""

    id: int
    kind: Literal["created", "approved", "assigned", "status", "edited", "comment", "steps", "source"]
    body: str = ""
    detail: dict
    at: str
    user_name: str | None = None


class TaskActivityOut(BaseModel):
    events: list[TaskEventOut]
    steps: list[StepOut]


class NotificationOut(BaseModel):
    id: int
    kind: Literal["assigned", "status", "comment", "source"]
    created_at: str
    read_at: str | None = None
    workspace_id: str
    workspace_name: str
    task_id: str | None = None
    task_title: str | None = None
    task_status: str | None = None
    actor_name: str | None = None


class NotificationList(BaseModel):
    notifications: list[NotificationOut]
    unread: int


class ReadIn(RequestModel):
    """Mark these notifications read; leave `ids` out to mark them all."""

    ids: list[Annotated[int, Field(ge=1, le=2**53)]] | None = Field(default=None, max_length=200)


class MyTaskOut(BaseModel):
    id: str
    workspace_id: str
    workspace_name: str
    title: str
    status: TaskStatus
    due_date: str | None = None
    updated_at: str
    created_by_name: str | None = None
    approved_by_name: str | None = None


class MyTaskList(BaseModel):
    tasks: list[MyTaskOut]


class RunOut(BaseModel):
    """What the agent did with a task it was given: the task as it is now, and its result."""

    task: TaskOut
    result: TaskEventOut


class PersonLoadOut(BaseModel):
    person: str
    open: int
    overdue: int
    waiting: int
    review: int
    done_this_week: int


class AttentionOut(BaseModel):
    id: str
    title: str
    status: TaskStatus
    due_date: str | None = None
    assignee: str
    updated_at: str


class OverviewOut(BaseModel):
    people: list[PersonLoadOut]
    attention: list[AttentionOut]  # waiting, needing review, or overdue
    open: int
    done: int


class InfoRequestIn(RequestModel):
    question: Annotated[str, StringConstraints(max_length=4000)]


class InfoRequestOut(BaseModel):
    id: str
    workspace_id: str
    question: str
    created_at: str
    resolved_at: str | None = None
    asked_by: str | None = None


class InfoRequestList(BaseModel):
    requests: list[InfoRequestOut]


class BriefOut(BaseModel):
    text: str | None = None  # None until written today
    date: str | None = None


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


# Accounts

Email = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
Password = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Role = Literal["admin", "member"]


class UserOut(BaseModel):
    id: str
    email: str
    name: str
    role: Role
    active: bool
    created_at: str
    last_login_at: str | None = None
    must_change_password: bool = False  # set by an admin: to be changed before anything else


class MeOut(BaseModel):
    team_mode: bool  # off: one person, no sign-in, no sign-out
    setup_required: bool
    user: UserOut | None = None


class SetupIn(RequestModel):
    name: Name
    email: Email
    password: Password
    setup_code: Annotated[str, StringConstraints(max_length=40)]  # shown in the server's console


class LoginIn(RequestModel):
    email: Email
    password: Password


class PasswordChangeIn(RequestModel):
    current_password: Password
    new_password: Password


class UserCreateIn(RequestModel):
    name: Name
    email: Email
    role: Role = "member"
    password: Password  # a first password the person changes after signing in


class UserUpdateIn(RequestModel):
    name: Name | None = None
    role: Role | None = None
    active: bool | None = None
    password: Password | None = None


class UserList(BaseModel):
    users: list[UserOut]


class MemberOut(BaseModel):
    id: str
    name: str
    email: str
    role: Role
    member: bool  # False for admins, who can open every workspace without being added
    workspace_role: Literal["admin", "manager", "member", "viewer"] | None = None


class MemberRoleIn(RequestModel):
    role: WorkspaceRole = "member"


class MemberList(BaseModel):
    members: list[MemberOut]


class AuditEntryOut(BaseModel):
    id: int
    at: str
    action: str
    target_type: str | None = None
    target_id: str | None = None
    detail: dict
    user_id: str | None = None
    user_name: str | None = None


class AuditList(BaseModel):
    entries: list[AuditEntryOut]
