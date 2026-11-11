"""How Varro holds up with thousands of documents: reading speed, search accuracy and the
time the pages and searches take as the library grows.

Usage, from the project root inside the virtual environment:

    python -m eval.scale_test                  # 2,000 documents, measured at 250, 1,000 and 2,000
    python -m eval.scale_test --docs 5000 --at 500 2000 5000

Everything runs in a temporary data folder with the real embeddings model and vector store, so
your own library is never touched. No model calls are made (summaries are off; nothing is
answered). Each document carries one unique fact, so search accuracy can be checked at scale.
Results are printed and written to eval/scale_results.md and eval/scale_results.json.
"""

import argparse
import json
import os
import random
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "scale_results"
QUERIES_PER_STAGE = 40
BUILD = "keyword index build + first search"
CHANGE = "keyword index after one document changes"

TOPICS = {
    "fleet": ["bikes", "batteries", "docks", "chargers", "depots", "riders", "repairs", "tyres"],
    "finance": ["invoices", "budgets", "refunds", "payroll", "audits", "forecasts", "grants", "fees"],
    "people": ["hiring", "onboarding", "leave", "training", "rotas", "reviews", "contracts", "benefits"],
    "safety": [
        "helmets",
        "incidents",
        "inspections",
        "lighting",
        "signage",
        "drills",
        "permits",
        "first aid",
    ],
    "it": ["laptops", "accounts", "backups", "networks", "licences", "printers", "passwords", "patches"],
}
PLACES = [
    "Kelana",
    "Bayan Lepas",
    "Georgetown",
    "Ipoh",
    "Shah Alam",
    "Klang",
    "Melaka",
    "Kuantan",
    "Seremban",
]
TEMPLATES = [
    "The {topic} team reviewed {a} and {b} for {place} during the {month} cycle.",
    "Any change to {a} at {place} must be approved by the {topic} lead before it starts.",
    "In {month}, {place} reported fewer problems with {a} after the new {b} schedule began.",
    "Staff at {place} should log {a} issues within two working days, with photos of the {b}.",
    "The {topic} handbook says {a} are checked weekly and {b} once a month at every site.",
    "Costs for {a} at {place} rose slightly, so the {topic} group asked for quotes on {b}.",
]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September"]


def make_document(i: int, rng: random.Random) -> tuple[str, bytes, dict]:
    """A document of a few paragraphs, with one fact that only it holds."""
    topic = rng.choice(list(TOPICS))
    words = TOPICS[topic]
    place = rng.choice(PLACES)
    site = f"Site {i:05d} {place}"
    code = f"REF-{i:05d}-{rng.randrange(1000, 9999)}"
    paragraphs = []
    for _ in range(rng.randrange(3, 9)):
        sentences = [
            rng.choice(TEMPLATES).format(
                topic=topic, a=rng.choice(words), b=rng.choice(words), place=place, month=rng.choice(MONTHS)
            )
            for _ in range(rng.randrange(3, 7))
        ]
        paragraphs.append(" ".join(sentences))
    fact = f"The permit reference for {site} is {code}."
    paragraphs.insert(rng.randrange(len(paragraphs) + 1), fact)
    text = f"{topic.title()} notes for {site}\n\n" + "\n\n".join(paragraphs) + "\n"
    name = f"{topic}-{i:05d}.{'md' if i % 3 == 0 else 'txt'}"
    return (
        name,
        text.encode(),
        {"question": f"What is the permit reference for {site}?", "code": code, "name": name},
    )


def _rss_mb() -> float:
    """This process's memory in use, in MB (Windows and Unix)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        kernel32, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        return counters.WorkingSetSize / 1e6
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e3


def _folder_mb(path: Path) -> float:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) / 1e6


def _timed(fn, repeat: int = 1) -> tuple[float, object]:
    """The median time of `repeat` calls, in ms, and the last result."""
    times, result = [], None
    for _ in range(repeat):
        start = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times), result


def _wait_until_read(workspace_id: str, total: int) -> None:
    from app import db

    while True:
        with db.connect() as conn:
            done = conn.execute(
                "SELECT COUNT(*) FROM documents WHERE workspace_id = ? AND status IN ('ready', 'failed')",
                (workspace_id,),
            ).fetchone()[0]
        if done >= total:
            return
        time.sleep(0.5)


def ingest(workspace_id: str, docs: list, start: int, stop: int) -> dict:
    """Add documents start..stop the way an upload does, waiting when the reading queue is full."""
    from app.errors import ConflictError
    from app.services import documents

    began = time.perf_counter()
    waits = 0
    for name, data, _ in docs[start:stop]:
        while True:
            try:
                documents.add_upload(workspace_id, name, data)
                break
            except ConflictError as exc:
                if exc.detail != documents.QUEUE_FULL:
                    raise  # too many failed files, say: waiting would never end
                waits += 1  # the reading queue is full: wait, as a person would
                time.sleep(0.2)
    _wait_until_read(workspace_id, stop)
    seconds = time.perf_counter() - began
    return {
        "added": stop - start,
        "seconds": round(seconds, 1),
        "per_minute": round((stop - start) / seconds * 60, 1),
        "queue_full_waits": waits,
    }


def measure(client, workspace_id: str, facts: list[dict], data_dir: Path, rng: random.Random) -> dict:
    from app import db
    from app.rag import keyword, retrieval
    from app.services.agent import AgentTurn, run_tool

    out: dict = {}
    with db.connect() as conn:
        out["documents"] = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        out["passages"] = conn.execute("SELECT COALESCE(SUM(chunk_count), 0) FROM documents").fetchone()[0]
        out["failed"] = conn.execute("SELECT COUNT(*) FROM documents WHERE status = 'failed'").fetchone()[0]

    def http(path):
        resp = client.get(path)
        if resp.status_code != 200:
            raise RuntimeError(f"{path} answered {resp.status_code}")
        return len(resp.content)

    pages = {}
    for label, path in (
        ("document list", f"/api/workspaces/{workspace_id}/documents"),
        ("document usage", f"/api/workspaces/{workspace_id}/document-usage"),
        ("workspaces", "/api/workspaces"),
        ("tasks", f"/api/workspaces/{workspace_id}/tasks"),
    ):
        ms, size = _timed(lambda p=path: http(p), repeat=3)
        pages[label] = {"ms": round(ms, 1), "kb": round(size / 1000, 1)}
    from app.services import graph as graph_service

    graph_service.reset()
    ms, size = _timed(lambda: http(f"/api/workspaces/{workspace_id}/graph"))
    pages["graph (first)"] = {"ms": round(ms, 1), "kb": round(size / 1000, 1)}
    ms, size = _timed(lambda: http(f"/api/workspaces/{workspace_id}/graph"), repeat=3)
    pages["graph (again)"] = {"ms": round(ms, 1), "kb": round(size / 1000, 1)}
    out["pages"] = pages

    sample = rng.sample(facts, min(QUERIES_PER_STAGE, len(facts)))
    keyword.invalidate(workspace_id)
    ms, _ = _timed(lambda: keyword.search(sample[0]["question"], workspace_id, None, 4))
    search = {BUILD: round(ms, 1)}
    from app import db

    with db.connect() as conn:
        changed = conn.execute("SELECT id FROM documents WHERE workspace_id = ? LIMIT 1", (workspace_id,))
        document_id = changed.fetchone()["id"]
    ms, _ = _timed(lambda: keyword.document_changed(workspace_id, document_id), repeat=3)
    search[CHANGE] = round(ms, 1)
    for mode, rerank in (("keyword", False), ("dense", False), ("hybrid", False), ("hybrid", True)):
        label = f"{mode}{' + rerank' if rerank else ''}"
        times, hits = [], 0
        for fact in sample:
            start = time.perf_counter()
            found = retrieval.retrieve(fact["question"], workspace_id, None, 4, mode=mode, rerank=rerank)
            times.append((time.perf_counter() - start) * 1000)
            hits += any(fact["code"] in d.page_content for d in found)
        search[label] = {
            "median ms": round(statistics.median(times), 1),
            "p95 ms": round(sorted(times)[int(len(times) * 0.95) - 1], 1),
            "found the fact": f"{hits}/{len(sample)}",
        }
    out["search"] = search

    me = client.get("/api/auth/me").json()["user"]
    turn = AgentTurn("", workspace_id, me, "admin", "q", [], None)
    ms, _ = _timed(lambda: run_tool(turn, "list_documents", {}), repeat=3)
    out["agent list_documents ms"] = round(ms, 1)
    out["memory MB"] = round(_rss_mb(), 1)
    out["database MB"] = round((data_dir / "sentinel.db").stat().st_size / 1e6, 1)
    from app.config import settings

    out["vector store MB"] = round(_folder_mb(settings.chroma_dir), 1)
    return out


def write_report(results: dict) -> None:
    RESULTS.with_suffix(".json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    lines = [f"# Scale test ({results['date']})", "", f"Machine: {results['machine']}", ""]
    for stage in results["stages"]:
        m = stage["measured"]
        lines += [
            f"## {m['documents']} documents, {m['passages']} passages",
            "",
            f"Reading: {stage['ingest']['added']} documents in {stage['ingest']['seconds']} s "
            f"({stage['ingest']['per_minute']} a minute; "
            f"queue full {stage['ingest']['queue_full_waits']} times). "
            f"Failed: {m['failed']}. Memory {m['memory MB']} MB; database {m['database MB']} MB; "
            f"vector store {m['vector store MB']} MB.",
            "",
            "| Page | ms | KB |",
            "|---|---|---|",
            *[f"| {k} | {v['ms']} | {v['kb']} |" for k, v in m["pages"].items()],
            "",
            "| Search | median ms | p95 ms | found the fact |",
            "|---|---|---|---|",
            f"| keyword index build + first search | {m['search'][BUILD]} | | |",
            f"| {CHANGE} | {m['search'].get(CHANGE, '')} | | |",
            *[
                f"| {k} | {v['median ms']} | {v['p95 ms']} | {v['found the fact']} |"
                for k, v in m["search"].items()
                if isinstance(v, dict)
            ],
            "",
            f"Agent list_documents: {m['agent list_documents ms']} ms.",
            "",
        ]
    RESULTS.with_suffix(".md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--docs", type=int, default=2000)
    parser.add_argument(
        "--at", type=int, nargs="*", help="sizes to measure at (default: a quarter of the way, half, all)"
    )
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    stages = sorted(set(args.at or [max(1, args.docs // 8), args.docs // 2, args.docs]))

    data_dir = Path(tempfile.mkdtemp(prefix="sentinel-scale-"))
    os.environ.update({"DATA_DIR": str(data_dir), "AUTO_SUMMARIES": "false", "TEAM_MODE": "false"})
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient

    from app.config import require_data_dir
    from app.main import create_app
    from app.rag import embeddings

    require_data_dir(data_dir)

    rng = random.Random(args.seed)  # noqa: S311 - repeatable test data, not secrets
    docs = [make_document(i, rng) for i in range(args.docs)]
    facts = [meta for _, _, meta in docs]
    processor = "GPU" if embeddings.device() == "cuda" else "CPU"
    results = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": f"{sys.platform}, {os.cpu_count()} CPUs, models on the {processor}",
        "stages": [],
    }
    with TestClient(create_app(), base_url="http://localhost") as client:
        workspace_id = client.get("/api/workspaces").json()["workspaces"][0]["id"]
        done = 0
        for size in stages:
            print(f"Reading documents {done + 1} to {size}...", flush=True)
            ingested = ingest(workspace_id, docs, done, size)
            done = size
            print(f"  {ingested['per_minute']} documents a minute. Measuring...", flush=True)
            measured = measure(client, workspace_id, facts[:size], data_dir, rng)
            results["stages"].append({"ingest": ingested, "measured": measured})
            print(json.dumps(measured, indent=1), flush=True)
            write_report(results)
    print(f"Written to {RESULTS.with_suffix('.md')}")


if __name__ == "__main__":
    main()
