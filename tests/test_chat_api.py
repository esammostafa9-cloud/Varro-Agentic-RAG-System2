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

    def test_follow_up_is_planned_using_history(self, client, workspace_id, upload, fake_llm):
        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["Parallel attention [1].", "Eight [2]."]
        fake_llm.plans = ['{"queries": ["How many heads does multi-head attention use?"]}']

        _ask(client, conv, "What is multi-head attention?")
        assert fake_llm.calls_of("plan") == []  # a simple first question needs no planning
        _ask(client, conv, "How many of them?")

        plan = fake_llm.calls_of("plan")
        assert len(plan) == 1
        assert "What is multi-head attention?" in plan[0]["messages"][-1].content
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


PLANNING_DOCS = {
    "speeds.txt": b"Kestrel bikes are limited to 25 km/h on public roads.",
    "incidents.txt": b"Riders must report any incident in the app within 24 hours.",
    "fleet.txt": b"The fleet had 1,240 e-bikes at 86 stations.",
}


class TestQueryPlanning:
    """Multi-part questions are split into sub-questions; each gets its own search."""

    def _setup(self, client, workspace_id, upload, monkeypatch):
        from app.rag import retrieval

        ids = {name: upload(workspace_id, name, body).json()["id"] for name, body in PLANNING_DOCS.items()}
        searched = []

        def fake_retrieve(query, workspace, document_ids, k, mode=None, rerank=None):
            searched.append(query)
            name = (
                "speeds.txt" if "speed" in query else "incidents.txt" if "incident" in query else "fleet.txt"
            )
            from langchain_core.documents import Document

            doc = Document(
                page_content=PLANNING_DOCS[name].decode(),
                metadata={"document_id": ids[name], "filename": name, "kind": "txt", "chunk_index": 0},
            )
            return [doc]

        monkeypatch.setattr(retrieval, "retrieve", fake_retrieve)
        return _new_conversation(client, workspace_id), searched

    def test_multi_part_question_searches_each_part(
        self, client, workspace_id, upload, fake_llm, monkeypatch
    ):
        conv, searched = self._setup(client, workspace_id, upload, monkeypatch)
        fake_llm.plans = ['{"queries": ["What is the speed limit?", "How fast must incidents be reported?"]}']
        events = parse_sse(
            _ask(client, conv, "What is the speed limit, and when must incidents be reported?").text
        )

        assert searched == ["What is the speed limit?", "How fast must incidents be reported?"]
        names = [s["filename"] for s in events[0]["data"]["sources"]]
        assert names == ["speeds.txt", "incidents.txt"]  # one passage per part, in order
        # The answer is written once, for the question as asked.
        answer = fake_llm.calls_of("answer")
        assert len(answer) == 1
        assert (
            answer[0]["messages"][-1]
            .content.rstrip()
            .endswith("What is the speed limit, and when must incidents be reported?")
        )

    def test_simple_question_skips_planning(self, client, workspace_id, upload, fake_llm, monkeypatch):
        conv, searched = self._setup(client, workspace_id, upload, monkeypatch)
        _ask(client, conv, "How many bikes are in the fleet?")
        assert fake_llm.calls_of("plan") == []
        assert searched == ["How many bikes are in the fleet?"]

    def test_bad_plan_falls_back_to_the_question(self, client, workspace_id, upload, fake_llm, monkeypatch):
        conv, searched = self._setup(client, workspace_id, upload, monkeypatch)
        fake_llm.plans = ["Sure! Here are some queries: speed, incidents"]
        question = "What is the speed limit, and when must incidents be reported?"
        assert parse_sse(_ask(client, conv, question).text)[-1]["event"] == "done"
        assert searched == [question]

    def test_planning_can_be_switched_off(self, client, workspace_id, upload, fake_llm, monkeypatch, app_env):
        conv, searched = self._setup(client, workspace_id, upload, monkeypatch)
        monkeypatch.setattr(app_env, "query_planning", False)
        question = "What is the speed limit, and when must incidents be reported?"
        _ask(client, conv, question)
        assert fake_llm.calls_of("plan") == []
        assert searched == [question]

    def test_planner_error_falls_back_and_still_answers(
        self, client, workspace_id, upload, fake_llm, monkeypatch, caplog
    ):
        conv, searched = self._setup(client, workspace_id, upload, monkeypatch)
        fake_llm.fail_plan = RuntimeError("planner unavailable")
        question = "What is the speed limit, and when must incidents be reported?"
        events = parse_sse(_ask(client, conv, question).text)
        assert events[-1]["event"] == "done"
        assert searched == [question]
        assert "Could not plan the search (RuntimeError)" in caplog.text


class TestResearch:
    """One extra, differently ranked search when the first answer falls short."""

    def _setup(self, client, workspace_id, upload, monkeypatch):
        from langchain_core.documents import Document

        from app.rag import retrieval

        ids = {name: upload(workspace_id, name, body).json()["id"] for name, body in PLANNING_DOCS.items()}

        def doc(name):
            return Document(
                page_content=PLANNING_DOCS[name].decode(),
                metadata={"document_id": ids[name], "filename": name, "kind": "txt", "chunk_index": 0},
            )

        calls = []

        def fake_retrieve_many(queries, workspace, document_ids, k, rerank=None):
            calls.append({"queries": list(queries), "rerank": rerank})
            # The first, reranked search only finds the fleet passage; the research search finds more.
            return [doc("fleet.txt")] if rerank is None else [doc("fleet.txt"), doc("incidents.txt")]

        monkeypatch.setattr(retrieval, "retrieve_many", fake_retrieve_many)
        return _new_conversation(client, workspace_id), calls

    def test_refusal_triggers_one_research_round(self, client, workspace_id, upload, fake_llm, monkeypatch):
        from app.rag import prompts

        conv, calls = self._setup(client, workspace_id, upload, monkeypatch)
        fake_llm.answers = [prompts.NOT_FOUND, "Report it within 24 hours [2]."]
        events = parse_sse(_ask(client, conv, "When must incidents be reported?").text)

        kinds = [e["event"] for e in events]
        assert kinds[0] == "sources" and "research" in kinds and kinds[-1] == "done"
        after = kinds.index("research")
        assert kinds[after + 1] == "sources"
        assert [s["filename"] for s in events[after + 1]["data"]["sources"]] == ["fleet.txt", "incidents.txt"]
        assert calls[1]["rerank"] is False  # the other ranking: hybrid order, no reranker
        saved = client.get(f"/api/conversations/{conv}/messages").json()["messages"][1]
        assert saved["content"] == "Report it within 24 hours [2]."
        assert len(fake_llm.calls_of("answer")) == 2

    def test_partial_answer_searches_for_the_missing_part(
        self, client, workspace_id, upload, fake_llm, monkeypatch
    ):
        conv, calls = self._setup(client, workspace_id, upload, monkeypatch)
        fake_llm.answers = [
            "There are 1,240 e-bikes [1]. The documents do not cover: how fast incidents must be reported.",
            "There are 1,240 e-bikes [1], and incidents must be reported within 24 hours [2].",
        ]
        _ask(client, conv, "How many bikes are there, and how fast must incidents be reported?")
        assert calls[-1]["queries"][0] == "how fast incidents must be reported"

    def test_nothing_new_found_keeps_the_first_answer(
        self, client, workspace_id, upload, fake_llm, monkeypatch
    ):
        from app.rag import prompts, retrieval

        conv, _calls = self._setup(client, workspace_id, upload, monkeypatch)
        same = retrieval.retrieve_many  # the fake; make research find only what was already there
        monkeypatch.setattr(
            retrieval, "retrieve_many", lambda q, w, d, k, rerank=None: same(q, w, d, k, rerank=None)
        )
        fake_llm.answers = [prompts.NOT_FOUND]
        events = parse_sse(_ask(client, conv, "When must incidents be reported?").text)
        assert "research" not in [e["event"] for e in events]
        assert len(fake_llm.calls_of("answer")) == 1

    def test_at_most_one_round(self, client, workspace_id, upload, fake_llm, monkeypatch):
        from app.rag import prompts

        conv, _calls = self._setup(client, workspace_id, upload, monkeypatch)
        fake_llm.answers = [prompts.NOT_FOUND, prompts.NOT_FOUND]
        events = parse_sse(_ask(client, conv, "Who is the CEO?").text)
        assert [e["event"] for e in events].count("research") == 1
        assert len(fake_llm.calls_of("answer")) == 2
        assert events[-1]["event"] == "done"

    def test_research_can_be_switched_off(self, client, workspace_id, upload, fake_llm, monkeypatch, app_env):
        from app.rag import prompts

        conv, calls = self._setup(client, workspace_id, upload, monkeypatch)
        monkeypatch.setattr(app_env, "research", False)
        fake_llm.answers = [prompts.NOT_FOUND]
        events = parse_sse(_ask(client, conv, "When must incidents be reported?").text)
        assert "research" not in [e["event"] for e in events]
        assert len(calls) == 1


class TestAnswersOnlyRead:
    """A normal answer can't draft or change anything; one that says it did copied an earlier
    Agent mode turn, and is corrected in the same reply."""

    def test_a_claim_to_have_drafted_is_corrected(self, client, workspace_id, upload, fake_llm):
        from app.rag import prompts

        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["I have drafted three tasks for the follow-up actions [1]."]
        events = parse_sse(_ask(client, conv, "Draft tasks for the actions").text)
        text = "".join(e["data"]["text"] for e in events if e["event"] == "token")
        assert text.endswith(prompts.ANSWERS_ONLY_READ)
        saved = client.get(f"/api/conversations/{conv}/messages").json()["messages"][-1]["content"]
        assert saved.endswith(prompts.ANSWERS_ONLY_READ)
        system = fake_llm.calls_of("answer")[0]["messages"][0].content
        assert "say that Agent mode does that" in system

    def test_an_ordinary_answer_is_left_alone(self, client, workspace_id, upload, fake_llm):
        from app.rag import prompts

        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = ["The base model uses eight heads [2]."]
        events = parse_sse(_ask(client, conv, "How many heads?").text)
        text = "".join(e["data"]["text"] for e in events if e["event"] == "token")
        assert prompts.ANSWERS_ONLY_READ not in text


class TestLengthLimit:
    """A reply that stopped at the model's length limit is not "the documents don't say"."""

    def test_an_empty_cut_off_reply_is_an_error_not_a_refusal(self, client, workspace_id, upload, fake_llm):
        from app.rag import prompts
        from tests.conftest import CUT_OFF

        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = [CUT_OFF]
        events = parse_sse(_ask(client, conv, "How many heads?").text)
        assert events[-1] == {"event": "error", "data": {"detail": prompts.OUT_OF_ROOM}}
        assert not any(e["event"] == "token" and prompts.NOT_FOUND in e["data"]["text"] for e in events)
        assert client.get(f"/api/conversations/{conv}/messages").json()["messages"] == []

    def test_a_cut_short_answer_says_so(self, client, workspace_id, upload, fake_llm):
        from app.rag import prompts
        from tests.conftest import CUT_OFF

        upload(workspace_id, "paper.pdf", PDF)
        conv = _new_conversation(client, workspace_id)
        fake_llm.answers = [("The base model uses eight heads [2] and", CUT_OFF)]
        events = parse_sse(_ask(client, conv, "How many heads?").text)
        text = "".join(e["data"]["text"] for e in events if e["event"] == "token")
        assert text.endswith(prompts.CUT_SHORT) and events[-1]["event"] == "done"

    def test_answers_get_room_to_reason(self, client):
        from app.rag import llm

        assert llm.build_chat_model("groq").max_tokens >= llm.CHAT_MAX_TOKENS
