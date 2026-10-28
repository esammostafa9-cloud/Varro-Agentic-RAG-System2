"""The workspace as a graph: documents, the person's conversations and the tasks, and what links
them. Everything is read from stored data, with no model call:

- a conversation links to each document its answers cited (weighted by how often);
- a task links to the document it was drafted or proposed from;
- two documents are "related" when their average passage embeddings are close, compared with
  how close the workspace's documents are to each other (a fixed cut-off would link everything
  in a workspace about one subject, and nothing in a varied one).

Conversations are private, so only the person's own appear.
"""

from functools import lru_cache

from app import db
from app.rag import vectorstore
from app.services import documents, workspaces

MAX_DOCUMENTS = 150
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
    return [p for p in _related_cached(workspace_id, fingerprint) if p[0] in allowed and p[1] in allowed]


def build(workspace_id: str, user_id: str) -> dict:
    workspaces.get_workspace(workspace_id)
    # Only documents that have been read: the others have no passages to link by yet.
    docs = [d for d in documents.list_documents(workspace_id) if d["status"] == "ready"]
    docs = sorted(docs, key=lambda d: d["created_at"], reverse=True)[:MAX_DOCUMENTS]
    doc_ids = {d["id"] for d in docs}
    nodes = [
        {
            "id": f"d:{d['id']}",
            "kind": "document",
            "ref": d["id"],
            "label": d["filename"],
            "doc_kind": d["kind"],
        }
        for d in docs
    ]
    edges: list[dict] = []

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
            "SELECT id, title, status, document_id FROM tasks WHERE workspace_id = ? AND status != 'draft' "
            "ORDER BY updated_at DESC LIMIT ?",
            (workspace_id, MAX_TASKS),
        ).fetchall()

    linked_convs = {conv for conv, _ in cited}
    for c in conversations:
        if c["id"] in linked_convs:  # a conversation that cited nothing has nothing to link
            nodes.append({"id": f"c:{c['id']}", "kind": "conversation", "ref": c["id"], "label": c["title"]})
    for (conv, doc), count in sorted(cited.items()):
        edges.append({"source": f"c:{conv}", "target": f"d:{doc}", "kind": "cited", "weight": count})
    for t in tasks:
        nodes.append(
            {"id": f"t:{t['id']}", "kind": "task", "ref": t["id"], "label": t["title"], "status": t["status"]}
        )
        if t["document_id"] in doc_ids:
            edges.append(
                {"source": f"t:{t['id']}", "target": f"d:{t['document_id']}", "kind": "task", "weight": 1}
            )
    for a, b, similarity in _related(workspace_id, docs):
        edges.append({"source": f"d:{a}", "target": f"d:{b}", "kind": "related", "weight": similarity})
    return {"nodes": nodes, "edges": edges}


def reset() -> None:
    _related_cached.cache_clear()
