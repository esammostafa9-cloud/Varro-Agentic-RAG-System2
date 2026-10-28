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
        assert {p["email"]: p["member"] for p in people} == {ADMIN["email"]: False, MEMBER["email"]: True}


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
