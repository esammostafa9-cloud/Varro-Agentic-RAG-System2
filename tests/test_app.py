from langchain_groq import ChatGroq
from langchain_ollama import ChatOllama

from app.rag import llm
from tests.conftest import setup_body


class TestHealthAndHeaders:
    def test_health_reports_model_without_secrets(self, client):
        data = client.get("/api/health").json()
        assert data["status"] == "ok"
        assert data["llm"]["provider"] == "groq"
        assert data["llm"]["configured"] is True
        assert data["max_upload_mb"] == 20
        assert "gsk_" not in str(data)

    def test_settings_describe_the_server_without_secrets(self, client, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "rerank", False)
        data = client.get("/api/settings").json()
        assert data["environment"] == "development"
        assert data["password_protected"] is False
        assert data["runtime"]["retrieval_mode"] == "hybrid"
        assert data["runtime"]["retrieval_k"] == app_env.retrieval_k
        assert data["runtime"]["rerank"] is False
        assert data["defaults"]["retrieval_k"] == app_env.retrieval_k
        assert data["ingestion"]["ocr_available"] is False
        assert data["ingestion"]["max_upload_mb"] == 20
        assert "gsk_" not in str(data)
        assert str(app_env.data_dir) not in str(data)

    def test_security_headers(self, client):
        headers = client.get("/").headers
        csp = headers["content-security-policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "script-src 'self';" in csp
        assert "unsafe-inline" not in csp
        # Everything, fonts included, comes from the app itself: no third-party hosts at all.
        assert "style-src 'self';" in csp
        assert "font-src 'self';" in csp
        assert "https:" not in csp
        assert headers["x-frame-options"] == "DENY"
        assert headers["x-content-type-options"] == "nosniff"

    def test_javascript_is_served_with_a_script_mime_type(self, client):
        resp = client.get("/static/js/app.js")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/javascript")
        assert resp.headers["cache-control"] == "no-cache"

    def test_fonts_are_served_by_the_app(self, client):
        page = client.get("/").text
        assert "fonts.googleapis" not in page and "fonts.gstatic" not in page
        font = client.get("/static/fonts/IBMPlexSans-Regular.woff2")
        assert font.status_code == 200
        assert font.headers["content-type"] == "font/woff2"
        assert font.content[:4] == b"wOF2"
        assert "SIL Open Font License" in client.get("/static/fonts/LICENSE.txt").text

    def test_api_docs_work_under_the_csp(self, client):
        page = client.get("/api/docs")
        assert page.status_code == 200
        html = page.text
        assert "/static/vendor/swagger-ui/swagger-ui-bundle.js" in html
        assert "cdn.jsdelivr" not in html and "unpkg" not in html
        assert "<script>" not in html  # the CSP blocks inline scripts
        for asset in (
            "/static/vendor/swagger-ui/swagger-ui-bundle.js",
            "/static/vendor/swagger-ui/swagger-ui.css",
            "/static/js/api-docs.js",
        ):
            assert client.get(asset).status_code == 200, asset
        assert client.get("/api/openapi.json").json()["info"]["title"] == "Varro RAG"

    def test_api_docs_are_off_in_production(self, app_env, monkeypatch):
        import base64

        from fastapi.testclient import TestClient
        from pydantic import SecretStr

        from app.main import create_app

        monkeypatch.setattr(app_env, "environment", "production")
        monkeypatch.setattr(app_env, "app_password", SecretStr("correct horse battery staple"))
        auth = {"Authorization": "Basic " + base64.b64encode(b"me:correct horse battery staple").decode()}
        # Production cookies are Secure (and __Host-), so the browser must be on https.
        with TestClient(create_app(), base_url="https://testserver") as c:
            assert c.post("/api/auth/setup", json=setup_body(), headers=auth).status_code == 200
            assert c.cookies.get("__Host-sentinel_session")
            assert c.get("/api/docs", headers=auth).status_code == 404
            assert c.get("/api/openapi.json", headers=auth).status_code == 404

    def test_unknown_route_is_json_404(self, client):
        resp = client.get("/api/nope")
        assert resp.status_code == 404

    def test_errors_do_not_leak_internals(self, app_env, monkeypatch):
        from fastapi.testclient import TestClient

        from app.main import create_app
        from app.services import workspaces

        def boom(*args):
            raise RuntimeError("secret internal path C:/x")

        with TestClient(create_app(), raise_server_exceptions=False) as c:
            c.post("/api/auth/setup", json=setup_body())
            monkeypatch.setattr(workspaces, "list_workspaces", boom)
            resp = c.get("/api/workspaces")
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error"}


class TestHardening:
    def test_crash_response_keeps_security_headers_and_logs_no_message(self, client, monkeypatch, caplog):
        from app.services import workspaces

        def boom(*args):
            raise RuntimeError("text from a private document")

        monkeypatch.setattr(workspaces, "list_workspaces", boom)
        resp = client.get("/api/workspaces")
        assert resp.status_code == 500
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'self'" in resp.headers["content-security-policy"]
        assert "RuntimeError" in caplog.text
        assert "private document" not in caplog.text

    def test_chunked_body_over_the_limit_is_refused(self, client, workspace_id, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "max_upload_size_mb", 1)

        def body():
            for _ in range(3):
                yield b"x" * (1024 * 1024)

        resp = client.post(
            f"/api/workspaces/{workspace_id}/documents/url",
            content=body(),
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 413
        assert "1 MB" in resp.json()["detail"]

    def test_rate_limit_uses_the_standard_error_shape(self, client):
        from app.limiter import limiter

        limiter.reset()
        limiter.enabled = True
        try:
            for _ in range(11):
                resp = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "x"})
        finally:
            limiter.enabled = False
            limiter.reset()
        assert resp.status_code == 429
        assert set(resp.json()) == {"detail"}
        assert resp.headers["retry-after"] == "60"

    def test_unknown_fields_are_rejected(self, client):
        resp = client.post("/api/workspaces", json={"name": "Thesis", "nmae": "typo"})
        assert resp.status_code == 422

    def test_http_libraries_do_not_log_request_urls(self, client):
        import logging

        # Their own level, not the effective one: pytest sets up root logging before the app does.
        for name in ("httpx", "httpcore", "groq"):
            assert logging.getLogger(name).level >= logging.WARNING, name


class TestModels:
    def test_lists_providers(self, client):
        data = client.get("/api/models").json()
        assert data["active"] == "groq"
        providers = {p["id"]: p for p in data["providers"]}
        assert providers["groq"]["available"] is True
        assert providers["ollama"]["available"] is False
        assert providers["ollama"]["reason"] == llm.PLANNED_REASON and providers["ollama"]["planned"] is True

    def test_cannot_switch_to_unavailable_provider(self, client):
        resp = client.put("/api/models/active", json={"provider": "ollama"})
        assert resp.status_code == 400
        assert client.get("/api/models").json()["active"] == "groq"

    def test_switch_persists(self, client):
        from app import db

        # Even a running Ollama is not used while it is planned.
        resp = client.put("/api/models/active", json={"provider": "groq"})
        assert resp.status_code == 200 and resp.json()["active"] == "groq"
        assert db.get_setting("llm_provider") == "groq"
        assert client.get("/api/health").json()["llm"]["provider"] == "groq"

    def test_rejects_unknown_provider(self, client):
        assert client.put("/api/models/active", json={"provider": "anthropic"}).status_code == 422

    def test_models_never_include_a_key(self, client):
        data = client.get("/api/models").json()
        groq_entry = next(p for p in data["providers"] if p["id"] == "groq")
        assert groq_entry["has_key"] is True and groq_entry["key_source"] == "environment"
        assert groq_entry["key_hint"] == "…0000"
        assert "gsk_test_placeholder" not in str(data)


class TestModelFactory:
    """Uses the real factory (not the fake), without making any network call. The app is started
    (client) so the database the provider settings live in exists."""

    def test_builds_groq_and_ollama_clients(self, client, app_env):
        groq_model = llm.build_chat_model("groq")
        assert isinstance(groq_model, ChatGroq)
        assert groq_model.model_name == app_env.llm_model

        ollama_model = llm.build_chat_model("ollama")
        assert isinstance(ollama_model, ChatOllama)
        assert ollama_model.model == app_env.ollama_model
        # A stalled local model must not pin a server thread forever.
        assert ollama_model.client_kwargs.get("timeout")
        # Ollama's default window would silently cut a long prompt.
        assert ollama_model.num_ctx == llm.OLLAMA_CONTEXT and ollama_model.format is None

    def test_extraction_models_are_deterministic_json_writers(self, client, app_env, monkeypatch):
        groq_model = llm.build_chat_model("groq", "extract")
        # langchain-groq sends 0 as 1e-8, its stand-in for "no sampling".
        assert groq_model.temperature < 1e-6 and groq_model.max_tokens == llm.EXTRACT_MAX_TOKENS
        assert groq_model.reasoning_effort == "low"  # GPT-OSS reasons within max_tokens
        ollama_model = llm.build_chat_model("ollama", "extract")
        assert ollama_model.format == "json" and ollama_model.num_predict == llm.EXTRACT_MAX_TOKENS
        # A larger configured limit is kept, and non-GPT-OSS models get no reasoning setting.
        monkeypatch.setattr(app_env, "llm_max_tokens", 6000)
        monkeypatch.setattr(app_env, "llm_model", "llama-3.3-70b-versatile")
        other = llm.build_chat_model("groq", "extract")
        assert other.max_tokens == 6000 and other.reasoning_effort is None

    def test_agent_models_have_room_to_reason_and_call_tools(self, client, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "llm_max_tokens", 800)
        agent = llm.build_chat_model("groq", "agent")
        # At 800, GPT-OSS ran out mid-reasoning before calling a tool, and the turn read as
        # "the documents don't say". It keeps the configured temperature and full reasoning.
        assert agent.max_tokens == llm.AGENT_MAX_TOKENS and agent.reasoning_effort is None
        # Plain answers reason first too: at least CHAT_MAX_TOKENS, so they don't come back empty.
        assert llm.build_chat_model("groq").max_tokens == llm.CHAT_MAX_TOKENS
        assert llm.build_chat_model("ollama", "agent").num_predict == llm.AGENT_MAX_TOKENS
        monkeypatch.setattr(app_env, "llm_max_tokens", 6000)
        assert llm.build_chat_model("groq", "agent").max_tokens == 6000  # a larger limit is kept
        assert llm.build_chat_model("groq").max_tokens == 6000

    def test_missing_groq_key_is_unavailable(self, client, app_env, monkeypatch):
        import pytest

        from app.errors import UnavailableError

        monkeypatch.setattr(app_env, "groq_api_key", None)
        with pytest.raises(UnavailableError, match="GROQ_API_KEY"):
            llm.ensure_available("groq")


class TestConfig:
    def test_placeholder_key_counts_as_missing(self):
        from app.config import Settings

        s = Settings(groq_api_key="your_groq_api_key_here", _env_file=None)
        assert s.groq_configured is False

    def test_key_is_not_exposed_in_repr(self):
        from app.config import Settings

        s = Settings(groq_api_key="gsk_supersecretvalue123", _env_file=None)
        assert "supersecret" not in repr(s)
        assert "supersecret" not in str(s.model_dump())

    def test_ollama_url_with_credentials_is_refused(self):
        """The Ollama URL is shown in the model menu, so it must never carry a password."""
        import pytest
        from pydantic import ValidationError

        from app.config import Settings

        with pytest.raises(ValidationError, match="username or password"):
            Settings(ollama_base_url="http://me:hunter2@localhost:11434", _env_file=None)


class TestPrivacy:
    def test_vector_store_telemetry_is_disabled(self, app_env, monkeypatch):
        """Chroma must never send usage telemetry, even if the environment turns it on."""
        from app.rag import vectorstore

        monkeypatch.setenv("ANONYMIZED_TELEMETRY", "True")
        vectorstore.reset()
        assert vectorstore.get_store()._client.get_settings().anonymized_telemetry is False


class TestPasswordProtection:
    """Deployed copies must not be open to anyone who finds the URL."""

    PASSWORD = "correct horse battery staple"

    def _client(self, app_env, monkeypatch, password):
        from fastapi.testclient import TestClient
        from pydantic import SecretStr

        from app.main import create_app

        monkeypatch.setattr(app_env, "app_password", SecretStr(password) if password else None)
        return TestClient(create_app())

    @staticmethod
    def _basic(password, user="me"):
        import base64

        return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}

    def test_production_refuses_to_start_without_a_password(self):
        import pytest
        from pydantic import ValidationError

        from app.config import Settings

        with pytest.raises(ValidationError, match="APP_PASSWORD"):
            Settings(environment="production", _env_file=None)
        with pytest.raises(ValidationError, match="12 characters"):
            Settings(environment="production", app_password="short", _env_file=None)
        assert Settings(environment="production", app_password=self.PASSWORD, _env_file=None).is_production

    def test_every_page_and_api_needs_the_password(self, app_env, monkeypatch):
        with self._client(app_env, monkeypatch, self.PASSWORD) as c:
            for path in ("/", "/static/js/app.js", "/api/workspaces"):
                resp = c.get(path)
                assert resp.status_code == 401, path
                assert resp.headers["www-authenticate"].startswith("Basic")
                assert resp.headers["x-content-type-options"] == "nosniff"
            assert c.get("/api/workspaces", headers=self._basic("wrong password!!")).status_code == 401
            assert c.get("/api/workspaces", headers={"Authorization": "Basic !!notbase64"}).status_code == 401
            assert c.get("/", headers=self._basic(self.PASSWORD, user="")).status_code == 200
            # Past the password, the API still needs someone signed in: no browser prompt this time.
            behind = c.get("/api/workspaces", headers=self._basic(self.PASSWORD))
            assert behind.status_code == 401 and behind.json()["code"] == "auth_required"
            assert "www-authenticate" not in behind.headers
            assert (
                c.post("/api/auth/setup", json=setup_body(), headers=self._basic(self.PASSWORD)).status_code
                == 200
            )
            assert c.get("/api/workspaces", headers=self._basic(self.PASSWORD)).status_code == 200

    def test_guessing_the_password_is_stopped(self, app_env, monkeypatch):
        from app.main import PasswordMiddleware

        with self._client(app_env, monkeypatch, self.PASSWORD) as c:
            for _ in range(PasswordMiddleware.MAX_FAILURES):
                assert c.get("/api/health/x", headers=self._basic("a wrong guess")).status_code == 401
            # Locked out now, even with the right password, and told when to come back.
            locked = c.get("/", headers=self._basic(self.PASSWORD))
            assert locked.status_code == 429 and locked.headers["retry-after"] == str(
                PasswordMiddleware.WINDOW
            )
            assert c.get("/api/health").status_code == 200  # the host's health check stays open

    def test_a_first_request_without_a_password_is_not_a_failed_guess(self, app_env, monkeypatch):
        from app.main import PasswordMiddleware

        with self._client(app_env, monkeypatch, self.PASSWORD) as c:
            for _ in range(PasswordMiddleware.MAX_FAILURES + 5):
                assert c.get("/").status_code == 401  # the browser's prompt, every time
            assert c.get("/", headers=self._basic(self.PASSWORD)).status_code == 200

    def test_health_check_stays_open_for_the_host(self, app_env, monkeypatch):
        with self._client(app_env, monkeypatch, self.PASSWORD) as c:
            data = c.get("/api/health").json()
        assert data["status"] == "ok"
        assert self.PASSWORD not in str(data)

    def test_settings_need_the_password_and_never_show_it(self, app_env, monkeypatch):
        with self._client(app_env, monkeypatch, self.PASSWORD) as c:
            assert c.get("/api/settings").status_code == 401
            c.post("/api/auth/setup", json=setup_body(), headers=self._basic(self.PASSWORD))
            resp = c.get("/api/settings", headers=self._basic(self.PASSWORD))
        assert resp.status_code == 200
        assert resp.json()["password_protected"] is True
        assert self.PASSWORD not in resp.text

    def test_document_usage_needs_the_password(self, app_env, monkeypatch):
        with self._client(app_env, monkeypatch, self.PASSWORD) as c:
            c.post("/api/auth/setup", json=setup_body(), headers=self._basic(self.PASSWORD))
            ws = c.get("/api/workspaces", headers=self._basic(self.PASSWORD)).json()["workspaces"][0]["id"]
            assert c.get(f"/api/workspaces/{ws}/document-usage").status_code == 401
            ok = c.get(f"/api/workspaces/{ws}/document-usage", headers=self._basic(self.PASSWORD))
        assert ok.status_code == 200

    def test_local_use_needs_no_password(self, client):
        assert client.get("/api/workspaces").status_code == 200
