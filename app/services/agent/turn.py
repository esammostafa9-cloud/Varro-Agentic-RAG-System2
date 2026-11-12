"""One agent turn: who it works for, what it may do, and what it has gathered so far."""

from dataclasses import dataclass, field

from app.config import settings
from app.errors import NotFoundError, ValidationError
from app.rag import llm
from app.security import check_english_question, clean_query, strip_invisible
from app.services import (
    access,
    accounts,
    chat,
    conversations,
    documents,
    preferences,
    task_activity,
    tasks,
    usage,
)

ROLE_NAMES = {"viewer": "a viewer", "member": "a member", "manager": "a manager", "admin": "an admin"}


@dataclass
class AgentTurn:
    conversation_id: str
    workspace_id: str
    user: dict
    role: str  # the person's role in the workspace (access.workspace_role)
    question: str
    history: list[tuple[str, str]]
    document_ids: list[str] | None
    provider: str | None = None  # the model that answers this person
    passages: list[chat.Passage] = field(default_factory=list)
    task_refs: dict[str, str] = field(default_factory=dict)  # "T3" -> task id
    doc_refs: dict[str, str] = field(default_factory=dict)  # "D2" -> document id
    proposals: list[dict] = field(default_factory=list)  # task changes and notes, applied by the person
    drafts: list[dict] = field(default_factory=list)  # tasks for the board, as drafts
    steps: list[dict] = field(default_factory=list)
    # Something read this turn (a passage, a summary, a task title, a name, an earlier answer)
    # speaks to an AI: everything the turn drafts or proposes is flagged.
    tainted: bool = False
    retried: bool = False  # the provider rejected a round once already
    # The provider kept rejecting tool rounds, so nothing was looked up: an answer now would
    # wrongly say the documents lack it.
    rejected: bool = False
    nudged: set[str] = field(default_factory=set)  # the follow-up rounds given (loop.think)
    focus: dict | None = None  # the task asked about ("Ask about this task"), with its steps
    # Working on a task it was given (runner.py): reading tools only, and never anyone's private
    # conversations, because the result is posted on the task for the workspace to see.
    run: bool = False
    graph: dict | None = None  # the workspace graph, built once per turn for follow_graph
    meter: usage.Meter = field(default_factory=usage.Meter)  # this turn's model calls and tokens

    @property
    def can_write(self) -> bool:
        """Members and up may draft and propose; viewers (and a run) only look things up."""
        return self.role in ("member", "manager", "admin") and not self.run

    @property
    def manages(self) -> bool:
        """Managers (and admins) may assign tasks to other people."""
        return self.role in ("manager", "admin")

    @property
    def queued(self) -> int:
        return len(self.proposals) + len(self.drafts)


def prepare(
    conversation_id: str,
    query: str,
    document_ids: list[str] | None,
    user: dict,
    task_id: str | None = None,
) -> AgentTurn:
    """All checks before any bytes are sent, so input errors are normal HTTP errors."""
    conversation = conversations.get_conversation(conversation_id)
    workspace_id = conversation["workspace_id"]
    role = access.workspace_role(user, workspace_id)
    if role is None:
        raise NotFoundError("Conversation not found")
    check_english_question(clean_query(query))
    if document_ids and not documents.ids_in_workspace(workspace_id, document_ids):
        raise ValidationError("Some selected documents are not in this workspace")
    focus = None
    if task_id:
        access.check_task(user, task_id)
        focus = tasks.get_task(task_id, user)  # someone else's draft is not found
        if focus["workspace_id"] != workspace_id:
            raise ValidationError("That task is in another workspace")
        focus["steps"] = task_activity.steps(task_id)
    provider = preferences.provider_for(user)
    llm.ensure_available(provider)
    turn = AgentTurn(
        conversation_id=conversation_id,
        workspace_id=workspace_id,
        user=user,
        role=role,
        question=clean_query(query),
        history=conversations.recent_history(conversation_id, settings.history_turns),
        document_ids=document_ids or None,
        provider=provider,
        focus=focus,
    )
    if focus:
        turn.task_refs["T1"] = focus["id"]
    return turn


def clean_line(text: str, limit: int = 200) -> str:
    """Titles, names and summaries are other people's (or a model's) text: one plain line each,
    with no angle brackets, so none can imitate the fences around tool results."""
    line = " ".join(strip_invisible(str(text)).split())[:limit]
    return line.replace("<", "‹").replace(">", "›")


def person(user: dict) -> str:
    """Who is asking, so "assign it to me" means them. In one-person mode the owner has no name."""
    if user.get("email") == accounts.LOCAL_OWNER_EMAIL:
        return "the person who runs this app"
    return clean_line(user.get("name") or "the person asking", 80).replace("{", "(").replace("}", ")")
