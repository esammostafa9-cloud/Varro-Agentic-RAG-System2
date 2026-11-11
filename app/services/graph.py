"""The workspace as a graph: documents and notes, the person's conversations, the tasks and the
people they are with, and what links them. Everything is read from stored data, with no model call:

- a conversation links to each document its answers cited (weighted by how often), and to the
  person's other conversations about the same thing (their first questions share most words);
- a task links to the document it was drafted or proposed from, to the conversation the agent
  drafted it in, and to whoever it is assigned to (a person, or the Varro agent);
- a note links to the documents it cites (their names are written in it);
- two documents are "related" when their average passage embeddings are close, compared with
  how close the workspace's documents are to each other (a fixed cut-off would link everything
  in a workspace about one subject, and nothing in a varied one).

Conversations are private, so only the person's own appear. The agent follows the same links
(neighbours) to find what else bears on a document.
"""

import logging
from functools import lru_cache

from app import db
from app.rag import prompts, vectorstore
from app.services import documents, workspaces

logger = logging.getLogger(__name__)

MAX_DOCUMENTS = 150
MAX_NOTES = 30  # notes whose sources are looked up
NOTE_CHUNKS = 20  # of each note's passages
SIMILAR = 0.4  # share of their words two conversations' first questions have in common
AGENT_LABEL = "Varro agent"
MAX_CONVERSATIONS = 75
MAX_TASKS = 100
RELATED_PER_DOCUMENT = 2
RELATED_FLOOR = 0.75  # never related below this, whatever the spread
RELATED_SPREAD = 0.5  # how many standard deviations above the workspace's average similarity


def related_pairs(centroids: dict[str, list[float]]) -> list[tuple[str, str, float]]:
    """Each document's closest documents, kept when clearly closer than the workspace's usual."""
    import numpy as np

    ids = sorted(centroids)
    if len(ids) < 2:
        return []
    matrix = np.asarray([centroids[i] for i in ids], dtype=np.float32)
    sims = matrix @ matrix.T
    upper = sims[np.triu_indices(len(ids), k=1)]
    cutoff = (
        max(RELATED_FLOOR, float(upper.mean() + RELATED_SPREAD * upper.std())) if len(upper) > 2 else 0.85
    )
    pairs: dict[tuple[str, str], float] = {}
    for i, doc_id in enumerate(ids):
        order = np.argsort(-sims[i])
        kept = 0
        for j in order:
            if j == i:
                continue
            if sims[i, j] < cutoff or kept >= RELATED_PER_DOCUMENT:
                break
            key = tuple(sorted((doc_id, ids[j])))
            pairs[key] = round(float(sims[i, j]), 3)  # type: ignore[index]
            kept += 1
    return [(a, b, s) for (a, b), s in sorted(pairs.items())]


@lru_cache(maxsize=16)
def _related_cached(workspace_id: str, fingerprint: tuple) -> tuple:
    return tuple(related_pairs(vectorstore.document_centroids(workspace_id)))


def _related(workspace_id: str, docs: list[dict]) -> list[tuple[str, str, float]]:
    # Recomputed only when the workspace's documents change.
    fingerprint = tuple(sorted((d["id"], d["chunk_count"]) for d in docs))
    allowed = {d["id"] for d in docs}
    try:
        pairs = _related_cached(workspace_id, fingerprint)  # a failure isn't cached: retried next time
    except Exception as exc:  # the links between documents are extra: the graph shows without them
        logger.warning("Related documents unavailable for the graph (%s)", type(exc).__name__)
        return []
    return [p for p in pairs if p[0] in allowed and p[1] in allowed]


def build(workspace_id: str, user_id: str) -> dict:
    workspaces.get_workspace(workspace_id)
    # Only documents that have been read: the others have no passages to link by yet.
    ready = [d for d in documents.list_documents(workspace_id) if d["status"] == "ready"]
    docs = sorted(ready, key=lambda d: d["created_at"], reverse=True)[:MAX_DOCUMENTS]
    doc_ids = {d["id"] for d in docs}
    nodes = [
        {
            "id": f"d:{d['id']}",
            "kind": "note" if d.get("origin") == "note" else "document",
            "ref": d["id"],
            "label": d["filename"],
            "doc_kind": d["kind"],
        }
        for d in docs
    ]
    edges: list[dict] = []
    edges += _note_sources(docs)

    with db.connect() as conn:
        conversations = conn.execute(
            "SELECT id, title FROM conversations WHERE workspace_id = ? AND user_id = ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (workspace_id, user_id, MAX_CONVERSATIONS),
        ).fetchall()
        conv_ids = [c["id"] for c in conversations]
        cited: dict[tuple[str, str], int] = {}
        if conv_ids:
            marks = ",".join("?" for _ in conv_ids)
            rows = conn.execute(
                f"SELECT conversation_id, sources FROM messages WHERE role = 'assistant' "  # noqa: S608
                f"AND sources IS NOT NULL AND conversation_id IN ({marks})",
                conv_ids,
            )
            for row in rows:
                for source in documents._cited_sources(row["sources"]):
                    if source["document_id"] in doc_ids:
                        key = (row["conversation_id"], source["document_id"])
                        cited[key] = cited.get(key, 0) + 1
        tasks = conn.execute(
            "SELECT t.id, t.title, t.status, t.document_id, t.conversation_id, t.assignee_id, "
            "t.agent_assigned, u.name AS person FROM tasks t LEFT JOIN users u ON u.id = t.assignee_id "
            "WHERE t.workspace_id = ? AND t.status != 'draft' ORDER BY t.updated_at DESC LIMIT ?",
            (workspace_id, MAX_TASKS),
        ).fetchall()

    # Only this person's own conversations, linked to what they cited and the tasks drafted in them.
    own = {c["id"] for c in conversations}
    drafted_in = {t["conversation_id"] for t in tasks if t["conversation_id"] in own}
    linked_convs = {conv for conv, _ in cited} | drafted_in
    shown = [c for c in conversations if c["id"] in linked_convs]  # one that links nothing is left out
    for c in shown:
        nodes.append({"id": f"c:{c['id']}", "kind": "conversation", "ref": c["id"], "label": c["title"]})
    for (conv, doc), count in sorted(cited.items()):
        edges.append({"source": f"c:{conv}", "target": f"d:{doc}", "kind": "cited", "weight": count})
    edges += _similar_conversations(shown)
    people: dict[str, str] = {}
    for t in tasks:
        nodes.append(
            {"id": f"t:{t['id']}", "kind": "task", "ref": t["id"], "label": t["title"], "status": t["status"]}
        )
        if t["document_id"] in doc_ids:
            edges.append(
                {"source": f"t:{t['id']}", "target": f"d:{t['document_id']}", "kind": "task", "weight": 1}
            )
        if t["conversation_id"] in drafted_in:
            edges.append(
                {
                    "source": f"t:{t['id']}",
                    "target": f"c:{t['conversation_id']}",
                    "kind": "drafted",
                    "weight": 1,
                }
            )
        owner = "agent" if t["agent_assigned"] else t["assignee_id"]
        if owner:
            people[owner] = AGENT_LABEL if owner == "agent" else (t["person"] or "Someone")
            edges.append({"source": f"t:{t['id']}", "target": f"p:{owner}", "kind": "assigned", "weight": 1})
    for person_id, name in people.items():
        nodes.append({"id": f"p:{person_id}", "kind": "person", "ref": person_id, "label": name})
    for a, b, similarity in _related(workspace_id, docs):
        edges.append({"source": f"d:{a}", "target": f"d:{b}", "kind": "related", "weight": similarity})
    # A large workspace shows its newest documents: the page says so rather than leave the rest out quietly.
    return {"nodes": nodes, "edges": edges, "documents_shown": len(docs), "documents_total": len(ready)}


def _similar_conversations(conversations: list) -> list[dict]:
    """Conversations about the same thing: their titles (the first question) share most words.
    Each keeps its two closest."""
    words = {c["id"]: prompts.title_words(c["title"]) for c in conversations}
    pairs: list[tuple[float, str, str]] = []
    ids = list(words)
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            shared = words[a] & words[b]
            if len(shared) >= 2:
                score = len(shared) / len(words[a] | words[b])
                if score >= SIMILAR:
                    pairs.append((score, a, b))
    pairs.sort(reverse=True)
    kept: dict[str, int] = {}
    edges = []
    for score, a, b in pairs:
        if kept.get(a, 0) < 2 and kept.get(b, 0) < 2:
            kept[a] = kept.get(a, 0) + 1
            kept[b] = kept.get(b, 0) + 1
            edges.append(
                {"source": f"c:{a}", "target": f"c:{b}", "kind": "similar", "weight": round(score, 2)}
            )
    return edges


def _note_sources(docs: list[dict]) -> list[dict]:
    """A note to the documents it cites: their names are written in it, "(report.pdf, p. 3)"."""
    names = {d["filename"]: d["id"] for d in docs if d.get("origin") != "note"}
    edges = []
    for note in [d for d in docs if d.get("origin") == "note"][:MAX_NOTES]:
        text = " ".join(c.page_content for c in vectorstore.document_chunks(note["id"], limit=NOTE_CHUNKS))
        for name, doc_id in names.items():
            if f"({name}" in text or f"; {name}" in text:
                edges.append(
                    {"source": f"d:{note['id']}", "target": f"d:{doc_id}", "kind": "source", "weight": 1}
                )
    return edges


def neighbours(
    workspace_id: str,
    user_id: str,
    document_id: str,
    *,
    conversations: bool = True,
    graph: dict | None = None,
) -> dict:
    """What is linked to one document, for the agent: related documents and notes, the tasks
    drawn from it and who they are with, and (unless left out) the person's own conversations
    that cited it."""
    graph = graph or build(workspace_id, user_id)
    by_id = {n["id"]: n for n in graph["nodes"]}
    me = f"d:{document_id}"
    out: dict[str, list] = {"documents": [], "tasks": [], "conversations": []}
    for e in graph["edges"]:
        if me not in (e["source"], e["target"]):
            continue
        other = by_id.get(e["target"] if e["source"] == me else e["source"])
        if other is None:
            continue
        if other["kind"] in ("document", "note"):
            out["documents"].append({**other, "link": e["kind"]})
        elif other["kind"] == "task":
            owner = next(
                (
                    by_id[x["target"]]["label"]
                    for x in graph["edges"]
                    if x["source"] == other["id"] and x["kind"] == "assigned"
                ),
                None,
            )
            out["tasks"].append({**other, "owner": owner})
        elif other["kind"] == "conversation" and conversations:
            out["conversations"].append(other)
    return out


def reset() -> None:
    _related_cached.cache_clear()
