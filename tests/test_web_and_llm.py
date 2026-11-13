import socket

import groq
import httpx
import pytest

from app.errors import ValidationError
from app.rag import llm, prompts, web
from app.services import chat
from tests.conftest import parse_sse

PUBLIC = {"example.com": "93.184.215.14", "other.example": "93.184.215.15", "evil.example": "10.0.0.8"}


@pytest.fixture
def own_data(tmp_path, monkeypatch):
    """An empty, initialised data folder. These tests read provider settings from the database
    but call the real Ollama check (app_env replaces it), so they need a folder of their own:
    without one they read whatever data/ exists, which is a person's real data locally and
    nothing at all in CI."""
    from app import db
    from app.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    db.init_db()


@pytest.fixture
def fake_dns(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host in PUBLIC:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC[host], port))]
        raise socket.gaierror("not found")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


@pytest.fixture
def serve(monkeypatch, fake_dns):
    """Route web.fetch_page's HTTP client through a handler function."""
    real_client = httpx.Client

    def install(handler):
        monkeypatch.setattr(
            httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
        )

    return install


HTML = (
    "<html><head><title>Guide</title></head>"
    "<body><p>Retrieval augmented generation explained.</p></body></html>"
)


class TestFetchPage:
    def test_fetches_html(self, serve):
        serve(
            lambda req: httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=HTML)
        )
        page = web.fetch_page("https://example.com/guide")
        assert page.title == "Guide"
        assert "Retrieval augmented generation explained." in page.text

    def test_a_compressed_page_is_unpacked(self, serve):
        import gzip

        body = gzip.compress(HTML.encode())
        serve(
            lambda req: httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                stream=httpx.ByteStream(body),
            )
        )
        assert "Retrieval augmented generation explained." in web.fetch_page("https://example.com/guide").text

    def test_a_gzip_bomb_is_stopped_while_unpacking(self, serve):
        import gzip

        bomb = gzip.compress(b"<p>" + b"a" * (60 * 1024 * 1024))  # 60 MB of text in about 60 KB
        assert len(bomb) < 200_000
        serve(
            lambda req: httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                stream=httpx.ByteStream(bomb),
            )
        )
        with pytest.raises(ValidationError, match="too large"):
            web.fetch_page("https://example.com/bomb")

    def test_a_corrupt_compressed_page_is_a_clear_error(self, serve):
        serve(
            lambda req: httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "gzip"},
                stream=httpx.ByteStream(bytes([0x1F, 0x8B, 0x08, 0x00]) + b" this is not gzip at all"),
            )
        )
        with pytest.raises(ValidationError, match="Could not load that page"):
            web.fetch_page("https://example.com/broken")

    def test_asks_for_an_uncompressed_page_and_refuses_unknown_packing(self, serve):
        seen = {}

        def handler(req):
            seen["accept"] = req.headers.get("accept-encoding")
            return httpx.Response(
                200,
                headers={"content-type": "text/html", "content-encoding": "br"},
                stream=httpx.ByteStream(b"x"),
            )

        serve(handler)
        with pytest.raises(ValidationError, match="compressed"):
            web.fetch_page("https://example.com/guide")
        assert seen["accept"] == "identity"

    def test_fetches_plain_text(self, serve):
        serve(
            lambda req: httpx.Response(200, headers={"content-type": "text/plain"}, text="Plain notes " * 5)
        )
        page = web.fetch_page("https://example.com/notes.txt")
        assert page.title == ""
        assert page.text.startswith("Plain notes")

    def test_follows_public_redirect(self, serve):
        def handler(req):
            if req.headers["host"] == "example.com":
                return httpx.Response(302, headers={"location": "https://other.example/final"})
            return httpx.Response(200, headers={"content-type": "text/html"}, text=HTML)

        serve(handler)
        assert web.fetch_page("https://example.com/start").url == "https://other.example/final"

    def test_blocks_redirect_into_private_network(self, serve):
        serve(lambda req: httpx.Response(302, headers={"location": "http://evil.example/admin"}))
        with pytest.raises(ValidationError, match="private or local"):
            web.fetch_page("https://example.com/start")

    def test_stops_redirect_loops(self, serve):
        serve(lambda req: httpx.Response(302, headers={"location": "https://example.com/again"}))
        with pytest.raises(ValidationError, match="too many times"):
            web.fetch_page("https://example.com/start")

    def test_rejects_non_web_content(self, serve):
        serve(lambda req: httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-"))
        with pytest.raises(ValidationError, match="Only web pages"):
            web.fetch_page("https://example.com/file.pdf")

    def test_rejects_error_status(self, serve):
        serve(lambda req: httpx.Response(404, headers={"content-type": "text/html"}, text="nope"))
        with pytest.raises(ValidationError, match="404"):
            web.fetch_page("https://example.com/missing")

    def test_rejects_oversized_page(self, serve, monkeypatch):
        monkeypatch.setattr(web, "MAX_BYTES", 100)
        serve(lambda req: httpx.Response(200, headers={"content-type": "text/html"}, text="x" * 500))
        with pytest.raises(ValidationError, match="too large"):
            web.fetch_page("https://example.com/big")

    def test_rejects_page_without_text(self, serve):
        serve(
            lambda req: httpx.Response(
                200, headers={"content-type": "text/html"}, text="<script>x()</script>"
            )
        )
        with pytest.raises(ValidationError, match="No readable text"):
            web.fetch_page("https://example.com/empty")

    def test_connects_to_the_address_that_was_checked(self, serve, monkeypatch):
        """DNS rebinding: a second lookup could return a private address, so there must be none."""
        answers = iter(["93.184.215.14", "127.0.0.1"])

        def rebinding_dns(host, port, *args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

        monkeypatch.setattr(socket, "getaddrinfo", rebinding_dns)
        seen = []

        def handler(req):
            seen.append((req.url.host, req.headers["host"], req.extensions.get("sni_hostname")))
            return httpx.Response(200, headers={"content-type": "text/html"}, text=HTML)

        serve(handler)
        web.fetch_page("https://example.com/guide")
        assert seen == [("93.184.215.14", "example.com", "example.com")]

    def test_network_failure_is_a_clear_message(self, serve):
        def handler(req):
            raise httpx.ConnectTimeout("timed out")

        serve(handler)
        with pytest.raises(ValidationError, match="Could not load"):
            web.fetch_page("https://example.com/guide")

    def test_slow_page_hits_the_overall_deadline(self, serve, monkeypatch):
        monkeypatch.setattr(web, "DEADLINE_SECONDS", 0)
        serve(lambda req: httpx.Response(200, headers={"content-type": "text/html"}, text=HTML))
        with pytest.raises(ValidationError, match="too long"):
            web.fetch_page("https://example.com/slow")


class TestOllamaStatus:
    @pytest.fixture(autouse=True)
    def clear_cache(self, own_data):
        llm._ollama_cache.clear()
        yield
        llm._ollama_cache.clear()

    def _tags(self, monkeypatch, names=None, error=None):
        def fake_get(url, timeout):
            if error:
                raise error
            return httpx.Response(
                200,
                json={"models": [{"name": n} for n in names or []]},
                request=httpx.Request("GET", url),
            )

        monkeypatch.setattr(llm.httpx, "get", fake_get)

    def test_ready_when_model_is_pulled(self, monkeypatch):
        self._tags(monkeypatch, ["llama3.1:8b", "mistral:latest"])
        assert llm.ollama_status() == (True, "")

    def test_accepts_latest_tag(self, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "ollama_model", "mistral")
        self._tags(monkeypatch, ["mistral:latest"])
        assert llm.ollama_status()[0] is True

    def test_reports_missing_model(self, monkeypatch):
        self._tags(monkeypatch, ["other:1b"])
        ok, reason = llm.ollama_status()
        assert ok is False and "ollama pull llama3.1:8b" in reason

    def test_reports_not_running(self, monkeypatch):
        self._tags(monkeypatch, error=httpx.ConnectError("refused"))
        ok, reason = llm.ollama_status()
        assert ok is False and "isn't running" in reason


class TestFriendlyErrors:
    def _req(self):
        return httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    def test_rate_limit(self):
        exc = groq.RateLimitError("slow down", response=httpx.Response(429, request=self._req()), body=None)
        assert "rate limit" in chat.friendly_error(exc)

    def test_groq_unreachable(self):
        assert "internet" in chat.friendly_error(groq.APIConnectionError(request=self._req()))

    def test_timeouts_say_so(self):
        assert "too long" in chat.friendly_error(groq.APITimeoutError(request=self._req()))
        assert "too long" in chat.friendly_error(httpx.ReadTimeout("slow"))

    def test_ollama_unreachable(self, own_data):
        assert "Ollama" in chat.friendly_error(httpx.ConnectError("refused"))

    def test_unknown_error_is_generic(self):
        message = chat.friendly_error(RuntimeError("internal details /secret/path"))
        assert "secret" not in message


class TestNoPassages:
    def test_answers_not_found_without_calling_the_model(
        self, client, workspace_id, upload, fake_llm, monkeypatch
    ):
        from app.rag import vectorstore

        upload(workspace_id, "a.txt", b"Some searchable content.")
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        monkeypatch.setattr(vectorstore, "search", lambda *a, **k: [])
        events = parse_sse(client.post(f"/api/conversations/{conv}/messages", json={"query": "Q?"}).text)
        assert events[0]["data"]["sources"] == []
        assert events[1]["data"]["text"] == prompts.NOT_FOUND
        assert events[-1]["event"] == "done"
        assert fake_llm.calls_of("answer") == []
