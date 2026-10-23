"""Measure retrieval and answer quality on the sample documents.

Usage, from the project root inside the virtual environment:

    python -m eval.run_eval              # retrieval only: free, no API calls
    python -m eval.run_eval --answers    # also answers every question with the configured model

Everything runs in a temporary data folder, so your own library is never touched.
Results are printed and written to eval/results.md and eval/results.json.
"""

import argparse
import gc
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "eval" / "dataset.json"
SAMPLES = ROOT / "samples"
MODES = ("dense", "keyword", "hybrid")


def _parse_sse(chunk: str) -> tuple[str, dict]:
    event, data = "message", ""
    for line in chunk.splitlines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data += line[5:].strip()
    return event, json.loads(data) if data else {}


def _mean(values) -> float:
    values = list(values)
    return statistics.mean(values) if values else 0.0


def _page_of(doc) -> tuple[str, int]:
    return doc.metadata.get("filename", ""), int(doc.metadata.get("page") or 0)


def evaluate_retrieval(questions, workspace_id, k, modes):
    from app.rag import retrieval
    from eval import metrics

    results = {}
    for mode in modes:
        rows = []
        for q in questions:
            if not q["answerable"] or q.get("exclude"):
                continue
            query = q.get("standalone") or q["question"]
            got = [_page_of(d) for d in retrieval.retrieve(query, workspace_id, None, k, mode=mode)]
            rows.append(
                {
                    "id": q["id"],
                    "kind": q["kind"],
                    "hit": metrics.hit_at_k(got, q["expected"]),
                    "recall": metrics.recall_at_k(got, q["expected"]),
                    "rr": metrics.reciprocal_rank(got, q["expected"]),
                    "retrieved": got,
                }
            )
        results[mode] = {
            "hit_at_k": _mean(r["hit"] for r in rows),
            "recall_at_k": _mean(r["recall"] for r in rows),
            "mrr": _mean(r["rr"] for r in rows),
            "questions": rows,
        }
    return results


def evaluate_answers(questions, workspace_id, doc_ids, pause):
    from app.rag import llm
    from app.services import chat, conversations
    from eval import metrics

    provider = llm.ensure_available()
    rows, thread = [], {}
    for q in questions:
        conversation = thread.get(q.get("follows")) or conversations.create_conversation(workspace_id)["id"]
        thread[q["id"]] = conversation
        allowed = (
            [i for name, i in doc_ids.items() if name not in q.get("exclude", [])]
            if q.get("exclude")
            else None
        )

        started = time.perf_counter()
        answer, sources, cited, error = "", [], [], None
        try:
            turn = chat.prepare(conversation, q["question"], allowed)
            for chunk in chat.stream(turn):
                event, data = _parse_sse(chunk)
                if event == "sources":
                    sources = data["sources"]
                elif event == "token":
                    answer += data["text"]
                elif event == "done":
                    cited = data["cited"]
                elif event == "error":
                    error = data["detail"]
        except Exception as exc:  # one bad question must not throw away the answers already paid for
            error = type(exc).__name__
        seconds = time.perf_counter() - started
        cited_sources = [s for s in sources if s["n"] in cited]

        row = {
            "id": q["id"],
            "kind": q["kind"],
            "seconds": round(seconds, 2),
            "error": error,
            "answer": answer,
            "cited": [[s["filename"], s["page"]] for s in cited_sources],
        }
        if q["answerable"]:
            row["correct"] = metrics.contains_facts(answer, q["must_include"])
            row["cited_right_page"] = metrics.citations_hit(cited_sources, q["expected"])
        else:
            row["refused"] = metrics.is_refusal(answer)
        rows.append(row)
        status = "error" if error else ("ok" if row.get("correct", row.get("refused")) else "MISS")
        print(f"  {q['id']:<20} {status:<5} {seconds:5.1f}s", flush=True)
        time.sleep(pause)

    return _summarise_answers(rows, provider, llm.provider_model(provider))


def rescore_answers(questions, previous):
    """Score saved answers against the current dataset, without calling the model again."""
    from eval import metrics

    by_id = {q["id"]: q for q in questions}
    rows = []
    for old in previous["questions"]:
        q = by_id.get(old["id"])
        if q is None:
            continue
        row = {key: old[key] for key in ("id", "kind", "seconds", "error", "answer", "cited")}
        if q["answerable"]:
            row["correct"] = metrics.contains_facts(row["answer"], q["must_include"])
            row["cited_right_page"] = metrics.citations_hit(
                [{"filename": name, "page": page} for name, page in row["cited"]], q["expected"]
            )
        else:
            row["refused"] = metrics.is_refusal(row["answer"])
        rows.append(row)
    return _summarise_answers(rows, previous["provider"], previous["model"])


def _summarise_answers(rows, provider, model):
    answerable = [r for r in rows if "correct" in r]
    refusals = [r for r in rows if "refused" in r]
    return {
        "provider": provider,
        "model": model,
        "correct": sum(r["correct"] for r in answerable),
        "answerable": len(answerable),
        "cited_right_page": sum(r["cited_right_page"] for r in answerable),
        "refused": sum(r["refused"] for r in refusals),
        "unanswerable": len(refusals),
        "errors": sum(1 for r in rows if r["error"]),
        "median_seconds": statistics.median(r["seconds"] for r in rows) if rows else 0.0,
        "by_kind": _by_kind(answerable + refusals),
        "questions": rows,
    }


def _by_kind(rows) -> dict:
    """Passes per question type: correct answers, or correct refusals for unanswerable ones."""
    kinds: dict = {}
    for r in rows:
        passed = r.get("correct", r.get("refused")) and r.get("cited_right_page", True)
        total, ok = kinds.get(r["kind"], (0, 0))
        kinds[r["kind"]] = (total + 1, ok + bool(passed))
    return {kind: {"passed": ok, "total": total} for kind, (total, ok) in kinds.items()}


def _markdown(report) -> str:
    flag = " --answers" if report.get("answers") else ""
    lines = [
        "# Evaluation results",
        "",
        f"_Generated {report['generated']} with `python -m eval.run_eval{flag}`. "
        f"{report['questions']} questions over the two fictional Kestrel documents in `samples/` "
        "(8 passages in total, so these numbers are a sanity check, not a benchmark)._",
        "",
        "## Retrieval",
        "",
        "Hit: any expected page retrieved. Recall: share of expected pages retrieved. "
        "MRR: 1 / rank of the first expected page.",
    ]
    for k, by_mode in report["retrieval"].items():
        lines += [
            "",
            f"### Top {k} passages",
            "",
            "| Mode | Hit | Recall | MRR | Questions missing a page |",
            "|---|---|---|---|---|",
        ]
        for mode, r in by_mode.items():
            misses = ", ".join(q["id"] for q in r["questions"] if q["recall"] < 1) or "none"
            lines.append(
                f"| {mode} | {r['hit_at_k']:.2f} | {r['recall_at_k']:.2f} | {r['mrr']:.2f} | {misses} |"
            )
    a = report.get("answers")
    if a:
        lines += [
            "",
            f"## Answers ({a['provider']}, `{a['model']}`, hybrid retrieval)",
            "",
            f"Answers generated {a.get('generated', report['generated'])}.",
            "",
            "| Measure | Result |",
            "|---|---|",
            f"| Correct facts | {a['correct']} / {a['answerable']} |",
            f"| Cited every expected page | {a['cited_right_page']} / {a['answerable']} |",
            f"| Refused unanswerable questions | {a['refused']} / {a['unanswerable']} |",
            f"| Errors | {a['errors']} |",
            f"| Median time per question | {a['median_seconds']:.1f} s |",
            "",
            "| Question type | Passed |",
            "|---|---|",
            *(f"| {kind} | {k['passed']} / {k['total']} |" for kind, k in a.get("by_kind", {}).items()),
            "",
            "Misses: "
            + (
                ", ".join(
                    q["id"]
                    for q in a["questions"]
                    if not q.get("correct", q.get("refused")) or q.get("cited_right_page") is False
                )
                or "none"
            ),
        ]
    return "\n".join(lines) + "\n"


def _depth(value: str) -> int:
    k = int(value)
    if not 1 <= k <= 12:  # the range the app itself accepts for RETRIEVAL_K
        raise argparse.ArgumentTypeError("must be between 1 and 12")
    return k


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--answers", action="store_true", help="also generate answers (uses your model quota)"
    )
    parser.add_argument(
        "--k", type=_depth, nargs="+", default=[2, 4], help="retrieval depths to test, 1-12 (default 2 4)"
    )
    parser.add_argument("--pause", type=float, default=2.0, help="seconds between answer calls (default 2)")
    parser.add_argument("--out", default=str(ROOT / "eval" / "results"), help="output path without extension")
    parser.add_argument(
        "--rescore", action="store_true", help="re-score the answers saved in --out.json (no model calls)"
    )
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.answers and args.rescore:
        parser.error("use either --answers or --rescore")

    # Chroma may still hold its files open on Windows when we finish, hence ignore_cleanup_errors.
    with tempfile.TemporaryDirectory(prefix="sentinel-eval-", ignore_cleanup_errors=True) as tmp:
        return _run(parser, args, Path(tmp))


def _run(parser, args, tmp: Path) -> int:
    # Must happen before the app is imported, so settings pick up the throwaway data folder.
    os.environ["DATA_DIR"] = str(tmp / "data")
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    sys.path.insert(0, str(ROOT))

    from app import db
    from app.services import documents, workspaces

    data = json.loads(DATASET.read_text(encoding="utf-8"))
    db.init_db()
    workspaces.ensure_default_workspace()
    workspace_id = workspaces.list_workspaces()[0]["id"]
    print(f"Indexing {len(data['documents'])} documents into a temporary workspace ...", flush=True)
    doc_ids = {
        name: documents.add_upload(workspace_id, name, (SAMPLES / name).read_bytes())["id"]
        for name in data["documents"]
    }

    report = {
        "generated": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "questions": len(data["questions"]),
        "retrieval": {k: evaluate_retrieval(data["questions"], workspace_id, k, MODES) for k in args.k},
    }
    for k, by_mode in report["retrieval"].items():
        print(f"\nRetrieval (top {k})       hit   recall   MRR")
        for mode, r in by_mode.items():
            print(f"  {mode:<20} {r['hit_at_k']:.2f}   {r['recall_at_k']:.2f}    {r['mrr']:.2f}")

    out = Path(args.out)
    if args.answers or args.rescore:
        if args.answers:
            print("\nAnswering every question ...", flush=True)
            report["answers"] = evaluate_answers(data["questions"], workspace_id, doc_ids, args.pause)
            report["answers"]["generated"] = report["generated"]
        else:
            previous = json.loads(out.with_suffix(".json").read_text(encoding="utf-8")).get("answers")
            if not previous:
                parser.error(f"no saved answers in {out.with_suffix('.json')}; run with --answers first")
            report["answers"] = rescore_answers(data["questions"], previous)
            report["answers"]["generated"] = previous.get("generated", "an earlier run")
        a = report["answers"]
        print(
            f"\nCorrect {a['correct']}/{a['answerable']} "
            f"| cited right page {a['cited_right_page']}/{a['answerable']} "
            f"| refused {a['refused']}/{a['unanswerable']} | errors {a['errors']}"
        )

    lf = chr(10)  # write LF line endings on every platform
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + lf, encoding="utf-8", newline=lf)
    out.with_suffix(".md").write_text(_markdown(report), encoding="utf-8", newline=lf)
    print(f"\nWrote {out.with_suffix('.md')} and {out.with_suffix('.json')}")

    # Close Chroma so its files can be deleted with the temporary folder (Windows locks open files).
    from chromadb.api.client import SharedSystemClient

    from app.rag import vectorstore

    vectorstore.reset()
    SharedSystemClient.clear_system_cache()
    gc.collect()  # the vector index files stay memory-mapped until their objects are collected
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
