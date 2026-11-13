"""Accounts, sign-in, who can see what, and the audit log."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ADMIN, MEMBER, MEMBER_FIRST_PASSWORD, setup_body


def _login(c: TestClient, email: str, password: str):
    return c.post("/api/auth/login", json={"email": email, "password": password})


class TestOnePersonMode:
    """TEAM_MODE off: whoever uses the app is its admin, with no sign-in."""

    @pytest.fixture
    def solo(self, app_env, monkeypatch):
        from app.main import create_app

        monkeypatch.setattr(app_env, "team_mode", False)
        with TestClient(create_app()) as c:
            yield c

    def test_everything_works_without_signing_in(self, solo):
        me = solo.get("/api/auth/me").json()
        assert me["team_mode"] is False and me["user"]["role"] == "admin"
        assert solo.get("/api/workspaces").status_code == 200
        assert solo.patch("/api/settings", json={"retrieval_k": 5}).status_code == 200

    def test_sign_in_endpoints_are_off(self, solo):
        assert solo.post("/api/auth/setup", json=setup_body()).status_code == 400
        assert _login(solo, ADMIN["email"], ADMIN["password"]).status_code == 400

    def test_turning_team_mode_on_keeps_your_conversations(self, solo, app_env, monkeypatch):
        ws = solo.get("/api/workspaces").json()["workspaces"][0]["id"]
        conv = solo.post(f"/api/workspaces/{ws}/conversations", json={"title": "Mine"}).json()["id"]
        monkeypatch.setattr(app_env, "team_mode", True)
        assert solo.get("/api/workspaces").status_code == 401
        assert solo.get("/api/auth/me").json()["setup_required"] is True
        assert solo.post("/api/auth/setup", json=setup_body()).status_code == 200
        listed = solo.get(f"/api/workspaces/{ws}/conversations").json()["conversations"]
        assert [c["id"] for c in listed] == [conv]


class TestSigningIn:
    def test_the_api_needs_a_session_but_the_page_and_health_do_not(self, anon_client):
        resp = anon_client.get("/api/workspaces")
        assert resp.status_code == 401 and resp.json()["code"] == "auth_required"
        assert anon_client.get("/api/health").status_code == 200
        assert anon_client.get("/").status_code == 200
        assert anon_client.get("/api/auth/me").json() == {
            "team_mode": True,
            "setup_required": True,
            "user": None,
        }

    def test_setup_happens_once(self, client, anon_client):
        assert client.post("/api/auth/setup", json=setup_body(email="second@example.com")).status_code == 409

    def test_session_cookie_is_http_only_and_strict(self, anon_client):
        resp = anon_client.post("/api/auth/setup", json=setup_body())
        cookie = resp.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie

    def test_wrong_password_and_unknown_email_get_the_same_answer(self, client):
        other = TestClient(client.app)
        wrong = _login(other, ADMIN["email"], "not the password")
        unknown = _login(other, "nobody@example.com", "not the password")
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json() == {"detail": "Wrong email or password."}
        assert "code" not in wrong.json()  # a failed sign-in is not "please sign in"

    def test_repeated_failures_lock_the_address_for_a_while(self, client):
        other = TestClient(client.app)
        for _ in range(8):
            _login(other, ADMIN["email"], "guess")
        locked = _login(other, ADMIN["email"], ADMIN["password"])
        assert locked.status_code == 401 and "Too many attempts" in locked.json()["detail"]

    def test_sign_out_ends_the_session(self, client):
        assert client.post("/api/auth/logout").status_code == 204
        assert client.get("/api/workspaces").status_code == 401

    def test_a_forged_cookie_is_ignored(self, anon_client):
        anon_client.cookies.set("sentinel_session", "x" * 43)
        assert anon_client.get("/api/workspaces").status_code == 401

    def test_changing_your_password_signs_out_your_other_browsers(self, client):
        other = TestClient(client.app)
        assert _login(other, ADMIN["email"], ADMIN["password"]).status_code == 200
        bad = client.post(
            "/api/auth/password", json={"current_password": "wrong", "new_password": "new-password-123"}
        )
        assert bad.status_code == 400
        ok = client.post(
            "/api/auth/password",
            json={"current_password": ADMIN["password"], "new_password": "new-password-123"},
        )
        assert ok.status_code == 204
        assert client.get("/api/workspaces").status_code == 200  # this browser stays signed in
        assert other.get("/api/workspaces").status_code == 401
        assert _login(TestClient(client.app), ADMIN["email"], "new-password-123").status_code == 200


class TestPeople:
    @pytest.mark.parametrize(
        ("body", "status"),
        [
            ({"email": "not-an-email"}, 400),
            ({"password": "short"}, 400),
            ({"password": "max@example.com"}, 400),  # the password can't be the email
            ({"role": "owner"}, 422),
        ],
    )
    def test_new_people_are_validated(self, client, body, status):
        resp = client.post("/api/admin/users", json={**MEMBER, "role": "member", **body})
        assert resp.status_code == status

    def test_an_email_has_one_account(self, client, member_client):
        assert client.post("/api/admin/users", json={**MEMBER, "role": "member"}).status_code == 409

    def test_deactivating_someone_signs_them_out(self, client, member_client):
        assert member_client.get("/api/workspaces").status_code == 200
        resp = client.patch(f"/api/admin/users/{member_client.member_id}", json={"active": False})
        assert resp.status_code == 200
        assert member_client.get("/api/workspaces").status_code == 401
        assert _login(TestClient(client.app), MEMBER["email"], MEMBER["password"]).status_code == 401

    def test_admins_cannot_lock_themselves_out(self, client):
        me = client.get("/api/auth/me").json()["user"]["id"]
        assert client.patch(f"/api/admin/users/{me}", json={"active": False}).status_code == 400
        assert client.patch(f"/api/admin/users/{me}", json={"role": "member"}).status_code == 400

    def test_there_is_always_an_active_admin(self, client, member_client):
        me = client.get("/api/auth/me").json()["user"]["id"]
        client.patch(f"/api/admin/users/{member_client.member_id}", json={"role": "admin"})
        assert member_client.patch(f"/api/admin/users/{me}", json={"role": "member"}).status_code == 200
        # Now the member-turned-admin is the only admin, and can't step down.
        assert (
            member_client.patch(
                f"/api/admin/users/{member_client.member_id}", json={"role": "member"}
            ).status_code
            == 400
        )


class TestMembersSeeOnlyTheirWorkspaces:
    def test_a_new_member_sees_nothing_until_added(self, client, member_client, workspace_id, upload):
        doc = upload(workspace_id, "notes.txt", b"The depot opens in May.").json()
        assert member_client.get("/api/workspaces").json()["workspaces"] == []
        for path in (
            f"/api/workspaces/{workspace_id}/documents",
            f"/api/documents/{doc['id']}/file",
            f"/api/documents/{doc['id']}/chunks/0",
            f"/api/workspaces/{workspace_id}/tasks",
        ):
            assert member_client.get(path).status_code == 404, path
        assert member_client.delete(f"/api/documents/{doc['id']}").status_code == 404

        assert (
            client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}").status_code
            == 200
        )
        assert [w["id"] for w in member_client.get("/api/workspaces").json()["workspaces"]] == [workspace_id]
        assert member_client.get(f"/api/documents/{doc['id']}/chunks/0").status_code == 200

        client.delete(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        assert member_client.get(f"/api/workspaces/{workspace_id}/documents").status_code == 404

    def test_conversations_are_private_even_in_a_shared_workspace(self, client, member_client, workspace_id):
        client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        mine = client.post(f"/api/workspaces/{workspace_id}/conversations", json={"title": "Admin's"}).json()[
            "id"
        ]
        theirs = member_client.post(
            f"/api/workspaces/{workspace_id}/conversations", json={"title": "Max's"}
        ).json()
        listed = member_client.get(f"/api/workspaces/{workspace_id}/conversations").json()["conversations"]
        assert [c["id"] for c in listed] == [theirs["id"]]
        for method, path in (
            ("get", f"/api/conversations/{mine}/messages"),
            ("patch", f"/api/conversations/{mine}"),
            ("delete", f"/api/conversations/{mine}"),
            ("get", f"/api/conversations/{mine}/export"),
        ):
            kwargs = {"json": {"title": "x"}} if method == "patch" else {}
            assert getattr(member_client, method)(path, **kwargs).status_code == 404, path
        # Admins don't read members' conversations either.
        assert client.get(f"/api/conversations/{theirs['id']}/messages").status_code == 404

    def test_members_cannot_use_admin_features(self, client, member_client, workspace_id):
        client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        forbidden = [
            ("patch", "/api/settings", {"retrieval_k": 5}),
            ("post", "/api/settings/reset", None),
            ("put", "/api/models/active", {"provider": "groq"}),
            ("put", "/api/providers/openai", {"model": "x"}),
            ("delete", "/api/providers/groq/key", None),
            ("get", "/api/providers/groq/models", None),
            ("get", "/api/admin/users", None),
            ("post", "/api/admin/users", {**MEMBER, "email": "new@example.com", "role": "admin"}),
            ("get", "/api/admin/audit", None),
            ("delete", f"/api/workspaces/{workspace_id}", None),
            ("put", f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}", None),
        ]
        for method, path, body in forbidden:
            kwargs = {"json": body} if body is not None else {}
            resp = getattr(member_client, method)(path, **kwargs)
            assert resp.status_code == 403, (method, path, resp.status_code)
        # Reading the settings and the model list is fine: they hold no secrets.
        assert member_client.get("/api/settings").status_code == 200
        assert member_client.get("/api/models").status_code == 200

    def test_a_members_new_workspace_is_theirs(self, member_client):
        ws = member_client.post("/api/workspaces", json={"name": "Max's projects"}).json()
        assert [w["id"] for w in member_client.get("/api/workspaces").json()["workspaces"]] == [ws["id"]]

    def test_people_in_a_workspace(self, client, member_client, workspace_id):
        client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        people = member_client.get(f"/api/workspaces/{workspace_id}/people").json()["members"]
        assert {p["name"]: p["member"] for p in people} == {ADMIN["name"]: False, MEMBER["name"]: True}
        # Emails are for managers: a member sees names and roles.
        assert {p["email"] for p in people} == {""}
        managed = client.get(f"/api/workspaces/{workspace_id}/people").json()["members"]
        assert {p["email"] for p in managed} == {ADMIN["email"], MEMBER["email"]}


class TestWorkspaceRoles:
    """Viewers read and ask; members keep their own work; managers run the workspace."""

    def _join(self, client, workspace_id, member_id, role):
        resp = client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_id}", json={"role": role})
        assert resp.status_code == 200, resp.text
        return resp.json()["members"]

    def test_roles_are_set_changed_and_shown(self, client, member_client, workspace_id):
        people = self._join(client, workspace_id, member_client.member_id, "viewer")
        assert {p["email"]: p["workspace_role"] for p in people} == {
            ADMIN["email"]: "admin",
            MEMBER["email"]: "viewer",
        }
        assert member_client.get("/api/workspaces").json()["workspaces"][0]["role"] == "viewer"
        self._join(client, workspace_id, member_client.member_id, "manager")
        assert member_client.get("/api/workspaces").json()["workspaces"][0]["role"] == "manager"
        log = client.get("/api/admin/audit", params={"action": "workspace.member_added"}).json()["entries"]
        assert log[0]["detail"]["role"] == "manager"
        bad = client.put(
            f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}", json={"role": "owner"}
        )
        assert bad.status_code == 422

    def test_admins_are_not_added_as_members(self, client, workspace_id):
        me = client.get("/api/auth/me").json()["user"]["id"]
        assert client.put(f"/api/admin/workspaces/{workspace_id}/members/{me}").status_code == 400

    def test_a_viewer_reads_and_asks_but_changes_nothing(
        self, client, member_client, workspace_id, upload, fake_llm
    ):
        doc = upload(workspace_id, "notes.txt", b"The depot opens in May.").json()
        task = client.post(f"/api/workspaces/{workspace_id}/tasks", json={"title": "Open depot"}).json()
        self._join(client, workspace_id, member_client.member_id, "viewer")
        assert member_client.get(f"/api/workspaces/{workspace_id}/documents").status_code == 200
        conv = member_client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        assert (
            member_client.post(f"/api/conversations/{conv}/messages", json={"query": "When?"}).status_code
            == 200
        )
        refused = [
            ("post", f"/api/workspaces/{workspace_id}/documents/url", {"url": "https://example.com"}),
            ("delete", f"/api/documents/{doc['id']}", None),
            ("post", f"/api/documents/{doc['id']}/summary", None),
            ("post", f"/api/workspaces/{workspace_id}/tasks", {"title": "Mine"}),
            ("patch", f"/api/tasks/{task['id']}", {"status": "done"}),
            ("delete", f"/api/tasks/{task['id']}", None),
            ("post", f"/api/documents/{doc['id']}/task-drafts", {}),
            ("patch", f"/api/workspaces/{workspace_id}", {"name": "Renamed"}),
        ]
        for method, path, body in refused:
            kwargs = {"json": body} if body is not None else {}
            resp = getattr(member_client, method)(path, **kwargs)
            assert resp.status_code == 403, (method, path, resp.status_code)
        upload_resp = member_client.post(
            f"/api/workspaces/{workspace_id}/documents",
            files={"file": ("x.txt", b"Hello there.", "text/plain")},
        )
        assert upload_resp.status_code == 403
        assert member_client.get(f"/api/workspaces/{workspace_id}/tasks").json()["tasks"][0]["can"] == "read"

    def test_a_member_keeps_their_own_tasks(self, client, member_client, workspace_id):
        self._join(client, workspace_id, member_client.member_id, "member")
        tasks = f"/api/workspaces/{workspace_id}/tasks"
        mine = member_client.post(tasks, json={"title": "My task", "assignee": "Max Member"}).json()
        assert mine["assignee_id"] == member_client.member_id and mine["can"] == "all"
        assert member_client.patch(f"/api/tasks/{mine['id']}", json={"title": "Renamed"}).status_code == 200
        # Only managers give work to other people.
        assert member_client.post(tasks, json={"title": "Yours", "assignee": "Ada Admin"}).status_code == 403
        assert (
            member_client.post(tasks, json={"title": "Theirs", "assignee": "The landlord"}).status_code == 403
        )
        assert (
            member_client.patch(f"/api/tasks/{mine['id']}", json={"assignee": "Ada Admin"}).status_code == 403
        )
        # A task someone else made: read only. One assigned to them: its status only.
        other = client.post(tasks, json={"title": "Admin's"}).json()
        given = client.post(tasks, json={"title": "For Max", "assignee_id": member_client.member_id}).json()
        listed = {t["title"]: t["can"] for t in member_client.get(tasks).json()["tasks"]}
        assert listed == {"Renamed": "all", "Admin's": "read", "For Max": "progress"}
        assert member_client.patch(f"/api/tasks/{other['id']}", json={"status": "done"}).status_code == 403
        assert (
            member_client.patch(f"/api/tasks/{given['id']}", json={"status": "blocked"}).json()["status"]
            == "blocked"
        )
        assert member_client.patch(f"/api/tasks/{given['id']}", json={"title": "x"}).status_code == 403
        assert member_client.delete(f"/api/tasks/{given['id']}").status_code == 403
        assert member_client.delete(f"/api/tasks/{mine['id']}").status_code == 204

    def test_a_manager_assigns_and_runs_the_workspace(self, client, member_client, workspace_id):
        self._join(client, workspace_id, member_client.member_id, "manager")
        tasks = f"/api/workspaces/{workspace_id}/tasks"
        given = member_client.post(tasks, json={"title": "For Ada", "assignee": "ada admin"}).json()
        assert given["assignee"] == "Ada Admin" and given["assignee_id"] is not None
        other = client.post(tasks, json={"title": "Admin's"}).json()
        assert member_client.patch(f"/api/tasks/{other['id']}", json={"title": "Edited"}).status_code == 200
        assert member_client.patch(f"/api/workspaces/{workspace_id}", json={"name": "Ops"}).status_code == 200
        # Deleting a workspace stays with admins.
        assert member_client.delete(f"/api/workspaces/{workspace_id}").status_code == 403

    def test_assigning_someone_who_cannot_open_the_workspace_is_refused(
        self, client, member_client, workspace_id
    ):
        resp = client.post(
            f"/api/workspaces/{workspace_id}/tasks",
            json={"title": "X", "assignee_id": member_client.member_id},
        )
        assert resp.status_code == 400

    def test_whoever_creates_a_workspace_manages_it(self, member_client):
        ws = member_client.post("/api/workspaces", json={"name": "Max's projects"}).json()
        assert ws["role"] == "manager"
        assert member_client.patch(f"/api/workspaces/{ws['id']}", json={"name": "Renamed"}).status_code == 200


class TestAuditLog:
    def test_actions_are_recorded_without_secrets(self, client, member_client):
        client.patch(f"/api/admin/users/{member_client.member_id}", json={"password": "a-brand-new-password"})
        client.patch("/api/settings", json={"retrieval_k": 6})
        entries = client.get("/api/admin/audit").json()["entries"]
        actions = [e["action"] for e in entries]
        assert {"auth.setup", "user.created", "auth.login", "user.updated", "settings.changed"} <= set(
            actions
        )
        text = str(entries)
        assert "a-brand-new-password" not in text and MEMBER["password"] not in text
        updated = next(e for e in entries if e["action"] == "user.updated")
        assert updated["detail"] == {"fields": ["password"]} and updated["user_name"] == ADMIN["name"]

    def test_failed_sign_ins_are_recorded(self, client):
        _login(TestClient(client.app), ADMIN["email"], "wrong")
        assert client.get("/api/admin/audit", params={"action": "auth.login_failed"}).json()["entries"]

    def test_paging_and_filters_are_validated(self, client):
        assert client.get("/api/admin/audit", params={"limit": 0}).status_code == 422
        assert client.get("/api/admin/audit", params={"action": "x'; drop"}).status_code == 422
        first = client.get("/api/admin/audit", params={"limit": 1}).json()["entries"]
        older = client.get("/api/admin/audit", params={"before": first[0]["id"]}).json()["entries"]
        assert all(e["id"] < first[0]["id"] for e in older)

    def test_unknown_detail_keys_are_dropped(self, client):
        from app.services import audit

        audit.record(
            "test.event", user_id=None, detail={"name": "ok", "question": "private text", "fields": ["a"]}
        )
        entry = client.get("/api/admin/audit", params={"action": "test.event"}).json()["entries"][0]
        assert entry["detail"] == {"name": "ok", "fields": ["a"]}


class TestYourData:
    """Export what the app holds about a person; erase a person on request."""

    def _activity(self, client, member_client, workspace_id) -> dict:
        """The member asks, comments, sends a question to managers and is given a task."""
        from app.services import conversations

        client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        conv = member_client.post(
            f"/api/workspaces/{workspace_id}/conversations", json={"title": "Mine"}
        ).json()
        source = {"n": 1, "filename": "plan.pdf", "page": 2, "snippet": "Opens in May.", "cited": True}
        conversations.add_exchange(conv["id"], "When does the depot open?", "In May [1].", [source])
        task = client.post(
            f"/api/workspaces/{workspace_id}/tasks",
            json={"title": "Check tyres", "assignee_id": member_client.member_id},
        ).json()
        member_client.post(f"/api/tasks/{task['id']}/comments", json={"body": "On it this week."})
        member_client.post(
            f"/api/workspaces/{workspace_id}/info-requests", json={"question": "Who signs the lease?"}
        )
        # The admin names them in the activity log by giving them access.
        return {"conversation": conv["id"], "task": task["id"]}

    def test_you_can_download_your_own_data(self, client, member_client, workspace_id):
        made = self._activity(client, member_client, workspace_id)
        resp = member_client.get("/api/account/export")
        assert resp.status_code == 200
        assert resp.headers["content-disposition"] == 'attachment; filename="varro-my-data.json"'
        assert resp.headers["cache-control"] == "no-store"
        data = resp.json()
        assert data["format"] == "varro-account-export/1"
        assert data["person"]["email"] == MEMBER["email"] and "password_hash" not in str(data)
        assert [w["role"] for w in data["workspaces"]] == ["member"]
        (conv,) = data["conversations"]
        assert conv["id"] == made["conversation"]
        assert [m["content"] for m in conv["messages"]] == ["When does the depot open?", "In May [1]."]
        assert conv["messages"][1]["sources"] == [
            {"n": 1, "filename": "plan.pdf", "page": 2, "snippet": "Opens in May.", "cited": True}
        ]
        (task,) = data["tasks"]
        assert task["title"] == "Check tyres" and task["yours_because"] == ["assigned"]
        assert [c["body"] for c in data["comments"]] == ["On it this week."]
        assert [q["question"] for q in data["questions_sent_to_managers"]] == ["Who signs the lease?"]
        assert any(a["action"] == "auth.login" for a in data["activity"])
        # Only their own: nothing of the admin's.
        assert ADMIN["email"] not in resp.text

    def test_an_admin_can_export_someone_and_it_is_logged(self, client, member_client, workspace_id):
        self._activity(client, member_client, workspace_id)
        resp = client.get(f"/api/admin/users/{member_client.member_id}/export")
        assert resp.status_code == 200 and resp.json()["person"]["name"] == MEMBER["name"]
        assert client.get("/api/admin/audit", params={"action": "user.exported"}).json()["entries"]
        # Members can't export other people.
        me = client.get("/api/auth/me").json()["user"]["id"]
        assert member_client.get(f"/api/admin/users/{me}/export").status_code == 403

    def test_deleting_someone_erases_them_and_keeps_the_workspace_records(
        self, client, member_client, workspace_id
    ):
        from app import db

        made = self._activity(client, member_client, workspace_id)
        person = member_client.member_id
        # Deactivating comes first.
        assert client.delete(f"/api/admin/users/{person}").status_code == 400
        client.patch(f"/api/admin/users/{person}", json={"active": False})
        assert client.delete(f"/api/admin/users/{person}").status_code == 204

        anon = f"Deleted person {person[:6]}"
        assert all(p["id"] != person for p in client.get("/api/admin/users").json()["users"])
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (person,)).fetchone()
            assert row["name"] == anon and row["email"].endswith("@deleted.invalid")
            assert row["password_hash"] == "!" and not row["active"] and row["deleted_at"]
            for table in ("conversations", "info_requests", "notifications", "sessions", "workspace_members"):
                count = f"SELECT COUNT(*) FROM {table} WHERE user_id = ?"  # noqa: S608 - fixed names
                assert conn.execute(count, (person,)).fetchone()[0] == 0, table
            assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
            everything = " ".join(
                str(tuple(r))
                for t in ("users", "tasks", "audit_log")
                for r in conn.execute(f"SELECT * FROM {t}")  # noqa: S608
            )
        assert MEMBER["name"] not in everything and MEMBER["email"] not in everything
        # The task and the comment stay, under the new name.
        task = client.get(f"/api/tasks/{made['task']}/activity")
        assert task.status_code == 200
        assert client.get(f"/api/workspaces/{workspace_id}/tasks").json()["tasks"][0]["assignee"] == anon
        assert "On it this week." in task.text
        # Gone for good: no sign-in, no changes, no second delete, no export.
        assert _login(TestClient(client.app), MEMBER["email"], MEMBER["password"]).status_code == 401
        assert client.patch(f"/api/admin/users/{person}", json={"active": True}).status_code == 404
        assert client.delete(f"/api/admin/users/{person}").status_code == 404
        assert client.get(f"/api/admin/users/{person}/export").status_code == 404
        deleted = client.get("/api/admin/audit", params={"action": "user.deleted"}).json()["entries"]
        assert deleted[0]["target_id"] == person and deleted[0]["detail"] == {}

    def test_your_own_download_leaves_out_workspaces_you_were_removed_from(
        self, client, member_client, workspace_id
    ):
        self._activity(client, member_client, workspace_id)
        client.delete(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        mine = member_client.get("/api/account/export").json()
        for key in ("workspaces", "conversations", "tasks", "comments", "questions_sent_to_managers"):
            assert mine[key] == [], key
        # An admin answering a request to see their data gets the workspace records, but not the
        # conversations of someone still active: those are private, and theirs to download.
        full = client.get(f"/api/admin/users/{member_client.member_id}/export").json()
        assert full["tasks"] and full["comments"]
        assert full["conversations"] == [] and full["conversations_left_out"] >= 1
        # Once deactivated they can't sign in to download them, so the export carries them.
        client.patch(f"/api/admin/users/{member_client.member_id}", json={"active": False})
        gone = client.get(f"/api/admin/users/{member_client.member_id}/export").json()
        assert gone["conversations"] and "conversations_left_out" not in gone

    def test_a_name_in_any_alphabet_is_erased_from_the_log(self, client, member_client, workspace_id):
        from app import db

        person = member_client.member_id
        client.patch(f"/api/admin/users/{person}", json={"name": "Zoë Ölmez علي"})
        client.put(f"/api/admin/workspaces/{workspace_id}/members/{person}")  # logs {"user": name}
        client.patch(f"/api/admin/users/{person}", json={"active": False})
        assert client.delete(f"/api/admin/users/{person}").status_code == 204
        with db.connect() as conn:
            log = " ".join(r["detail"] for r in conn.execute("SELECT detail FROM audit_log"))
        assert "Zoë" not in log and "علي" not in log and f"Deleted person {person[:6]}" in log

    def test_a_deleted_person_cannot_be_changed_by_a_second_admin_racing(
        self, client, member_client, monkeypatch
    ):
        from app.services import accounts

        person = member_client.member_id
        before = accounts.get_user(person)
        client.patch(f"/api/admin/users/{person}", json={"active": False})
        admin = client.get("/api/auth/me").json()["user"]["id"]
        accounts.delete_person(person, acting_user_id=admin)
        # A second admin's change passed its first check just before the delete committed.
        monkeypatch.setattr(accounts, "_real_person", lambda _id: before)
        with pytest.raises(accounts.NotFoundError):
            accounts.update_user(
                person, {"active": True, "password": "a-new-password-1"}, acting_user_id=admin
            )
        assert accounts.get_user(person)["active"] is False

    def test_nobody_deletes_themselves_or_the_local_owner(self, client, member_client):
        from app.services import accounts

        me = client.get("/api/auth/me").json()["user"]["id"]
        assert client.delete(f"/api/admin/users/{me}").status_code == 400
        assert client.delete(f"/api/admin/users/{accounts.local_owner()['id']}").status_code == 404
        client.patch(f"/api/admin/users/{member_client.member_id}", json={"role": "admin"})
        # Another admin can't delete an active admin either: deactivating comes first.
        assert member_client.delete(f"/api/admin/users/{me}").status_code == 400

    def test_members_cannot_delete_people(self, client, member_client):
        me = client.get("/api/auth/me").json()["user"]["id"]
        assert member_client.delete(f"/api/admin/users/{me}").status_code == 403


class TestPasswords:
    def test_hashes_are_salted_and_verify(self):
        from app.services import accounts

        a, b = accounts.hash_password("same-password-1"), accounts.hash_password("same-password-1")
        assert a != b and a.startswith("scrypt$")
        assert accounts.verify_password("same-password-1", a) and not accounts.verify_password("other", a)
        assert not accounts.verify_password("anything", "!") and not accounts.verify_password(
            "x", "scrypt$bad"
        )


class TestReviewFixes:
    def test_setup_needs_the_code_from_the_console(self, anon_client):
        wrong = anon_client.post("/api/auth/setup", json=setup_body(setup_code="aaaaaa-bbbbbb-cccccc"))
        assert wrong.status_code == 400 and "setup code" in wrong.json()["detail"]
        assert anon_client.get("/api/auth/me").json()["setup_required"] is True
        assert anon_client.post("/api/auth/setup", json=setup_body()).status_code == 200

    def test_the_setup_code_is_printed_at_startup(self, app_env, caplog):
        from app.main import create_app
        from app.services import accounts

        with caplog.at_level("WARNING"), TestClient(create_app()):
            pass
        assert accounts.setup_code() in caplog.text

    def test_an_admin_set_password_must_be_changed_first(self, client):
        client.post("/api/admin/users", json={**MEMBER, "password": MEMBER_FIRST_PASSWORD, "role": "member"})
        other = TestClient(client.app)
        assert _login(other, MEMBER["email"], MEMBER_FIRST_PASSWORD).status_code == 200
        me = other.get("/api/auth/me").json()
        assert me["user"]["must_change_password"] is True
        blocked = other.get("/api/workspaces")
        assert blocked.status_code == 403 and blocked.json()["code"] == "password_change_required"
        same = {"current_password": MEMBER_FIRST_PASSWORD, "new_password": MEMBER_FIRST_PASSWORD}
        assert other.post("/api/auth/password", json=same).status_code == 400  # must differ
        new = {"current_password": MEMBER_FIRST_PASSWORD, "new_password": "my-own-password-1"}
        assert other.post("/api/auth/password", json=new).status_code == 204
        assert other.get("/api/workspaces").status_code == 200

    def test_a_reset_password_must_be_changed_too(self, client, member_client):
        client.patch(f"/api/admin/users/{member_client.member_id}", json={"password": "reset-by-admin-1"})
        other = TestClient(client.app)
        assert _login(other, MEMBER["email"], "reset-by-admin-1").status_code == 200
        assert other.get("/api/workspaces").json()["code"] == "password_change_required"

    def test_a_stranger_cannot_lock_someone_out_from_elsewhere(self, client, monkeypatch):
        from app.services import accounts

        for _ in range(8):
            accounts._record_failure(ADMIN["email"], "203.0.113.9")  # an attacker's address
        assert accounts._locked(ADMIN["email"], "203.0.113.9") is True
        assert accounts._locked(ADMIN["email"], "testclient") is False
        assert _login(TestClient(client.app), ADMIN["email"], ADMIN["password"]).status_code == 200

    def test_many_failures_from_many_places_still_lock(self, client):
        from app.services import accounts

        for n in range(40):
            accounts._record_failure(ADMIN["email"], f"198.51.100.{n}")
        assert accounts._locked(ADMIN["email"], "anywhere") is True

    def test_the_hidden_local_owner_is_never_a_real_person(self, client, app_env, monkeypatch):
        from app.services import accounts

        owner = accounts.local_owner()  # e.g. team mode was turned off and on again
        assert owner["email"] not in [u["email"] for u in client.get("/api/admin/users").json()["users"]]
        assert (
            client.patch(
                f"/api/admin/users/{owner['id']}", json={"password": "sneaky-password-1"}
            ).status_code
            == 404
        )
        me = client.get("/api/auth/me").json()["user"]["id"]
        # It doesn't count as an admin: the real one still can't be removed.
        assert client.patch(f"/api/admin/users/{me}", json={"active": False}).status_code == 400
        ws = client.get("/api/workspaces").json()["workspaces"][0]["id"]
        people = client.get(f"/api/workspaces/{ws}/people").json()["members"]
        assert accounts.LOCAL_OWNER_EMAIL not in [p["email"] for p in people]

    def test_over_https_only_the_host_cookie_counts(self, app_env, monkeypatch):
        from app.main import create_app

        with TestClient(create_app(), base_url="https://testserver") as c:
            c.post("/api/auth/setup", json=setup_body())
            token = c.cookies.get("__Host-sentinel_session")
            assert token
            c.cookies.clear()
            c.cookies.set("sentinel_session", token)  # the same token under the plain name
            assert c.get("/api/workspaces").status_code == 401

    def test_people_are_only_added_in_team_mode(self, client, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "team_mode", False)
        resp = client.post("/api/admin/users", json={**MEMBER, "role": "member"})
        assert resp.status_code == 400 and "TEAM_MODE" in resp.json()["detail"]

    def test_weaker_hashes_are_upgraded_at_sign_in(self, client, monkeypatch):
        from app import db
        from app.services import accounts

        monkeypatch.setattr(accounts, "_N", 2**11)  # the cost went up since the password was set
        assert _login(TestClient(client.app), ADMIN["email"], ADMIN["password"]).status_code == 200
        with db.connect() as conn:
            stored = conn.execute(
                "SELECT password_hash FROM users WHERE email = ?", (ADMIN["email"],)
            ).fetchone()[0]
        assert stored.startswith("scrypt$2048$")


class TestTeamModeSwitchedOff:
    """A database with team accounts, started with team mode off: every visitor is the admin."""

    def test_refuses_to_start_when_other_machines_could_reach_it(self, client, app_env, monkeypatch):
        import pytest

        from app.main import refuse_unlocked_team_data

        monkeypatch.setattr(app_env, "team_mode", False)
        monkeypatch.setattr(app_env, "allowed_hosts", "localhost,varro.example.com")
        with pytest.raises(RuntimeError, match="TEAM_MODE is off"):
            refuse_unlocked_team_data()

    def test_on_this_computer_alone_it_only_warns(self, client, app_env, monkeypatch, caplog):
        from app.main import refuse_unlocked_team_data

        monkeypatch.setattr(app_env, "team_mode", False)
        monkeypatch.setattr(app_env, "allowed_hosts", "localhost,127.0.0.1,[::1]")
        refuse_unlocked_team_data()  # this computer only: no error
        assert "Team mode is off" in caplog.text

    def test_a_password_in_front_is_enough(self, client, app_env, monkeypatch):
        from pydantic import SecretStr

        from app.main import refuse_unlocked_team_data

        monkeypatch.setattr(app_env, "team_mode", False)
        monkeypatch.setattr(app_env, "allowed_hosts", "varro.example.com")
        monkeypatch.setattr(app_env, "app_password", SecretStr("a long enough password"))
        refuse_unlocked_team_data()
