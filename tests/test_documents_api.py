import json

from app import db
from app.rag import vectorstore
from tests.builders import make_docx, make_pdf


def _pdf():
    return make_pdf(
        [
            ["The Transformer uses multi-head attention.", "It has eight heads."],
            ["The decoder is also a stack of six layers."],
        ]
    )


class TestWorkspaces:
    def test_default_workspace_exists(self, client):
        workspaces = client.get("/api/workspaces").json()["workspaces"]
        assert len(workspaces) == 1
        assert workspaces[0]["name"] == "My documents"
        assert workspaces[0]["document_count"] == 0

    def test_create_rename_delete(self, client):
        created = client.post("/api/workspaces", json={"name": "  Thesis  "})
        assert created.status_code == 201
        ws = created.json()
        assert ws["name"] == "Thesis"

        renamed = client.patch(f"/api/workspaces/{ws['id']}", json={"name": "Thesis 2026"})
        assert renamed.json()["name"] == "Thesis 2026"

        assert client.delete(f"/api/workspaces/{ws['id']}").status_code == 204
        ids = [w["id"] for w in client.get("/api/workspaces").json()["workspaces"]]
        assert ws["id"] not in ids

    def test_cannot_delete_last_workspace(self, client, workspace_id):
        resp = client.delete(f"/api/workspaces/{workspace_id}")
        assert resp.status_code == 409

    def test_rejects_blank_name(self, client):
        assert client.post("/api/workspaces", json={"name": "   "}).status_code == 422

    def test_unknown_workspace_is_404(self, client):
        assert client.get(f"/api/workspaces/{'a' * 32}/documents").status_code == 404

    def test_malformed_id_is_rejected(self, client):
        assert client.get("/api/workspaces/..%2F..%2Fetc/documents").status_code in (404, 422)


class TestUpload:
    def test_upload_pdf_indexes_and_lists(self, client, workspace_id, upload):
        resp = upload(workspace_id, "paper.pdf", _pdf(), "application/pdf")
        assert resp.status_code == 201, resp.text
        doc = resp.json()
        assert doc["kind"] == "pdf"
        assert doc["filename"] == "paper.pdf"
        assert doc["page_count"] == 2
        assert doc["chunk_count"] >= 2

        docs = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        assert [d["id"] for d in docs] == [doc["id"]]

    def test_summary_is_generated_after_upload(self, client, workspace_id, upload):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        docs = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        stored = next(d for d in docs if d["id"] == doc["id"])
        assert stored["summary_status"] == "ready"
        assert stored["summary"] == "A short test summary."
        assert stored["questions"] == ["What is it?", "Who wrote it?", "Why does it matter?"]

    def test_summary_failure_does_not_break_upload(self, client, workspace_id, upload, fake_llm):
        fake_llm.summary = "not json"
        doc = upload(workspace_id, "paper.pdf", _pdf())
        assert doc.status_code == 201
        stored = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"][0]
        assert stored["summary_status"] == "failed"

    def test_summary_of_a_document_deleted_meanwhile_does_not_raise(
        self, client, workspace_id, upload, monkeypatch
    ):
        from app.services import documents, summaries

        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        real_parse = summaries.prompts.parse_summary

        def delete_then_parse(raw):
            documents.delete_document(doc["id"])
            return real_parse(raw)

        monkeypatch.setattr(summaries.prompts, "parse_summary", delete_then_parse)
        assert summaries.summarize_document(doc["id"]) == {}

    def test_upload_docx_txt_md(self, client, workspace_id, upload):
        assert upload(workspace_id, "a.docx", make_docx(["Alpha.", "Beta."])).json()["kind"] == "docx"
        assert upload(workspace_id, "b.txt", b"Some plain notes about RAG.").json()["kind"] == "txt"
        assert upload(workspace_id, "c.md", b"# Notes\n\nMarkdown body.").json()["kind"] == "md"

    def test_rejects_disguised_file(self, client, workspace_id, upload, app_env):
        resp = upload(workspace_id, "evil.pdf", b"MZ" + b"\x00" * 300)
        assert resp.status_code == 400
        assert "not a valid PDF" in resp.json()["detail"]
        assert [p for p in app_env.upload_dir.iterdir() if p.name != ".gitkeep"] == []

    def test_rejects_scanned_pdf_and_cleans_up(self, client, workspace_id, upload, app_env):
        from tests.builders import make_blank_pdf

        resp = upload(workspace_id, "scan.pdf", make_blank_pdf(2))  # OCR is not installed here
        assert resp.status_code == 400
        assert "no selectable text" in resp.json()["detail"]
        assert [p for p in app_env.upload_dir.iterdir() if p.name != ".gitkeep"] == []

    def test_scanned_pdf_is_read_with_ocr(self, client, workspace_id, upload, fake_ocr):
        from tests.builders import make_blank_pdf

        doc = upload(workspace_id, "scan.pdf", make_blank_pdf(2)).json()
        assert doc["ocr_pages"] == 2 and doc["chunk_count"] == 2
        chunk = client.get(f"/api/documents/{doc['id']}/chunks/0").json()
        assert chunk["text"] == "Scanned text 1"
        # No text layer to place it on, so the highlight comes from the box OCR read the line in.
        assert chunk["highlights"] == [{"x": 0.05, "y": 0.1, "w": 0.4, "h": 0.04}]
        listed = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        assert listed[0]["ocr_pages"] == 2

    def test_deleting_a_scanned_pdf_removes_its_ocr_layout(self, client, workspace_id, upload, fake_ocr):
        from app import db
        from tests.builders import make_blank_pdf

        doc = upload(workspace_id, "scan.pdf", make_blank_pdf(2)).json()
        count = "SELECT COUNT(*) FROM ocr_layouts WHERE document_id = ?"
        with db.connect() as conn:
            assert conn.execute(count, (doc["id"],)).fetchone()[0] == 2
        assert client.delete(f"/api/documents/{doc['id']}").status_code == 204
        with db.connect() as conn:
            assert conn.execute(count, (doc["id"],)).fetchone()[0] == 0

    def test_rejects_oversized_request_early(self, client, workspace_id, app_env):
        too_big = b"a" * (app_env.max_upload_bytes + 2 * 1024 * 1024)
        resp = client.post(
            f"/api/workspaces/{workspace_id}/documents",
            files={"file": ("big.txt", too_big, "text/plain")},
        )
        assert resp.status_code == 413

    def test_upload_to_unknown_workspace(self, client, upload):
        assert upload("b" * 32, "a.txt", b"hello world text").status_code == 404


class TestWorkspaceIsolation:
    def test_documents_are_scoped_to_their_workspace(self, client, workspace_id, upload):
        other = client.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        upload(workspace_id, "mine.txt", b"Mine: the launch code is blue.")
        upload(other, "theirs.txt", b"Theirs: the launch code is red.")

        mine = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        theirs = client.get(f"/api/workspaces/{other}/documents").json()["documents"]
        assert [d["filename"] for d in mine] == ["mine.txt"]
        assert [d["filename"] for d in theirs] == ["theirs.txt"]

        hits = vectorstore.search("launch code", workspace_id, None, k=10)
        assert {h.metadata["filename"] for h, _ in hits} == {"mine.txt"}


class TestDocumentAccess:
    def test_file_page_image_and_chunk(self, client, workspace_id, upload):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()

        f = client.get(f"/api/documents/{doc['id']}/file")
        assert f.status_code == 200
        assert f.headers["content-type"] == "application/pdf"
        assert f.content.startswith(b"%PDF-")
        # Always a download: an uploaded file must never render on the app's own origin.
        assert f.headers["content-disposition"].startswith("attachment")
        assert 'filename="paper.pdf"' in f.headers["content-disposition"]

        img = client.get(f"/api/documents/{doc['id']}/pages/2/image")
        assert img.status_code == 200
        assert img.headers["content-type"] == "image/png"

        assert client.get(f"/api/documents/{doc['id']}/pages/3/image").status_code == 400

        chunk = client.get(f"/api/documents/{doc['id']}/chunks/0").json()
        assert chunk["page"] == 1
        assert "multi-head attention" in chunk["text"]
        assert len(chunk["highlights"]) >= 1

    def test_text_document_has_no_page_image(self, client, workspace_id, upload):
        doc = upload(workspace_id, "a.txt", b"Plain text body for testing.").json()
        assert client.get(f"/api/documents/{doc['id']}/pages/1/image").status_code == 400
        chunk = client.get(f"/api/documents/{doc['id']}/chunks/0").json()
        assert chunk["page"] is None
        assert chunk["highlights"] == []
        f = client.get(f"/api/documents/{doc['id']}/file")
        assert f.headers["content-type"].startswith("text/plain")

    def test_missing_chunk_is_404(self, client, workspace_id, upload):
        doc = upload(workspace_id, "a.txt", b"Plain text body for testing.").json()
        assert client.get(f"/api/documents/{doc['id']}/chunks/999").status_code == 404

    def test_delete_removes_file_chunks_and_row(self, client, workspace_id, upload, app_env):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        assert client.delete(f"/api/documents/{doc['id']}").status_code == 204
        assert client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"] == []
        assert vectorstore.document_chunks(doc["id"]) == []
        assert [p for p in app_env.upload_dir.iterdir() if p.name != ".gitkeep"] == []
        assert client.get(f"/api/documents/{doc['id']}/file").status_code == 404

    def test_deleting_workspace_removes_its_documents(self, client, upload, app_env):
        ws = client.post("/api/workspaces", json={"name": "Temp"}).json()["id"]
        doc = upload(ws, "a.txt", b"Temporary notes for a workspace.").json()
        assert client.delete(f"/api/workspaces/{ws}").status_code == 204
        assert vectorstore.document_chunks(doc["id"]) == []
        assert client.get(f"/api/documents/{doc['id']}/file").status_code == 404

    def test_regenerate_summary(self, client, workspace_id, upload, fake_llm):
        fake_llm.summary = "broken"
        doc = upload(workspace_id, "a.txt", b"Notes about retrieval augmented generation.").json()
        fake_llm.summary = '{"summary": "Fixed.", "questions": ["One?"]}'
        resp = client.post(f"/api/documents/{doc['id']}/summary")
        assert resp.status_code == 200
        assert resp.json()["summary"] == "Fixed."
        assert resp.json()["summary_status"] == "ready"


class TestUrlIngestion:
    def test_adds_web_page(self, client, workspace_id, monkeypatch):
        from app.rag import web

        page_text = "Retrieval augmented generation combines search with an LLM."
        monkeypatch.setattr(
            web,
            "fetch_page",
            lambda url: web.FetchedPage(url=url, title="RAG explained", text=page_text),
        )
        resp = client.post(
            f"/api/workspaces/{workspace_id}/documents/url",
            json={"url": "https://example.com/rag"},
        )
        assert resp.status_code == 201, resp.text
        doc = resp.json()
        assert doc["kind"] == "url"
        assert doc["filename"] == "RAG explained"
        assert doc["source_url"] == "https://example.com/rag"

    def test_rejects_private_address(self, client, workspace_id):
        resp = client.post(
            f"/api/workspaces/{workspace_id}/documents/url",
            json={"url": "http://127.0.0.1:8000/api/health"},
        )
        assert resp.status_code == 400


class TestPersistence:
    def test_index_survives_a_restart(self, client, workspace_id, upload, app_env):
        """Chunks must be written to disk, not kept in memory."""
        doc = upload(workspace_id, "notes.txt", b"Persistent notes about retrieval.").json()
        vectorstore.reset()  # drop the open store, as a process restart would
        assert len(vectorstore.document_chunks(doc["id"])) == doc["chunk_count"]
        assert any(app_env.chroma_dir.iterdir()), "nothing was written to the Chroma folder"


class TestDuplicates:
    def test_same_file_twice_is_refused(self, client, workspace_id, upload, app_env):
        first = upload(workspace_id, "notes.txt", b"Retrieval augmented generation notes.")
        assert first.status_code == 201
        stored = sorted(p.name for p in app_env.upload_dir.iterdir())
        chunks = vectorstore.get_store()._collection.count()

        again = upload(workspace_id, "notes (copy).txt", b"Retrieval augmented generation notes.")
        assert again.status_code == 409
        assert "notes.txt" in again.json()["detail"] and "already" in again.json()["detail"]
        docs = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        assert [d["filename"] for d in docs] == ["notes.txt"]
        # Nothing was left behind by the refused copy.
        assert sorted(p.name for p in app_env.upload_dir.iterdir()) == stored
        assert vectorstore.get_store()._collection.count() == chunks

    def test_same_file_in_another_workspace_is_fine(self, client, workspace_id, upload):
        other = client.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        assert upload(workspace_id, "a.txt", b"Shared reading list.").status_code == 201
        assert upload(other, "a.txt", b"Shared reading list.").status_code == 201

    def test_parallel_copy_is_caught_by_the_database(self, workspace_id, upload, app_env, monkeypatch):
        from app.services import documents

        upload(workspace_id, "a.txt", b"Race condition notes.")
        stored = len(list(app_env.upload_dir.iterdir()))
        # As if both requests checked for duplicates before either had saved.
        monkeypatch.setattr(documents, "_existing_name", lambda *args, **kwargs: None)
        resp = upload(workspace_id, "b.txt", b"Race condition notes.")
        assert resp.status_code == 409
        assert len(list(app_env.upload_dir.iterdir())) == stored

    def test_deleted_file_can_be_added_again(self, client, workspace_id, upload):
        doc = upload(workspace_id, "a.txt", b"Temporary notes.").json()
        client.delete(f"/api/documents/{doc['id']}")
        assert upload(workspace_id, "a.txt", b"Temporary notes.").status_code == 201

    def test_same_web_page_twice_is_refused_without_fetching_it(self, client, workspace_id, monkeypatch):
        from app.rag import web

        fetched = []

        def fake_fetch(url):
            fetched.append(url)
            return web.FetchedPage(url=url, title="RAG explained", text="Retrieval augmented generation " * 3)

        monkeypatch.setattr(web, "fetch_page", fake_fetch)
        body = {"url": "https://example.com/rag"}
        assert client.post(f"/api/workspaces/{workspace_id}/documents/url", json=body).status_code == 201
        again = client.post(f"/api/workspaces/{workspace_id}/documents/url", json=body)
        assert again.status_code == 409
        assert "RAG explained" in again.json()["detail"]
        assert fetched == ["https://example.com/rag"]

    def test_existing_libraries_are_backfilled(self, app_env):
        """Databases from before duplicate detection get hashes for their stored files."""
        import hashlib
        import sqlite3

        from app import db

        old_schema = db.SCHEMA.replace("    content_hash    TEXT,\n", "")
        assert old_schema != db.SCHEMA
        conn = sqlite3.connect(app_env.db_path)
        conn.executescript(old_schema)
        conn.execute("INSERT INTO workspaces VALUES ('w1', 'Old', '2026-01-01')")
        for doc_id in ("d1", "d2"):  # the same bytes stored twice by an older version
            conn.execute(
                "INSERT INTO documents (id, workspace_id, filename, kind, storage_name, chunk_count, "
                "size_bytes, created_at) VALUES (?, 'w1', ?, 'txt', ?, 1, 5, '2026-01-01')",
                (doc_id, f"{doc_id}.txt", f"{doc_id}.txt"),
            )
            (app_env.upload_dir / f"{doc_id}.txt").write_bytes(b"hello")
        conn.commit()
        conn.close()

        db.init_db()
        with db.connect() as conn:
            hashes = dict(conn.execute("SELECT id, content_hash FROM documents").fetchall())
        assert hashes == {"d1": hashlib.sha256(b"hello").hexdigest(), "d2": None}


class TestDocumentUsage:
    """Citations come from the saved answers' sources; only cited passages count."""

    def _ask(self, client, workspace_id, answer, fake_llm, query="How many heads?"):
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        fake_llm.answers = [answer]
        resp = client.post(f"/api/conversations/{conv}/messages", json={"query": query})
        assert resp.status_code == 200
        return conv

    def _usage(self, client, workspace_id) -> dict:
        resp = client.get(f"/api/workspaces/{workspace_id}/document-usage")
        assert resp.status_code == 200
        return {d["document_id"]: d for d in resp.json()["documents"]}

    def test_new_document_has_no_usage(self, client, workspace_id, upload):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        usage = self._usage(client, workspace_id)[doc["id"]]
        assert usage == {
            "document_id": doc["id"],
            "citations": 0,
            "answers": 0,
            "last_cited_at": None,
            "open_tasks": 0,
            "drafts": 0,
            "top_passages": [],
        }

    def test_counts_only_cited_passages(self, client, workspace_id, upload, fake_llm):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        self._ask(client, workspace_id, "It has eight heads [1].", fake_llm)
        self._ask(client, workspace_id, "Eight heads [1], six layers [2].", fake_llm)
        self._ask(client, workspace_id, "Not in the documents.", fake_llm)  # cites nothing
        usage = self._usage(client, workspace_id)[doc["id"]]
        assert usage["answers"] == 2
        assert usage["citations"] == 3
        assert usage["last_cited_at"] is not None
        top = usage["top_passages"]
        assert sum(p["count"] for p in top) == 3
        assert top == sorted(top, key=lambda p: (-p["count"], p["chunk_index"]))
        assert all(p["snippet"] and p["page"] in (1, 2) for p in top)

    def test_counts_tasks_by_status(self, client, workspace_id, upload):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        stamp = db.now()
        with db.connect() as conn:
            for n, status in enumerate(("draft", "todo", "doing", "done", "draft")):
                conn.execute(
                    "INSERT INTO tasks (id, workspace_id, document_id, chunk_index, page, title, status, "
                    "created_at, updated_at) VALUES (?, ?, ?, 0, 1, ?, ?, ?, ?)",
                    (db.new_id(), workspace_id, doc["id"], f"Task {n}", status, stamp, stamp),
                )
        usage = self._usage(client, workspace_id)[doc["id"]]
        assert (usage["open_tasks"], usage["drafts"]) == (2, 2)

    def test_removed_document_is_left_out(self, client, workspace_id, upload, fake_llm):
        keep = upload(workspace_id, "paper.pdf", _pdf()).json()
        gone = upload(workspace_id, "notes.txt", b"The decoder has six layers and eight heads.").json()
        self._ask(client, workspace_id, "Six layers [1] [2].", fake_llm, query="How many layers?")
        assert client.delete(f"/api/documents/{gone['id']}").status_code == 204
        usage = self._usage(client, workspace_id)
        assert set(usage) == {keep["id"]}

    def test_malformed_saved_sources_are_skipped(self, client, workspace_id, upload, fake_llm):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        conv = self._ask(client, workspace_id, "It has eight heads [1].", fake_llm)
        before = self._usage(client, workspace_id)[doc["id"]]
        entries = [
            "a string",
            {"document_id": doc["id"], "chunk_index": "0", "cited": True},
            {"document_id": doc["id"], "chunk_index": True, "cited": True},
            {"document_id": doc["id"], "chunk_index": -1, "cited": True},
            {"document_id": 7, "chunk_index": 0, "cited": True},
            {"document_id": doc["id"], "chunk_index": 0, "cited": "yes"},
            {"document_id": doc["id"], "chunk_index": 0, "cited": True, "page": "2", "snippet": None},
        ]
        bad = ["not json", json.dumps({"not": "a list"}), json.dumps(entries)]
        stamp = db.now()
        with db.connect() as conn:
            for sources in bad:
                conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, sources, created_at) "
                    "VALUES (?, 'assistant', 'x', ?, ?)",
                    (conv, sources, stamp),
                )
        usage = self._usage(client, workspace_id)[doc["id"]]
        # Only the last entry is well formed; its bad page and snippet are dropped.
        assert usage["answers"] == before["answers"] + 1
        assert usage["citations"] == before["citations"] + 1
        zero = next(p for p in usage["top_passages"] if p["chunk_index"] == 0)
        assert zero["page"] is None and zero["snippet"] == ""

    def test_other_workspaces_answers_do_not_count(self, client, workspace_id, upload, fake_llm):
        doc = upload(workspace_id, "paper.pdf", _pdf()).json()
        other = client.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        upload(other, "paper.pdf", _pdf())
        self._ask(client, other, "Eight heads [1].", fake_llm)
        assert self._usage(client, workspace_id)[doc["id"]]["citations"] == 0

    def test_unknown_workspace_is_404(self, client):
        assert client.get(f"/api/workspaces/{'0' * 32}/document-usage").status_code == 404
