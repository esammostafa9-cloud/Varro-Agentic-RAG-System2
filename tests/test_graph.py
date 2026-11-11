"""The workspace graph: documents, the person's conversations and tasks, and their links."""

import math

from app.services import graph
from tests.builders import make_pdf


def _unit(*xs: float) -> list[float]:
    norm = math.sqrt(sum(x * x for x in xs))
    return [x / norm for x in xs]


class TestRelatedDocuments:
    def test_only_clearly_close_documents_are_related(self):
        centroids = {
            "report-2024": _unit(1.0, 0.05, 0.0),
            "report-2025": _unit(1.0, 0.07, 0.0),
            "policy": _unit(0.6, 0.8, 0.0),
            "faq": _unit(0.62, 0.78, 0.05),
            "other-org": _unit(0.0, 0.1, 1.0),
        }
        pairs = {(a, b) for a, b, _ in graph.related_pairs(centroids)}
        assert ("report-2024", "report-2025") in pairs
        assert ("faq", "policy") in pairs
        assert not any("other-org" in p for p in pairs)

    def test_at_most_two_neighbours_each_and_no_self_links(self):
        near = {f"d{i}": _unit(1.0, 0.01 * i, 0.0) for i in range(6)}
        pairs = graph.related_pairs(near)
        counts: dict[str, int] = {}
        for a, b, _ in pairs:
            assert a != b
            counts[a] = counts.get(a, 0) + 1
            counts[b] = counts.get(b, 0) + 1
        # A document is listed in its own top two and may also be another's top two.
        assert all(c <= 2 * graph.RELATED_PER_DOCUMENT for c in counts.values())

    def test_tiny_workspaces(self):
        assert graph.related_pairs({}) == []
        assert graph.related_pairs({"only": _unit(1.0, 0.0)}) == []
        two = graph.related_pairs({"a": _unit(1.0, 0.0), "b": _unit(1.0, 0.01)})
        assert [(a, b) for a, b, _ in two] == [("a", "b")]


class TestGraphEndpoint:
    def _doc(self, upload, workspace_id, name, text):
        return upload(workspace_id, name, make_pdf([[text]])).json()

    def test_nodes_and_links(self, client, workspace_id, upload, fake_llm, monkeypatch):
        a = self._doc(upload, workspace_id, "a.pdf", "The depot lease must be signed by March.")
        b = self._doc(upload, workspace_id, "b.pdf", "Riders must wear helmets on shared paths.")
        monkeypatch.setattr(graph, "_related", lambda ws, docs: [(a["id"], b["id"], 0.91)])
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.answers = ["The lease is due in March [1]."]
        client.post(f"/api/conversations/{conv}/messages", json={"query": "When is the lease due?"})
        idle = client.post(
            f"/api/workspaces/{workspace_id}/conversations", json={"title": "Nothing cited"}
        ).json()
        client.post(f"/api/workspaces/{workspace_id}/tasks", json={"title": "Buy helmets"})

        data = client.get(f"/api/workspaces/{workspace_id}/graph").json()
        kinds = {n["id"]: n["kind"] for n in data["nodes"]}
        assert kinds[f"d:{a['id']}"] == "document" and kinds[f"c:{conv}"] == "conversation"
        assert f"c:{idle['id']}" not in kinds  # cited nothing, so nothing to link
        assert any(n["kind"] == "task" and n["label"] == "Buy helmets" for n in data["nodes"])
        edges = {(e["source"], e["target"], e["kind"]) for e in data["edges"]}
        cited_docs = {t for s, t, k in edges if s == f"c:{conv}" and k == "cited"}
        assert cited_docs and cited_docs <= {f"d:{a['id']}", f"d:{b['id']}"}
        assert (f"d:{a['id']}", f"d:{b['id']}", "related") in edges
        # Every edge joins two nodes that are in the graph.
        assert all(e["source"] in kinds and e["target"] in kinds for e in data["edges"])

    def test_a_task_from_a_document_links_to_it(self, client, workspace_id, upload, fake_llm):
        import json

        doc = self._doc(
            upload, workspace_id, "plan.pdf", "Operations must sign the depot lease by 15 March 2026."
        )
        fake_llm.tasks = [json.dumps({"tasks": [{"title": "Sign the depot lease", "passage": 1}]})]
        drafts = client.post(f"/api/documents/{doc['id']}/task-drafts", json={}).json()["tasks"]
        resp = client.post(
            f"/api/workspaces/{workspace_id}/tasks/review",
            json={
                "approve": [{k: drafts[0][k] for k in ("id", "title", "details", "assignee", "due_date")}],
                "discard": [],
            },
        )
        assert resp.status_code == 200, resp.text
        edges = client.get(f"/api/workspaces/{workspace_id}/graph").json()["edges"]
        assert any(e["kind"] == "task" and e["target"] == f"d:{doc['id']}" for e in edges)

    def test_drafts_are_left_out(self, client, workspace_id, upload, fake_llm):
        import json

        doc = self._doc(
            upload, workspace_id, "plan.pdf", "Operations must sign the depot lease by 15 March 2026."
        )
        fake_llm.tasks = [json.dumps({"tasks": [{"title": "Sign the depot lease", "passage": 1}]})]
        client.post(f"/api/documents/{doc['id']}/task-drafts", json={})
        nodes = client.get(f"/api/workspaces/{workspace_id}/graph").json()["nodes"]
        assert not any(n["kind"] == "task" for n in nodes)

    def test_other_peoples_conversations_never_appear(
        self, client, member_client, workspace_id, upload, fake_llm
    ):
        self._doc(upload, workspace_id, "a.pdf", "The depot lease must be signed by March.")
        client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.answers = ["March [1]."]
        client.post(f"/api/conversations/{conv}/messages", json={"query": "When?"})
        theirs = member_client.get(f"/api/workspaces/{workspace_id}/graph").json()
        assert not any(n["kind"] == "conversation" for n in theirs["nodes"])
        assert any(
            n["kind"] == "conversation"
            for n in client.get(f"/api/workspaces/{workspace_id}/graph").json()["nodes"]
        )

    def test_someone_outside_the_workspace_gets_nothing(self, member_client, workspace_id):
        assert member_client.get(f"/api/workspaces/{workspace_id}/graph").status_code == 404

    def test_related_documents_from_real_embeddings(self, client, workspace_id, upload):
        self._doc(upload, workspace_id, "a.pdf", "Depot lease and station rollout.")
        self._doc(upload, workspace_id, "b.pdf", "Depot lease and station rollout, revised.")
        graph.reset()
        data = client.get(f"/api/workspaces/{workspace_id}/graph").json()
        related = [e for e in data["edges"] if e["kind"] == "related"]
        assert all(0 <= e["weight"] <= 1 for e in related)

    def test_the_graph_shows_without_related_links_when_embeddings_fail(
        self, client, workspace_id, upload, monkeypatch
    ):
        # Seen on 9 November: Windows briefly blocked PyTorch's DLL, and the graph returned a 500.
        self._doc(upload, workspace_id, "a.pdf", "Depot lease.")
        graph.reset()

        def blocked(_workspace_id):
            raise ImportError("torch.dll was blocked")

        monkeypatch.setattr(graph.vectorstore, "document_centroids", blocked)
        resp = client.get(f"/api/workspaces/{workspace_id}/graph")
        assert resp.status_code == 200
        assert [n["label"] for n in resp.json()["nodes"] if n["kind"] == "document"] == ["a.pdf"]
        assert not [e for e in resp.json()["edges"] if e["kind"] == "related"]

    def test_sizes_are_capped(self, client, workspace_id, monkeypatch):
        monkeypatch.setattr(graph, "MAX_TASKS", 3)
        for n in range(5):
            client.post(f"/api/workspaces/{workspace_id}/tasks", json={"title": f"Task {n}"})
        nodes = client.get(f"/api/workspaces/{workspace_id}/graph").json()["nodes"]
        assert sum(n["kind"] == "task" for n in nodes) == 3

    def test_a_capped_graph_says_how_many_documents_it_shows(self, client, workspace_id, upload, monkeypatch):
        monkeypatch.setattr(graph, "MAX_DOCUMENTS", 2)
        for n in range(3):
            upload(workspace_id, f"note{n}.txt", f"Station {n} opens in May.".encode())
        g = client.get(f"/api/workspaces/{workspace_id}/graph").json()
        assert (g["documents_shown"], g["documents_total"]) == (2, 3)
        assert sum(n["kind"] == "document" for n in g["nodes"]) == 2


class TestTheBrain:
    """People, notes, drafted-in and similar-conversation links, and the agent following them."""

    def _graph(self, client, workspace_id):
        g = client.get(f"/api/workspaces/{workspace_id}/graph").json()
        kinds = {(e["kind"], e["source"][:2], e["target"][:2]) for e in g["edges"]}
        return g, kinds

    def test_people_drafts_notes_and_similar_conversations(
        self, client, member_client, workspace_id, upload, fake_llm
    ):
        from tests.conftest import parse_sse

        client.put(
            f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}", json={"role": "member"}
        )
        plan = upload(
            workspace_id, "plan.txt", b"Max Member orders the helmets before the depot opens."
        ).json()
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.agent = [
            [{"name": "search_documents", "args": {"query": "helmets"}}],
            [
                {
                    "name": "draft_task",
                    "args": {"title": "Order helmets", "assignee": "Max Member", "passage": 1},
                },
                {"name": "propose_note", "args": {"title": "Helmets", "content": "Max orders them [1]."}},
            ],
            "Done [1].",
        ]
        events = parse_sse(
            client.post(f"/api/conversations/{conv}/agent", json={"query": "Who orders the helmets?"}).text
        )
        draft = next(e for e in events if e["event"] == "drafts")["data"]["drafts"][0]
        note = next(e for e in events if e["event"] == "proposals")["data"]["proposals"][0]
        edit = {k: draft[k] for k in ("id", "title", "details", "assignee", "assignee_id", "due_date")}
        client.post(f"/api/workspaces/{workspace_id}/tasks/review", json={"approve": [edit]})
        client.post(f"/api/proposals/{note['id']}/apply")
        # A second conversation about the same thing.
        conv2 = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.answers = ["They are ordered by Max [1]."]
        client.post(
            f"/api/conversations/{conv2}/messages", json={"query": "Who orders the helmets for the depot?"}
        )
        g, kinds = self._graph(client, workspace_id)
        nodes = {n["id"]: n for n in g["nodes"]}
        assert nodes[f"p:{member_client.member_id}"]["label"] == "Max Member"
        assert any(n["kind"] == "note" for n in g["nodes"])
        assert ("assigned", "t:", "p:") in kinds
        assert ("drafted", "t:", "c:") in kinds
        assert ("source", "d:", "d:") in kinds
        assert ("similar", "c:", "c:") in kinds
        # Someone else's view: no conversations of the admin, so no drafted-in or similar links.
        _, theirs = self._graph(member_client, workspace_id)
        assert not any(k[0] in ("drafted", "similar", "cited") for k in theirs)
        assert plan  # the document stays a document node

    def test_the_agent_follows_the_links_of_a_document(self, client, workspace_id, upload, fake_llm):
        from langchain_core.messages import ToolMessage

        from tests.conftest import parse_sse

        upload(workspace_id, "plan.txt", b"The depot opens in May. Helmets are ordered in April.")
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.answers = ["In May [1]."]
        client.post(f"/api/conversations/{conv}/messages", json={"query": "When does the depot open?"})
        client.post(
            f"/api/workspaces/{workspace_id}/tasks",
            json={"title": "Order helmets", "assignee": "Varro agent"},
        )
        conv2 = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.agent = [
            [{"name": "list_documents", "args": {}}],
            [{"name": "follow_graph", "args": {"document": "D1"}}],
            "Linked.",
        ]
        parse_sse(
            client.post(f"/api/conversations/{conv2}/agent", json={"query": "What relates to the plan?"}).text
        )
        links = [m.content for m in fake_llm.calls_of("agent")[-1]["messages"] if isinstance(m, ToolMessage)][
            -1
        ]
        assert links.startswith("<links>") and "your conversation: When does the depot open?" in links
        assert "follow_graph" in {t["function"]["name"] for t in fake_llm.tools}

    def test_a_run_leaves_conversations_out(self, client, workspace_id, upload):
        from app.services import graph as g
        from app.services.agent import AgentTurn, run_tool

        doc = upload(workspace_id, "plan.txt", b"The depot opens in May.").json()
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        me = client.get("/api/auth/me").json()["user"]
        turn = AgentTurn(conv, workspace_id, me, "admin", "q", [], None, run=True)
        turn.doc_refs["D1"] = doc["id"]
        original = g.neighbours
        seen = {}

        def spy(*args, **kwargs):
            seen.update(kwargs)
            return original(*args, **kwargs)

        g.neighbours = spy
        try:
            run_tool(turn, "follow_graph", {"document": "D1"})
        finally:
            g.neighbours = original
        assert seen["conversations"] is False and seen["graph"] is turn.graph
