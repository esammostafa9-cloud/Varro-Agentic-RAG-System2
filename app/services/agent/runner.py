"""The agent working on a task it was given ("Run").

Someone who may change the task (whoever keeps it, or a manager) runs it. The agent only
reads: it lists and searches the documents and looks at tasks and people, never anyone's private
conversations. Its result is posted on the task as a comment marked as the agent's, with the
sources written in, and the task moves to Needs review, or to Waiting when the documents didn't
have what it needed. A person checks the work either way.
"""

import logging
import threading

from app import db
from app.errors import ConflictError, ForbiddenError, NotFoundError, UnavailableError, ValidationError
from app.rag import llm, prompts
from app.security import addresses_ai, clean_text
from app.services import access, chat, inbox, preferences, task_activity, tasks
from app.services.agent.loop import TOOLS_REJECTED, ToolsRejected, drop_refs, think
from app.services.agent.turn import AgentTurn

logger = logging.getLogger(__name__)

_running: set[str] = set()  # tasks being worked on now: one run at a time per task
_lock = threading.Lock()
# Runs at once, across everyone: each holds a server thread and makes several model calls.
_runs = threading.BoundedSemaphore(2)


def run_task(task_id: str, user: dict) -> dict:
    task = tasks.get_task(task_id, user)
    if not task["agent_assigned"]:
        raise ValidationError("Give the task to the Varro agent first.")
    if task["can"] != "all":
        raise ForbiddenError("Only whoever keeps this task, or a manager, can run it.")
    if task["status"] in ("draft", "done"):
        raise ValidationError("Only an open task can be run.")
    provider = preferences.provider_for(user)
    llm.ensure_available(provider)
    with _lock:
        if task_id in _running:
            raise ConflictError("The agent is already working on this task.")
        _running.add(task_id)
    if not _runs.acquire(blocking=False):
        with _lock:
            _running.discard(task_id)
        raise ConflictError("The agent is already doing two tasks. Try again in a minute.")
    try:
        return _run(task, user, provider)
    finally:
        _runs.release()
        with _lock:
            _running.discard(task_id)


def _run(task: dict, user: dict, provider: str) -> dict:
    turn = AgentTurn(
        conversation_id="",
        workspace_id=task["workspace_id"],
        user=user,
        role=access.workspace_role(user, task["workspace_id"]) or "viewer",
        question=prompts.RUN_QUESTION,
        history=[],
        document_ids=None,
        provider=provider,
        focus={**task, "steps": task_activity.steps(task["id"])},
        run=True,
    )
    turn.task_refs["T1"] = task["id"]
    thinking = think(turn)
    try:
        while True:
            next(thinking)  # the steps are not shown for a run
    except StopIteration as done:
        answer = prompts.normalize_citations(drop_refs(turn, done.value or ""))
    except ToolsRejected:
        # Not "the documents lack it": nothing was looked up. Leave the task as it is.
        raise UnavailableError(TOOLS_REJECTED) from None
    except Exception as exc:
        logger.warning("The agent could not run task %s (%s)", task["id"], type(exc).__name__)
        raise UnavailableError(chat.friendly_error(exc)) from None
    missing = not answer.strip() or answer.strip() == prompts.NOT_FOUND
    if missing:
        result = (
            "The documents don't have what this task needs, so nothing was done. "
            "Add the missing document, or say more in the task."
        )
    else:
        labels = {p.n: f"{p.filename}, p. {p.page}" if p.page else p.filename for p in turn.passages}
        result = clean_text(prompts.cite_inline(answer, labels), multiline=True)[:4000]
        if prompts.claims_action(result):  # a run only reads: whatever it says it drafted, it did not
            result = f"{result[: 4000 - len(prompts.NOTHING_QUEUED) - 2]}\n\n{prompts.NOTHING_QUEUED}"
    flagged = turn.tainted or addresses_ai(result)
    # The model took a while: the task, and what this person may do with it, may have changed.
    try:
        now = tasks.get_task(task["id"], user)
    except NotFoundError:
        raise ConflictError("The task was removed while the agent worked on it.") from None
    if not now["agent_assigned"] or now["can"] != "all" or now["status"] in ("draft", "done"):
        raise ConflictError("The task changed while the agent worked on it, so its result was not posted.")
    with db.connect() as conn:
        event_id = inbox.record(
            conn,
            task["id"],
            user["id"],
            "comment",
            body=result,
            detail={"origin": "agent", "flagged": flagged},
        )
    updated = tasks.update_task(task["id"], {"status": "blocked" if missing else "review"}, user)
    return {"task": updated, "result": inbox.event(event_id)}
