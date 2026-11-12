"""Token usage: counted for each answer and each day, shown to admins, and never any text."""

from datetime import date, timedelta

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from app import db
from app.rag import llm
from app.services import usage
from tests.conftest import parse_sse


def _ask(client, workspace_id, path="messages", query="When does the depot open?"):
    conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
    resp = client.post(f"/api/conversations/{conv}/{path}", json={"query": query})
    events = parse_sse(resp.text)
    return conv, next(e["data"] for e in events if e["event"] == "done")


class TestEachAnswer:
    def test_an_answer_says_what_it_used_and_keeps_it(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "notes.txt", b"The depot opens in May.")
        conv, done = _ask(client, workspace_id)
        assert done["usage"] == {"calls": 1, "input_tokens": 100, "output_tokens": 20}
        saved = client.get(f"/api/conversations/{conv}/messages").json()["messages"]
        assert saved[0]["usage"] is None  # the question
        assert saved[1]["usage"] == done["usage"]

    def test_search_planning_counts_towards_the_answer(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "notes.txt", b"The depot opens in May. Riders wear helmets.")
        _, done = _ask(client, workspace_id, query="When does the depot open, and what do riders wear?")
        assert done["usage"]["calls"] == 2  # the plan, then the answer

    def test_an_agent_turn_adds_up_its_rounds(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "notes.txt", b"The depot opens in May.")
        fake_llm.agent = [[{"name": "list_documents", "args": {}}], "It opens in May."]
        _, done = _ask(client, workspace_id, path="agent", query="When does it open?")
        assert done["usage"] == {"calls": 2, "input_tokens": 200, "output_tokens": 40}


class TestEachDay:
    def test_totals_by_day_and_model(self, client):
        today = date.today()
        usage.record("groq", "openai/gpt-oss-120b", 1000, 200)
        usage.record("groq", "openai/gpt-oss-120b", 500, 100)
        usage.record("groq", "openai/gpt-oss-20b", 10, 5)
        usage.record("groq", "openai/gpt-oss-120b", 7, 7, day=today - timedelta(days=2))
        usage.record("groq", "openai/gpt-oss-120b", 9, 9, day=today - timedelta(days=30))  # too old to show
        data = client.get("/api/usage").json()
        assert data["today"] == {
            "day": today.isoformat(),
            "calls": 3,
            "input_tokens": 1510,
            "output_tokens": 305,
        }
        assert [d["day"] for d in data["days"]][-1] == today.isoformat() and len(data["days"]) == 7
        assert data["days"][-3]["calls"] == 1 and data["days"][0]["calls"] == 0
        by_model = {m["model"]: m for m in data["models"]}
        assert by_model["openai/gpt-oss-120b"]["calls"] == 3 and by_model["openai/gpt-oss-20b"]["calls"] == 1

    def test_only_counts_are_stored(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "notes.txt", b"The depot opens in May.")
        usage.record("groq", "openai/gpt-oss-120b", 1, 1)
        with db.connect() as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(model_usage)")]
        assert columns == ["day", "provider", "model", "calls", "input_tokens", "output_tokens"]

    def test_admins_only(self, client, member_client):
        assert member_client.get("/api/usage").status_code == 403

    def test_every_model_built_counts_its_calls(self, client):
        model = llm.build_chat_model("groq", "agent")
        recorders = [c for c in model.callbacks if isinstance(c, usage.Recorder)]
        assert [(r.provider, r.model) for r in recorders] == [("groq", llm.provider_model("groq"))]

    def test_a_recorded_call_reaches_the_day(self, client):
        result = LLMResult(
            generations=[
                [
                    ChatGeneration(
                        message=AIMessage(
                            content="x",
                            usage_metadata={"input_tokens": 30, "output_tokens": 4, "total_tokens": 34},
                        )
                    )
                ]
            ]
        )
        usage.Recorder("groq", "m").on_llm_end(result)
        assert usage.summary()["today"]["input_tokens"] == 30

    def test_counting_never_breaks_an_answer(self, client, monkeypatch):
        def broken(*args, **kwargs):
            raise RuntimeError("database locked")

        monkeypatch.setattr(usage, "record", broken)
        usage.Recorder("groq", "m").on_llm_end(LLMResult(generations=[[]]))  # logged, not raised


class TestCounts:
    def test_falls_back_to_the_providers_own_report(self):
        result = LLMResult(
            generations=[[ChatGeneration(message=AIMessage(content="x"))]],
            llm_output={"token_usage": {"prompt_tokens": 12, "completion_tokens": 3}},
        )
        assert usage._counts(result) == (12, 3)

    def test_a_reply_without_counts_is_still_a_call(self):
        meter = usage.Meter()
        assert meter.summary() is None
        meter.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(content="x"))]]))
        assert meter.summary() == {"calls": 1, "input_tokens": 0, "output_tokens": 0}

    def test_an_old_database_gains_the_usage_column(self, client):
        with db.connect() as conn:
            conn.execute("ALTER TABLE messages DROP COLUMN usage")
        db.init_db()
        with db.connect() as conn:
            assert "usage" in [row[1] for row in conn.execute("PRAGMA table_info(messages)")]
