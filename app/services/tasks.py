"""Tasks: a board for each workspace, and drafting tasks from a document.

Drafting is the one place where the model's output becomes data, so it is boxed in:

- The model reads passages from one document and proposes tasks as JSON. A task that cites no
  passage it was given is dropped (prompts.parse_task_plan).
- The code then checks each task against the passages, as far as plain text allows (_ground):
  it is linked to the passage that supports its title best, and a due date or an owner that
  the passage doesn't contain is removed. The sentence it came from is kept as its excerpt,
  and a task whose sentence speaks to an AI is flagged as a possible prompt injection.
- Everything is stored as drafts. Nothing becomes a real task until a person reviews it.

Document text is never logged; only error types, ids and counts are.
"""

import logging
import re
import sqlite3
import threading

from langchain_core.documents import Document

from app import db
from app.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnavailableError,
    UpstreamError,
    ValidationError,
)
from app.rag import llm, prompts, retrieval, vectorstore
from app.security import addresses_ai
from app.services import access, chat, documents, inbox, preferences, workspaces

logger = logging.getLogger(__name__)

MAX_TASKS_PER_WORKSPACE = 2000
MAX_AGENT_DRAFTS = 50  # one person's agent drafts waiting for review, in one workspace
AGENT_NAME = "Sentinel agent"  # the assignee name that gives a task to the agent
MAX_DRAFT_PASSAGES = 12  # read in one model call: about 3,500 tokens of passages
FOCUS_PASSAGES = 8  # passages found for a focus, searched across the whole document
EXCERPT_CHARS = 280
HEADING_WORDS = 6  # a line this short with no end punctuation is a heading, not half a sentence
# Model calls at once. Each holds a server thread for up to a few minutes, and the rest of the
# app needs threads too.
_drafting = threading.BoundedSemaphore(2)

_FIELDS = (
    "id",
    "workspace_id",
    "title",
    "details",
    "assignee",
    "assignee_id",
    "due_date",
    "status",
    "excerpt",
    "origin",
    "conversation_id",
    "message_id",
    "created_by",
    "created_by_name",
    "approved_by",
    "approved_by_name",
    "approved_at",
    "agent_assigned",
    "new_excerpt",
    "created_at",
    "updated_at",
)
_EDITABLE = ("title", "details", "assignee", "assignee_id", "due_date", "status")
_STORED = (*_EDITABLE, "agent_assigned")  # what an update may write, once the assignee is resolved
# What the person a task is assigned to may change on it, when they may not change all of it.
PROGRESS_FIELDS = frozenset({"status"})

_SELECT = """
SELECT t.*, d.filename AS source_filename, d.kind AS source_kind,
       cu.name AS created_by_name, au.name AS approved_by_name
FROM tasks t
LEFT JOIN documents d ON d.id = t.document_id
LEFT JOIN users cu ON cu.id = t.created_by
LEFT JOIN users au ON au.id = t.approved_by
"""


def _out(row: sqlite3.Row) -> dict:
    task = {key: row[key] for key in _FIELDS}
    task["flagged"] = bool(row["flagged"])
    task["agent_assigned"] = bool(row["agent_assigned"])
    task["source_changed"] = bool(row["source_changed"])
    has_source = row["document_id"] is not None and row["chunk_index"] is not None
    task["source"] = (
        {
            "document_id": row["document_id"],
            "filename": row["source_filename"],
            "kind": row["source_kind"],
            "page": row["page"],
            "chunk_index": row["chunk_index"],
        }
        if has_source
        else None
    )
    return task


def _select(where: str, params: tuple) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(f"{_SELECT} WHERE {where} ORDER BY t.created_at, t.rowid", params).fetchall()
    return [_out(row) for row in rows]


def _by_ids(ids: list[str]) -> list[dict]:
    """These tasks, in the order of `ids`."""
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    found = {task["id"]: task for task in _select(f"t.id IN ({placeholders})", tuple(ids))}
    return [found[task_id] for task_id in ids if task_id in found]


def _check_room(
    conn: sqlite3.Connection, workspace_id: str, adding: int, replacing_drafts_of: str = ""
) -> None:
    """Refuse to grow a workspace past MAX_TASKS_PER_WORKSPACE (drafts about to be replaced don't count)."""
    sql, params = "SELECT COUNT(*) FROM tasks WHERE workspace_id = ?", [workspace_id]
    if replacing_drafts_of:
        sql += " AND NOT (status = 'draft' AND origin = 'document' AND document_id = ?)"
        params.append(replacing_drafts_of)
    count = conn.execute(sql, params).fetchone()[0]
    if count + adding > MAX_TASKS_PER_WORKSPACE:
        raise ConflictError(
            f"This workspace has reached its limit of {MAX_TASKS_PER_WORKSPACE} tasks. Delete some first."
        )


# ---------- Who may do what with a task ----------


def rights(user: dict, task: dict, role: str | None = None) -> str:
    """What this person may do with this task: 'all', 'progress' (PROGRESS_FIELDS only) or 'read'.

    Managers (and admins) may do anything. A member keeps their own tasks: those they created
    (or older ones nobody owns) that aren't assigned to someone else; on a task someone assigned
    to them, they may update its progress. Viewers read.
    """
    role = role or access.workspace_role(user, task["workspace_id"])
    if role in ("admin", "manager"):
        return "all"
    if role != "member":
        return "read"
    me, owner, creator = user["id"], task["assignee_id"], task["created_by"]
    if owner in (None, me) and (creator == me or (creator is None and owner is None)):
        return "all"
    return "progress" if owner == me else "read"


def _visible(user: dict, task: dict, role: str | None) -> bool:
    """A draft is seen by whoever made it and by managers, until it is approved: it may come
    from a private conversation, and nobody else can act on it yet."""
    return task["status"] != "draft" or role in ("admin", "manager") or task["created_by"] == user["id"]


def _with_rights(tasks: list[dict], user: dict, role: str | None) -> list[dict]:
    out = []
    for task in tasks:
        if not _visible(user, task, role):
            continue
        shown = {**task, "can": rights(user, task, role)}
        if task["created_by"] != user["id"]:
            # Where someone else drafted it is theirs: their conversations are private.
            shown["conversation_id"] = shown["message_id"] = None
        out.append(shown)
    return out


def _resolve_assignee(workspace_id: str, fields: dict, user: dict, role: str) -> dict:
    """Turn the assignee fields into a name and, when it is a person here, their account.

    `assignee_id` names a person directly; a name that matches someone here becomes them; any
    other name stays text (someone without an account). Only managers assign other people.
    """
    if "assignee_id" not in fields and "assignee" not in fields:
        return fields
    out = {k: v for k, v in fields.items() if k not in ("assignee", "assignee_id")}
    if (
        not fields.get("assignee_id")
        and " ".join((fields.get("assignee") or "").split()).casefold() == AGENT_NAME.casefold()
    ):
        # The agent is not a person: anyone who may change the task may give it to the agent.
        return {**out, "assignee": AGENT_NAME, "assignee_id": None, "agent_assigned": 1}
    out["agent_assigned"] = 0
    person = None
    if fields.get("assignee_id"):
        person = next((m for m in access.members(workspace_id) if m["id"] == fields["assignee_id"]), None)
        if person is None:
            raise ValidationError("That person can't open this workspace.")
        name = person["name"]
    else:
        name = fields.get("assignee") or ""
        person = access.find_member(workspace_id, name) if name else None
        if person:
            name = person["name"]
    # First who may assign: only then anything about the person (whether an email belongs to a
    # viewer, say), so the answer tells a non-manager nothing about other people.
    if role not in ("admin", "manager") and name and (person is None or person["id"] != user["id"]):
        raise ForbiddenError("Only a manager can assign tasks to other people. You can take a task yourself.")
    if person and person["workspace_role"] == "viewer":
        # They couldn't update it: a viewer changes nothing.
        raise ValidationError(f"{person['name']} is a viewer here. Make them a member to give them tasks.")
    out["assignee"] = name
    out["assignee_id"] = person["id"] if person else None
    return out


# ---------- The board ----------


def list_tasks(workspace_id: str, user: dict | None = None) -> list[dict]:
    """Every task in the workspace, drafts included. With `user`, each says what they may do."""
    workspaces.get_workspace(workspace_id)
    found = _select("t.workspace_id = ?", (workspace_id,))
    if user is None:
        return found
    return _with_rights(found, user, access.workspace_role(user, workspace_id))


def for_messages(message_ids: list[int], user: dict) -> list[dict]:
    """The tasks the agent drafted in these answers, as they are now (drafts or approved)."""
    if not message_ids:
        return []
    marks = ",".join("?" for _ in message_ids)
    found = _select(f"t.message_id IN ({marks})", tuple(message_ids))
    if not found:
        return []
    return _with_rights(found, user, access.workspace_role(user, found[0]["workspace_id"]))


def get_task(task_id: str, user: dict | None = None) -> dict:
    found = _select("t.id = ?", (task_id,))
    if not found:
        raise NotFoundError("Task not found")
    if user is None:
        return found[0]
    shown = _with_rights(found, user, access.workspace_role(user, found[0]["workspace_id"]))
    if not shown:
        raise NotFoundError("Task not found")
    return shown[0]


def create_task(
    workspace_id: str,
    fields: dict,
    user: dict,
    *,
    source: dict | None = None,
    origin: str = "manual",
    status: str | None = None,
    conversation_id: str | None = None,
    message_id: int | None = None,
) -> dict:
    """A task on the board, created by `user` (who must be a member or more here).

    `source` links it to the passage it came from, with that passage's excerpt and whether it
    spoke to an AI. `status` "draft" waits for review (the agent's tasks do).
    """
    workspaces.get_workspace(workspace_id)
    role = access.workspace_role(user, workspace_id)
    access.require_role(user, workspace_id, "member")
    fields = _resolve_assignee(workspace_id, fields, user, role)
    task_id, now = db.new_id(), db.now()
    src = source or {}
    try:
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")  # count and insert under one write lock
            _check_room(conn, workspace_id, 1)
            if origin == "agent" and status == "draft":
                waiting = conn.execute(
                    "SELECT COUNT(*) FROM tasks WHERE workspace_id = ? AND created_by = ? "
                    "AND origin = 'agent' AND status = 'draft'",
                    (workspace_id, user["id"]),
                ).fetchone()[0]
                if waiting >= MAX_AGENT_DRAFTS:
                    raise ConflictError(
                        f"You have {waiting} drafts from the agent waiting. Review some before drafting more."
                    )
            conn.execute(
                """INSERT INTO tasks (id, workspace_id, document_id, chunk_index, page, title, details,
                                      assignee, assignee_id, due_date, excerpt, flagged, status, origin,
                                      created_by, conversation_id, message_id, created_at, updated_at,
                                      agent_assigned)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    workspace_id,
                    src.get("document_id"),
                    src.get("chunk_index"),
                    src.get("page"),
                    fields["title"],
                    fields.get("details", ""),
                    fields.get("assignee", ""),
                    fields.get("assignee_id"),
                    fields.get("due_date"),
                    src.get("excerpt", ""),
                    1 if src.get("flagged") else 0,
                    status or fields.get("status", "todo"),
                    origin,
                    user["id"],
                    conversation_id,
                    message_id,
                    now,
                    now,
                    fields.get("agent_assigned", 0),
                ),
            )
            created = {
                "id": task_id,
                "workspace_id": workspace_id,
                "status": status or fields.get("status", "todo"),
                "assignee": fields.get("assignee", ""),
                "assignee_id": fields.get("assignee_id"),
                "created_by": user["id"],
                "approved_by": None,
            }
            inbox.record(conn, task_id, user["id"], "created", detail={"origin": origin})
            if created["status"] != "draft" and created["assignee_id"]:
                inbox.record(conn, task_id, user["id"], "assigned", detail={"assignee": created["assignee"]})
                inbox.notify(conn, created, user["id"], "assigned", {created["assignee_id"]})
    except sqlite3.IntegrityError:  # the workspace (or conversation) was deleted a moment ago
        raise NotFoundError("Workspace not found") from None
    return get_task(task_id, user)


def _record_changes(
    conn: sqlite3.Connection, before: dict, changes: dict, user: dict, approving: bool
) -> None:
    """Write down what changed, and tell the people it concerns."""
    actor = user["id"]
    after = {**before, **changes}
    if approving:
        after["approved_by"] = actor
        inbox.record(conn, before["id"], actor, "approved")
    reassigned = after["assignee_id"] != before["assignee_id"] or after["assignee"] != before["assignee"]
    if reassigned:
        inbox.record(conn, before["id"], actor, "assigned", detail={"assignee": after["assignee"]})
    live = after["status"] != "draft"
    if live and after["assignee_id"] and (approving or after["assignee_id"] != before["assignee_id"]):
        inbox.notify(conn, after, actor, "assigned", {after["assignee_id"]})
    if not approving and after["status"] != before["status"]:
        inbox.record(
            conn, before["id"], actor, "status", detail={"status": after["status"], "from": before["status"]}
        )
        if live:
            inbox.notify(conn, after, actor, "status", inbox.concerned(after))
    edited = [f for f in ("title", "details", "due_date") if f in changes and changes[f] != before[f]]
    if edited:
        inbox.record(conn, before["id"], actor, "edited", detail={"fields": edited})


def update_task(task_id: str, changes: dict, user: dict) -> dict:
    """Change only the given fields, as far as this person may. Column names come from a fixed
    list, never from input.

    A draft given an open status counts as approved, for API clients without the review panel.
    """
    task = get_task(task_id)
    role = access.workspace_role(user, task["workspace_id"])
    allowed = rights(user, task, role)
    wanted = {key: changes[key] for key in _EDITABLE if key in changes}
    if not wanted:
        raise ValidationError("Nothing to update")
    if task["status"] == "draft" and allowed != "all":
        # A draft becomes a task only through review, by its author or a manager.
        raise ForbiddenError("Only a manager can review drafts made by or for other people.")
    if allowed == "read" or (allowed == "progress" and not set(wanted) <= PROGRESS_FIELDS):
        raise ForbiddenError(
            "You can update the status of a task assigned to you. Ask a manager to change the rest."
            if allowed == "progress"
            else "You can't change this task."
        )
    wanted = _resolve_assignee(task["workspace_id"], wanted, user, role)
    approving = task["status"] == "draft" and wanted.get("status", "draft") != "draft"
    columns = [key for key in _STORED if key in wanted]
    values = [wanted[key] for key in columns]
    if approving:
        columns += ["approved_by", "approved_at"]
        values += [user["id"], db.now()]
    assignments = ", ".join(f"{column} = ?" for column in columns)
    with db.connect() as conn:
        cur = conn.execute(
            f"UPDATE tasks SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608
            (*values, db.now(), task_id),
        )
        if cur.rowcount:
            _record_changes(conn, task, wanted, user, approving)
    if cur.rowcount == 0:
        raise NotFoundError("Task not found")
    return get_task(task_id, user)


def source_reviewed(task_id: str, user: dict) -> dict:
    """Someone checked the task against the new wording of its source: clear the flag."""
    task = get_task(task_id)
    if rights(user, task) == "read":
        raise ForbiddenError("You can't change this task.")
    with db.connect() as conn:
        conn.execute(
            "UPDATE tasks SET source_changed = 0, excerpt = CASE WHEN new_excerpt != '' THEN new_excerpt "
            "ELSE excerpt END, new_excerpt = '', updated_at = ? WHERE id = ?",
            (db.now(), task_id),
        )
    return get_task(task_id, user)


def delete_task(task_id: str, user: dict) -> None:
    if rights(user, get_task(task_id)) != "all":
        raise ForbiddenError("You can't delete this task.")
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    if cur.rowcount == 0:
        raise NotFoundError("Task not found")


def review_drafts(workspace_id: str, approve: list[dict], discard: list[str], user: dict) -> list[dict]:
    """Approve drafts (with the reviewer's edits) and discard others, all or nothing.

    A member reviews their own drafts (assigned to them or nobody); managers review any.
    """
    workspaces.get_workspace(workspace_id)
    role = access.workspace_role(user, workspace_id)
    access.require_role(user, workspace_id, "member")
    ids = [edit["id"] for edit in approve] + list(discard)
    if not ids:
        raise ValidationError("Choose drafts to add or discard")
    if len(set(ids)) != len(ids):
        raise ValidationError("Each draft can be added or discarded only once")
    # Who each approved draft goes to, checked before anything is written.
    edits = [{**edit, **_resolve_assignee(workspace_id, edit, user, role)} for edit in approve]
    now = db.now()
    placeholders = ",".join("?" for _ in ids)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT * FROM tasks WHERE workspace_id = ? AND id IN ({placeholders})",  # noqa: S608
            (workspace_id, *ids),
        ).fetchall()
        if len(rows) != len(ids):
            raise NotFoundError("Some of these drafts no longer exist")
        if any(row["status"] != "draft" for row in rows):
            raise ConflictError("Only drafts can be reviewed")
        if any(rights(user, dict(row), role) != "all" for row in rows):
            raise ForbiddenError("Only a manager can review drafts made by or for other people.")
        before = {row["id"]: dict(row) for row in rows}
        for edit in edits:
            conn.execute(
                """UPDATE tasks SET title = ?, details = ?, assignee = ?, assignee_id = ?, due_date = ?,
                                    agent_assigned = ?, status = 'todo', approved_by = ?, approved_at = ?,
                                    updated_at = ?
                   WHERE id = ?""",
                (
                    edit["title"],
                    edit["details"],
                    edit["assignee"],
                    edit["assignee_id"],
                    edit["due_date"],
                    edit.get("agent_assigned", 0),
                    user["id"],
                    now,
                    now,
                    edit["id"],
                ),
            )
            changes = {k: edit[k] for k in ("title", "details", "assignee", "assignee_id", "due_date")}
            _record_changes(conn, before[edit["id"]], {**changes, "status": "todo"}, user, approving=True)
        if discard:
            marks = ",".join("?" for _ in discard)
            conn.execute(f"DELETE FROM tasks WHERE id IN ({marks})", tuple(discard))  # noqa: S608
    return _with_rights(_by_ids([edit["id"] for edit in approve]), user, role)


# ---------- Checking a draft against its passage ----------

_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
# A sentence ends at . ! or ? followed by a space and a capital, digit, quote or bracket, so
# "RM 1.50" and "p. 2" stay whole.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+|[0-9]+", text.lower()))


def _support(words: frozenset[str], text: str) -> float:
    """The share of `words` that appear in `text`."""
    return len(words & _words(text)) / len(words) if words else 0.0


def _date_in(iso: str, text: str) -> bool:
    """The passage writes this date: its year, its day, and its month by name or number."""
    year, month, day = iso.split("-")
    words = _words(text)
    name = _MONTHS[int(month) - 1]
    has_month = bool({name, name[:3], month, str(int(month))} & words)
    return year in words and has_month and bool({day, str(int(day))} & words)


def _owner_in(assignee: str, text: str) -> bool:
    """A word of the owner's name starts a word of the passage ("Host" finds "hosts")."""
    words = _words(text)
    stems = [word.rstrip("s") or word for word in prompts.title_words(assignee)]
    return any(word.startswith(stem) for stem in stems for word in words)


def sentences(text: str) -> list[str]:
    """The passage's sentences. PDF text breaks lines inside sentences, and puts headings on
    lines of their own: a long line without end punctuation runs on into the next one, a short
    one (a heading) stands alone."""
    units: list[str] = []
    for line in text.splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        last = units[-1] if units else ""
        if last and not last.endswith((".", "!", "?")) and len(last.split()) > HEADING_WORDS:
            units[-1] = f"{last} {line}"
        else:
            units.append(line)
    sentences: list[str] = []
    for unit in units:
        for piece in _SENTENCE_END.split(unit):
            if sentences and re.fullmatch(r"[0-9]+\.", sentences[-1]):
                sentences[-1] = f"{sentences[-1]} {piece}"  # "1." numbers a heading; it ends nothing
            elif piece:
                sentences.append(piece)
    return sentences


def excerpt_for(task: dict, text: str) -> tuple[str, bool]:
    """The sentence of the passage a task most likely came from, and whether it speaks to an AI."""
    found = sentences(text)
    if not found:
        return "", False
    words = prompts.title_words(f"{task['title']} {task['details']}")
    best = max(found, key=lambda sentence: _support(words, sentence))
    flagged = addresses_ai(best)
    if len(best) > EXCERPT_CHARS:
        best = best[: EXCERPT_CHARS - 1].rstrip() + "…"
    return best, flagged


def _ground(task: dict, texts: list[str]) -> dict:
    """Check a drafted task against the passages it could have come from (see the module notes)."""
    words = prompts.title_words(task["title"])
    support = [_support(words, text) for text in texts]
    cited = task["passage"]
    best = max(range(len(texts)), key=support.__getitem__) + 1
    if support[cited - 1] < 0.5 and support[best - 1] >= support[cited - 1] + 0.25:
        cited = best  # the model cited the wrong passage
    text = texts[cited - 1]
    excerpt, flagged = excerpt_for(task, text)
    return {
        **task,
        "passage": cited,
        "due_date": task["due_date"] if task["due_date"] and _date_in(task["due_date"], text) else "",
        "assignee": task["assignee"] if task["assignee"] and _owner_in(task["assignee"], text) else "",
        "excerpt": excerpt,
        "flagged": flagged,
    }


# ---------- Drafting ----------


def _passages_for(doc: dict, focus: str | None, start: int) -> list[Document]:
    """With a focus, the passages that match it anywhere in the document; otherwise the next ones."""
    if focus:
        hits = retrieval.retrieve_many([focus], doc["workspace_id"], [doc["id"]], FOCUS_PASSAGES)
        return sorted(hits, key=lambda hit: int(hit.metadata.get("chunk_index", 0)))
    return vectorstore.document_chunk_range(doc["id"], start, MAX_DRAFT_PASSAGES)


def _page(hit: Document) -> int | None:
    return int(hit.metadata.get("page") or 0) or None  # 0 means the source has no pages


def _reply_text(reply) -> str:
    """The reply's text, also when a provider returns a list of content blocks."""
    content = reply.content
    if isinstance(content, str):
        return content
    return "".join(part if isinstance(part, str) else str(part.get("text", "")) for part in content)


def _was_cut_off(reply) -> bool:
    meta = getattr(reply, "response_metadata", None) or {}
    return "length" in (meta.get("finish_reason"), meta.get("done_reason"))


def _count_drafts(document_id: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE document_id = ? AND status = 'draft'", (document_id,)
        ).fetchone()[0]


def draft_tasks(document_id: str, user: dict, focus: str | None = None, start: int = 0) -> dict:
    """Ask the model for the tasks in part of one document and store them as drafts for review.

    Without a focus it reads MAX_DRAFT_PASSAGES passages from `start`; with one, the passages
    that match the focus anywhere in the document. A first read (no focus, from the start)
    replaces the document's earlier drafts; other reads add to them. A task that repeats one
    already drafted or on the board is left out, and a run that finds nothing changes nothing.
    """
    documents.ensure_ready(document_id)
    access.require_role(user, documents.get_document(document_id)["workspace_id"], "member")
    if focus and start:
        raise ValidationError("Draft either with a focus or from a starting point, not both")
    doc = documents.get_document(document_id)
    # The person's own model (fails fast when none is set up).
    model = llm.get_chat_model(preferences.provider_for(user), purpose="extract")
    hits = _passages_for(doc, focus, start)
    if not hits:
        raise ValidationError(
            "There is nothing more to read in this document"
            if start
            else "This document has no text to draft tasks from"
        )
    texts = [hit.page_content for hit in hits]
    # Passages are cited by number, so the file name (free text from an upload or a web page
    # title) stays out of the prompt.
    numbered = [
        (n, "document", _page(hit), text) for n, (hit, text) in enumerate(zip(hits, texts, strict=True), 1)
    ]
    messages = prompts.build_task_messages(numbered, focus)
    if not _drafting.acquire(blocking=False):
        raise ConflictError("Two drafts are already being written. Wait for one to finish, then try again.")
    try:
        reply = model.invoke(messages)
    except Exception as exc:
        # The type only: the error could echo document text back.
        logger.warning("Task drafting failed for document %s (%s)", document_id, type(exc).__name__)
        raise UnavailableError(
            chat.friendly_error(
                exc, "The language model couldn't draft tasks just now. Try again in a moment."
            )
        ) from None
    finally:
        _drafting.release()
    try:
        plan = prompts.parse_task_plan(_reply_text(reply), len(texts))
    except ValueError:
        logger.warning("Task drafting for document %s returned no task list", document_id)
        raise UpstreamError("The model's reply wasn't a task list. Try again.") from None
    cut_off = plan.truncated or _was_cut_off(reply)
    if not plan.tasks and cut_off:
        raise UpstreamError(
            "The model ran out of room before finishing the list. Draft with a focus to read less at once."
        )
    if not plan.tasks and plan.offered:
        logger.warning(
            "Task drafting for document %s: none of %d tasks cited a passage", document_id, plan.offered
        )
        raise UpstreamError("The model's tasks didn't say which passage they came from. Try again.")

    grounded = [_ground(task, texts) for task in plan.tasks]
    ids, skipped = _save_drafts(
        doc,
        hits,
        grounded,
        user,
        replace=not focus and start == 0,
        manages=access.has_role(user, doc["workspace_id"], "manager"),
    )
    end = start + len(hits)
    more = not focus and doc["chunk_count"] > end
    pages = [page for page in (_page(hit) for hit in hits) if page]
    return {
        "tasks": _with_rights(_by_ids(ids), user, access.workspace_role(user, doc["workspace_id"])),
        "passages": len(hits),
        "partial": more,
        "next_start": end if more else None,
        "last_page": max(pages) if pages else None,
        "capped": plan.capped,
        "truncated": cut_off,
        "skipped": skipped,
        "waiting": _count_drafts(doc["id"]),
        "instructions_found": any(addresses_ai(text) for text in texts),
    }


def _save_drafts(
    doc: dict, hits: list[Document], tasks: list[dict], user: dict, *, replace: bool, manages: bool = False
) -> tuple[list[str], int]:
    """Store new drafts, leaving out repeats; returns their ids and how many were left out."""
    now = db.now()
    rows: list[tuple] = []
    skipped = 0
    try:
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")  # the checks and the writes under one write lock
            existing = conn.execute(
                "SELECT title, status, origin, created_by FROM tasks WHERE document_id = ?", (doc["id"],)
            ).fetchall()

            # A first read replaces the earlier drafts this person may replace (their own, or any
            # for a manager), so those don't count as already there.
            def replaced(row) -> bool:
                mine = manages or row["created_by"] == user["id"]
                return replace and row["status"] == "draft" and row["origin"] == "document" and mine

            known = [prompts.title_words(row["title"]) for row in existing if not replaced(row)]
            people = [p for p in access.members(doc["workspace_id"]) if p["workspace_role"] != "viewer"]
            for task in tasks:
                words = prompts.title_words(task["title"])
                if any(prompts.similar_titles(words, other) for other in known):
                    skipped += 1
                    continue
                known.append(words)
                hit = hits[task["passage"] - 1]  # parse_task_plan only keeps passages that were given
                # A named owner who has an account here is linked to it (told only once approved).
                wanted = " ".join(task["assignee"].split()).casefold()
                owner = next(
                    (p for p in people if wanted and " ".join(p["name"].split()).casefold() == wanted), None
                )
                rows.append(
                    (
                        db.new_id(),
                        doc["workspace_id"],
                        doc["id"],
                        int(hit.metadata.get("chunk_index", 0)),
                        _page(hit),
                        task["title"],
                        task["details"],
                        owner["name"] if owner else task["assignee"],
                        owner["id"] if owner else None,
                        task["due_date"] or None,
                        task["excerpt"],
                        int(task["flagged"]),
                        user["id"],
                        now,
                        now,
                    )
                )
            if rows:
                _check_room(
                    conn, doc["workspace_id"], len(rows), replacing_drafts_of=doc["id"] if replace else ""
                )
                if replace:
                    conn.execute(
                        "DELETE FROM tasks WHERE document_id = ? AND status = 'draft' "
                        "AND origin = 'document' AND (created_by = ? OR ?)",
                        (doc["id"], user["id"], 1 if manages else 0),
                    )
                conn.executemany(
                    """INSERT INTO tasks (id, workspace_id, document_id, chunk_index, page, title,
                                          details, assignee, assignee_id, due_date, excerpt, flagged,
                                          status, origin, created_by, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', 'document', ?, ?, ?)""",
                    rows,
                )
    except sqlite3.IntegrityError:  # the document was removed while the model was writing
        raise NotFoundError("Document not found") from None
    return [row[0] for row in rows], skipped
