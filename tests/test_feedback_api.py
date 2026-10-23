from tests.conftest import parse_sse


def _answered(client, workspace_id, upload):
    upload(workspace_id, "a.txt", b"Some searchable content about bikes.")
    conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
    events = parse_sse(client.post(f"/api/conversations/{conv}/messages", json={"query": "Bikes?"}).text)
    return conv, events[-1]["data"]["message_id"]


class TestFeedback:
    def test_rate_and_clear_an_answer(self, client, workspace_id, upload):
        conv, message_id = _answered(client, workspace_id, upload)

        resp = client.put(f"/api/messages/{message_id}/feedback", json={"rating": "up"})
        assert resp.status_code == 200
        assert resp.json() == {"message_id": message_id, "rating": "up"}

        client.put(f"/api/messages/{message_id}/feedback", json={"rating": "down"})
        saved = client.get(f"/api/conversations/{conv}/messages").json()["messages"]
        assert saved[1]["feedback"] == "down"
        assert saved[0]["feedback"] is None

        client.put(f"/api/messages/{message_id}/feedback", json={"rating": None})
        saved = client.get(f"/api/conversations/{conv}/messages").json()["messages"]
        assert saved[1]["feedback"] is None

    def test_questions_cannot_be_rated(self, client, workspace_id, upload):
        _conv, message_id = _answered(client, workspace_id, upload)
        resp = client.put(f"/api/messages/{message_id - 1}/feedback", json={"rating": "up"})
        assert resp.status_code == 400

    def test_unknown_message(self, client):
        assert client.put("/api/messages/999999/feedback", json={"rating": "up"}).status_code == 404

    def test_rejects_invalid_rating(self, client, workspace_id, upload):
        _conv, message_id = _answered(client, workspace_id, upload)
        assert client.put(f"/api/messages/{message_id}/feedback", json={"rating": "meh"}).status_code == 422
        assert client.put("/api/messages/0/feedback", json={"rating": "up"}).status_code == 422

    def test_cross_site_rating_is_blocked(self, client, workspace_id, upload):
        _conv, message_id = _answered(client, workspace_id, upload)
        resp = client.put(
            f"/api/messages/{message_id}/feedback",
            json={"rating": "up"},
            headers={"origin": "https://attacker.example"},
        )
        assert resp.status_code == 403


class TestDatabaseMigration:
    def test_adds_feedback_column_to_an_existing_database(self, app_env):
        """Databases created before feedback existed must gain the column on startup."""
        import sqlite3

        from app import db

        conn = sqlite3.connect(app_env.db_path)
        conn.executescript(
            """CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
               CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
                   role TEXT NOT NULL, content TEXT NOT NULL, sources TEXT, created_at TEXT NOT NULL);"""
        )
        conn.close()
        db.init_db()
        db.init_db()  # running twice must be harmless
        conn = sqlite3.connect(app_env.db_path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
        conn.close()
        assert "feedback" in columns
