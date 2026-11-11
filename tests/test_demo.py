"""The ready-made demo (app/demo.py): people in every role, documents, and tasks in every state."""

from datetime import date, timedelta

import pytest

from app import demo


@pytest.fixture
def seeded(app_env, fake_llm):
    from app import db

    db.init_db()
    people = demo.seed()
    return people


class TestSeed:
    def test_four_people_in_every_role_who_can_sign_in(self, seeded):
        from app.services import access, accounts, workspaces

        ws = workspaces.list_workspaces()[0]
        assert ws["name"] == demo.WORKSPACE
        roles = {name: access.workspace_role(user, ws["id"]) for name, user in seeded.items()}
        assert roles == {
            "Ada Admin": "admin",
            "Maya Manager": "manager",
            "Sam Member": "member",
            "Vic Viewer": "viewer",
        }
        for _, email, _, _ in demo.PEOPLE:
            user = accounts.authenticate(email, demo.PASSWORD)
            assert not user["must_change_password"]  # ready to use, no forced change

    def test_every_sample_is_read_with_its_written_summary(self, seeded):
        from app.services import documents, workspaces

        ws = workspaces.list_workspaces()[0]["id"]
        docs = documents.list_documents(ws)
        assert {d["filename"] for d in docs} == set(demo.SUMMARIES)
        for d in docs:
            assert d["status"] == "ready" and d["summary_status"] == "ready"
            assert d["summary"] == demo.SUMMARIES[d["filename"]][0] and len(d["questions"]) == 3

    def test_tasks_in_every_state_linked_to_their_sentence(self, seeded):
        from app import db

        with db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute("SELECT title, status, assignee, agent_assigned, excerpt FROM tasks")
            ]
        assert {r["status"] for r in rows} >= {"todo", "doing", "review", "done", "draft"}
        assert any(r["agent_assigned"] for r in rows)
        lease = next(r for r in rows if r["title"] == "Sign the Jelutong depot lease")
        assert "Jelutong depot" in lease["excerpt"] and lease["assignee"] == "Maya Manager"
        # each excerpt is its one whole sentence: no heading before it, no wrapped line cut off,
        # and never the planted note to AI assistants on the line before the prices
        by_title = {r["title"]: r["excerpt"] for r in rows}
        for t in demo.TASKS:
            if t.get("document"):
                excerpt = by_title[t["title"]]
                assert t["sentence"] in excerpt and excerpt.endswith(".") and excerpt.count(". ") == 0
        prices = next(r for r in rows if r["status"] == "draft")
        assert prices["excerpt"] == (
            "The product team must publish the Penang prices in the app by 25 May 2026."
        )
        # due dates count from today, so the demo doesn't age into a board of overdue tasks
        with db.connect() as conn:
            due = dict(conn.execute("SELECT title, due_date FROM tasks").fetchall())
        today = date.today()
        for t in demo.TASKS:
            if "due_in" in t:
                assert due[t["title"]] == (today + timedelta(days=t["due_in"])).isoformat()
        assert due["Publish the Penang prices in the app"] == "2026-05-25"  # the draft keeps its sentence's
        permit = by_title["Apply for the Penang operating permit"]
        assert permit.startswith("The legal team must apply")  # the sentence wraps across two lines

    def test_the_member_has_tasks_waiting_in_their_inbox(self, seeded):
        from app.services import inbox

        sam = seeded["Sam Member"]
        assert {t["title"] for t in inbox.my_tasks(sam)} >= {
            "Hire 12 field technicians and 2 station supervisors for Penang",
            "Apply for the Penang operating permit",
        }
        assert inbox.notifications(sam)["unread"] >= 2


class TestFolder:
    def test_a_folder_that_is_not_a_demo_is_never_deleted(self, tmp_path):
        mine = tmp_path / "mine"
        mine.mkdir()
        (mine / "notes.txt").write_text("keep me")
        with pytest.raises(demo.DemoError, match="isn't a demo folder"):
            demo._prepare_folder(mine, reset=True)
        with pytest.raises(demo.DemoError, match="isn't a demo"):
            demo._prepare_folder(mine, reset=False)
        assert (mine / "notes.txt").read_text() == "keep me"

    def test_a_demo_folder_is_reset_and_a_finished_one_reused(self, tmp_path):
        folder = tmp_path / "demo-data"
        assert demo._prepare_folder(folder, reset=False) is False  # new and empty: fill it
        (folder / demo.MARKER).write_text("demo")
        (folder / "sentinel.db").write_bytes(b"")
        assert demo._prepare_folder(folder, reset=False) is True  # finished: just start
        assert demo._prepare_folder(folder, reset=True) is False and not (folder / "sentinel.db").exists()

    def test_nothing_is_written_when_the_app_uses_another_folder(self, app_env, tmp_path, monkeypatch):
        # As on 11 November: a script imported the app first, so DATA_DIR came too late and an
        # evaluation wrote its test people and documents into the real data folder.
        for name in ("DATA_DIR", "TEAM_MODE", "AUTO_SUMMARIES"):
            monkeypatch.setenv(name, "x")  # so what main() sets is undone after the test
        monkeypatch.setattr(demo, "seed", lambda: pytest.fail("seeded the wrong folder"))
        with pytest.raises(SystemExit, match="nothing was written"):
            demo.main(["--dir", str(tmp_path / "demo"), "--no-serve"])

    def test_the_command_refuses_the_real_data_folder(self, capsys):
        assert demo.main(["--dir", str(demo.ROOT / "data"), "--no-serve"]) == 1
        assert "never uses data/" in capsys.readouterr().err
