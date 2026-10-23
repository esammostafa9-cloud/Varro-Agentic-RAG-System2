from langchain_groq import ChatGroq
from langchain_ollama import ChatOllama

from app.rag import llm


class TestHealthAndHeaders:
    def test_health_reports_model_without_secrets(self, client):
        data = client.get("/api/health").json()
        assert data["status"] == "ok"
        assert data["llm"]["provider"] == "groq"
        assert data["llm"]["configured"] is True
        assert data["max_upload_mb"] == 20
        assert "gsk_" not in str(data)

    def test_security_headers(self, client):
        headers = client.get("/").headers
        csp = headers["content-security-policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "script-src 'self';" in csp
        assert headers["x-frame-options"] == "DENY"
        assert headers["x-content-type-options"] == "nosniff"

    def test_javascript_is_served_with_a_script_mime_type(self, client):
        resp = client.get("/static/js/app.js")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/javascript")
        assert resp.headers["cache-control"] == "no-cache"

    def test_unknown_route_is_json_404(self, client):
        resp = client.get("/api/nope")
        assert resp.status_code == 404

    def test_errors_do_not_leak_internals(self, app_env, monkeypatch):
        from fastapi.testclient import TestClient

        from app.main import create_app
        from app.services import workspaces

        def boom():
            raise RuntimeError("secret internal path C:/x")

        with TestClient(create_app(), raise_server_exceptions=False) as c:
            monkeypatch.setattr(workspaces, "list_workspaces", boom)
            resp = c.get("/api/workspaces")
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error"}


class TestModels:
    def test_lists_providers(self, client):
        data = client.get("/api/models").json()
        assert data["active"] == "groq"
        providers = {p["id"]: p for p in data["providers"]}
        assert providers["groq"]["available"] is True
        assert providers["ollama"]["available"] is False
        assert "Ollama" in providers["ollama"]["reason"]

    def test_cannot_switch_to_unavailable_provider(self, client):
        resp = client.put("/api/models/active", json={"provider": "ollama"})
        assert resp.status_code == 400
        assert client.get("/api/models").json()["active"] == "groq"

    def test_switch_persists(self, client, monkeypatch):
        monkeypatch.setattr(llm, "ollama_status", lambda: (True, ""))
        resp = client.put("/api/models/active", json={"provider": "ollama"})
        assert resp.status_code == 200
        assert resp.json()["active"] == "ollama"
        assert client.get("/api/health").json()["llm"]["provider"] == "ollama"

    def test_rejects_unknown_provider(self, client):
        assert client.put("/api/models/active", json={"provider": "openai"}).status_code == 422


class TestModelFactory:
    """Uses the real factory (not the fake), without making any network call."""

    def test_builds_groq_and_ollama_clients(self, app_env):
        groq_model = llm.build_chat_model("groq")
        assert isinstance(groq_model, ChatGroq)
        assert groq_model.model_name == app_env.llm_model

        ollama_model = llm.build_chat_model("ollama")
        assert isinstance(ollama_model, ChatOllama)
        assert ollama_model.model == app_env.ollama_model

    def test_missing_groq_key_is_unavailable(self, app_env, monkeypatch):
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


class TestPrivacy:
    def test_vector_store_telemetry_is_disabled(self, app_env, monkeypatch):
        """Chroma must never send usage telemetry, even if the environment turns it on."""
        from app.rag import vectorstore

        monkeypatch.setenv("ANONYMIZED_TELEMETRY", "True")
        vectorstore.reset()
        assert vectorstore.get_store()._client.get_settings().anonymized_telemetry is False
