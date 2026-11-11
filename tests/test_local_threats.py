"""A local app with no login must not be usable by other websites open in the same browser, and
files built to attack it, or whoever opens them later, must be refused or stay inert."""

import io
import re
import zipfile

import pytest


class TestDnsRebinding:
    def test_rejects_unknown_host_header(self, client):
        resp = client.get("/api/workspaces", headers={"host": "attacker.example"})
        assert resp.status_code == 400

    def test_accepts_localhost(self, client):
        assert client.get("/api/health", headers={"host": "localhost:8000"}).status_code == 200
        assert client.get("/api/health", headers={"host": "127.0.0.1:8000"}).status_code == 200


class TestCrossSiteWrites:
    def test_blocks_cross_site_upload(self, client, workspace_id):
        resp = client.post(
            f"/api/workspaces/{workspace_id}/documents",
            files={"file": ("x.txt", b"injected instructions", "text/plain")},
            headers={"origin": "https://attacker.example"},
        )
        assert resp.status_code == 403
        docs = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        assert docs == []

    def test_blocks_cross_site_delete(self, client):
        ws = client.post("/api/workspaces", json={"name": "Keep me"}).json()["id"]
        resp = client.delete(f"/api/workspaces/{ws}", headers={"origin": "https://attacker.example"})
        assert resp.status_code == 403
        assert ws in [w["id"] for w in client.get("/api/workspaces").json()["workspaces"]]

    def test_blocks_null_origin(self, client):
        resp = client.post("/api/workspaces", json={"name": "x"}, headers={"origin": "null"})
        assert resp.status_code == 403

    def test_allows_same_origin_write(self, client):
        resp = client.post(
            "/api/workspaces",
            json={"name": "Mine"},
            headers={"origin": "http://localhost:8000"},
        )
        assert resp.status_code == 201

    def test_allows_same_origin_on_another_port(self, client):
        resp = client.post(
            "/api/workspaces",
            json={"name": "Port 8765"},
            headers={"origin": "http://localhost:8765", "host": "localhost:8765"},
        )
        assert resp.status_code == 201

    def test_spoofed_port_in_origin_is_blocked(self, client):
        resp = client.post(
            "/api/workspaces",
            json={"name": "x"},
            headers={"origin": "http://localhost:9999", "host": "localhost:8765"},
        )
        assert resp.status_code == 403

    def test_reads_are_not_blocked_by_origin(self, client):
        resp = client.get("/api/health", headers={"origin": "https://attacker.example"})
        assert resp.status_code == 200
        # CORS still stops the attacker's page from reading the response.
        assert "access-control-allow-origin" not in resp.headers


class TestHostileUploads:
    """Files built to attack the app or whoever opens them later. Each is refused, or kept only
    as inert text that is never run, never shown as a web page and only offered back as a download."""

    @staticmethod
    def _docx_with(extra: dict[str, bytes], document_xml: str | None = None) -> bytes:
        from tests.builders import make_docx

        src = zipfile.ZipFile(io.BytesIO(make_docx(["Quarterly figures."])))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "word/document.xml" and document_xml is not None:
                    data = document_xml.encode()
                out.writestr(item.filename, data)
            for name, data in extra.items():
                out.writestr(name, data)
        return buf.getvalue()

    @staticmethod
    def _nothing_stored(app_env) -> bool:
        return [p for p in app_env.upload_dir.iterdir() if p.name != ".gitkeep"] == []

    @pytest.mark.parametrize(
        "name",
        [
            "setup.exe", "run.bat", "run.cmd", "script.ps1", "script.sh", "script.py", "script.js",
            "page.html", "page.htm", "image.svg", "app.msi", "lib.dll", "macro.docm", "sheet.xlsm",
            "archive.zip", "shortcut.lnk", "invoice.pdf.exe", "report.scr", "x.jar", "noextension",
        ],
    )  # fmt: skip
    def test_other_file_types_are_refused(self, client, workspace_id, upload, app_env, name):
        resp = upload(workspace_id, name, b"MZ\x90\x00 anything at all")
        assert resp.status_code == 400 and "Unsupported file type" in resp.json()["detail"]
        assert self._nothing_stored(app_env)

    @pytest.mark.parametrize(
        ("name", "data"),
        [
            ("report.pdf", b"MZ\x90\x00\x03" + b"\x00" * 200),  # a Windows program
            ("report.pdf", b"\x7fELF\x02\x01\x01" + b"\x00" * 200),  # a Linux program
            ("report.pdf", b"#!/bin/sh\nrm -rf /\n"),  # a script
            ("report.pdf", b"<html><script>alert(1)</script></html>"),
            ("notes.docx", b"MZ\x90\x00" + b"\x00" * 200),
            ("notes.docx", b"PK\x03\x04 not really a zip"),
            ("notes.txt", b"MZ\x90\x00\x03\x00\x00\x00\x04\x00"),  # binary posing as text
            ("notes.txt", b"\xff\xfe\x00\x00 not utf-8 \x80\x81"),
            ("notes.md", b"text with a NUL\x00 byte"),
        ],
    )
    def test_content_that_does_not_match_its_name_is_refused(
        self, client, workspace_id, upload, app_env, name, data
    ):
        assert upload(workspace_id, name, data).status_code == 400
        assert self._nothing_stored(app_env)

    def test_a_right_to_left_override_cannot_disguise_a_program(self, client, workspace_id, upload, app_env):
        # "invoice" + U+202E + "fdp.exe" displays as "invoiceexe.pdf" but is a .exe.
        resp = upload(workspace_id, "invoice‮fdp.exe", b"%PDF-1.4 fake")
        assert resp.status_code == 400 and self._nothing_stored(app_env)

    def test_word_files_with_macros_or_activex_are_refused(self, client, workspace_id, upload, app_env):
        for extra in (
            {"word/vbaProject.bin": b"\xd0\xcf\x11\xe0 macro"},
            {"word/activeX/activeX1.xml": b"<ax/>"},
        ):
            resp = upload(workspace_id, "memo.docx", self._docx_with(extra))
            assert resp.status_code == 400 and "macros" in resp.json()["detail"]
        assert self._nothing_stored(app_env)

    def test_zip_bombs_and_huge_word_files_are_refused(self, client, workspace_id, upload, app_env):
        bomb = self._docx_with({"word/media/fill.bin": b"\x00" * (101 * 1024 * 1024)})  # 101 MB unpacked
        assert len(bomb) < 1024 * 1024  # but under 1 MB packed
        assert upload(workspace_id, "bomb.docx", bomb).status_code == 400
        many = self._docx_with({f"word/media/{i}.txt": b"x" for i in range(5001)})
        assert upload(workspace_id, "many.docx", many).status_code == 400
        assert self._nothing_stored(app_env)

    def test_an_external_entity_in_a_word_file_is_never_expanded(self, client, workspace_id, upload, app_env):
        secret = app_env.data_dir / "secret.txt"
        secret.write_text("TOP-SECRET-VALUE", encoding="utf-8")
        xxe = (
            '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x SYSTEM "file:///'
            + secret.as_posix()
            + '">]><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Before &x; after.</w:t></w:r></w:p></w:body></w:document>"
        )
        resp = upload(workspace_id, "xxe.docx", self._docx_with({}, document_xml=xxe))
        assert resp.status_code == 201
        chunk = client.get(f"/api/documents/{resp.json()['id']}/chunks/0")
        assert "TOP-SECRET-VALUE" not in chunk.text

    def test_a_traversal_name_is_only_a_label(self, client, workspace_id, upload, app_env):
        from tests.builders import make_pdf

        for i, name in enumerate(
            ("../../../../app/main.pdf", "..\\..\\windows\\system32\\evil.pdf", "/etc/passwd.pdf")
        ):
            resp = upload(workspace_id, name, make_pdf([[f"Text number {i}."]]))
            assert resp.status_code == 201
            assert "/" not in resp.json()["filename"] and "\\" not in resp.json()["filename"]
        stored = [p.name for p in app_env.upload_dir.iterdir() if p.name != ".gitkeep"]
        assert len(stored) == 3 and all(re.fullmatch(r"[0-9a-f]{32}\.pdf", n) for n in stored)

    def test_scripts_and_html_in_text_files_stay_inert(self, client, workspace_id, upload):
        payload = "<script>fetch('/api/admin/users')</script>\n<img src=x onerror=alert(1)>\nrm -rf /"
        resp = upload(workspace_id, "page.md", payload.encode())
        assert resp.status_code == 201
        original = client.get(f"/api/documents/{resp.json()['id']}/file")
        # Offered back only as a download, typed as text, never sniffed into a web page.
        assert original.headers["content-disposition"].startswith("attachment")
        assert original.headers["content-type"].startswith(("text/markdown", "text/plain"))
        assert original.headers["x-content-type-options"] == "nosniff"
        # The text reaches the page as JSON data, which static/js/markdown.js shows with DOM nodes.
        chunk = client.get(f"/api/documents/{resp.json()['id']}/chunks/0")
        assert chunk.headers["content-type"] == "application/json" and "<script>" in chunk.json()["text"]

    def test_javascript_inside_a_pdf_never_runs(self, client, workspace_id, upload):
        from tests.builders import make_pdf

        armed = make_pdf([["The depot opens in May."]]).replace(
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Catalog /Pages 2 0 R /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>",
        )
        resp = upload(workspace_id, "armed.pdf", armed)
        assert resp.status_code == 201
        doc_id = resp.json()["id"]
        # Read as text and shown as a picture of the page: the script is never run.
        assert "The depot opens in May." in client.get(f"/api/documents/{doc_id}/chunks/0").json()["text"]
        image = client.get(f"/api/documents/{doc_id}/pages/1/image")
        assert image.headers["content-type"] == "image/png" and image.content.startswith(b"\x89PNG")
        original = client.get(f"/api/documents/{doc_id}/file")
        assert original.headers["content-disposition"].startswith("attachment")

    def test_a_broken_pdf_fails_cleanly(self, client, workspace_id, upload):
        resp = upload(workspace_id, "broken.pdf", b"%PDF-1.7\n" + b"\x00garbage" * 500)
        assert resp.status_code in (201, 400)
        if resp.status_code == 201:
            listed = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
            assert next(d for d in listed if d["id"] == resp.json()["id"])["status"] == "failed"
        assert client.get("/api/health").status_code == 200  # still up

    def test_files_over_the_size_limit_are_refused(self, client, workspace_id, upload, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "max_upload_size_mb", 1)
        resp = upload(workspace_id, "big.txt", b"a" * (1024 * 1024 + 10))
        assert resp.status_code == 413 and self._nothing_stored(app_env)
