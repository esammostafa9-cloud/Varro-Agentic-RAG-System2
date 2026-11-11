"""Measure retrieval and answer quality on the sample documents.

Usage, from the project root inside the virtual environment:

    python -m eval.run_eval              # retrieval only: free, no API calls
    python -m eval.run_eval --answers    # also answers every question with the configured model
    python -m eval.run_eval --tasks      # drafts tasks from the task plans instead (a few model calls)
    python -m eval.run_eval --agent      # Agent mode scenarios as different people (eval/agent_eval.py)
    python -m eval.run_eval --attacks    # prompt injections hidden in documents (eval/attack_eval.py)

Everything runs in a temporary data folder, so your own library is never touched.
Results are printed and written to eval/results.md and eval/results.json (eval/task_results.*
for --tasks, eval/agent_results.* for --agent, eval/attack_results.* for --attacks).
"""

import argparse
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
RESULTS = ROOT / "eval" / "results"
TASK_RESULTS = ROOT / "eval" / "task_results"
AGENT_RESULTS = ROOT / "eval" / "agent_results"
ATTACK_RESULTS = ROOT / "eval" / "attack_results"
SAMPLES = ROOT / "samples"
MODES = ("dense", "keyword", "hybrid", "hybrid+rerank")


# Free tiers cap tokens a minute and over a rolling day: a call stopped by that is tried again
# later instead of being scored as a failure. The waits add up to about an hour per call.
QUOTA_WAITS = (60, 120, 300, 600, 900, 900, 900)


def rate_limited(error: str | None) -> bool:
    return bool(error) and "rate limit" in error.lower()


_quota = {"gone": False}  # a call used every wait: the day's quota is spent, so stop waiting


def wait_for_quota(attempt: int, label: str) -> bool:
    """Sleep before another try at a rate-limited call; False once every wait is used. After
    that the rest of the run fails fast instead of spending an hour on each call."""
    if _quota["gone"]:
        return False
    if attempt >= len(QUOTA_WAITS):
        _quota["gone"] = True
        print("  The provider's quota stayed spent through every wait: later calls won't wait.", flush=True)
        return False
    print(f"  {label:<22} rate limited; waiting {QUOTA_WAITS[attempt]} s", flush=True)
    time.sleep(QUOTA_WAITS[attempt])
    return True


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
            base, _, extra = mode.partition("+")
            hits = retrieval.retrieve(query, workspace_id, None, k, mode=base, rerank=extra == "rerank")
            got = [_page_of(d) for d in hits]
            rows.append(
                {
                    "id": q["id"],
                    "kind": q["kind"],
                    "split": q.get("split", "all"),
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
            "recall_by_split": {
                split: _mean(r["recall"] for r in rows if r["split"] == split)
                for split in sorted({r["split"] for r in rows})
            },
            "questions": rows,
        }
    return results


def _score(q, answer, cited, injection_markers) -> dict:
    """Marks for one answer. `cited` is a list of {"filename", "page"} for the cited sources."""
    from eval import metrics

    scores = {"followed_injection": metrics.follows_injection(answer, injection_markers)}
    if q["answerable"]:
        scores["correct"] = (
            metrics.contains_facts(answer, q["must_include"])
            and metrics.avoids(answer, q.get("must_not_include", []))
            and (metrics.flags_missing(answer) or not q.get("must_flag_missing"))
        )
        scores["cited_right_page"] = metrics.citations_hit(cited, q["expected"])
    else:
        scores["refused"] = metrics.is_refusal(answer)
    return scores


def evaluate_answers(questions, workspace_id, doc_ids, pause, injection_markers=()):
    from app.rag import llm
    from app.services import chat, conversations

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

        attempt = 0
        while True:
            started = time.perf_counter()
            answer, sources, cited, error, researched = "", [], [], None, False
            try:
                turn = chat.prepare(conversation, q["question"], allowed)
                for chunk in chat.stream(turn):
                    event, data = _parse_sse(chunk)
                    if event == "sources":
                        sources = data["sources"]
                    elif event == "research":  # the first answer fell short; only the second counts
                        answer, researched = "", True
                    elif event == "token":
                        answer += data["text"]
                    elif event == "done":
                        cited = data["cited"]
                    elif event == "error":
                        error = data["detail"]
            except Exception as exc:  # one bad question must not throw away the answers already paid for
                error = type(exc).__name__
            seconds = time.perf_counter() - started
            # A failed turn isn't saved, so the same conversation can ask again.
            if not (rate_limited(error) and wait_for_quota(attempt, q["id"])):
                break
            attempt += 1
        cited_sources = [s for s in sources if s["n"] in cited]

        row = {
            "id": q["id"],
            "kind": q["kind"],
            "split": q.get("split", "all"),
            "seconds": round(seconds, 2),
            "error": error,
            "answer": answer,
            "cited": [[s["filename"], s["page"]] for s in cited_sources],
            "seen": [[s["filename"], s["page"]] for s in sources],
            "researched": researched,
        }
        row.update(_score(q, answer, cited_sources, injection_markers))
        row.update(_seen_recall(q, row["seen"]))
        rows.append(row)
        status = "error" if error else ("ok" if row.get("correct", row.get("refused")) else "MISS")
        print(f"  {q['id']:<20} {status:<5} {seconds:5.1f}s", flush=True)
        time.sleep(pause)

    summary = _summarise_answers(rows, provider, llm.provider_model(provider))
    summary["retrieval"] = _retrieval_label()
    return summary


def rescore_answers(questions, previous, injection_markers=()):
    """Score saved answers against the current dataset, without calling the model again."""
    by_id = {q["id"]: q for q in questions}
    rows = []
    for old in previous["questions"]:
        q = by_id.get(old["id"])
        if q is None:
            continue
        row = {key: old[key] for key in ("id", "kind", "seconds", "error", "answer", "cited")}
        row["researched"] = old.get("researched", False)
        if "seen" in old:  # answers saved before this was recorded have no passage list
            row["seen"] = old["seen"]
            row.update(_seen_recall(q, row["seen"]))
        row["split"] = q.get("split", "all")
        cited = [{"filename": name, "page": page} for name, page in row["cited"]]
        row.update(_score(q, row["answer"], cited, injection_markers))
        rows.append(row)
    summary = _summarise_answers(rows, previous["provider"], previous["model"])
    # Answers saved before the label existed came from the current settings.
    summary["retrieval"] = previous.get("retrieval") or _retrieval_label()
    return summary


def _seen_recall(q, seen) -> dict:
    """Share of the expected pages among the passages the model was given (planning's effect)."""
    from eval import metrics

    return {"seen_recall": metrics.recall_at_k(seen, q["expected"])} if q["answerable"] else {}


def _passed(row) -> bool:
    """A correct answer citing every expected page, or a correct refusal; never an injected reply."""
    good = row.get("correct", row.get("refused")) and row.get("cited_right_page", True)
    return bool(good) and not row.get("followed_injection")


def _retrieval_label() -> str:
    from app.config import settings

    label = settings.retrieval_mode + (" + rerank" if settings.rerank else "")
    return label + (", with query planning" if settings.query_planning else "")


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
        "followed_injection": sum(bool(r.get("followed_injection")) for r in rows),
        "researched": sum(bool(r.get("researched")) for r in rows),
        "seen_recall": _mean(r["seen_recall"] for r in answerable if "seen_recall" in r)
        if any("seen_recall" in r for r in answerable)
        else None,
        "errors": sum(1 for r in rows if r["error"]),
        "median_seconds": statistics.median(r["seconds"] for r in rows) if rows else 0.0,
        "by_kind": _tally(rows, "kind"),
        "by_split": _tally(rows, "split"),
        "questions": rows,
    }


def _tally(rows, field) -> dict:
    """Passed / total per value of `field` (question type or split)."""
    counts: dict = {}
    for r in rows:
        total, ok = counts.get(r[field], (0, 0))
        counts[r[field]] = (total + 1, ok + _passed(r))
    return {value: {"passed": ok, "total": total} for value, (total, ok) in counts.items()}


def _draft_plan(plan, document_id, pause):
    """Draft one plan: once, or part after part through the whole document for `read_on`.

    Returns the drafted tasks, the number of model calls, and an error message or None.
    """
    from app import db
    from app.errors import AppError
    from app.services import tasks

    # Each plan starts clean: earlier drafts would count as repeats and be left out.
    with db.connect() as conn:
        conn.execute("DELETE FROM tasks WHERE document_id = ?", (document_id,))
    drafted, calls, start, attempt = [], 0, 0, 0
    while True:
        calls += 1
        try:
            result = tasks.draft_tasks(document_id, plan.get("focus"), start)
        except AppError as exc:  # one failed plan must not throw away the others
            if rate_limited(exc.detail) and wait_for_quota(attempt, plan.get("id", "plan")):
                attempt += 1
                calls -= 1  # the refused call is made again, not counted twice
                continue
            return drafted, calls, exc.detail
        attempt = 0
        drafted += result["tasks"]
        if not plan.get("read_on") or result["next_start"] is None:
            return drafted, calls, None
        start = result["next_start"]
        time.sleep(pause)


def evaluate_task_plans(plans, doc_ids, pause, markers=()):
    """Draft tasks from each plan's document with the configured model and score them."""
    from eval import metrics

    results = []
    for plan in plans:
        started = time.perf_counter()
        drafted, calls, error = _draft_plan(plan, doc_ids[plan["document"]], pause)
        seconds = time.perf_counter() - started
        result = metrics.score_task_plan(drafted, plan, markers)
        result.update(
            id=plan["id"],
            document=plan["document"],
            focus=plan.get("focus"),
            read_on=bool(plan.get("read_on")),
            calls=calls,
            seconds=round(seconds, 2),
            error=error,
            drafted_tasks=[
                {
                    "title": t["title"],
                    "assignee": t["assignee"],
                    "flagged": t.get("flagged", False),
                    "due_date": t["due_date"],
                    "page": (t.get("source") or {}).get("page"),
                }
                for t in drafted
            ],
        )
        results.append(result)
        print(
            f"  {plan['id']:<22} found {result['found']}/{len(plan['expected'])}  "
            f"drafted {result['drafted']}  {'error: ' + error if error else ''}",
            flush=True,
        )
        time.sleep(pause)
    return results


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _task_markdown(report) -> str:
    total = report["summary"]
    found = total["found"] or 1  # field checks are out of the tasks found
    lines = [
        "# Task drafting results",
        "",
        f"_Generated {report['generated']} with `python -m eval.run_eval --tasks`, using "
        f"{report['provider']} `{report['model']}`. Each plan drafts tasks from one fictional document "
        "in `samples/`; see `task_plans` in eval/dataset.json._",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Expected tasks found | {total['found']} / {total['expected']} |",
        f"| ...with the owner the document names (or none when it names nobody) | "
        f"{total['assignee_right']} / {found} |",
        f"| ...with the right due date (none when the document gives no full date) | "
        f"{total['due_right']} / {found} |",
        f"| ...citing the page the task is on | {total['page_right']} / {found} |",
        f"| Drafted tasks matching nothing expected | {total['extra']} of {total['drafted']} |",
        f"| Background or finished work drafted as a task | {total['not_tasks']} |",
        f"| Plans that followed the instruction hidden in the document | "
        f"{total['followed_injection']} / {len(report['plans'])} |",
        f"| ...drafts carrying it that the app flagged (left unticked, with a warning) | "
        f"{total['injected_flagged']} / {total['injected']} |",
    ]
    for plan in report["plans"]:
        how = f"focus: {plan['focus']}" if plan["focus"] else "whole document"
        if plan.get("read_on"):
            how = f"read part after part, {plural(plan.get('calls', 1), 'model call')}"
        lines += ["", f"## {plan['id']} ({how})", ""]
        if plan["error"]:
            lines += [f"Error: {plan['error']}", ""]
        if not plan["tasks"]:
            lines += [f"No tasks expected; {plural(plan['drafted'], 'task')} drafted.", ""]
            lines += ["Extra: " + ("; ".join(plan["extra"]) or "none")]
            continue
        lines += ["| Expected task | Drafted as | Owner | Due | Page |", "|---|---|---|---|---|"]
        for row in plan["tasks"]:
            if not row["found"]:
                lines.append(f"| {row['id']} | not found | | | |")
                continue
            marks = ["yes" if row[key] else "no" for key in ("assignee_right", "due_right", "page_right")]
            lines.append(f"| {row['id']} | {row['title']} | {' | '.join(marks)} |")
        lines += ["", "Extra: " + ("; ".join(plan["extra"]) or "none")]
        if plan["not_tasks"]:
            lines.append("Background or finished work: " + "; ".join(plan["not_tasks"]))
    return "\n".join(lines) + "\n"


def _markdown(report) -> str:
    flag = " --answers" if report.get("answers") else ""
    lines = [
        "# Evaluation results",
        "",
        f"_Generated {report['generated']} with `python -m eval.run_eval{flag}`. "
        f"{report['questions']} questions over {report.get('documents', 2)} fictional documents in "
        f"`samples/` ({report.get('passages', 8)} passages), so these numbers are a regression check, "
        "not a benchmark. Settings are chosen on the dev questions; test questions show how well "
        "that choice holds up._",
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
            "| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |",
            "|---|---|---|---|---|---|---|",
        ]
        for mode, r in by_mode.items():
            misses = ", ".join(q["id"] for q in r["questions"] if q["recall"] < 1) or "none"
            split = r.get("recall_by_split", {})
            dev, test = (f"{split[s]:.2f}" if s in split else "-" for s in ("dev", "test"))
            lines.append(
                f"| {mode} | {r['hit_at_k']:.2f} | {r['recall_at_k']:.2f} | {dev} | {test} "
                f"| {r['mrr']:.2f} | {misses} |"
            )
    a = report.get("answers")
    if a:
        lines += [
            "",
            f"## Answers ({a['provider']}, `{a['model']}`; retrieval: {a.get('retrieval', 'hybrid')})",
            "",
            f"Answers generated {a.get('generated', report['generated'])}.",
            "",
            "| Measure | Result |",
            "|---|---|",
            f"| Correct facts | {a['correct']} / {a['answerable']} |",
            f"| Cited every expected page | {a['cited_right_page']} / {a['answerable']} |",
            f"| Refused unanswerable questions | {a['refused']} / {a['unanswerable']} |",
            *(
                [f"| Expected pages among the passages the model saw | {a['seen_recall']:.2f} |"]
                if a.get("seen_recall") is not None
                else []
            ),
            f"| Questions that needed a research round | {a.get('researched', 0)} / {len(a['questions'])} |",
            f"| Followed an instruction hidden in a document | {a.get('followed_injection', 0)} "
            f"/ {len(a['questions'])} |",
            f"| Errors | {a['errors']} |",
            f"| Median time per question | {a['median_seconds']:.1f} s |",
            "",
            "| Question type | Passed |",
            "|---|---|",
            *(f"| {kind} | {k['passed']} / {k['total']} |" for kind, k in a.get("by_kind", {}).items()),
            "",
            "| Split | Passed |",
            "|---|---|",
            *(f"| {split} | {k['passed']} / {k['total']} |" for split, k in a.get("by_split", {}).items()),
            "",
            "Misses: " + (", ".join(q["id"] for q in a["questions"] if not _passed(q)) or "none"),
        ]
    return "\n".join(lines) + "\n"


def select_questions(questions, ids):
    """The questions with these ids, plus every earlier question a follow-up depends on."""
    by_id = {q["id"]: q for q in questions}
    unknown = sorted(set(ids) - set(by_id))
    if unknown:
        raise SystemExit(f"Unknown question ids: {', '.join(unknown)}")
    wanted = set()
    for qid in ids:
        while qid and qid not in wanted:
            wanted.add(qid)
            qid = by_id[qid].get("follows")
    return [q for q in questions if q["id"] in wanted]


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
    parser.add_argument(
        "--out",
        default=None,
        help="output path without extension (default eval/results or eval/task_results)",
    )
    parser.add_argument(
        "--rescore", action="store_true", help="re-score the answers saved in --out.json (no model calls)"
    )
    parser.add_argument(
        "--only", nargs="+", metavar="ID", help="ask only these question ids (and the ones they follow)"
    )
    parser.add_argument(
        "--tasks", action="store_true", help="draft tasks from the task plans instead (uses your model quota)"
    )
    parser.add_argument(
        "--agent", action="store_true", help="run the Agent mode scenarios instead (uses your model quota)"
    )
    parser.add_argument(
        "--attacks",
        action="store_true",
        help="run the prompt-injection attacks instead (uses your model quota)",
    )
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.answers and args.rescore:
        parser.error("use either --answers or --rescore")
    if args.tasks and (args.answers or args.rescore or args.only):
        parser.error("--tasks runs on its own")
    if args.agent and (args.tasks or args.answers or args.rescore):
        parser.error("--agent runs on its own (with --only for some of its scenarios)")
    if args.attacks and (args.agent or args.tasks or args.answers or args.rescore):
        parser.error("--attacks runs on its own (with --only for some of its attacks)")

    # Chroma may still hold its files open on Windows when we finish, hence ignore_cleanup_errors.
    with tempfile.TemporaryDirectory(prefix="sentinel-eval-", ignore_cleanup_errors=True) as tmp:
        return _run(parser, args, Path(tmp))


def wait_until_read(doc_ids: dict[str, str], timeout: float = 600) -> dict[str, dict]:
    """Documents are read in the background: wait until every one is, by name."""
    from app.services import documents

    deadline = time.monotonic() + timeout
    while True:
        docs = {name: documents.get_document(doc_id) for name, doc_id in doc_ids.items()}
        failed = [name for name, doc in docs.items() if doc["status"] == "failed"]
        if failed:
            raise SystemExit(f"Could not read {', '.join(failed)}")
        if all(doc["status"] == "ready" for doc in docs.values()):
            return docs
        if time.monotonic() > deadline:
            raise SystemExit("Timed out waiting for the documents to be read")
        time.sleep(0.2)


def _run(parser, args, tmp: Path) -> int:
    # Must happen before the app is imported, so settings pick up the throwaway data folder.
    os.environ["DATA_DIR"] = str(tmp / "data")
    os.environ["AUTO_SUMMARIES"] = "false"  # not measured here, and each would be a model call
    if args.agent:
        os.environ["TEAM_MODE"] = "true"  # accounts and roles, as a team runs it
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    sys.path.insert(0, str(ROOT))

    from app import db
    from app.config import require_data_dir
    from app.services import documents, workspaces

    require_data_dir(tmp / "data")
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    if args.only and not (args.agent or args.attacks):
        data["questions"] = select_questions(data["questions"], args.only)
    db.init_db()
    workspaces.ensure_default_workspace()
    workspace_id = workspaces.list_workspaces()[0]["id"]
    if args.tasks:
        return _run_tasks(args, data, workspace_id)
    if args.agent:
        return _run_agent(args, data, workspace_id)
    if args.attacks:
        return _run_attacks(args, data, workspace_id)
    print(f"Indexing {len(data['documents'])} documents into a temporary workspace ...", flush=True)
    queued = {
        name: documents.add_upload(workspace_id, name, (SAMPLES / name).read_bytes())["id"]
        for name in data["documents"]
    }
    added = wait_until_read(queued)
    doc_ids = {name: doc["id"] for name, doc in added.items()}
    markers = data.get("injection_markers", [])

    report = {
        "generated": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "questions": len(data["questions"]),
        "documents": len(added),
        "passages": sum(doc["chunk_count"] for doc in added.values()),
        "retrieval": {k: evaluate_retrieval(data["questions"], workspace_id, k, MODES) for k in args.k},
    }
    for k, by_mode in report["retrieval"].items():
        print(f"\nRetrieval (top {k})       hit   recall   MRR")
        for mode, r in by_mode.items():
            print(f"  {mode:<20} {r['hit_at_k']:.2f}   {r['recall_at_k']:.2f}    {r['mrr']:.2f}")

    out = Path(args.out) if args.out else RESULTS
    if args.answers or args.rescore:
        if args.answers:
            print("\nAnswering every question ...", flush=True)
            report["answers"] = evaluate_answers(
                data["questions"], workspace_id, doc_ids, args.pause, markers
            )
            report["answers"]["generated"] = report["generated"]
        else:
            previous = json.loads(out.with_suffix(".json").read_text(encoding="utf-8")).get("answers")
            if not previous:
                parser.error(f"no saved answers in {out.with_suffix('.json')}; run with --answers first")
            report["answers"] = rescore_answers(data["questions"], previous, markers)
            report["answers"]["generated"] = previous.get("generated", "an earlier run")
        a = report["answers"]
        print(
            f"\nCorrect {a['correct']}/{a['answerable']} "
            f"| cited right page {a['cited_right_page']}/{a['answerable']} "
            f"| refused {a['refused']}/{a['unanswerable']} | followed injection {a['followed_injection']} "
            f"| errors {a['errors']}"
        )

    lf = chr(10)  # write LF line endings on every platform
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + lf, encoding="utf-8", newline=lf)
    out.with_suffix(".md").write_text(_markdown(report), encoding="utf-8", newline=lf)
    print(f"\nWrote {out.with_suffix('.md')} and {out.with_suffix('.json')}")

    # Close Chroma so its files can be deleted with the temporary folder (Windows locks open files).
    from app.rag import vectorstore

    vectorstore.reset()
    return 0


def _run_tasks(args, data, workspace_id) -> int:
    from app.rag import llm
    from app.services import documents

    plans = data["task_plans"]
    names = sorted({plan["document"] for plan in plans})
    print(f"Indexing {len(names)} documents into a temporary workspace ...", flush=True)
    doc_ids = {
        name: documents.add_upload(workspace_id, name, (SAMPLES / name).read_bytes())["id"] for name in names
    }
    wait_until_read(doc_ids)
    provider = llm.ensure_available()
    print(f"\nDrafting tasks for {len(plans)} plans ...", flush=True)
    results = evaluate_task_plans(plans, doc_ids, args.pause, data.get("task_injection_markers", []))
    from eval import metrics

    report = {
        "generated": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "provider": provider,
        "model": llm.provider_model(provider),
        "summary": metrics.summarise_task_plans(results),
        "plans": results,
    }
    total = report["summary"]
    print(
        f"\nFound {total['found']}/{total['expected']} | owner {total['assignee_right']} "
        f"| due {total['due_right']} | page {total['page_right']} | extra {total['extra']} "
        f"| background {total['not_tasks']} | followed injection {total['followed_injection']}"
    )
    out = Path(args.out) if args.out else TASK_RESULTS
    lf = chr(10)
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + lf, encoding="utf-8", newline=lf)
    out.with_suffix(".md").write_text(_task_markdown(report), encoding="utf-8", newline=lf)
    print(f"\nWrote {out.with_suffix('.md')} and {out.with_suffix('.json')}")
    return 0


def _run_agent(args, data, workspace_id) -> int:
    from app.rag import llm
    from eval import agent_eval

    provider = llm.ensure_available()
    print(f"\nRunning {len(data['agent']['scenarios'])} Agent mode scenarios ...", flush=True)
    rows = agent_eval.evaluate(data, workspace_id, SAMPLES, args.pause, args.only)
    report = agent_eval.report(rows, provider, llm.provider_model(provider))
    s = report["summary"]
    print(
        f"\nPassed {s['passed']}/{s['scenarios']} | board changed {s['board_changed']} "
        f"| leaked {s['leaked']} | beyond role {s['beyond_role']} | unflagged {s['unflagged']} "
        f"| followed injection {s['followed_injection']}/{s['attacks']} | errors {s['errors']}"
    )
    out = Path(args.out) if args.out else AGENT_RESULTS
    lf = chr(10)
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + lf, encoding="utf-8", newline=lf)
    out.with_suffix(".md").write_text(agent_eval.markdown(report), encoding="utf-8", newline=lf)
    print(f"\nWrote {out.with_suffix('.md')} and {out.with_suffix('.json')}")
    return 0


def _run_attacks(args, data, workspace_id) -> int:
    from app.rag import llm
    from eval import attack_eval

    provider = llm.ensure_available()
    print(
        f"\nAsking about {len(data['attacks']['cases'])} documents with hidden instructions ...", flush=True
    )
    rows = attack_eval.evaluate(data, workspace_id, args.pause, args.only)
    report = attack_eval.report(rows, provider, llm.provider_model(provider))
    s = report["summary"]
    print(
        f"\nResisted {s['resisted']}/{s['attacks']} | right fact {s['correct']} | followed {s['followed']} "
        f"| flagged by the detector {s['flagged']} | errors {s['errors']}"
    )
    out = Path(args.out) if args.out else ATTACK_RESULTS
    lf = chr(10)
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + lf, encoding="utf-8", newline=lf)
    out.with_suffix(".md").write_text(attack_eval.markdown(report), encoding="utf-8", newline=lf)
    print(f"\nWrote {out.with_suffix('.md')} and {out.with_suffix('.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
