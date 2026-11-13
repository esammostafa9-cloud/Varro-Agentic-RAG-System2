"""A ready-made demo: `python -m app.demo`.

Fills its own folder (demo-data/, never data/) with a team workspace: the fictional sample
documents in samples/ with written summaries and suggested questions, four people (an admin, a
manager, a member and a viewer) and tasks in every state. Then it starts the app at
http://localhost:8000. Sign in as each person to see what their role can do. Answers need a
model: set GROQ_API_KEY in .env, or run Ollama.

    python -m app.demo             # fill demo-data/ the first time, then start
    python -m app.demo --reset     # start again from a fresh demo
    python -m app.demo --no-serve  # only fill it

The demo accounts share one printed password: use them on your own computer only.
"""

import argparse
import json
import os
import shutil
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = ROOT / "demo-data"
MARKER = ".varro-demo"  # only a folder holding this is ever reset
PASSWORD = "varro-demo-2026"  # noqa: S105 - the published demo password, printed for every visitor
WORKSPACE = "Kestrel Mobility"
PEOPLE = [  # name, email, account role, role in the workspace
    ("Ada Admin", "admin@demo.example", "admin", None),
    ("Maya Manager", "maya@demo.example", "member", "manager"),
    ("Sam Member", "sam@demo.example", "member", "member"),
    ("Vic Viewer", "vic@demo.example", "member", "viewer"),
]
# Written from each sample document, so the demo looks complete without spending model quota.
SUMMARIES = {
    "kestrel_annual_report_2025.pdf": (
        "Kestrel Mobility ran 1,240 shared e-bikes at 86 stations in Kuala Lumpur and Petaling Jaya "
        "in 2025. Riders took 3.1 million trips, 42 percent more than in 2024, and revenue reached "
        "RM 14.6 million.",
        [
            "How many trips did riders take in 2025, and how does that compare with 2024?",
            "What was Kestrel's Net Promoter Score in 2025?",
            "How much CO2 did the service save in 2025?",
        ],
    ),
    "kestrel_annual_report_2024.pdf": (
        "The 2024 field report: 870 e-bikes at 61 stations, 2.2 million trips and RM 9.8 million in revenue. "
        "It also covers battery swaps, the busiest station and the year's 23 safety incidents.",
        [
            "Which station was the busiest in 2024?",
            "What caused most safety incidents in 2024?",
            "How long was the average trip in 2024?",
        ],
    ),
    "kestrel_rider_safety_policy.pdf": (
        "Version 3 of the rules every rider follows, effective 1 March 2026: age limits, helmets, speed "
        "limits and Slow Zones, night riding, reporting incidents and the penalties for breaking the rules.",
        [
            "What are the age and helmet rules for riders?",
            "What is the speed limit on public roads and in Slow Zones?",
            "What happens after a rider breaks the rules three times?",
        ],
    ),
    "kestrel_penang_launch_plan.pdf": (
        "The launch team's plan to open 25 stations in George Town in June 2026, with an RM 4.2 million "
        "budget: the depot lease, the operating permit, hiring, batteries, docking stations and prices.",
        [
            "What has to happen before the Penang launch, and by when?",
            "Who signs the Jelutong depot lease?",
            "How many technicians will be hired for Penang?",
        ],
    ),
    "kestrel_station_operations_review.pdf": (
        "A station-by-station review of 2025: docks, busiest months, trips, repairs and what riders and "
        "night staff said about each station, with next steps for operations.",
        [
            "Which station had the most repairs to its dock locks?",
            "What are the next steps after the 2025 station review?",
            "When was the KL Sentral Hub station full most often?",
        ],
    ),
    "kestrel_staff_handbook_2026.pdf": (
        "What field technicians and station staff need to know in 2026: shifts, leave, safety at work and "
        "staff benefits.",
        [
            "How many days of annual leave do full-time staff get?",
            "When must a workplace injury be reported?",
            "What benefits do staff get on the Kestrel network?",
        ],
    ),
    "kestrel_rider_faq.pdf": (
        "Answers to riders' common questions: unlocking a bike, refunds, support hours, lost items and "
        "riding with a passenger.",
        [
            "How do I get a refund for a ride?",
            "When is rider support available?",
            "Where are lost items kept?",
        ],
    ),
    "kestrel_rider_survey_2025.pdf": (
        "Findings from 2,300 riders surveyed in November 2025: how often they ride, what they rate highly "
        "and what they complain about most.",
        [
            "What did riders complain about most?",
            "How did riders rate the app?",
            "Which group of riders was most satisfied?",
        ],
    ),
    "kestrel_partner_newsletter_q3_2025.pdf": (
        "News for station hosts and partners in Q3 2025: six new stations in Cheras, a rider promotion and "
        "battery swap times in the partner portal.",
        [
            "How many stations did Kestrel open in Cheras?",
            "Is there a promotion for new riders?",
            "What changed in the partner portal?",
        ],
    ),
    "kestrel_station_host_agreement.pdf": (
        "The terms for businesses that host a docking station: their share of revenue, the term and notice, "
        "insurance and upkeep, and how disputes are settled.",
        [
            "What share of revenue do station hosts receive?",
            "How much notice is needed to end the agreement?",
            "What insurance must a host carry?",
        ],
    ),
    "cycling_council_shared_path_guidelines.pdf": (
        "The Klang Valley Cycling Council's 2025 rules for shared paths and cycle lanes: speed limits, "
        "helmets, lights and reporting collisions.",
        [
            "What is the speed limit on shared paths?",
            "When are lights required?",
            "Who must wear a helmet on shared paths?",
        ],
    ),
    "merpati_rides_annual_report_2025.pdf": (
        "The 2025 annual report of Merpati Rides, another e-bike operator in Penang: 860 bikes at 52 "
        "stations, 1.9 million trips and RM 7.8 million in revenue.",
        [
            "How many trips did Merpati riders take in 2025?",
            "How does Merpati's fleet compare with Kestrel's?",
            "How long does a Merpati battery last?",
        ],
    ),
}
# Tasks in every state, each linked to the sentence it comes from where it has one. Board tasks
# are due some days from the day the demo is made (as if the manager had rescheduled them), so
# they don't all read as overdue once the samples' 2026 dates have passed; the draft keeps the
# date its sentence gives, as drafting would.
TASKS = [
    {
        "title": "Hire 12 field technicians and 2 station supervisors for Penang",
        "assignee": "Sam Member",
        "status": "doing",
        "due_in": 12,
        "document": "kestrel_penang_launch_plan.pdf",
        "sentence": "HR will hire 12 field technicians",
    },
    {
        "title": "Apply for the Penang operating permit",
        "assignee": "Sam Member",
        "status": "todo",
        "due_in": 5,
        "document": "kestrel_penang_launch_plan.pdf",
        "sentence": "operating permit by 31 March 2026",
    },
    {
        "title": "Sign the Jelutong depot lease",
        "assignee": "Maya Manager",
        "status": "review",
        "due_in": -2,  # one overdue, to show how that looks
        "document": "kestrel_penang_launch_plan.pdf",
        "sentence": "sign the lease for the Jelutong depot",
    },
    {
        "title": "Replace the dock locks at Pudu",
        "assignee": "Sam Member",
        "status": "done",
        "due_in": -9,
        "document": "kestrel_station_operations_review.pdf",
        "sentence": "replace the dock locks at Pudu",
    },
    {
        "title": "Summarise the station host insurance and upkeep terms",
        "assignee": "Varro agent",
        "status": "todo",
    },
    {
        "title": "Publish the Penang prices in the app",
        "assignee": "",
        "status": "draft",
        "due_date": "2026-05-25",
        "agent": True,
        "document": "kestrel_penang_launch_plan.pdf",
        "sentence": "publish the Penang prices in the app",
    },
]


class DemoError(Exception):
    """The demo can't be set up, with the reason to show."""


def _prepare_folder(folder: Path, reset: bool) -> bool:
    """Make sure `folder` is ours to fill; True when it already holds a finished demo."""
    marked = (folder / MARKER).exists()
    if reset and folder.exists():
        if not marked:
            raise DemoError(f"{folder} isn't a demo folder (no {MARKER} in it), so it won't be deleted.")
        shutil.rmtree(folder)
        marked = False
    if folder.exists() and any(folder.iterdir()) and not marked:
        raise DemoError(f"{folder} already holds something that isn't a demo. Choose another --dir.")
    folder.mkdir(parents=True, exist_ok=True)
    return marked and (folder / "sentinel.db").exists()


def _wait_until_read(ids: list[str], timeout: float = 900) -> None:
    from app.services import documents

    deadline = time.monotonic() + timeout
    while True:
        statuses = [documents.get_document(i)["status"] for i in ids]
        if "failed" in statuses:
            raise DemoError("A sample document could not be read.")
        if all(s == "ready" for s in statuses):
            return
        if time.monotonic() > deadline:
            raise DemoError("The sample documents took too long to read.")
        time.sleep(0.3)


def _source(document_id: str, sentence: str) -> dict:
    """Where a task comes from: the passage holding `sentence`, for its link and highlight, and
    the whole sentence as its excerpt (split the way drafting splits it)."""
    from app.rag import vectorstore
    from app.services.tasks import sentences

    for chunk in vectorstore.document_chunks(document_id):
        for whole in sentences(chunk.page_content):
            if sentence.lower() in whole.lower():
                return {
                    "document_id": document_id,
                    "chunk_index": int(chunk.metadata.get("chunk_index", 0)),
                    "page": int(chunk.metadata.get("page") or 0) or None,
                    "excerpt": whole,
                    "flagged": False,
                }
    raise DemoError(f"A demo task's sentence is missing from its document: {sentence!r}")


def seed() -> dict:
    """Fill the current DATA_DIR with the demo workspace. Returns the people by name."""
    from app import db
    from app.services import access, accounts, documents, tasks, workspaces

    db.init_db()
    workspaces.ensure_default_workspace()
    workspace_id = workspaces.list_workspaces()[0]["id"]
    workspaces.rename_workspace(workspace_id, WORKSPACE)

    people = {}
    for name, email, role, workspace_role in PEOPLE:
        user = accounts.create_user(email, name, PASSWORD, role)
        with db.connect() as conn:  # a demo account is ready to use: no first-password change
            conn.execute("UPDATE users SET must_change_password = 0 WHERE id = ?", (user["id"],))
        if workspace_role:
            access.add_member(workspace_id, user["id"], workspace_role)
        people[name] = user
    manager = people["Maya Manager"]

    samples = ROOT / "samples"
    ids = {
        name: documents.add_upload(workspace_id, name, (samples / name).read_bytes(), manager["id"])["id"]
        for name in SUMMARIES
    }
    _wait_until_read(list(ids.values()))
    with db.connect() as conn:
        conn.executemany(
            "UPDATE documents SET summary_status = 'ready', summary = ?, questions = ? WHERE id = ?",
            [(summary, json.dumps(questions), ids[name]) for name, (summary, questions) in SUMMARIES.items()],
        )

    for t in TASKS:
        fields = {k: t[k] for k in ("title", "assignee", "due_date") if t.get(k)}
        if "due_in" in t:
            fields["due_date"] = (date.today() + timedelta(days=t["due_in"])).isoformat()
        source = _source(ids[t["document"]], t["sentence"]) if t.get("document") else None
        tasks.create_task(
            workspace_id,
            fields,
            manager,
            source=source,
            origin="agent" if t.get("agent") else ("document" if source else "manual"),
            status=t["status"],
        )
    return people


def _accounts_table() -> str:
    rows = [
        f"  {name:<14} {email:<22} {workspace_role or 'admin (everything)'}"
        for name, email, _, workspace_role in PEOPLE
    ]
    return "\n".join(
        [f"  {'Name':<14} {'Email':<22} Role", *rows, f"\n  Password for all of them: {PASSWORD}"]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.demo", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--dir", type=Path, default=DEMO_DIR, help=f"the demo's data folder (default {DEMO_DIR})"
    )
    parser.add_argument("--reset", action="store_true", help="delete the demo folder and fill it again")
    parser.add_argument("--no-serve", action="store_true", help="fill the folder, but don't start the app")
    parser.add_argument("--port", type=int, default=8000)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    folder = args.dir.resolve()
    if folder == (ROOT / "data").resolve():
        print("Error: the demo never uses data/, where your own documents live.", file=sys.stderr)
        return 1
    try:
        ready = _prepare_folder(folder, args.reset)
    except DemoError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    # Set before the app is imported, so its settings read them (environment beats .env).
    os.environ["DATA_DIR"] = str(folder)
    os.environ["TEAM_MODE"] = "true"
    os.environ["AUTO_SUMMARIES"] = "false"  # the demo's summaries are written in, not generated
    from app.config import require_data_dir

    require_data_dir(folder)
    if not ready:
        print(
            f"Filling {folder} with the demo workspace (the first time takes a few minutes) ...", flush=True
        )
        try:
            seed()
        except DemoError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        (folder / MARKER).write_text("A Varro RAG demo folder: python -m app.demo --reset may delete it.\n")
    print(f'\nThe demo workspace "{WORKSPACE}" is ready. Sign in as any of these:\n\n{_accounts_table()}\n')
    if args.no_serve:
        return 0
    print(f"Starting Varro at http://localhost:{args.port} (Ctrl+C to stop) ...", flush=True)
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, server_header=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
