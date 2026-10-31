from langchain_core.documents import Document

from app.rag import keyword, retrieval


def _doc(doc_id: str, index: int, text: str) -> Document:
    return Document(page_content=text, metadata={"document_id": doc_id, "chunk_index": index})


class TestTokenize:
    def test_lowercases_and_drops_stopwords(self):
        assert keyword.tokenize("What is THE Payback time?") == ["payback", "time"]

    def test_keeps_decimals_and_drops_thousands_separators(self):
        assert keyword.tokenize("1,240 bikes, 6.8 years, 25 km/h") == [
            "1240",
            "bikes",
            "6.8",
            "years",
            "25",
            "km",
            "h",
        ]
        assert keyword.tokenize("1240") == keyword.tokenize("1,240")

    def test_splits_comma_separated_numbers(self):
        assert keyword.tokenize("2023,2024,2025") == ["2023", "2024", "2025"]

    def test_handles_any_language(self):
        assert keyword.tokenize("Café Müller, naïve") == ["café", "müller", "naïve"]
        assert keyword.tokenize("سياسة السلامة") == ["سياسة", "السلامة"]
        assert keyword.tokenize("１２ km") == ["12", "km"]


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

    def test_equal_scores_keep_the_order_chunks_were_added_in(self):
        docs = [_doc(name, 0, "helmet rules") for name in "abcd"]
        hits = keyword.BM25Index.build(docs).search("helmet", k=3)
        assert [h.metadata["document_id"] for h, _ in hits] == ["a", "b", "c"]

    def test_a_replaced_document_scores_as_in_a_fresh_index(self):
        def hits(index, query):
            return sorted((d.metadata["document_id"], round(s, 9)) for d, s in index.search(query, k=10))

        docs = [_doc("a", 0, "helmet rules for site 00042"), _doc("b", 0, "battery depot")]
        docs += [_doc("c", i, f"helmet figures part {i}") for i in range(3)]
        index = keyword.BM25Index.build(docs)
        index.replace_document("c", lambda: [_doc("c", 0, "zephyr notes for site 00042")])
        fresh = keyword.BM25Index.build([*docs[:2], _doc("c", 0, "zephyr notes for site 00042")])
        for query in ("helmet", "zephyr", "site 00042", "battery helmet"):
            assert hits(index, query) == hits(fresh, query)
        assert index.codes("site 00042") == fresh.codes("site 00042") == {"00042"}
        index.replace_document("a", list)  # removed: nothing left of it, its code included
        assert {d.metadata["document_id"] for d, _ in index.search("helmet site", k=10)} == {"c"}
        index.replace_document("c", list)
        assert index.codes("site 00042") == frozenset() and index.search("zephyr", k=3) == []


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
        theirs = upload(other, "theirs.txt", b"Kestrel helmet secrets.").json()["id"]
        ids = {d.metadata["document_id"] for d, _ in keyword.search("helmet", workspace_id, None, k=10)}
        assert theirs not in ids and len(ids) == 2
        only = keyword.search("helmet", workspace_id, [mine], k=10)
        assert {d.metadata["document_id"] for d, _ in only} == {mine}


class TestIndexCache:
    def test_change_during_a_build_is_not_lost(self, app_env, monkeypatch):
        from app.rag import vectorstore

        builds = []

        def chunks_while_a_document_changes(workspace_id):
            builds.append(workspace_id)
            keyword.invalidate(workspace_id)  # an upload finishes while the index is being built
            return [_doc("a", 0, "zephyr notes")]

        monkeypatch.setattr(vectorstore, "workspace_chunks", chunks_while_a_document_changes)
        keyword.search("zephyr", "ws", None, k=3)
        keyword.search("zephyr", "ws", None, k=3)
        assert len(builds) == 2  # the first index was already stale, so it was not cached

    def test_a_document_change_during_a_build_is_not_lost(self, app_env, monkeypatch):
        from app.rag import vectorstore

        builds = []

        def chunks_while_a_document_changes(workspace_id):
            builds.append(workspace_id)
            keyword.document_changed(workspace_id, "b")  # nothing cached yet to patch
            return [_doc("a", 0, "zephyr notes")]

        monkeypatch.setattr(vectorstore, "workspace_chunks", chunks_while_a_document_changes)
        keyword.search("zephyr", "ws", None, k=3)
        keyword.search("zephyr", "ws", None, k=3)
        assert len(builds) == 2

    def test_changes_patch_the_cached_index_not_rebuild_it(self, client, workspace_id, upload, monkeypatch):
        from app.rag import vectorstore

        upload(workspace_id, "a.txt", b"Alpha notes about stations.")
        builds = []
        real = vectorstore.workspace_chunks
        monkeypatch.setattr(vectorstore, "workspace_chunks", lambda ws: builds.append(ws) or real(ws))
        assert keyword.search("zephyr", workspace_id, None, k=3) == []
        added = upload(workspace_id, "b.txt", b"The zephyr model is quieter.").json()
        found = keyword.search("zephyr", workspace_id, None, k=3)
        assert [d.metadata["document_id"] for d, _ in found] == [added["id"]]
        client.delete(f"/api/documents/{added['id']}")
        assert keyword.search("zephyr", workspace_id, None, k=3) == []
        assert len(builds) == 1  # built once; the upload and the deletion were patched in

    def test_a_failed_read_drops_the_index_instead_of_raising(self, app_env, monkeypatch):
        from app.rag import vectorstore

        builds = []
        monkeypatch.setattr(
            vectorstore, "workspace_chunks", lambda ws: builds.append(ws) or [_doc("a", 0, "zephyr notes")]
        )
        assert keyword.search("zephyr", "ws", None, k=3)

        def chroma_down(document_id, limit=None):
            raise RuntimeError("store locked")

        monkeypatch.setattr(vectorstore, "document_chunks", chroma_down)
        keyword.document_changed("ws", "a")  # must not raise: it runs on failure and delete paths
        assert keyword.search("zephyr", "ws", None, k=3)  # rebuilt, nothing lost
        assert len(builds) == 2

    def test_only_the_most_recently_searched_workspaces_stay_cached(self, app_env, monkeypatch):
        from app.rag import vectorstore

        builds = []
        monkeypatch.setattr(vectorstore, "workspace_chunks", lambda ws: builds.append(ws) or [])
        monkeypatch.setattr(keyword, "MAX_CACHED", 2)
        for ws in ("one", "two", "one", "three", "one", "two"):
            keyword.search("zephyr", ws, None, k=3)
        # "two" was searched longest ago when "three" came in, so it had to be built again
        assert builds == ["one", "two", "three", "two"]

    def test_failed_upload_leaves_no_ghost_passages(self, client, workspace_id, upload, monkeypatch):
        from app.rag import vectorstore
        from app.services import documents

        upload(workspace_id, "a.txt", b"Alpha notes about stations.")
        real_add = vectorstore.add_chunks

        def add_then_fail(**kwargs):
            real_add(**kwargs)
            keyword.search("zephyr", workspace_id, None, k=3)  # a question arrives mid-upload
            raise RuntimeError("disk full")

        monkeypatch.setattr(vectorstore, "add_chunks", add_then_fail)
        doc = documents.add_upload(workspace_id, "b.txt", b"The zephyr model is quieter.")
        assert documents.get_document(doc["id"])["status"] == "failed"
        assert keyword.search("zephyr", workspace_id, None, k=3) == []


class TestReranking:
    """The cross-encoder is replaced by a fake (conftest), so no model is downloaded."""

    def _docs(self, workspace_id, upload):
        upload(workspace_id, "fleet.txt", b"Fleet notes: bikes, stations and batteries across the city.")
        target = upload(
            workspace_id, "helmets.txt", b"Helmet lockers raised helmet use to 81 percent."
        ).json()
        upload(workspace_id, "other.txt", b"Station opening hours and staff rotas.")
        return target

    def test_reranker_puts_the_best_passage_first(self, client, workspace_id, upload, fake_reranker):
        target = self._docs(workspace_id, upload)
        fake_reranker.favour = "Helmet lockers"
        hits = retrieval.retrieve("bikes and stations", workspace_id, None, k=2)
        assert hits[0].metadata["document_id"] == target["id"]
        assert fake_reranker.calls == 1

    def test_reranking_can_be_turned_off(
        self, client, workspace_id, upload, fake_reranker, app_env, monkeypatch
    ):
        self._docs(workspace_id, upload)
        monkeypatch.setattr(app_env, "rerank", False)
        retrieval.retrieve("bikes", workspace_id, None, k=2)
        assert fake_reranker.calls == 0

    def test_unavailable_reranker_falls_back_and_backs_off(
        self, client, workspace_id, upload, fake_reranker, caplog
    ):
        from app.rag import reranker

        self._docs(workspace_id, upload)
        fake_reranker.fail = True
        reranker.reset()  # as if the app had started offline, before the model was downloaded
        attempts = fake_reranker.load_attempts
        first = retrieval.retrieve("bikes and stations", workspace_id, None, k=2)
        second = retrieval.retrieve("bikes and stations", workspace_id, None, k=2)
        assert len(first) == len(second) == 2  # the fused order is used instead
        assert fake_reranker.load_attempts == attempts + 1  # no new attempt on every question
        assert "Reranking unavailable" in caplog.text


class TestRetrieveMany:
    def _doc(self, name):
        return Document(page_content=name, metadata={"document_id": name, "chunk_index": 0})

    def test_takes_turns_between_queries_and_skips_repeats(self, monkeypatch):
        results = {"a": ["a1", "a2", "shared"], "b": ["shared", "b2", "b3"]}
        monkeypatch.setattr(
            retrieval, "retrieve", lambda q, ws, ids, k, **kw: [self._doc(n) for n in results[q]][:k]
        )
        got = [d.page_content for d in retrieval.retrieve_many(["a", "b"], "ws", None, k=3)]
        assert got == ["a1", "shared", "a2", "b2", "b3"]  # budget for two queries: k + 2

    def test_one_query_is_a_plain_search(self, monkeypatch):
        monkeypatch.setattr(retrieval, "retrieve", lambda q, ws, ids, k, **kw: [self._doc(q)])
        assert [d.page_content for d in retrieval.retrieve_many(["only"], "ws", None, k=4)] == ["only"]

    def test_extra_room_for_sub_questions_is_capped(self, monkeypatch):
        monkeypatch.setattr(
            retrieval, "retrieve", lambda q, ws, ids, k, **kw: [self._doc(f"{q}{i}") for i in range(k)]
        )
        # Three queries at k=4 would allow 4 + 2 + 2 = 8, which is also the cap.
        assert len(retrieval.retrieve_many(["a", "b", "c"], "ws", None, k=4)) == retrieval.MAX_PASSAGES
        assert len(retrieval.retrieve_many(["a", "b", "c"], "ws", None, k=7)) == retrieval.MAX_PASSAGES

    def test_never_fewer_passages_than_a_simple_question_gets(self, monkeypatch):
        monkeypatch.setattr(
            retrieval, "retrieve", lambda q, ws, ids, k, **kw: [self._doc(f"{q}{i}") for i in range(k)]
        )
        assert len(retrieval.retrieve_many(["a", "b"], "ws", None, k=10)) == 10


class TestScopeByExclusion:
    """With thousands of documents, leaving a few out is sent as the few, not the thousands."""

    def test_excluded_documents_are_not_searched(self, client, workspace_id, upload, fake_llm):
        from app.rag import retrieval, vectorstore

        keep = upload(workspace_id, "keep.txt", b"The zephyr model is quieter than the old one.").json()
        drop = upload(workspace_id, "drop.txt", b"The zephyr model was recalled last year.").json()
        for mode in ("dense", "keyword", "hybrid"):
            hits = retrieval.retrieve(
                "zephyr model", workspace_id, vectorstore.Excluding([drop["id"]]), 4, mode=mode
            )
            assert {h.metadata["document_id"] for h in hits} == {keep["id"]}, mode
        everything = retrieval.retrieve(
            "zephyr model", workspace_id, vectorstore.Excluding(), 4, mode="hybrid"
        )
        assert {h.metadata["document_id"] for h in everything} == {keep["id"], drop["id"]}

    def test_the_chat_takes_a_list_to_leave_out(self, client, workspace_id, upload, fake_llm):
        from tests.conftest import parse_sse

        keep = upload(workspace_id, "keep.txt", b"The zephyr model is quieter than the old one.").json()
        drop = upload(workspace_id, "drop.txt", b"The zephyr model was recalled last year.").json()
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.answers = ["Quieter [1]."]
        resp = client.post(
            f"/api/conversations/{conv}/messages",
            json={"query": "What about the zephyr model?", "exclude_document_ids": [drop["id"]]},
        )
        sources = parse_sse(resp.text)[0]["data"]["sources"]
        assert {s["document_id"] for s in sources} == {keep["id"]}
        both = {"query": "Hi", "document_ids": [keep["id"]], "exclude_document_ids": [drop["id"]]}
        assert client.post(f"/api/conversations/{conv}/messages", json=both).status_code == 422


class TestDevice:
    """DEVICE picks where the local models run; a missing GPU never stops the app."""

    def _choose(self, monkeypatch, setting, cuda):
        import torch

        from app.config import settings
        from app.rag import embeddings

        monkeypatch.setattr(settings, "device", setting)
        monkeypatch.setattr(torch.cuda, "is_available", lambda: cuda)
        embeddings.device.cache_clear()
        try:
            return embeddings.device()
        finally:
            embeddings.device.cache_clear()

    def test_auto_uses_a_gpu_when_there_is_one(self, monkeypatch):
        assert self._choose(monkeypatch, "auto", cuda=True) == "cuda"
        assert self._choose(monkeypatch, "auto", cuda=False) == "cpu"

    def test_cpu_can_be_forced(self, monkeypatch):
        assert self._choose(monkeypatch, "cpu", cuda=True) == "cpu"

    def test_asking_for_cuda_without_one_falls_back(self, monkeypatch):
        assert self._choose(monkeypatch, "cuda", cuda=False) == "cpu"


class TestCodesFirst:
    """Semantic search and the cross-encoder blur "Site 00042" and "Site 00142"; the passage that
    contains the code asked about must still come first."""

    def test_what_counts_as_a_code(self):
        assert keyword.is_code("00042") and keyword.is_code("ab12") and keyword.is_code("2024")
        assert keyword.is_code("q3") and keyword.is_code("6.8")
        assert not keyword.is_code("10") and not keyword.is_code("7") and not keyword.is_code("permit")

    def test_a_code_must_be_in_few_documents(self):
        docs = [_doc(f"d{i}", 0, f"Report for 2024, site {i:05d}.") for i in range(5)]
        index = keyword.BM25Index.build(docs)
        # "2024" is in every document, so it names nothing in particular; "00003" names one site.
        assert index.codes("What happened at site 00003 in 2024?") == {"00003"}
        assert index.codes("What happened at site 99999?") == frozenset()
        assert index.codes("What are the 10 risks?") == frozenset()

    def _look_alikes(self, monkeypatch, codes=frozenset({"00042"})):
        from app.rag import vectorstore

        target = _doc("t", 0, "The permit reference for Site 00042 is REF-7Q.")
        alikes = [
            _doc(f"a{i}", 0, f"The permit reference for Site {i:05d} is REF-{i}.") for i in range(100, 112)
        ]
        # Semantic search misses the target; keyword search finds it first, then the look-alikes,
        # which then appear in both rankings and would outscore it in plain fusion.
        monkeypatch.setattr(vectorstore, "search", lambda q, ws, ids, n: [(d, 0.9) for d in alikes][:n])
        monkeypatch.setattr(
            keyword, "search", lambda q, ws, ids, n: [(d, 1.0) for d in [target, *alikes]][:n]
        )
        monkeypatch.setattr(keyword, "codes", lambda q, ws: codes)
        return target

    def test_plain_fusion_would_lose_the_passage(self):
        target = _doc("t", 0, "x")
        alikes = [_doc(f"a{i}", 0, "y") for i in range(12)]
        fused = retrieval.reciprocal_rank_fusion([alikes, [target, *alikes]], 4)
        assert target not in fused

    def test_hybrid_puts_the_passage_with_the_code_first(self, monkeypatch):
        target = self._look_alikes(monkeypatch)
        hits = retrieval.retrieve(
            "Permit reference for Site 00042?", "ws", None, 4, mode="hybrid", rerank=False
        )
        assert hits[0] is target and len(hits) == 4

    def test_reranking_keeps_it_first(self, monkeypatch):
        from app.rag import reranker

        target = self._look_alikes(monkeypatch)
        monkeypatch.setattr(reranker, "rerank", lambda q, docs, k: list(reversed(docs))[:k])
        hits = retrieval.retrieve(
            "Permit reference for Site 00042?", "ws", None, 4, mode="hybrid", rerank=True
        )
        assert hits[0] is target and len(hits) == 4

    def test_without_a_code_the_order_is_unchanged(self, monkeypatch):
        target = self._look_alikes(monkeypatch, codes=frozenset())
        hits = retrieval.retrieve("Which permits are there?", "ws", None, 4, mode="hybrid", rerank=False)
        assert target not in hits

    def test_codes_first_keeps_each_group_in_order(self):
        a, b, c, d = (
            _doc(x, 0, text) for x, text in [("a", "x 00042"), ("b", "y"), ("c", "z 00042"), ("d", "w")]
        )
        assert retrieval.codes_first([b, a, d, c], frozenset({"00042"})) == [a, c, b, d]
        assert retrieval.codes_first([b, a], frozenset()) == [b, a]
