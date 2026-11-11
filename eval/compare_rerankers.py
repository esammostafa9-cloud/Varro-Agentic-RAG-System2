"""Compare reranking options on one split of the evaluation set (local, no API calls).

    python -m eval.compare_rerankers --split dev
    python -m eval.compare_rerankers --split test

For every answerable question it takes the hybrid search's top 12 passages, then reports
recall in the top 2 and top 4 and MRR for: no reranker, each cross-encoder on its own, and
each cross-encoder blended with the hybrid order (reciprocal rank fusion of the two orders).
Choose on dev; check the choice on test. The first run downloads BAAI/bge-reranker-base
(about 1.1 GB).
"""

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = {"MiniLM": "cross-encoder/ms-marco-MiniLM-L6-v2", "bge-base": "BAAI/bge-reranker-base"}
POOL = 12
RRF_K = 60


def blend_orders(first: list[int], second: list[int]) -> list[int]:
    """Reciprocal rank fusion of two orders of the same items; ties keep the first order."""
    score: dict[int, float] = {}
    for order in (first, second):
        for rank, item in enumerate(order, start=1):
            score[item] = score.get(item, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(score, key=lambda item: score[item], reverse=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--split", choices=("dev", "test"), required=True)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="sentinel-rerank-", ignore_cleanup_errors=True) as tmp:
        os.environ["DATA_DIR"] = str(Path(tmp) / "data")
        os.environ["AUTO_SUMMARIES"] = "false"
        os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
        sys.path.insert(0, str(ROOT))
        from app.config import require_data_dir

        require_data_dir(Path(tmp) / "data")
        _run(args.split)
    return 0


def _run(split: str) -> None:
    from sentence_transformers import CrossEncoder

    from app import db
    from app.rag import retrieval
    from app.services import documents, workspaces
    from eval import metrics
    from eval.run_eval import wait_until_read

    data = json.loads((ROOT / "eval" / "dataset.json").read_text(encoding="utf-8"))
    db.init_db()
    workspaces.ensure_default_workspace()
    ws = workspaces.list_workspaces()[0]["id"]
    wait_until_read(
        {
            name: documents.add_upload(ws, name, (ROOT / "samples" / name).read_bytes())["id"]
            for name in data["documents"]
        }
    )

    questions = [
        q for q in data["questions"] if q["answerable"] and not q.get("exclude") and q["split"] == split
    ]
    pools = {}
    for q in questions:
        query = q.get("standalone") or q["question"]
        pools[q["id"]] = (query, retrieval.retrieve(query, ws, None, POOL, rerank=False))

    def pages(q, order):
        docs = pools[q["id"]][1]
        return [(docs[i].metadata.get("filename", ""), int(docs[i].metadata.get("page") or 0)) for i in order]

    def row(label, order_for, ms=None):
        scores = []
        for q in questions:
            ranked = pages(q, order_for(q))
            scores.append(
                (
                    metrics.recall_at_k(ranked[:2], q["expected"]),
                    metrics.recall_at_k(ranked[:4], q["expected"]),
                    metrics.reciprocal_rank(ranked[:4], q["expected"]),
                )
            )
        r2, r4, mrr = (statistics.mean(column) for column in zip(*scores, strict=True))
        timing = f"{ms:.0f}" if ms is not None else "-"
        print(f"| {label} | {r2:.2f} | {r4:.2f} | {mrr:.2f} | {timing} |", flush=True)

    print(f"{split}: {len(questions)} questions, top {POOL} hybrid candidates\n")
    print("| Option | Recall, top 2 | Recall, top 4 | MRR | ms per question |")
    print("|---|---|---|---|---|")
    hybrid = {q["id"]: list(range(len(pools[q["id"]][1]))) for q in questions}
    row("Hybrid, no reranker", lambda q: hybrid[q["id"]])
    for tag, name in MODELS.items():
        model = CrossEncoder(name, device="cpu")
        model.predict([("warm-up", "warm-up")])  # keep one-off start-up cost out of the timing
        order, started = {}, time.perf_counter()
        for q in questions:
            query, docs = pools[q["id"]]
            scores = model.predict([(query, doc.page_content) for doc in docs])
            order[q["id"]] = sorted(range(len(docs)), key=lambda i: float(scores[i]), reverse=True)
        ms = (time.perf_counter() - started) / len(questions) * 1000
        row(f"{tag}", lambda q, order=order: order[q["id"]], ms)
        row(
            f"{tag} blended with hybrid",
            lambda q, order=order: blend_orders(hybrid[q["id"]], order[q["id"]]),
            ms,
        )

    # Close Chroma so the temporary folder can be deleted (Windows locks memory-mapped files).
    from app.rag import vectorstore

    vectorstore.reset()


if __name__ == "__main__":
    raise SystemExit(main())
