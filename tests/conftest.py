"""Shared fixtures. Tests never touch the network, the real data folder or a real model."""

import os

# Must be set before the app (and pydantic-settings) is imported. Environment variables
# take precedence over any developer .env file, so a real key is never used by tests.
os.environ["GROQ_API_KEY"] = "gsk_test_placeholder_key_000000"
os.environ["LLM_PROVIDER"] = "groq"
os.environ["ENVIRONMENT"] = "development"
os.environ["ANONYMIZED_TELEMETRY"] = "False"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["ALLOWED_HOSTS"] = "localhost,127.0.0.1,testserver"

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import Field

from app.rag import prompts

CUT_OFF = object()  # in ScriptedChatModel.agent: a reply that ran out of room before saying anything


# What every fake model call reports using, like a real provider does.
FAKE_USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


class ScriptedChatModel(BaseChatModel):
    """Fake chat model. Routes each call by its system prompt and records every call."""

    answers: list[str] = Field(default_factory=list)
    plans: list[str] = Field(default_factory=list)  # raw planner replies, used in order
    tasks: list[str] = Field(default_factory=list)  # raw task-drafting replies, used in order
    # The assistant's turns, in order: a list of tool calls ({"name", "args"}), the final text, or
    # CUT_OFF (an empty reply that hit the output limit).
    agent: list[Any] = Field(default_factory=list)
    purposes: list[str] = Field(default_factory=list)  # what each get_chat_model asked for
    tools: list[Any] = Field(default_factory=list)  # what bind_tools was given
    summary: str = (
        '{"summary": "A short test summary.", '
        '"questions": ["What is it?", "Who wrote it?", "Why does it matter?"]}'
    )
    fail_with: Exception | None = None
    fail_plan: Exception | None = None  # fail only the planning call
    on_call: Any = None  # called with the kind before each reply, e.g. to change data mid-call
    calls: list[dict] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def _kind(self, messages: list[BaseMessage]) -> str:
        system = str(messages[0].content) if messages else ""
        if system.startswith(prompts.PLAN_SYSTEM[:40]):
            return "plan"
        if system.startswith(prompts.SUMMARY_SYSTEM[:40]):
            return "summary"
        if system.startswith(prompts.TASK_SYSTEM[:40]):
            return "tasks"
        if system.startswith(prompts.AGENT_SYSTEM[:40]):
            return "agent"
        return "answer"

    def _reply(self, messages: list[BaseMessage]) -> str:
        kind = self._kind(messages)
        self.calls.append({"kind": kind, "messages": messages})
        if self.on_call is not None:
            self.on_call(kind)
        if self.fail_with is not None and kind != "summary":
            raise self.fail_with
        if self.fail_plan is not None and kind == "plan":
            raise self.fail_plan
        if kind == "plan":
            # An empty plan makes the app fall back to the question as asked.
            return self.plans.pop(0) if self.plans else '{"queries": []}'
        if kind == "summary":
            return self.summary
        if kind == "tasks":
            return self.tasks.pop(0) if self.tasks else '{"tasks": []}'
        if kind == "agent":
            return self.agent.pop(0) if self.agent else "Default assistant answer."
        return self.answers.pop(0) if self.answers else "Default answer [1]."

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        reply = self._reply(messages)
        if reply is CUT_OFF:
            cut = AIMessage(
                content="", response_metadata={"finish_reason": "length"}, usage_metadata=FAKE_USAGE
            )
            return ChatResult(generations=[ChatGeneration(message=cut)])
        if isinstance(reply, list):  # the assistant calls tools
            calls = [
                {"name": c["name"], "args": c.get("args", {}), "id": f"call-{i}"} for i, c in enumerate(reply)
            ]
            message = AIMessage(content="", tool_calls=calls, usage_metadata=FAKE_USAGE)
            return ChatResult(generations=[ChatGeneration(message=message)])
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=reply, usage_metadata=FAKE_USAGE))]
        )

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedChatModel":
        self.tools = list(tools)
        return self

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        text = self._reply(messages)
        # CUT_OFF, or (text, CUT_OFF): a reply that stopped at the length limit.
        cut = text is CUT_OFF or (isinstance(text, tuple) and text[1] is CUT_OFF)
        text = "" if text is CUT_OFF else (text[0] if isinstance(text, tuple) else text)
        for piece in re.split(r"(\s+)", text):
            if piece:
                yield ChatGenerationChunk(message=AIMessageChunk(content=piece))
        # Providers report why a streamed reply stopped, and what it used, in its last chunk.
        meta = {"finish_reason": "length" if cut else "stop"}
        yield ChatGenerationChunk(
            message=AIMessageChunk(content="", usage_metadata=FAKE_USAGE, response_metadata=meta)
        )

    def calls_of(self, kind: str) -> list[dict]:
        return [c for c in self.calls if c["kind"] == kind]


class FakeReranker:
    """Stands in for the cross-encoder: scores a passage by how many query words it contains,
    plus a large bonus if it contains `favour`. `fail` makes loading the model fail."""

    def __init__(self) -> None:
        self.favour: str | None = None
        self.fail = False
        self.calls = 0
        self.load_attempts = 0

    def load(self) -> "FakeReranker":
        self.load_attempts += 1
        if self.fail:
            raise OSError("model not downloaded")
        return self

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        self.calls += 1
        scores = []
        for query, text in pairs:
            score = sum(word in text.lower() for word in query.lower().split())
            if self.favour and self.favour in text:
                score += 100
            scores.append(float(score))
        return scores


class FakeOcr:
    """Stands in for the OCR engine: page N read becomes one line, "Scanned text N", in BOX."""

    BOX = (100, 140, 50, 450)  # top, bottom, left, right on a 1000 x 1000 image

    def __init__(self) -> None:
        self.pages_read = 0

    def read_image(self, image):
        from app.rag import ocr

        self.pages_read += 1
        return ocr.layout([(*self.BOX, f"Scanned text {self.pages_read}")], 1000, 1000)


@pytest.fixture
def fake_ocr(monkeypatch) -> FakeOcr:
    from app.rag import ocr

    engine = FakeOcr()
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "read_image", engine.read_image)
    return engine


@pytest.fixture
def fake_llm() -> ScriptedChatModel:
    return ScriptedChatModel()


@pytest.fixture
def fake_reranker() -> FakeReranker:
    return FakeReranker()


@pytest.fixture
def app_env(tmp_path, monkeypatch, fake_llm, fake_reranker):
    """Point the app at a temp data folder and swap in fake embeddings, reranker and LLM."""
    from app import limiter as limiter_mod
    from app.config import settings
    from app.rag import embeddings, keyword, llm, reranker, vectorstore

    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    fake_embeddings = DeterministicFakeEmbedding(size=64)
    monkeypatch.setattr(embeddings, "get_embeddings", lambda: fake_embeddings)
    monkeypatch.setattr(reranker, "load_model", fake_reranker.load)
    reranker.reset()
    # Behave as if the optional OCR package were absent, unless a test asks for fake_ocr.
    from app.rag import ocr

    if not isinstance(getattr(ocr.read_image, "__self__", None), FakeOcr):
        monkeypatch.setattr(ocr, "available", lambda: False)
    vectorstore.reset()
    keyword.invalidate()

    def _fake_get_chat_model(provider: str | None = None, *, purpose: str = "chat") -> BaseChatModel:
        llm.ensure_available(provider)
        fake_llm.purposes.append(purpose)
        return fake_llm

    monkeypatch.setattr(llm, "get_chat_model", _fake_get_chat_model)
    monkeypatch.setattr(
        llm, "ollama_status", lambda: (False, "Ollama isn't running at http://localhost:11434")
    )
    from app import crypto
    from app.services import accounts, preferences

    crypto.reset()  # a new data folder gets its own key file
    llm.forget_models()
    accounts.reset_failures()
    accounts.reset_setup_code()
    # Documents are read in the background; in tests the work runs at once, in order.
    from app.services import documents, summaries

    monkeypatch.setattr(documents, "_submit", lambda fn, *args: fn(*args))
    monkeypatch.setattr(documents, "_submit_summary", lambda doc_id: summaries.summarize_document(doc_id))
    # Real cost (32 MiB a hash) makes every sign-in slow; tests check behaviour, not the cost.
    monkeypatch.setattr(accounts, "_N", 2**10)
    # Most tests check accounts and access; single-person mode has its own tests.
    monkeypatch.setattr(settings, "team_mode", True)
    limiter_mod.limiter.enabled = False
    yield settings
    limiter_mod.limiter.enabled = True
    vectorstore.reset()
    preferences.restore_defaults_in_memory()  # runtime settings changed by a test must not leak
    llm.forget_models()
    crypto.reset()


ADMIN = {"name": "Ada Admin", "email": "ada@example.com", "password": "admin-password-123"}
MEMBER = {"name": "Max Member", "email": "max@example.com", "password": "member-password-123"}
MEMBER_FIRST_PASSWORD = "first-password-from-admin"


def setup_body(**overrides) -> dict:
    """The setup screen's form, with the code the server printed."""
    from app.services import accounts

    return {**ADMIN, "setup_code": accounts.setup_code(), **overrides}


@pytest.fixture
def anon_client(app_env) -> Iterator[TestClient]:
    """The app with nobody signed in (and no accounts yet)."""
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def client(anon_client) -> TestClient:
    """Signed in as the first admin, created on the setup screen."""
    resp = anon_client.post("/api/auth/setup", json=setup_body())
    assert resp.status_code == 200, resp.text
    return anon_client


@pytest.fixture
def member_client(client) -> TestClient:
    """A second browser, signed in as a member the admin created (in no workspace yet)."""
    resp = client.post(
        "/api/admin/users", json={**MEMBER, "password": MEMBER_FIRST_PASSWORD, "role": "member"}
    )
    assert resp.status_code == 201, resp.text
    other = TestClient(client.app)
    login = {"email": MEMBER["email"], "password": MEMBER_FIRST_PASSWORD}
    assert other.post("/api/auth/login", json=login).status_code == 200
    # The admin chose that password, so the member picks their own first.
    change = {"current_password": MEMBER_FIRST_PASSWORD, "new_password": MEMBER["password"]}
    assert other.post("/api/auth/password", json=change).status_code == 204
    other.member_id = resp.json()["id"]  # type: ignore[attr-defined]
    return other


@pytest.fixture
def workspace_id(client) -> str:
    return client.get("/api/workspaces").json()["workspaces"][0]["id"]


@pytest.fixture
def upload(client) -> Callable[..., dict]:
    def _upload(
        workspace: str, name: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> Any:
        return client.post(
            f"/api/workspaces/{workspace}/documents",
            files={"file": (name, data, content_type)},
        )

    return _upload


def parse_sse(body: str) -> list[dict]:
    """Split a text/event-stream body into [{'event': ..., 'data': {...}}]."""
    import json

    events = []
    for block in body.strip().split("\n\n"):
        event, data = "message", ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if data:
            events.append({"event": event, "data": json.loads(data)})
    return events
