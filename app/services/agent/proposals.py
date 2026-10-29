"""What an agent turn leaves behind: drafts on the task board, and proposals the person applies.

Drafts are tasks with status "draft" (origin "agent"), linked to the conversation and message;
whoever may review them approves them on the board or on the answer's card. Proposals (a change
to a task, or a note to save) are rows in agent_proposals: nothing happens until the person who
asked applies one, and it is checked again then, with what they may do at that moment.
"""

import json
import logging
from datetime import UTC, datetime, timedelta

from app import db
from app.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.models.schemas import CommentIn, NoteIn, StepsIn, TaskCreate, TaskUpdate
from app.services import access, documents, task_activity, tasks
from app.services.agent.turn import AgentTurn

logger = logging.getLogger(__name__)


PENDING_DAYS = 30  # proposals nobody decided on are dropped after this


def save(turn: AgentTurn, message_id: int) -> tuple[list[dict], list[dict]]:
    """Store the turn's proposals and put its drafts on the board; returns (proposals, drafts)."""
    stamp = db.now()
    stale = (datetime.now(UTC) - timedelta(days=PENDING_DAYS)).isoformat()
    with db.connect() as conn:
        conn.execute("DELETE FROM agent_proposals WHERE status = 'pending' AND created_at < ?", (stale,))
        for p in turn.proposals:
            conn.execute(
                """INSERT INTO agent_proposals
                       (id, workspace_id, conversation_id, message_id, user_id, kind, task_id, payload,
                        document_id, chunk_index, page, excerpt, flagged, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
                (
                    db.new_id(),
                    turn.workspace_id,
                    turn.conversation_id,
                    message_id,
                    turn.user["id"],
                    p["kind"],
                    p["task_id"],
                    json.dumps(p["payload"]),
                    p["document_id"],
                    p["chunk_index"],
                    p["page"],
                    p["excerpt"],
                    1 if p["flagged"] else 0,
                    stamp,
                ),
            )
    drafted = []
    for draft in turn.drafts:
        fields = {k: draft[k] for k in ("title", "details", "assignee", "assignee_id", "due_date")}
        source = {k: draft[k] for k in ("document_id", "chunk_index", "page", "excerpt", "flagged")}
        try:
            task = tasks.create_task(
                turn.workspace_id,
                fields,
                turn.user,
                source=source if draft["document_id"] else {"flagged": draft["flagged"]},
                origin="agent",
                status="draft",
                conversation_id=turn.conversation_id,
                message_id=message_id,
            )
        except (ConflictError, ForbiddenError, NotFoundError, ValidationError) as exc:
            # The board is full, or what they may do changed during the turn: keep the rest.
            logger.warning(
                "An agent draft was not added for %s (%s)", turn.conversation_id, type(exc).__name__
            )
            continue
        drafted.append(task)
    return proposals_for([message_id]), drafted


def _out(row) -> dict:
    payload = json.loads(row["payload"])
    assignee_known = bool(payload.pop("assignee_known", True))
    current_title = payload.pop("current_title", None)
    payload.pop("seen_at", None)
    return {
        "id": row["id"],
        "message_id": row["message_id"],
        "kind": row["kind"],
        "task_id": row["task_id"],
        "current_title": current_title,
        "changes": payload,
        "assignee_known": assignee_known,
        "source": (
            {"document_id": row["document_id"], "chunk_index": row["chunk_index"], "page": row["page"]}
            if row["document_id"]
            else None
        ),
        "excerpt": row["excerpt"],
        "flagged": bool(row["flagged"]),
        "status": row["status"],
        "result_task_id": row["result_task_id"],
    }


def proposals_for(message_ids: list[int]) -> list[dict]:
    if not message_ids:
        return []
    marks = ",".join("?" for _ in message_ids)
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM agent_proposals WHERE message_id IN ({marks}) ORDER BY created_at, rowid",  # noqa: S608
            list(message_ids),
        ).fetchall()
    return [_out(r) for r in rows]


def _get(proposal_id: str, user: dict) -> dict:
    """The proposal, if this person asked for it and can still open its workspace."""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM agent_proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None or row["user_id"] != user["id"] or not access.can_see_workspace(user, row["workspace_id"]):
        raise NotFoundError("Proposal not found")
    return dict(row)


def _claim(proposal_id: str, status: str) -> None:
    """Mark a pending proposal decided, atomically: a second click (or tab) finds it taken."""
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE agent_proposals SET status = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
            (status, db.now(), proposal_id),
        )
    if cur.rowcount != 1:
        raise ValidationError("This proposal was already decided.")


def _release(proposal_id: str, status: str) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE agent_proposals SET status = ?, decided_at = ? WHERE id = ?",
            (status, None if status == "pending" else db.now(), proposal_id),
        )


def _decide(proposal_id: str, result_id: str | None) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE agent_proposals SET status = 'applied', decided_at = ?, result_task_id = ? WHERE id = ?",
            (db.now(), result_id, proposal_id),
        )


def apply_proposal(proposal_id: str, user: dict) -> dict:
    """Do exactly what the card showed, checked again now with what this person may do.
    Claimed first, so it happens once; an update is refused if the task changed since.
    Returns {"proposal", "task"} or {"proposal", "document"}."""
    row = _get(proposal_id, user)
    _claim(proposal_id, "applied")
    try:
        result = _apply(row, user)
    except NotFoundError:
        _release(proposal_id, "failed")
        raise
    except Exception:
        _release(proposal_id, "pending")  # nothing happened: it can be tried again
        raise
    _decide(proposal_id, (result.get("task") or result.get("document") or {}).get("id"))
    return {"proposal": _one(row["message_id"], proposal_id), **result}


def _apply(row: dict, user: dict) -> dict:
    payload = json.loads(row["payload"])
    payload.pop("assignee_known", None)
    payload.pop("current_title", None)
    seen_at = payload.pop("seen_at", None)
    if row["kind"] in ("add_steps", "comment"):
        try:
            current = tasks.get_task(row["task_id"] or "")
        except NotFoundError:
            raise NotFoundError("That task no longer exists.") from None
        if current["workspace_id"] != row["workspace_id"]:
            raise NotFoundError("That task no longer exists.")
        if row["kind"] == "add_steps":
            steps = StepsIn.model_validate({"steps": payload["steps"]}).steps
            task_activity.add_steps(current["id"], user, steps)
        else:
            task_activity.comment(
                current["id"], user, CommentIn.model_validate({"body": payload["body"]}).body
            )
        return {"task": tasks.get_task(current["id"], user)}
    if row["kind"] == "save_note":
        note = NoteIn.model_validate(payload)
        access.require_role(user, row["workspace_id"], "member")
        document = documents.add_note(
            row["workspace_id"], note.title, note.content, user, flagged=bool(row["flagged"])
        )
        return {"document": document}
    if row["kind"] == "create_task":
        # Proposed by an earlier version, before the agent drafted onto the board.
        fields = TaskCreate.model_validate(payload).model_dump(exclude_unset=True)
        source = None
        if row["document_id"]:
            source = {
                "document_id": row["document_id"],
                "chunk_index": row["chunk_index"],
                "page": row["page"],
                "excerpt": row["excerpt"],
                "flagged": bool(row["flagged"]),
            }
        return {"task": tasks.create_task(row["workspace_id"], fields, user, source=source, origin="agent")}
    changes = TaskUpdate.model_validate(payload).model_dump(exclude_unset=True)
    try:
        current = tasks.get_task(row["task_id"] or "")
    except NotFoundError:
        raise NotFoundError("That task no longer exists.") from None
    if current["workspace_id"] != row["workspace_id"]:
        raise NotFoundError("That task no longer exists.")
    if seen_at and current["updated_at"] != seen_at:
        raise NotFoundError("That task changed after this was proposed. Ask the agent again.")
    return {"task": tasks.update_task(current["id"], changes, user)}


def _one(message_id: int, proposal_id: str) -> dict:
    return next(p for p in proposals_for([message_id]) if p["id"] == proposal_id)


def dismiss_proposal(proposal_id: str, user: dict) -> dict:
    row = _get(proposal_id, user)
    _claim(proposal_id, "dismissed")
    return _one(row["message_id"], proposal_id)
