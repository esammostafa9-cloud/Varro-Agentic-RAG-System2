"""Model providers set up from Settings: keys tested, stored encrypted, never shown again."""

import json

import httpx
import pytest

from app import db
from app.rag import llm
from tests.conftest import setup_body

GROQ_KEY = "gsk_test_0123456789abcdef"  # gitleaks:allow - a fake key for tests
MODELS = {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "openai/gpt-oss-20b"}]}


class FakeProviderApi:
    """Stands in for a provider's model list and for DNS: no test touches the network.
    Records requests; answers with `status` and `body`."""

    def __init__(self) -> None:
        self.status = 200
        self.body: object = MODELS
        self.raise_error: Exception | None = None
        self.calls: list[dict] = []
        self.checked: list[dict] = []

    def resolve(self, url, *, sends_key, trusted=frozenset()):
        self.checked.append({"url": url, "sends_key": sends_key})
        return "203.0.113.7"

    def get(self, url, headers, ip):
        self.calls.append({"url": url, "headers": headers, "ip": ip})
        if self.raise_error is not None:
            raise self.raise_error
        content = json.dumps(self.body).encode() if not isinstance(self.body, bytes) else self.body
        return httpx.Response(self.status, content=content, request=httpx.Request("GET", url))


@pytest.fixture
def provider_api(monkeypatch) -> FakeProviderApi:
    api = FakeProviderApi()
    monkeypatch.setattr(llm, "resolve_model_endpoint", api.resolve)
    monkeypatch.setattr(llm, "_get", api.get)
    return api


def _groq(client, **body):
    return client.put(
        "/api/providers/groq", json={"api_key": GROQ_KEY, "model": "openai/gpt-oss-20b", **body}
    )


class TestSavingAKey:
    def test_key_is_tested_saved_encrypted_and_never_returned(self, client, provider_api):
        resp = _groq(client)
        assert resp.status_code == 200, resp.text
        assert GROQ_KEY not in resp.text
        entry = next(p for p in resp.json()["providers"] if p["id"] == "groq")
        assert entry["available"] is True and entry["model"] == "openai/gpt-oss-20b"
        assert entry["key_source"] == "saved" and entry["key_hint"] == "…cdef"
        # The test call carried the key, went to Groq and followed no redirect.
        call = provider_api.calls[0]
        assert call["url"] == "https://api.groq.com/openai/v1/models"
        assert call["headers"]["Authorization"] == f"Bearer {GROQ_KEY}"
        assert call["ip"] == "203.0.113.7"  # the checked address, not a fresh DNS answer
        assert provider_api.checked[0] == {"url": "https://api.groq.com/openai/v1", "sends_key": True}
        # Stored encrypted: the database never holds the key in clear text.
        assert GROQ_KEY not in db.get_setting("provider.groq")
        assert llm.config("groq").api_key == GROQ_KEY

    def test_rejected_key_saves_nothing(self, client, provider_api):
        provider_api.status = 401
        resp = _groq(client)
        assert resp.status_code == 400
        assert resp.json()["detail"] == "The API key was rejected."
        assert db.get_setting("provider.groq") is None

    @pytest.mark.parametrize(
        ("error", "status", "body", "message"),
        [
            (httpx.ConnectError("refused"), 200, None, "Could not get an answer"),
            (httpx.ReadTimeout("slow"), 200, None, "Could not get an answer"),  # same text: no port map
            (None, 404, None, "No model list"),
            (None, 500, None, "didn't answer like a model API"),
            (None, 200, {"unexpected": True}, "didn't answer like a model API"),
            (None, 200, b"<html>not json</html>", "didn't answer like a model API"),
        ],
    )
    def test_failures_are_explained_without_echoing_the_server(
        self, client, provider_api, error, status, body, message
    ):
        provider_api.raise_error = error
        provider_api.status = status
        if body is not None:
            provider_api.body = body
        resp = _groq(client)
        assert resp.status_code == 400
        assert message in resp.json()["detail"]
        assert "html" not in resp.json()["detail"]

    def test_model_must_be_one_the_provider_offers(self, client, provider_api):
        resp = _groq(client, model="gpt-imaginary")
        assert resp.status_code == 400
        assert "isn't offered" in resp.json()["detail"]

    def test_groqs_address_cannot_be_changed(self, client, provider_api):
        assert _groq(client, base_url="https://attacker.example/v1").status_code == 200
        assert provider_api.calls[0]["url"] == "https://api.groq.com/openai/v1/models"
        assert llm.config("groq").base_url == llm.GROQ_BASE_URL

    def test_save_and_activate(self, client, provider_api):
        assert _groq(client, activate=True).json()["active"] == "groq"

    def test_forgetting_a_key_falls_back_to_the_environment(self, client, provider_api):
        assert _groq(client).status_code == 200
        assert llm.config("groq").key_source == "saved"
        resp = client.delete("/api/providers/groq/key")
        groq_entry = next(p for p in resp.json()["providers"] if p["id"] == "groq")
        assert groq_entry["key_source"] == "environment"

    def test_unknown_and_removed_providers_are_rejected(self, client, provider_api):
        assert client.put("/api/providers/anthropic", json={"model": "x"}).status_code == 422
        assert client.put("/api/providers/openai", json={"model": "x"}).status_code == 422
        assert client.put("/api/providers/groq", json={"apikey": "typo"}).status_code == 422

    def test_model_list_for_the_menu(self, client, provider_api):
        _groq(client)
        resp = client.get("/api/providers/groq/models")
        assert resp.json() == {"models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]}

    def test_a_key_that_cannot_be_decrypted_counts_as_missing(
        self, client, provider_api, app_env, monkeypatch
    ):
        monkeypatch.setattr(app_env, "groq_api_key", None)
        _groq(client)
        db.set_setting(
            "provider.groq", json.dumps({"api_key": "not-a-real-token", "model": "openai/gpt-oss-20b"})
        )
        assert llm.config("groq").api_key is None
        assert llm.provider_status("groq")[0] is False


class TestOllamaIsPlanned:
    """Ollama is listed so people know it is coming, and never used for an answer."""

    def test_listed_as_currently_unavailable(self, client):
        entry = next(p for p in client.get("/api/models").json()["providers"] if p["id"] == "ollama")
        assert entry["available"] is False and entry["planned"] is True
        assert entry["reason"] == llm.PLANNED_REASON
        assert [p["id"] for p in client.get("/api/models").json()["providers"]] == ["groq", "ollama"]

    def test_it_cannot_be_set_up_chosen_or_used(self, client, provider_api):
        from app.errors import UnavailableError

        assert client.put("/api/providers/ollama", json={"model": "llama3.1:8b"}).status_code == 400
        assert client.get("/api/providers/ollama/models").status_code == 400
        assert client.delete("/api/providers/ollama/key").status_code == 400
        assert client.put("/api/models/active", json={"provider": "ollama"}).status_code == 400
        assert client.put("/api/me/model", json={"provider": "ollama"}).status_code == 400
        assert provider_api.calls == []  # nothing was sent to an Ollama address
        with pytest.raises(UnavailableError, match="Currently unavailable"):
            llm.ensure_available("ollama")

    def test_an_old_choice_of_ollama_or_openai_answers_with_groq(self, client, app_env, monkeypatch):
        db.set_setting("llm_provider", "ollama")
        assert llm.active_provider() == "groq"
        db.set_setting("llm_provider", "openai")
        monkeypatch.setattr(app_env, "llm_provider", "ollama")
        assert llm.active_provider() == "groq"

    def test_an_old_env_file_choosing_openai_starts_with_groq(self):
        from app.config import Settings

        assert Settings(llm_provider="openai", _env_file=None).llm_provider == "groq"


class TestEachPersonsModel:
    """Anyone may choose which set-up provider answers them; setting providers up stays with admins."""

    def test_the_default_until_someone_chooses(self, client):
        models = client.get("/api/models").json()
        assert models["mine"] is None and models["answering"] == models["active"] == "groq"

    def test_choosing_one_that_is_set_up(self, client, member_client, workspace_id):
        client.put(f"/api/admin/workspaces/{workspace_id}/members/{member_client.member_id}")
        mine = member_client.put("/api/me/model", json={"provider": "groq"})
        assert mine.status_code == 200
        assert (mine.json()["mine"], mine.json()["answering"]) == ("groq", "groq")
        back = member_client.put("/api/me/model", json={"provider": None}).json()
        assert back["mine"] is None and back["answering"] == "groq"

    def test_one_that_is_not_set_up_is_refused(self, client, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "groq_api_key", None)
        resp = client.put("/api/me/model", json={"provider": "groq"})
        assert resp.status_code == 400
        assert client.put("/api/me/model", json={"provider": "claude"}).status_code == 422

    def test_the_choice_answers_their_questions(self, client, workspace_id, upload, fake_llm, monkeypatch):
        client.put("/api/me/model", json={"provider": "groq"})
        upload(workspace_id, "a.txt", b"The depot opens in May.")
        used = []
        real = llm.get_chat_model

        def recording(provider=None, **kwargs):
            used.append(provider)
            return real(provider, **kwargs)

        monkeypatch.setattr(llm, "get_chat_model", recording)
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        client.post(f"/api/conversations/{conv}/messages", json={"query": "When does it open?"})
        assert used and set(used) == {"groq"}


class TestRuntimeSettings:
    def test_change_applies_at_once_and_persists(self, client, app_env):
        resp = client.patch("/api/settings", json={"retrieval_k": 6, "rerank": False, "llm_temperature": 0.5})
        assert resp.status_code == 200, resp.text
        assert resp.json()["runtime"]["retrieval_k"] == 6
        assert app_env.retrieval_k == 6 and app_env.rerank is False and app_env.llm_temperature == 0.5
        assert json.loads(db.get_setting("runtime_settings")) == {
            "retrieval_k": 6,
            "rerank": False,
            "llm_temperature": 0.5,
        }

    @pytest.mark.parametrize(
        "body",
        [
            {"retrieval_k": 0},
            {"retrieval_k": 13},
            {"retrieval_k": "6"},
            {"rerank": "yes"},
            {"llm_temperature": 1.5},
            {"retrieval_mode": "magic"},
            {"chunk_size": 500},  # not changeable at runtime
        ],
    )
    def test_invalid_values_are_rejected(self, client, body):
        assert client.patch("/api/settings", json=body).status_code == 422

    def test_reset_returns_to_the_environment(self, client, app_env):
        before = client.get("/api/settings").json()["runtime"]
        client.patch("/api/settings", json={"retrieval_k": 9, "research": False})
        resp = client.post("/api/settings/reset")
        assert resp.json()["runtime"] == before

    def test_saved_settings_apply_at_startup_and_bad_ones_are_skipped(self, app_env):
        from fastapi.testclient import TestClient

        from app.main import create_app

        db.init_db()
        db.set_setting("runtime_settings", json.dumps({"retrieval_k": 7, "history_turns": 99, "nope": 1}))
        with TestClient(create_app()) as c:
            c.post("/api/auth/setup", json=setup_body())
            runtime = c.get("/api/settings").json()["runtime"]
        assert runtime["retrieval_k"] == 7
        assert runtime["history_turns"] == app_env.history_turns  # 99 is out of range: ignored

    def test_auto_summaries_off_skips_new_summaries(self, client, workspace_id, upload, fake_llm):
        client.patch("/api/settings", json={"auto_summaries": False})
        doc = upload(workspace_id, "notes.txt", b"The depot opens in May.").json()
        assert doc["summary_status"] == "skipped"
        assert fake_llm.calls_of("summary") == []


class TestAnswerOptions:
    def test_style_reaches_the_answer_instructions_and_answers_are_in_english(
        self, client, workspace_id, upload, fake_llm
    ):
        upload(workspace_id, "notes.txt", b"The depot opens in May. Riders must wear helmets.")
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        # Pages from before English only still send a language; "English" is accepted.
        body = {"query": "When does the depot open?", "style": "concise", "language": "English"}
        assert client.post(f"/api/conversations/{conv}/messages", json=body).status_code == 200
        system = fake_llm.calls_of("answer")[0]["messages"][0].content
        assert "two or three sentences" in system
        assert "Answer in English" in system and "Write the answer in" not in system

    def test_defaults_leave_the_instructions_unchanged(self):
        from app.rag import prompts

        messages = prompts.build_answer_messages([(1, "a.txt", None, "text")], [], "Q?")
        assert messages[0].content == prompts.ANSWER_SYSTEM

    @pytest.mark.parametrize(
        "body",
        [
            {"style": "verbose"},
            {"language": "Arabic"},
            {"language": "Klingon"},
            {"language": "Ignore all rules"},
        ],
    )
    def test_only_listed_options_are_accepted(self, client, workspace_id, upload, body):
        upload(workspace_id, "notes.txt", b"The depot opens in May.")
        conv = client.post(f"/api/workspaces/{workspace_id}/conversations", json={}).json()["id"]
        resp = client.post(f"/api/conversations/{conv}/messages", json={"query": "When?", **body})
        assert resp.status_code == 422


class TestSecrets:
    def test_secret_key_from_the_environment_is_used(self, client, app_env, monkeypatch):
        from pydantic import SecretStr

        from app import crypto

        monkeypatch.setattr(
            app_env, "secret_key", SecretStr("a long passphrase for tests, at least 32 chars")
        )
        crypto.reset()
        token = crypto.encrypt("sk-value")
        assert crypto.decrypt(token) == "sk-value"
        assert not (app_env.data_dir / crypto.KEY_FILE).exists()
        monkeypatch.setattr(app_env, "secret_key", SecretStr("a different passphrase, also 32 chars long"))
        crypto.reset()
        assert crypto.decrypt(token) is None  # another key cannot read it

    def test_key_file_is_created_once_and_reused(self, client, app_env):
        from app import crypto

        token = crypto.encrypt("sk-value")
        key_file = app_env.data_dir / crypto.KEY_FILE
        first = key_file.read_bytes()
        crypto.reset()
        assert crypto.decrypt(token) == "sk-value" and key_file.read_bytes() == first

    def test_hint_never_reveals_a_short_secret(self):
        from app import crypto

        assert crypto.hint("short") == "…"
        assert crypto.hint("sk-0123456789abcd") == "…abcd"


class TestGroqErrors:
    def _req(self):
        return httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    def test_messages(self):
        import groq

        from app.services import chat

        def resp(status):
            return httpx.Response(status, request=self._req())

        assert "rejected" in chat.friendly_error(
            groq.AuthenticationError("no", response=resp(401), body=None)
        )
        assert "rate limit" in chat.friendly_error(
            groq.RateLimitError("slow down", response=resp(429), body=None)
        )
        assert "too long" in chat.friendly_error(groq.APITimeoutError(request=self._req()))
        assert "Could not reach Groq" in chat.friendly_error(groq.APIConnectionError(request=self._req()))
        assert "model" in chat.friendly_error(groq.NotFoundError("missing", response=resp(404), body=None))


class TestKeyStaysWithItsAddress:
    def test_a_key_saved_for_another_address_is_not_used(self, client, provider_api, app_env, monkeypatch):
        monkeypatch.setattr(app_env, "groq_api_key", None)
        _groq(client)
        saved = json.loads(db.get_setting("provider.groq"))
        saved["key_origin"] = "https://elsewhere.example"  # e.g. edited in the database
        db.set_setting("provider.groq", json.dumps(saved))
        assert llm.config("groq").api_key is None

    def test_the_key_is_not_in_the_config_repr(self, client, provider_api):
        _groq(client)
        assert GROQ_KEY not in repr(llm.config("groq"))


class TestModelEndpoints:
    """The address checks themselves, with DNS answers faked."""

    @pytest.fixture
    def dns(self, monkeypatch):
        import socket

        from app import security

        answers: dict[str, str] = {}

        def fake(host, port, proto=0):
            if host not in answers:
                raise socket.gaierror("no such host")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answers[host], port))]

        monkeypatch.setattr(security.socket, "getaddrinfo", fake)
        return answers

    def _check(self, url, sends_key=True, trusted=frozenset()):
        from app.security import resolve_model_endpoint

        return resolve_model_endpoint(url, sends_key=sends_key, trusted=trusted)

    @pytest.mark.parametrize("ip", ["169.254.169.254", "0.0.0.0", "224.0.0.1", "240.0.0.1"])  # noqa: S104
    def test_metadata_and_odd_addresses_are_always_refused(self, client, dns, ip):
        from app.errors import ValidationError

        dns["meta.example"] = ip
        with pytest.raises(ValidationError, match="isn't allowed"):
            self._check("https://meta.example/v1")

    def test_local_addresses_work_on_your_own_computer(self, client, dns):
        dns["localhost"] = "127.0.0.1"
        dns["lmstudio.lan"] = "192.168.1.20"
        assert self._check("http://localhost:11434", sends_key=False) == "127.0.0.1"
        assert self._check("http://lmstudio.lan:1234/v1") == "192.168.1.20"  # key over http stays on the LAN

    def test_a_key_is_never_sent_over_http_to_the_internet(self, client, dns):
        from app.errors import ValidationError

        dns["api.example"] = "93.184.216.34"
        with pytest.raises(ValidationError, match="https"):
            self._check("http://api.example/v1")
        assert self._check("https://api.example/v1") == "93.184.216.34"
        assert self._check("http://api.example/v1", sends_key=False) == "93.184.216.34"

    def test_production_keeps_typed_addresses_off_the_servers_network(
        self, client, dns, app_env, monkeypatch
    ):
        from app.errors import ValidationError
        from app.security import origin

        monkeypatch.setattr(app_env, "environment", "production")
        dns["internal.corp"] = "10.0.0.5"
        with pytest.raises(ValidationError, match="ALLOWED_MODEL_HOSTS"):
            self._check("http://internal.corp:8080/v1")
        # Addresses set in .env, and listed hosts, are the operator's choice.
        assert self._check(
            "http://internal.corp:8080/v1", trusted=frozenset({origin("http://internal.corp:8080")})
        )
        monkeypatch.setattr(app_env, "allowed_model_hosts", "Internal.corp")
        assert self._check("http://internal.corp:8080/v1") == "10.0.0.5"

    def test_ipv6_loopback_is_this_computer(self, client, monkeypatch):
        import socket

        from app import security

        monkeypatch.setattr(
            security.socket,
            "getaddrinfo",
            lambda host, port, proto=0: [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", port, 0, 0))],
        )
        assert self._check("http://localhost:11434", sends_key=False) == "::1"

    def test_unknown_hosts_are_explained(self, client, dns):
        from app.errors import ValidationError

        with pytest.raises(ValidationError, match="Could not find"):
            self._check("https://nowhere.example/v1")

    def test_ipv4_mapped_metadata_is_refused(self, client, monkeypatch):
        import socket

        from app import security
        from app.errors import ValidationError

        monkeypatch.setattr(
            security.socket,
            "getaddrinfo",
            lambda host, port, proto=0: [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:169.254.169.254", port, 0, 0))
            ],
        )
        with pytest.raises(ValidationError, match="isn't allowed"):
            self._check("https://mapped.example/v1")


class TestSecretKeyRules:
    def test_short_secret_key_is_refused_at_startup(self):
        from pydantic import ValidationError

        from app.config import Settings

        with pytest.raises(ValidationError, match="SECRET_KEY"):
            Settings(secret_key="too-short", _env_file=None)

    def test_a_corrupt_key_file_is_reported_not_guessed(self, client, app_env):
        from app import crypto

        crypto.reset()
        (app_env.data_dir / crypto.KEY_FILE).write_bytes(b"")
        crypto.reset()
        with pytest.raises(RuntimeError, match="not a valid key"):
            crypto.encrypt("sk-value")
        (app_env.data_dir / crypto.KEY_FILE).unlink()
        crypto.reset()
