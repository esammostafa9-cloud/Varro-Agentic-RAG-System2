"""Saved conversations and their messages."""

import json
import re
from datetime import UTC, datetime

from app import db
from app.errors import NotFoundError, ValidationError
from app.services import workspaces

DEFAULT_TITLE = "New conversation"
TITLE_MAX = 60

_SELECT = """
SELECT c.id, c.workspace_id, c.title, c.created_at, c.updated_at,
       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
FROM conversations c
"""


def list_conversations(workspace_id: str, user_id: str | None = None) -> list[dict]:
    """The workspace's conversations; only `user_id`'s when given."""
    workspaces.get_workspace(workspace_id)
    where, params = " WHERE c.workspace_id = ?", [workspace_id]
    if user_id is not None:
        where += " AND c.user_id = ?"
        params.append(user_id)
    with db.connect() as conn:
        rows = conn.execute(_SELECT + where + " ORDER BY c.updated_at DESC", params).fetchall()
    return [dict(r) for r in rows]


def get_conversation(conversation_id: str) -> dict:
    with db.connect() as conn:
        row = conn.execute(_SELECT + " WHERE c.id = ?", (conversation_id,)).fetchone()
    if row is None:
        raise NotFoundError("Conversation not found")
    return dict(row)


def create_conversation(workspace_id: str, title: str | None = None, user_id: str | None = None) -> dict:
    workspaces.get_workspace(workspace_id)
    conversation_id = db.new_id()
    stamp = db.now()
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO conversations
                   (id, workspace_id, title, title_locked, created_at, updated_at, user_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (conversation_id, workspace_id, title or DEFAULT_TITLE, 1 if title else 0, stamp, stamp, user_id),
        )
    return get_conversation(conversation_id)


def rename_conversation(conversation_id: str, title: str) -> dict:
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE conversations SET title = ?, title_locked = 1 WHERE id = ?",
            (title, conversation_id),
        )
    if cur.rowcount == 0:
        raise NotFoundError("Conversation not found")
    return get_conversation(conversation_id)


def delete_conversation(conversation_id: str) -> None:
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
    if cur.rowcount == 0:
        raise NotFoundError("Conversation not found")


def get_messages(conversation_id: str) -> list[dict]:
    get_conversation(conversation_id)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, role, content, sources, feedback, usage, created_at FROM messages "
            "WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["sources"] = json.loads(d["sources"]) if d["sources"] else []
        d["usage"] = json.loads(d["usage"]) if d["usage"] else None
        out.append(d)
    return out


def set_feedback(message_id: int, rating: str | None) -> dict:
    """Record thumbs up/down (or clear it) on an answer."""
    with db.connect() as conn:
        row = conn.execute("SELECT role FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            raise NotFoundError("Message not found")
        if row["role"] != "assistant":
            raise ValidationError("Only answers can be rated")
        conn.execute("UPDATE messages SET feedback = ? WHERE id = ?", (rating, message_id))
    return {"message_id": message_id, "rating": rating}


def recent_history(conversation_id: str, turns: int) -> list[tuple[str, str]]:
    """The last `turns` (question, answer) pairs, oldest first."""
    if turns <= 0:
        return []
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (conversation_id, turns * 2),
        ).fetchall()
    rows = list(reversed(rows))
    pairs = []
    i = 0
    while i + 1 < len(rows):
        if rows[i]["role"] == "user" and rows[i + 1]["role"] == "assistant":
            pairs.append((rows[i]["content"], rows[i + 1]["content"]))
            i += 2
        else:
            i += 1
    return pairs


def make_title(question: str) -> str:
    text = " ".join(question.split())
    if len(text) <= TITLE_MAX:
        return text
    cut = text[:TITLE_MAX].rsplit(" ", 1)[0] or text[:TITLE_MAX]
    return cut.rstrip(" ,.;:") + "…"


def add_exchange(
    conversation_id: str, question: str, answer: str, sources: list[dict], usage: dict | None = None
) -> dict:
    """Save a question and its answer together and bump the conversation. Returns ids and title."""
    stamp = db.now()
    with db.connect() as conn:
        conv = conn.execute(
            "SELECT title, title_locked FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if conv is None:
            raise NotFoundError("Conversation not found")
        insert = (
            "INSERT INTO messages (conversation_id, role, content, sources, usage, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)"
        )
        conn.execute(insert, (conversation_id, "user", question, None, None, stamp))
        spent = json.dumps(usage) if usage else None
        cur = conn.execute(insert, (conversation_id, "assistant", answer, json.dumps(sources), spent, stamp))
        title = conv["title"]
        if not conv["title_locked"]:
            title = make_title(question)
        conn.execute(
            "UPDATE conversations SET title = ?, title_locked = 1, updated_at = ? WHERE id = ?",
            (title, stamp, conversation_id),
        )
    return {"message_id": cur.lastrowid, "title": title}


def _md_text(text: str) -> str:
    """Neutralise HTML: a Markdown previewer would load an <img> a document slipped into an answer."""
    return text.replace("<", "&lt;")


def export_markdown(conversation_id: str) -> tuple[str, str]:
    """(markdown text, filename) for a conversation. The filename may contain any letters."""
    conv = get_conversation(conversation_id)
    messages = get_messages(conversation_id)
    workspace = workspaces.get_workspace(conv["workspace_id"])
    exported = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# {_md_text(conv['title'])}",
        "",
        f"_Workspace: {_md_text(workspace['name'])} · Exported {exported} from Varro RAG_",
        "",
    ]
    for m in messages:
        if m["role"] == "user":
            lines += ["---", "", f"**You:** {_md_text(m['content'])}", ""]
        else:
            lines += ["**Varro:**", "", _md_text(m["content"]), ""]
            # List what the answer cites; older answers without citation flags list everything.
            listed = [s for s in m["sources"] if s.get("cited")] or m["sources"]
            if listed:
                lines.append("Sources:")
                for s in listed:
                    where = f"{s['filename']}, page {s['page']}" if s.get("page") else s["filename"]
                    lines.append(f"{s['n']}. {_md_text(where)}")
                lines.append("")
    filename = re.sub(r"[^\w\- ]", "_", conv["title"]).strip()[:80] or "conversation"
    return "\n".join(lines).rstrip() + "\n", f"{filename}.md"
