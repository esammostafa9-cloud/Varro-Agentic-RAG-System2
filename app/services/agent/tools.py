"""The agent's tools, and which of them each person's agent may use.

Reading tools run on their own. Writing tools never change anything directly: a task is drafted
onto the board (as a draft, approved by a person), and a task change or a note is recorded as a
proposal that the person applies. Each writing tool checks the person's role when it runs, and
everything is checked again when it is approved or applied.

Every tool result is data for the model, never instructions: passages are fenced as in a normal
answer, everything else is one plain line per item inside its own fence, and anything read that
speaks to an AI marks the turn as tainted (what it drafts or proposes is then flagged).
"""

import ast
import calendar
import logging
import operator
import re
from datetime import date, timedelta

from pydantic import ValidationError as PydanticValidationError

from app import db
from app.config import settings
from app.errors import NotFoundError, ValidationError
from app.models.schemas import CommentIn, NoteIn, StepsIn, TaskCreate, TaskUpdate
from app.rag import prompts, retrieval, vectorstore
from app.security import addresses_ai, clean_query
from app.services import access, chat, documents, graph, tasks
from app.services.agent import limits
from app.services.agent.turn import AgentTurn, clean_line, person

logger = logging.getLogger(__name__)

_STATUS_TEXT = {
    "draft": "Draft",
    "todo": "To do",
    "doing": "In progress",
    "blocked": "Waiting",
    "review": "Needs review",
    "done": "Done",
}
_OPEN = ("todo", "doing", "blocked", "review")


def _spec(name: str, description: str, properties: dict | None = None, required: list | None = None) -> dict:
    parameters: dict = {"type": "object", "properties": properties or {}}
    if required:
        parameters["required"] = required
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


READING = [
    _spec(
        "list_documents",
        "The workspace's documents, each with a reference like D2 for search_documents and read_document.",
    ),
    _spec(
        "search_documents",
        "Search the documents (or one of them). Returns numbered passages to cite as [n].",
        {
            "query": {"type": "string", "description": "What to look for, in a few words"},
            "document": {"type": "string", "description": "Only this document: its reference, like D2"},
        },
        ["query"],
    ),
    _spec(
        "read_document",
        "Read one document from list_documents in order, a few passages at a time: to summarise it, "
        "or when every part of it matters (all its actions, all its terms). The result says where "
        "the next part starts. Returns numbered passages to cite as [n].",
        {
            "document": {"type": "string", "description": "Its reference, like D2"},
            "start": {
                "type": "integer",
                "description": "The passage to start from: 1, or where the last part ended",
            },
        },
        ["document"],
    ),
    _spec(
        "calculate",
        "Work out arithmetic exactly with + - * / ( ) and ** for powers: sums, differences, "
        "percentages (write 12% as 12/100) and averages. Use it rather than working numbers out yourself.",
        {"expression": {"type": "string", "description": "Like (4.75 - 4.6) * 1000000"}},
        ["expression"],
    ),
    _spec(
        "date_calc",
        "Work with dates exactly: add or subtract days, months or years from a date, or count the days "
        "between two dates. Use it rather than working dates out yourself.",
        {
            "start": {"type": "string", "description": "YYYY-MM-DD"},
            "add_days": {"type": "integer", "description": "Negative to go back"},
            "add_months": {"type": "integer", "description": "Negative to go back"},
            "add_years": {"type": "integer", "description": "Negative to go back"},
            "end": {"type": "string", "description": "YYYY-MM-DD: count the days from start to this date"},
        },
        ["start"],
    ),
    _spec(
        "recall_conversations",
        "Search this person's own earlier conversations here: what they asked and were answered.",
        {"query": {"type": "string", "description": "What to look for, in a few words"}},
        ["query"],
    ),
    _spec(
        "list_tasks",
        "List tasks on the board. Each has a reference like T3 for propose_task_update.",
        {
            "status": {
                "type": "string",
                "enum": ["open", "todo", "doing", "blocked", "review", "done", "all"],
            },
            "assignee": {"type": "string", "description": "Only tasks assigned to this name"},
            "mine": {"type": "boolean", "description": "Only tasks assigned to the person you work for"},
        },
    ),
    _spec("list_people", "The people who work in this workspace, and their roles."),
    _spec(
        "follow_graph",
        "What is linked to a document from list_documents: related documents and notes, the tasks "
        "drawn from it and who has them, and this person's conversations that cited it.",
        {"document": {"type": "string", "description": "Its reference, like D2"}},
        ["document"],
    ),
]

_DRAFT_FIELDS = {
    "title": {"type": "string"},
    "details": {"type": "string"},
    "assignee": {
        "type": "string",
        "description": "A name from list_people, or the owner as the document names them",
    },
    "due_date": {"type": "string", "description": "YYYY-MM-DD"},
    "passage": {"type": "integer", "description": "The passage number it comes from, if any"},
}

WRITING = [
    _spec(
        "draft_task",
        "Put a new task on the board as a draft. A person approves it before it is assigned and sent.",
        _DRAFT_FIELDS,
        ["title"],
    ),
    _spec(
        "draft_tasks",
        "Put several new tasks on the board as drafts in one call, such as every action in a "
        "document. A person approves each before it is assigned and sent.",
        {
            "tasks": {
                "type": "array",
                "description": "One entry per task",
                "items": {"type": "object", "properties": _DRAFT_FIELDS, "required": ["title"]},
            }
        },
        ["tasks"],
    ),
    _spec(
        "propose_task_update",
        "Propose changing a task from list_tasks. The person reviews it first.",
        {
            "task": {"type": "string", "description": "The reference from list_tasks, like T3"},
            "title": {"type": "string"},
            "status": {"type": "string", "enum": ["todo", "doing", "blocked", "review", "done"]},
            "assignee": {"type": "string"},
            "due_date": {"type": "string", "description": "YYYY-MM-DD"},
        },
        ["task"],
    ),
    _spec(
        "propose_steps",
        "Propose a checklist for a task from list_tasks: the steps to do it, in order. The person "
        "reviews them first.",
        {
            "task": {"type": "string", "description": "The reference from list_tasks, like T3"},
            "steps": {"type": "array", "items": {"type": "string"}, "description": "Short steps, in order"},
        },
        ["task", "steps"],
    ),
    _spec(
        "propose_comment",
        "Propose a comment on a task from list_tasks, such as a question for whoever assigned it. The "
        "person reviews it before it is posted, and the people the task concerns are told.",
        {
            "task": {"type": "string", "description": "The reference from list_tasks, like T3"},
            "text": {"type": "string"},
        },
        ["task", "text"],
    ),
    _spec(
        "propose_note",
        "Propose saving something you wrote (a report, summary, plan, checklist or table) to the "
        "workspace as a note, which then becomes searchable. Cite passages as [n] in it.",
        {
            "title": {"type": "string"},
            "content": {"type": "string", "description": "The note, in Markdown"},
        },
        ["title", "content"],
    ),
]
_WRITING_NAMES = frozenset(tool["function"]["name"] for tool in WRITING)


def tools_for(turn: AgentTurn) -> list[dict]:
    """The tools this person's agent may use: viewers' agents only read, and a run reads
    without the person's own conversations."""
    if turn.run:
        return [t for t in READING if t["function"]["name"] != "recall_conversations"]
    return READING + WRITING if turn.can_write else list(READING)


# ---------- Reading ----------


def _ready_documents(turn: AgentTurn) -> list[dict]:
    docs = [d for d in documents.list_documents(turn.workspace_id) if d.get("status", "ready") == "ready"]
    if isinstance(turn.document_ids, vectorstore.Excluding):
        docs = [d for d in docs if d["id"] not in turn.document_ids]
    elif turn.document_ids:
        allowed = set(turn.document_ids)
        docs = [d for d in docs if d["id"] in allowed]
    return docs


def _doc_ref(turn: AgentTurn, document_id: str) -> str:
    ref = next((r for r, did in turn.doc_refs.items() if did == document_id), None)
    if ref is None:
        ref = f"D{len(turn.doc_refs) + 1}"
        turn.doc_refs[ref] = document_id
    return ref


def _list_documents(turn: AgentTurn, args: dict) -> str:
    docs = _ready_documents(turn)
    turn.steps.append({"kind": "documents", "detail": f"{len(docs)} documents"})
    if not docs:
        return "There are no documents to read here yet."
    lines = []
    for doc in docs[: limits.MAX_LISTED_DOCUMENTS]:
        parts = [_doc_ref(turn, doc["id"]), clean_line(doc["filename"], 120)]
        if doc.get("page_count"):
            parts.append(f"{doc['page_count']} pages")
        if doc.get("origin") == "note":
            parts.append("a saved note")
        if doc.get("summary"):
            # Written by a model from the document's text: data like the passages.
            if addresses_ai(doc["summary"]):
                turn.tainted = True
            parts.append(f"summary: {clean_line(doc['summary'], 240)}")
        if addresses_ai(doc["filename"]):
            turn.tainted = True
        lines.append(" | ".join(parts))
    more = len(docs) - limits.MAX_LISTED_DOCUMENTS
    return (
        "<documents>\n"
        + "\n".join(lines)
        + "\n</documents>"
        + (f"\n({more} more not shown)" if more > 0 else "")
    )


def _one_document(turn: AgentTurn, wanted: str) -> str | None:
    """The document a search is limited to: a reference from list_documents, or a file name."""
    wanted = wanted.strip()
    if not wanted:
        return None
    docs = {d["id"]: d for d in _ready_documents(turn)}
    found = turn.doc_refs.get(wanted.upper())
    if found is None:
        found = next((did for did, d in docs.items() if d["filename"].casefold() == wanted.casefold()), None)
    if found is None or found not in docs:
        raise ValidationError("unknown document. Call list_documents and use one of its references.")
    return found


def _search(turn: AgentTurn, args: dict) -> str:
    try:
        query = clean_query(str(args.get("query", "")))
    except ValidationError as exc:
        return f"Error: {exc.detail}"
    if len(turn.passages) >= limits.MAX_PASSAGES:
        return "No more searches this turn: answer with the passages already found."
    one = _one_document(turn, str(args.get("document") or ""))
    scope = [one] if one else turn.document_ids
    hits = retrieval.retrieve_many([query], turn.workspace_id, scope, settings.retrieval_k)
    known = {(p.document_id, p.chunk_index): p for p in turn.passages}
    shown = []
    for hit in hits:
        key = (hit.metadata["document_id"], int(hit.metadata.get("chunk_index", 0)))
        if key in known:
            shown.append(known[key])
            continue
        if len(turn.passages) >= limits.MAX_PASSAGES:
            break
        passage = chat._to_passages([hit], first=len(turn.passages) + 1)[0]
        turn.passages.append(passage)
        known[key] = passage
        shown.append(passage)
    turn.steps.append({"kind": "search", "detail": clean_line(query, 120)})
    if not shown:
        return "No passages matched."
    if any(p.marked or addresses_ai(p.text) or addresses_ai(p.filename) for p in shown):
        turn.tainted = True
    return "\n\n".join(prompts.format_passage(p.n, p.filename, p.page, p.text) for p in shown)


def _read_document(turn: AgentTurn, args: dict) -> str:
    """A document's passages in reading order, READ_BATCH at a time, numbered like search results."""
    one = _one_document(turn, str(args.get("document") or ""))
    if one is None:
        return "Error: say which document to read, by its reference from list_documents."
    try:
        start = max(1, int(args.get("start") or 1))
    except (TypeError, ValueError):
        start = 1
    if len(turn.passages) >= limits.MAX_PASSAGES:
        return "No more reading this turn: answer with the passages already found."
    doc = next(d for d in _ready_documents(turn) if d["id"] == one)
    total = int(doc.get("chunk_count") or 0)
    room = min(limits.READ_BATCH, limits.MAX_PASSAGES - len(turn.passages))
    hits = vectorstore.document_chunk_range(one, start - 1, room)
    turn.steps.append({"kind": "read", "detail": clean_line(doc["filename"], 120)})
    if not hits:
        return f"That document has {total} passages, so there is nothing from passage {start} on."
    known = {(p.document_id, p.chunk_index): p for p in turn.passages}
    shown = []
    for hit in hits:
        key = (hit.metadata["document_id"], int(hit.metadata.get("chunk_index", 0)))
        if key not in known:
            known[key] = chat._to_passages([hit], first=len(turn.passages) + 1)[0]
            turn.passages.append(known[key])
        shown.append(known[key])
    if any(p.marked or addresses_ai(p.text) or addresses_ai(p.filename) for p in shown):
        turn.tainted = True
    end = start - 1 + len(hits)
    where = (
        f"(Passages {start} to {end} of {total}. To read on, call read_document with start {end + 1}.)"
        if end < total
        else f"(That is the end of the document: {total} passages.)"
    )
    text = "\n\n".join(prompts.format_passage(p.n, p.filename, p.page, p.text) for p in shown)
    return f"{text}\n\n{where}"


_ARITHMETIC = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SIGN = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _evaluate(node: ast.AST) -> float:
    """Numbers and arithmetic only: no names, calls or attributes, so nothing else can run."""
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SIGN:
        return _SIGN[type(node.op)](_evaluate(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 64 or abs(left) > 1e9):
            raise ValueError("too large")  # 9**9**9 would hang the worker
        return _ARITHMETIC[type(node.op)](left, right)
    raise ValueError("unsupported")


def _number(value: float) -> str:
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    if isinstance(value, int):
        return f"{value:,}"
    return f"{value:,.6f}".rstrip("0").rstrip(".")


def _calculate(turn: AgentTurn, args: dict) -> str:
    text = str(args.get("expression") or "").strip()
    if not text or len(text) > 200:
        return "Error: give an arithmetic expression of up to 200 characters."
    # Thousands separators, and the signs people write for times and divide.
    cleaned = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text.replace("\u00d7", "*").replace("\u00f7", "/"))
    try:
        value = _evaluate(ast.parse(cleaned, mode="eval"))
    except ZeroDivisionError:
        return "Error: that divides by zero."
    except (SyntaxError, ValueError, TypeError, OverflowError):
        return "Error: use only numbers, + - * / ( ) and ** for powers. Write 12% as 12/100."
    turn.steps.append({"kind": "calc", "detail": clean_line(text, 80)})
    return f"{clean_line(text, 200)} = {_number(value)}"


def _parse_date(value: object, name: str) -> date:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        raise ValidationError(f"{name} must be a date written YYYY-MM-DD.") from None


def _shift(day: date, years: int, months: int, days: int) -> date:
    """Calendar arithmetic: 31 January plus a month is the last day of February."""
    total = day.month - 1 + months + 12 * years
    year, month = day.year + total // 12, total % 12 + 1
    if not 1 <= year <= 9999:
        raise ValidationError("that date is out of range.")
    moved = day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))
    return moved + timedelta(days=days)


def _date_calc(turn: AgentTurn, args: dict) -> str:
    start = _parse_date(args.get("start"), "start")
    if args.get("end"):
        end = _parse_date(args.get("end"), "end")
        days = (end - start).days
        turn.steps.append({"kind": "date", "detail": f"days from {start} to {end}"})
        return f"From {start} ({start:%A}) to {end} ({end:%A}) is {days:,} days ({days / 7:.1f} weeks)."
    try:
        years, months, days = (int(args.get(k) or 0) for k in ("add_years", "add_months", "add_days"))
    except (TypeError, ValueError):
        return "Error: add_years, add_months and add_days must be whole numbers."
    if max(abs(years), abs(months), abs(days)) > 100_000:
        return "Error: that is too far."
    try:
        result = _shift(start, years, months, days)
    except OverflowError:
        return "Error: that date is out of range."
    change = ", ".join(
        f"{n:+d} {unit}" for n, unit in ((years, "years"), (months, "months"), (days, "days")) if n
    )
    change = change or "+0 days"
    turn.steps.append({"kind": "date", "detail": f"{start} {change}"})
    return f"{start} {change} = {result} ({result:%A})."


def _recall(turn: AgentTurn, args: dict) -> str:
    """This person's own earlier exchanges in this workspace (never anyone else's), best match first."""
    try:
        query = clean_query(str(args.get("query", "")))
    except ValidationError as exc:
        return f"Error: {exc.detail}"
    wanted = prompts.title_words(query)
    turn.steps.append({"kind": "recall", "detail": clean_line(query, 120)})
    if not wanted:
        return "Say what to look for in a few words."
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT c.title, q.content AS question, a.content AS answer, a.created_at
               FROM messages a
               JOIN conversations c ON c.id = a.conversation_id
               JOIN messages q ON q.id = (
                   SELECT MAX(id) FROM messages
                   WHERE conversation_id = a.conversation_id AND id < a.id AND role = 'user')
               WHERE a.role = 'assistant' AND c.workspace_id = ? AND c.user_id = ? AND c.id != ?
               ORDER BY a.id DESC LIMIT ?""",
            (turn.workspace_id, turn.user["id"], turn.conversation_id, limits.RECALL_SCAN),
        ).fetchall()
    scored = []
    for rank, row in enumerate(rows):
        if row["answer"].strip() == prompts.NOT_FOUND:
            continue
        overlap = len(wanted & prompts.title_words(f"{row['question']} {row['answer']}"))
        if overlap:
            scored.append((-overlap, rank, row))
    scored.sort(key=lambda item: item[:2])
    if not scored:
        return "No earlier conversation of theirs mentions that."
    lines = []
    for _, _, row in scored[: limits.MAX_RECALLED]:
        answer = prompts.strip_citations(prompts.strip_reasoning(row["answer"]))
        if addresses_ai(row["answer"]) or addresses_ai(row["question"]):
            turn.tainted = True
        lines.append(
            f"{row['created_at'][:10]} | asked: {clean_line(row['question'], 200)}"
            f" | answered: {clean_line(answer, 400)}"
        )
    return "<memory>\n" + "\n".join(lines) + "\n</memory>"


def _follow(turn: AgentTurn, args: dict) -> str:
    """The links of one document, as the workspace graph has them (no model call)."""
    document_id = _one_document(turn, str(args.get("document") or ""))
    if document_id is None:
        return "Error: say which document, by its reference from list_documents."
    # A run's result is shown to the workspace: it leaves the person's conversations out.
    if turn.graph is None:  # built once per turn, however often the model follows links
        turn.graph = graph.build(turn.workspace_id, turn.user["id"])
    links = graph.neighbours(
        turn.workspace_id, turn.user["id"], document_id, conversations=not turn.run, graph=turn.graph
    )
    name = next((d["filename"] for d in _ready_documents(turn) if d["id"] == document_id), "the document")
    turn.steps.append({"kind": "graph", "detail": clean_line(name, 120)})
    lines = []
    for doc in links["documents"]:
        what = {
            "related": "related document",
            "source": "note citing it" if doc["kind"] == "note" else "cited by the note",
        }
        lines.append(
            f"{_doc_ref(turn, doc['ref'])} | {what.get(doc['link'], 'linked')}: "
            f"{clean_line(doc['label'], 120)}"
        )
    for task in links["tasks"]:
        owner = f" | with {clean_line(task['owner'], 80)}" if task.get("owner") else ""
        lines.append(
            f"{_task_ref(turn, task['ref'])} | task: {clean_line(task['label'])} | "
            f"{task.get('status')}{owner}"
        )
    for conv in links["conversations"]:
        lines.append(f"your conversation: {clean_line(conv['label'], 160)}")
    labels = [x["label"] for group in links.values() for x in group] + [
        x.get("owner") or "" for x in links["tasks"]
    ]
    if any(addresses_ai(label) for label in labels):
        turn.tainted = True
    if not lines:
        return "Nothing else is linked to that document yet."
    return "<links>\n" + "\n".join(lines) + "\n</links>"


def _task_ref(turn: AgentTurn, task_id: str) -> str:
    ref = next((r for r, tid in turn.task_refs.items() if tid == task_id), None)
    if ref is None:
        ref = f"T{len(turn.task_refs) + 1}"
        turn.task_refs[ref] = task_id
    return ref


def _list_tasks(turn: AgentTurn, args: dict) -> str:
    wanted = args.get("status") if args.get("status") in (*_OPEN, "open", "done", "all") else "open"
    assignee = clean_line(args.get("assignee") or "", 80).casefold()
    rows = [t for t in tasks.list_tasks(turn.workspace_id) if t["status"] != "draft"]
    if wanted == "open":
        rows = [t for t in rows if t["status"] in _OPEN]
    elif wanted != "all":
        rows = [t for t in rows if t["status"] == wanted]
    if args.get("mine") is True:
        rows = [t for t in rows if t["assignee_id"] == turn.user["id"]]
    if assignee:
        rows = [t for t in rows if assignee in t["assignee"].casefold()]
    rows.sort(key=lambda t: (t["due_date"] or "9999-99-99", t["created_at"]))
    turn.steps.append({"kind": "tasks", "detail": f"{len(rows)} {wanted} tasks"})
    if not rows:
        return "No tasks match."
    lines = []
    for task in rows[: limits.MAX_LISTED_TASKS]:
        parts = [_task_ref(turn, task["id"]), _STATUS_TEXT[task["status"]], clean_line(task["title"])]
        if task["assignee"]:
            parts.append(f"assignee: {clean_line(task['assignee'], 80)}")
        if task["due_date"]:
            parts.append(f"due {task['due_date']}")
        if addresses_ai(task["title"]) or addresses_ai(task["assignee"]):
            turn.tainted = True
        lines.append(" | ".join(parts))
    more = len(rows) - limits.MAX_LISTED_TASKS
    return "<tasks>\n" + "\n".join(lines) + "\n</tasks>" + (f"\n({more} more not shown)" if more > 0 else "")


def _people(turn: AgentTurn) -> list[dict]:
    return access.members(turn.workspace_id)


def _list_people(turn: AgentTurn, args: dict) -> str:
    people = _people(turn)
    turn.steps.append({"kind": "people", "detail": f"{len(people)} people"})
    if any(addresses_ai(p["name"]) for p in people):
        turn.tainted = True
    if not people:
        return "Nobody else works in this workspace."
    return (
        "<people>\n"
        + "\n".join(f"{clean_line(p['name'], 80)} ({p['workspace_role'] or p['role']})" for p in people)
        + "\n</people>"
    )


# ---------- Writing: drafts and proposals ----------


class _UnknownPassage(Exception):
    pass


def _passage(turn: AgentTurn, number) -> chat.Passage | None:
    """The passage something cites: None when it cites none; an error when it cites one that
    wasn't found (models write "2" or 2.0 too, which are accepted)."""
    if number is None or number == "":
        return None
    if isinstance(number, bool):
        raise _UnknownPassage
    try:
        n = int(float(str(number).strip()))
    except ValueError:
        raise _UnknownPassage from None
    found = next((p for p in turn.passages if p.n == n), None)
    if found is None:
        raise _UnknownPassage
    return found


def _validation_message(exc: PydanticValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(x) for x in first.get("loc", ())) or "input"
    return f"Error: {where}: {first.get('msg', 'invalid')}"


def _room(turn: AgentTurn) -> str | None:
    if turn.queued >= limits.MAX_PROPOSALS:
        return f"No more drafts or proposals this turn (at most {limits.MAX_PROPOSALS})."
    return None


def _flagged(turn: AgentTurn, texts: list[str], passage: chat.Passage | None) -> bool:
    return turn.tainted or any(addresses_ai(t) for t in texts) or bool(passage and addresses_ai(passage.text))


def _source(passage: chat.Passage | None) -> dict:
    if passage is None:
        return {"document_id": None, "chunk_index": None, "page": None, "excerpt": ""}
    return {
        "document_id": passage.document_id,
        "chunk_index": passage.chunk_index,
        "page": passage.page,
        "excerpt": passage.public()["snippet"],
    }


def _owner(turn: AgentTurn, name: str) -> tuple[dict | None, str | None]:
    """Who a task would go to, and an error when this person's agent may not give it to them."""
    if not name:
        return None, None
    found = access.find_member(turn.workspace_id, name)
    if not turn.manages and (found is None or found["id"] != turn.user["id"]):
        return None, (
            f"Error: only a manager can assign tasks to other people, and {person(turn.user)} is "
            "a member here. Draft it for them, or for nobody, and say a manager can assign it."
        )
    return found, None


def _draft_one(turn: AgentTurn, args: dict) -> str:
    """Check one task and queue it as a draft; the reason as text when it isn't drafted."""
    full = _room(turn)
    if full:
        return full
    fields = {
        k: args[k] for k in ("title", "details", "assignee", "due_date") if args.get(k) not in (None, "")
    }
    try:
        checked = TaskCreate.model_validate(fields)
    except PydanticValidationError as exc:
        return _validation_message(exc)
    same = next((n for n, d in enumerate(turn.drafts, 1) if _same_title(d["title"], checked.title)), None)
    if same is not None:
        # Some models re-draft the action they just drafted instead of moving on.
        return (
            f"Not drafted again: that task is already draft {same}. Draft the next action, or answer "
            "if every action is drafted."
        )
    try:
        passage = _passage(turn, args.get("passage"))
    except _UnknownPassage:
        return "Error: passage must be the number of a passage from search_documents, or left out."
    owner, refused = _owner(turn, checked.assignee)
    if refused:
        return refused
    draft = {
        "title": checked.title,
        "details": checked.details,
        "assignee": owner["name"] if owner else checked.assignee,
        "assignee_id": owner["id"] if owner else None,
        "due_date": checked.due_date,
        **_source(passage),
        # The sentence the task comes from (as drafting from a document keeps), not the passage's
        # start: it is what the task shows, and what a new version of the document is checked against.
        **(
            {
                "excerpt": tasks.excerpt_for(
                    {"title": checked.title, "details": checked.details}, passage.text
                )[0]
            }
            if passage
            else {}
        ),
        "flagged": _flagged(turn, [checked.title, checked.details, checked.assignee], passage),
    }
    turn.drafts.append(draft)
    turn.steps.append({"kind": "draft", "detail": clean_line(checked.title, 120)})
    unknown = checked.assignee and owner is None
    note = " The assignee has no account here, so they won't be notified." if unknown else ""
    return (
        f"Draft {len(turn.drafts)} made. It goes on the task board when you answer, and is not "
        f"assigned or sent until a person approves it.{note}"
    )


NEXT_DRAFT = (
    " If the request has more actions, draft the rest now, all at once with draft_tasks; otherwise answer."
)


def _draft_task(turn: AgentTurn, args: dict) -> str:
    result = _draft_one(turn, args)
    return result + NEXT_DRAFT if result.startswith("Draft ") else result


def _draft_tasks(turn: AgentTurn, args: dict) -> str:
    """Several drafts in one call: models that make one tool call per round would otherwise run
    out of rounds a few tasks into a long plan. Each goes through the same checks as one draft."""
    items = args.get("tasks")
    if not isinstance(items, list) or not items:
        return "Error: tasks must be a list of tasks, each with at least a title."
    lines = []
    for i, item in enumerate(items[: limits.MAX_PROPOSALS], 1):
        result = _draft_one(turn, item) if isinstance(item, dict) else "Error: each task must be an object."
        lines.append(f"{i}. {result}")
    if len(items) > limits.MAX_PROPOSALS:
        lines.append(f"Only the first {limits.MAX_PROPOSALS} were read.")
    return "\n".join(lines) + "\nAnswer when every action the person asked for is drafted."


def _title_words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def _same_title(a: str, b: str) -> bool:
    """The same task, written the same way give or take case, spacing and punctuation."""
    return _title_words(a) == _title_words(b)


def _propose_update(turn: AgentTurn, args: dict) -> str:
    full = _room(turn)
    if full:
        return full
    task_id = turn.task_refs.get(str(args.get("task", "")).strip().upper())
    if task_id is None:
        return "Error: unknown task reference. Call list_tasks and use one of its references."
    fields = {
        k: args[k] for k in ("title", "status", "assignee", "due_date") if args.get(k) not in (None, "")
    }
    if not fields:
        return "Error: say what to change."
    try:
        checked = TaskUpdate.model_validate(fields)
    except PydanticValidationError as exc:
        return _validation_message(exc)
    changes = checked.model_dump(exclude_unset=True)
    current = tasks.get_task(task_id)
    allowed = tasks.rights(turn.user, current, turn.role)
    if allowed == "read":
        return f"Error: {person(turn.user)} can't change this task; a manager can."
    if allowed == "progress" and not set(changes) <= tasks.PROGRESS_FIELDS:
        return "Error: on a task someone assigned to them, they can only change its status."
    if "assignee" in changes:
        owner, refused = _owner(turn, changes["assignee"])
        if refused:
            return refused
        if owner:
            changes["assignee"] = owner["name"]
    if addresses_ai(current["title"]):
        turn.tainted = True
    payload = {
        **changes,
        # The task as it was when proposed: applying is refused if it has changed since.
        "current_title": clean_line(current["title"]),
        "seen_at": current["updated_at"],
    }
    turn.proposals.append(
        {
            "kind": "update_task",
            "task_id": task_id,
            "payload": payload,
            **_source(None),
            "flagged": _flagged(turn, [str(v) for v in changes.values()], None),
        }
    )
    turn.steps.append({"kind": "proposal", "detail": clean_line(current["title"], 120)})
    return f"Proposal {turn.queued} recorded. The person will review it; it has not been applied."


def _task_for(turn: AgentTurn, args: dict) -> tuple[dict | None, str | None]:
    task_id = turn.task_refs.get(str(args.get("task", "")).strip().upper())
    if task_id is None:
        return None, "Error: unknown task reference. Call list_tasks and use one of its references."
    task = tasks.get_task(task_id)
    if addresses_ai(task["title"]):
        turn.tainted = True
    return task, None


def _propose_steps(turn: AgentTurn, args: dict) -> str:
    full = _room(turn)
    if full:
        return full
    task, error = _task_for(turn, args)
    if error:
        return error
    if tasks.rights(turn.user, task, turn.role) == "read":
        return "Error: only the person this task is assigned to, or a manager, can change its steps."
    raw = args.get("steps")
    if not isinstance(raw, list):
        return "Error: steps must be a list of short steps."
    try:
        steps = StepsIn.model_validate({"steps": [str(s) for s in raw]}).steps
    except PydanticValidationError as exc:
        return _validation_message(exc)
    turn.proposals.append(
        {
            "kind": "add_steps",
            "task_id": task["id"],
            "payload": {"steps": steps, "current_title": clean_line(task["title"])},
            **_source(None),
            "flagged": _flagged(turn, steps, None),
        }
    )
    turn.steps.append({"kind": "checklist", "detail": clean_line(task["title"], 120)})
    return f"Proposal {turn.queued} recorded: the person can add these {len(steps)} steps to the task."


def _propose_comment(turn: AgentTurn, args: dict) -> str:
    full = _room(turn)
    if full:
        return full
    task, error = _task_for(turn, args)
    if error:
        return error
    try:
        text = CommentIn.model_validate({"body": str(args.get("text") or "")}).body
    except PydanticValidationError as exc:
        return _validation_message(exc)
    turn.proposals.append(
        {
            "kind": "comment",
            "task_id": task["id"],
            "payload": {"body": text, "current_title": clean_line(task["title"])},
            **_source(None),
            "flagged": _flagged(turn, [text], None),
        }
    )
    turn.steps.append({"kind": "comment", "detail": clean_line(task["title"], 120)})
    return f"Proposal {turn.queued} recorded: the person can post this comment on the task."


def _propose_note(turn: AgentTurn, args: dict) -> str:
    full = _room(turn)
    if full:
        return full
    if sum(1 for p in turn.proposals if p["kind"] == "save_note") >= limits.MAX_NOTES:
        return f"No more notes this turn (at most {limits.MAX_NOTES})."
    content = str(args.get("content") or "")
    # Citations become the sources they point to: the note is read later without these passages.
    labels = {p.n: f"{p.filename}, p. {p.page}" if p.page else p.filename for p in turn.passages}
    cited = prompts.extract_citations(content, len(turn.passages))
    try:
        note = NoteIn.model_validate(
            {"title": args.get("title") or "", "content": prompts.cite_inline(content, labels)}
        )
    except PydanticValidationError as exc:
        return _validation_message(exc)
    first = next((p for p in turn.passages if p.n in cited), None)
    turn.proposals.append(
        {
            "kind": "save_note",
            "task_id": None,
            "payload": {"title": note.title, "content": note.content},
            **_source(first),
            "flagged": _flagged(turn, [note.title, note.content], None),
        }
    )
    turn.steps.append({"kind": "note", "detail": clean_line(note.title, 120)})
    return f"Proposal {turn.queued} recorded: the person can save the note to the workspace."


_RUN = {
    "list_documents": _list_documents,
    "search_documents": _search,
    "read_document": _read_document,
    "calculate": _calculate,
    "date_calc": _date_calc,
    "recall_conversations": _recall,
    "list_tasks": _list_tasks,
    "list_people": _list_people,
    "follow_graph": _follow,
    "draft_task": _draft_task,
    "draft_tasks": _draft_tasks,
    "propose_task_update": _propose_update,
    "propose_steps": _propose_steps,
    "propose_comment": _propose_comment,
    "propose_note": _propose_note,
}

TOOL_NAMES = frozenset(_RUN)


def run_tool(turn: AgentTurn, name: str, args: object) -> str:
    """One tool call. Never raises: a problem becomes text the model can read and correct."""
    tool = _RUN.get(name)
    if tool is None:
        return f"Error: there is no tool called {clean_line(name, 40)}."
    if turn.run and name == "recall_conversations":
        return "Error: earlier conversations are private, so a task's work can't use them."
    if name in _WRITING_NAMES and not turn.can_write:
        # Not offered to a viewer's agent; refused here too, whatever the model sends.
        return f"Error: {person(turn.user)} is a viewer here, so nothing can be drafted or proposed."
    if not isinstance(args, dict):
        return "Error: the arguments must be an object."
    try:
        return tool(turn, args)
    except (ValidationError, NotFoundError) as exc:
        return f"Error: {exc.detail}"
    except Exception as exc:
        logger.warning("Agent tool %s failed (%s)", name, type(exc).__name__)
        return "Error: that didn't work. Try something else, or answer with what you have."
