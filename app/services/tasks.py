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
from app.errors import ConflictError, NotFoundError, UnavailableError, UpstreamError, ValidationError
from app.rag import llm, prompts, retrieval, vectorstore
from app.security import addresses_ai
from app.services import chat, documents, workspaces

logger = logging.getLogger(__name__)

MAX_TASKS_PER_WORKSPACE = 2000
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
    "due_date",
    "status",
    "excerpt",
    "created_at",
    "updated_at",
)
_EDITABLE = {"title", "details", "assignee", "due_date", "status"}

_SELECT = """
SELECT t.*, d.filename AS source_filename, d.kind AS source_kind
FROM tasks t LEFT JOIN documents d ON d.id = t.document_id
"""


def _out(row: sqlite3.Row) -> dict:
    task = {key: row[key] for key in _FIELDS}
    task["flagged"] = bool(row["flagged"])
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
        sql += " AND NOT (status = 'draft' AND document_id = ?)"
        params.append(replacing_drafts_of)
    count = conn.execute(sql, params).fetchone()[0]
    if count + adding > MAX_TASKS_PER_WORKSPACE:
        raise ConflictError(
            f"This workspace has reached its limit of {MAX_TASKS_PER_WORKSPACE} tasks. Delete some first."
        )


# ---------- The board ----------


def list_tasks(workspace_id: str) -> list[dict]:
    workspaces.get_workspace(workspace_id)
    return _select("t.workspace_id = ?", (workspace_id,))


def get_task(task_id: str) -> dict:
    found = _select("t.id = ?", (task_id,))
    if not found:
        raise NotFoundError("Task not found")
    return found[0]


def create_task(workspace_id: str, fields: dict, source: dict | None = None) -> dict:
    """A task on the board. `source` links it to the passage it came from (the assistant's
    proposals), with that passage's excerpt and whether it spoke to an AI."""
    workspaces.get_workspace(workspace_id)
    task_id, now = db.new_id(), db.now()
    src = source or {}
    try:
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")  # count and insert under one write lock
            _check_room(conn, workspace_id, 1)
            conn.execute(
                """INSERT INTO tasks (id, workspace_id, document_id, chunk_index, page, title, details,
                                      assignee, due_date, excerpt, flagged, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    workspace_id,
                    src.get("document_id"),
                    src.get("chunk_index"),
                    src.get("page"),
                    fields["title"],
                    fields.get("details", ""),
                    fields.get("assignee", ""),
                    fields.get("due_date"),
                    src.get("excerpt", ""),
                    1 if src.get("flagged") else 0,
                    fields.get("status", "todo"),
                    now,
                    now,
                ),
            )
    except sqlite3.IntegrityError:  # the workspace was deleted a moment ago
        raise NotFoundError("Workspace not found") from None
    return get_task(task_id)


def update_task(task_id: str, changes: dict) -> dict:
    """Change only the given fields. Column names come from a fixed list, never from input.

    A draft given an open status counts as approved, for API clients without the review panel.
    """
    columns = [key for key in changes if key in _EDITABLE]
    if not columns:
        raise ValidationError("Nothing to update")
    assignments = ", ".join(f"{column} = ?" for column in columns)
    with db.connect() as conn:
        cur = conn.execute(
            f"UPDATE tasks SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608
            (*(changes[column] for column in columns), db.now(), task_id),
        )
    if cur.rowcount == 0:
        raise NotFoundError("Task not found")
    return get_task(task_id)


def delete_task(task_id: str) -> None:
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    if cur.rowcount == 0:
        raise NotFoundError("Task not found")


def review_drafts(workspace_id: str, approve: list[dict], discard: list[str]) -> list[dict]:
    """Approve drafts (with the reviewer's edits) and discard others, all or nothing."""
    workspaces.get_workspace(workspace_id)
    ids = [edit["id"] for edit in approve] + list(discard)
    if not ids:
        raise ValidationError("Choose drafts to add or discard")
    if len(set(ids)) != len(ids):
        raise ValidationError("Each draft can be added or discarded only once")
    now = db.now()
    placeholders = ",".join("?" for _ in ids)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT id, status FROM tasks WHERE workspace_id = ? AND id IN ({placeholders})",  # noqa: S608
            (workspace_id, *ids),
        ).fetchall()
        if len(rows) != len(ids):
            raise NotFoundError("Some of these drafts no longer exist")
        if any(row["status"] != "draft" for row in rows):
            raise ConflictError("Only drafts can be reviewed")
        for edit in approve:
            conn.execute(
                """UPDATE tasks SET title = ?, details = ?, assignee = ?, due_date = ?, status = 'todo',
                                    updated_at = ?
                   WHERE id = ?""",
                (edit["title"], edit["details"], edit["assignee"], edit["due_date"], now, edit["id"]),
            )
        if discard:
            marks = ",".join("?" for _ in discard)
            conn.execute(f"DELETE FROM tasks WHERE id IN ({marks})", tuple(discard))  # noqa: S608
    return _by_ids([edit["id"] for edit in approve])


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


def _sentences(text: str) -> list[str]:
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


def _excerpt(task: dict, text: str) -> tuple[str, bool]:
    """The sentence of the passage a task most likely came from, and whether it speaks to an AI."""
    sentences = _sentences(text)
    if not sentences:
        return "", False
    words = prompts.title_words(f"{task['title']} {task['details']}")
    best = max(sentences, key=lambda sentence: _support(words, sentence))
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
    excerpt, flagged = _excerpt(task, text)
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


def draft_tasks(document_id: str, focus: str | None = None, start: int = 0) -> dict:
    """Ask the model for the tasks in part of one document and store them as drafts for review.

    Without a focus it reads MAX_DRAFT_PASSAGES passages from `start`; with one, the passages
    that match the focus anywhere in the document. A first read (no focus, from the start)
    replaces the document's earlier drafts; other reads add to them. A task that repeats one
    already drafted or on the board is left out, and a run that finds nothing changes nothing.
    """
    documents.ensure_ready(document_id)
    if focus and start:
        raise ValidationError("Draft either with a focus or from a starting point, not both")
    doc = documents.get_document(document_id)
    model = llm.get_chat_model(purpose="extract")  # fails fast when no model is set up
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
    ids, skipped = _save_drafts(doc, hits, grounded, replace=not focus and start == 0)
    end = start + len(hits)
    more = not focus and doc["chunk_count"] > end
    pages = [page for page in (_page(hit) for hit in hits) if page]
    return {
        "tasks": _by_ids(ids),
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
    doc: dict, hits: list[Document], tasks: list[dict], *, replace: bool
) -> tuple[list[str], int]:
    """Store new drafts, leaving out repeats; returns their ids and how many were left out."""
    now = db.now()
    rows: list[tuple] = []
    skipped = 0
    try:
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")  # the checks and the writes under one write lock
            existing = conn.execute(
                "SELECT title, status FROM tasks WHERE document_id = ?", (doc["id"],)
            ).fetchall()
            # A first read replaces the earlier drafts, so then only tasks on the board count.
            known = [
                prompts.title_words(row["title"])
                for row in existing
                if not (replace and row["status"] == "draft")
            ]
            for task in tasks:
                words = prompts.title_words(task["title"])
                if any(prompts.similar_titles(words, other) for other in known):
                    skipped += 1
                    continue
                known.append(words)
                hit = hits[task["passage"] - 1]  # parse_task_plan only keeps passages that were given
                rows.append(
                    (
                        db.new_id(),
                        doc["workspace_id"],
                        doc["id"],
                        int(hit.metadata.get("chunk_index", 0)),
                        _page(hit),
                        task["title"],
                        task["details"],
                        task["assignee"],
                        task["due_date"] or None,
                        task["excerpt"],
                        int(task["flagged"]),
                        now,
                        now,
                    )
                )
            if rows:
                _check_room(
                    conn, doc["workspace_id"], len(rows), replacing_drafts_of=doc["id"] if replace else ""
                )
                if replace:
                    conn.execute("DELETE FROM tasks WHERE document_id = ? AND status = 'draft'", (doc["id"],))
                conn.executemany(
                    """INSERT INTO tasks (id, workspace_id, document_id, chunk_index, page, title,
                                          details, assignee, due_date, excerpt, flagged, status,
                                          created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)""",
                    rows,
                )
    except sqlite3.IntegrityError:  # the document was removed while the model was writing
        raise NotFoundError("Document not found") from None
    return [row[0] for row in rows], skipped
