from langchain_core.documents import Document

from app.rag import keyword, retrieval


def _doc(doc_id: str, index: int, text: str) -> Document:
    return Document(page_content=text, metadata={"document_id": doc_id, "chunk_index": index})


class TestTokenize:
    def test_lowercases_and_drops_stopwords(self):
        assert keyword.tokenize("What is THE Payback time?") == ["payback", "time"]

    def test_keeps_numbers_with_separators(self):
        assert keyword.tokenize("1,240 bikes, 6.8 years, 25 km/h") == [
            "1,240",
            "bikes",
            "6.8",
            "years",
            "25",
            "km",
            "h",
        ]


class TestBM25:
    def test_rare_matching_term_ranks_first(self):
        docs = [
            _doc("a", 0, "Bikes and stations across the city."),
            _doc("b", 0, "The battery supplier changed from VoltaCell in August."),
            _doc("c", 0, "Stations, bikes and riders in the city centre."),
        ]
        hits = keyword.BM25Index.build(docs).search("Why did they leave VoltaCell?", k=3)
        assert hits[0][0].metadata["document_id"] == "b"
        assert all(score > 0 for _, score in hits)

    def test_no_overlap_returns_nothing(self):
        index = keyword.BM25Index.build([_doc("a", 0, "Bikes and stations.")])
        assert index.search("quantum chromodynamics", k=5) == []

    def test_respects_allowed_documents(self):
        docs = [_doc("a", 0, "helmet rules"), _doc("b", 0, "helmet usage figures")]
        hits = keyword.BM25Index.build(docs).search("helmet", k=5, allowed={"b"})
        assert [h.metadata["document_id"] for h, _ in hits] == ["b"]

    def test_empty_index(self):
        assert keyword.BM25Index.build([]).search("anything", k=3) == []


class TestFusion:
    def test_item_in_both_rankings_wins_and_duplicates_merge(self):
        x, y, z = _doc("x", 0, "x"), _doc("y", 0, "y"), _doc("z", 0, "z")
        fused = retrieval.reciprocal_rank_fusion([[x, y], [z, y]], k=3)
        keys = [d.metadata["document_id"] for d in fused]
        assert keys[0] == "y"
        assert sorted(keys) == ["x", "y", "z"]

    def test_limits_to_k(self):
        ranking = [_doc(str(i), 0, "t") for i in range(10)]
        assert len(retrieval.reciprocal_rank_fusion([ranking], k=4)) == 4


FILLER = [
    b"Station opening hours are listed on the website.",
    b"Riders can pause a trip from the app.",
    b"Bikes are serviced every quarter by the operations team.",
    b"The student plan includes unlimited short rides.",
    b"Weather affects ridership in the rainy season.",
    b"Docking stations charge the bikes overnight.",
    b"Customer support replies within one business day.",
]


class TestHybridRetrieval:
    def _seed(self, workspace_id, upload):
        for i, body in enumerate(FILLER):
            upload(workspace_id, f"filler_{i}.txt", body)
        return upload(
            workspace_id, "supplier.txt", b"In August the battery supplier VoltaCell was replaced."
        ).json()

    def test_exact_term_is_found_even_when_semantic_search_is_random(self, client, workspace_id, upload):
        target = self._seed(workspace_id, upload)
        hits = retrieval.retrieve("VoltaCell replacement", workspace_id, None, k=4, mode="hybrid")
        assert hits[0].metadata["document_id"] == target["id"]

    def test_dense_mode_does_not_use_keyword_search(self, client, workspace_id, upload, monkeypatch):
        self._seed(workspace_id, upload)

        def boom(*args, **kwargs):
            raise AssertionError("keyword search should not run in dense mode")

        monkeypatch.setattr(keyword, "search", boom)
        assert len(retrieval.retrieve("anything", workspace_id, None, k=4, mode="dense")) == 4

    def test_keyword_index_updates_when_documents_change(self, client, workspace_id, upload):
        upload(workspace_id, "a.txt", b"Alpha notes about stations.")
        assert keyword.search("zephyr", workspace_id, None, k=3) == []
        added = upload(workspace_id, "b.txt", b"The zephyr model is quieter.").json()
        assert [d.metadata["document_id"] for d, _ in keyword.search("zephyr", workspace_id, None, k=3)] == [
            added["id"]
        ]
        client.delete(f"/api/documents/{added['id']}")
        assert keyword.search("zephyr", workspace_id, None, k=3) == []

    def test_keyword_search_is_scoped(self, client, workspace_id, upload):
        other = client.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        mine = upload(workspace_id, "mine.txt", b"Kestrel helmet policy notes.").json()["id"]
        upload(workspace_id, "mine2.txt", b"Kestrel helmet usage figures.")
        upload(other, "theirs.txt", b"Kestrel helmet secrets.")
        ids = {d.metadata["document_id"] for d, _ in keyword.search("helmet", workspace_id, None, k=10)}
        assert "theirs" not in str(ids) and len(ids) == 2
        only = keyword.search("helmet", workspace_id, [mine], k=10)
        assert {d.metadata["document_id"] for d, _ in only} == {mine}
