"""A person's brief for the day: what to focus on, from the tasks assigned to them.

Written by the model only when the person asks, from their open tasks (titles, workspaces,
statuses and due dates, never documents), and kept for the rest of the day
so asking again costs nothing.
"""

import json
import logging
from datetime import date

from langchain_core.messages import HumanMessage, SystemMessage

from app import db
from app.errors import UnavailableError
from app.rag import llm, prompts
from app.security import clean_text
from app.services import chat, inbox, preferences
from app.services.agent.turn import clean_line

logger = logging.getLogger(__name__)

MAX_TASKS = 40


def _key(user: dict) -> str:
    return f"brief.{user['id']}"


def current(user: dict) -> dict:
    """Today's brief, if one was written today."""
    raw = db.get_setting(_key(user))
    try:
        saved = json.loads(raw) if raw else {}
    except ValueError:
        saved = {}
    if not isinstance(saved, dict) or saved.get("date") != date.today().isoformat():
        return {"text": None, "date": None}
    return {"text": str(saved.get("text") or ""), "date": saved["date"]}


def write(user: dict) -> dict:
    """Today's brief: the saved one, or a new one (one model call) when there is none yet."""
    saved = current(user)
    if saved["text"] is not None:
        return saved
    today = date.today().isoformat()
    open_tasks = [t for t in inbox.my_tasks(user) if t["status"] != "done"][:MAX_TASKS]
    if not open_tasks:
        text = "Nothing is assigned to you right now."
    else:
        lines = [
            " | ".join(
                part
                for part in (
                    clean_line(t["title"]),
                    clean_line(t["workspace_name"], 80),
                    t["status"],
                    f"due {t['due_date']}" if t["due_date"] else "no due date",
                )
                if part
            )
            for t in open_tasks
        ]
        messages = [
            SystemMessage(content=prompts.BRIEF_SYSTEM.format(today=today)),
            HumanMessage(content="<tasks>\n" + "\n".join(lines) + "\n</tasks>"),
        ]
        try:
            reply = llm.get_chat_model(preferences.provider_for(user)).invoke(messages)
        except Exception as exc:
            logger.warning("The brief could not be written (%s)", type(exc).__name__)
            raise UnavailableError(chat.friendly_error(exc)) from None
        written = clean_text(prompts.strip_reasoning(str(reply.content or "")), multiline=True)
        text = written[:3000] or "Nothing stands out today."
    db.set_setting(_key(user), json.dumps({"date": today, "text": text}))
    return {"text": text, "date": today}
