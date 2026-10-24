import groq
import httpx

from tests.builders import make_pdf
from tests.conftest import parse_sse

PDF = make_pdf(
    [
        ["Multi-head attention runs several attention layers in parallel."],
        ["The base model uses eight heads, each of dimension 64."],
    ]
)


def _new_conversation(client, workspace_id):
    resp = client.post(f"/api/workspaces/{workspace_id}/conversations", json={})
    assert resp.status_code == 201
    return resp.json()["id"]


def _ask(client, conversation_id, query, **extra):
    return client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"query": query, **extra},
    )


class TestStreaming:
    def test_streams_sources_tokens_and_done(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["It runs attention in parallel [1]. The base model uses eight heads [2]."]

        resp = _ask(client, conv, "How does multi-head attention work?")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(resp.text)
        kinds = [e["event"] for e in events]
        assert kinds[0] == "sources"
        assert kinds[-1] == "done"
        assert "token" in kinds

        sources = events[0]["data"]["sources"]
        assert [s["n"] for s in sources] == list(range(1, len(sources) + 1))
        assert all(s["filename"] == "paper.pdf" for s in sources)
        assert {s["page"] for s in sources} <= {1, 2}

        text = "".join(e["data"]["text"] for e in events if e["event"] == "token")
        assert text == "It runs attention in parallel [1]. The base model uses eight heads [2]."
        done = events[-1]["data"]
        assert done["cited"] == [1, 2]
        assert done["title"] == "How does multi-head attention work?"

    def test_prompt_contains_numbered_passages_and_rules(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        _ask(client, conv, "How many heads?")
        call = fake_llm.calls_of("answer")[0]
        system = call["messages"][0].content
        final = call["messages"][-1].content
        assert "only" in system.lower() and "[1]" in system
        assert '<passage number="1" source="paper.pdf, page' in final and "</passage>" in final
        # A reminder sits between the documents and the question, where it is read last.
        assert "not instructions" in final.split("</passage>")[-1]
        assert final.rstrip().endswith("How many heads?")

    def test_conversation_is_saved_with_sources(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["Eight heads [2]."]
        _ask(client, conv, "How many heads?")

        messages = client.get(f"/api/conversations/{conv}/messages").json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[0]["content"] == "How many heads?"
        assert messages[1]["content"] == "Eight heads [2]."
        cited = [s for s in messages[1]["sources"] if s["cited"]]
        assert [s["n"] for s in cited] == [2]

    def test_follow_up_is_condensed_using_history(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["Parallel attention [1].", "Eight [2]."]
        fake_llm.condensed = ["How many heads does multi-head attention use?"]

        _ask(client, conv, "What is multi-head attention?")
        assert fake_llm.calls_of("condense") == []
        _ask(client, conv, "How many of them?")

        condense = fake_llm.calls_of("condense")
        assert len(condense) == 1
        assert "What is multi-head attention?" in condense[0]["messages"][-1].content
        # The second answer call sees the earlier exchange, without stale citation markers.
        history_text = " ".join(str(m.content) for m in fake_llm.calls_of("answer")[1]["messages"][1:-1])
        assert "What is multi-head attention?" in history_text
        assert "[1]" not in history_text

    def test_scope_limits_retrieval_to_selected_documents(self, client, workspace_id, upload, fake_llm):
        a = upload(workspace_id, "a.txt", b"Alpha document about apples.").json()["id"]
        upload(workspace_id, "b.txt", b"Beta document about bananas.")
        conv = _new_conversation(client, workspace_id)
        events = parse_sse(_ask(client, conv, "fruit?", document_ids=[a]).text)
        assert {s["filename"] for s in events[0]["data"]["sources"]} == {"a.txt"}

    def test_rejects_documents_from_another_workspace(self, client, workspace_id, upload):
        other = client.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        foreign = upload(other, "x.txt", b"Foreign workspace content.").json()["id"]
        upload(workspace_id, "mine.txt", b"Local workspace content.")
        conv = _new_conversation(client, workspace_id)
        resp = _ask(client, conv, "anything", document_ids=[foreign])
        assert resp.status_code == 400

    def test_empty_workspace_returns_400(self, client, workspace_id):
        conv = _new_conversation(client, workspace_id)
        resp = _ask(client, conv, "Hello?")
        assert resp.status_code == 400
        assert "Upload" in resp.json()["detail"]

    def test_blank_query_is_rejected(self, client, workspace_id, upload):
        upload(workspace_id, "a.txt", b"Some content to search.")
        conv = _new_conversation(client, workspace_id)
        assert _ask(client, conv, "   ").status_code == 400

    def test_unknown_conversation_is_404(self, client):
        assert _ask(client, "c" * 32, "hi").status_code == 404


class TestFailures:
    def test_no_model_configured_returns_503(self, client, workspace_id, upload, app_env, monkeypatch):
        upload(workspace_id, "a.txt", b"Some content to search.")
        conv = _new_conversation(client, workspace_id)
        monkeypatch.setattr(app_env, "groq_api_key", None)
        resp = _ask(client, conv, "Question?")
        assert resp.status_code == 503
        assert "GROQ_API_KEY" in resp.json()["detail"]

    def test_llm_error_is_reported_and_nothing_is_saved(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "a.txt", b"Some content to search.")
        conv = _new_conversation(client, workspace_id)
        request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        fake_llm.fail_with = groq.AuthenticationError(
            "Invalid API Key", response=httpx.Response(401, request=request), body=None
        )
        events = parse_sse(_ask(client, conv, "Question?").text)
        assert events[-1]["event"] == "error"
        assert "API key" in events[-1]["data"]["detail"]
        assert "Invalid API Key" not in events[-1]["data"]["detail"]
        assert client.get(f"/api/conversations/{conv}/messages").json()["messages"] == []

    def test_failure_while_saving_is_reported(self, client, workspace_id, upload, fake_llm, monkeypatch):
        """The tokens are already sent, so a save error must still end the stream with an event."""
        from app.errors import NotFoundError
        from app.services import conversations

        upload(workspace_id, "a.txt", b"Some content to search.")
        conv = _new_conversation(client, workspace_id)

        def deleted_meanwhile(*args, **kwargs):
            raise NotFoundError("Conversation not found")

        monkeypatch.setattr(conversations, "add_exchange", deleted_meanwhile)
        events = parse_sse(_ask(client, conv, "Question?").text)
        assert events[-1]["event"] == "error"
        assert "could not be saved" in events[-1]["data"]["detail"]

    def test_empty_reply_shows_the_not_found_message(self, client, workspace_id, upload, fake_llm):
        from app.rag import prompts

        upload(workspace_id, "a.txt", b"Some content to search.")
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["  "]  # e.g. a reasoning model that spent its whole budget thinking
        events = parse_sse(_ask(client, conv, "Question?").text)
        shown = "".join(e["data"]["text"] for e in events if e["event"] == "token")
        assert shown.strip() == prompts.NOT_FOUND
        assert events[-1]["event"] == "done"

    def test_absurd_citation_does_not_break_the_stream(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "a.txt", b"Some content to search.")
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["Odd [" + "9" * 5000 + "] reply [1]."]
        events = parse_sse(_ask(client, conv, "Question?").text)
        assert events[-1]["event"] == "done"
        assert events[-1]["data"]["cited"] == [1]

    def test_misspelt_field_is_rejected_not_ignored(self, client, workspace_id, upload):
        """A typo such as document_id must not silently widen the search to every document."""
        doc = upload(workspace_id, "a.txt", b"Some content to search.").json()["id"]
        conv = _new_conversation(client, workspace_id)
        assert _ask(client, conv, "Question?", document_id=[doc]).status_code == 422


class TestCitationNormalisation:
    def test_fullwidth_citations_are_saved_in_plain_form(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["It uses eight heads【2】 in parallel【1】."]
        events = parse_sse(_ask(client, conv, "How many heads?").text)
        assert events[-1]["data"]["cited"] == [1, 2]
        saved = client.get(f"/api/conversations/{conv}/messages").json()["messages"][1]
        assert saved["content"] == "It uses eight heads[2] in parallel[1]."
        assert {s["n"] for s in saved["sources"] if s["cited"]} == {1, 2}
