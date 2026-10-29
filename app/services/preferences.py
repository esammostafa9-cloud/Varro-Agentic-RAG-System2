"""Settings that can be changed while the app runs.

Server-wide ones (the search settings) start from the environment (.env). Changes are stored in
the app database and applied to the live `settings` object, so the rest of the code keeps
reading `settings` as before. Values are validated with the same limits as the environment
variables.

Each person may also choose which of the set-up model providers answers them (provider_for);
setting providers up (keys, addresses) stays with admins.
"""

import json
import logging
import threading
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import db
from app.config import RetrievalMode, settings
from app.rag import llm

logger = logging.getLogger(__name__)

_KEY = "runtime_settings"
_lock = threading.Lock()


class RuntimeSettings(BaseModel):
    """Every field optional: a change sends only what changed."""

    model_config = ConfigDict(extra="forbid", strict=True)

    retrieval_mode: RetrievalMode | None = None
    retrieval_k: Annotated[int, Field(ge=1, le=12)] | None = None
    rerank: bool | None = None
    query_planning: bool | None = None
    research: bool | None = None
    history_turns: Annotated[int, Field(ge=0, le=20)] | None = None
    llm_temperature: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    auto_summaries: bool | None = None
    people_choose_models: bool | None = None


FIELDS = tuple(RuntimeSettings.model_fields)
# What the environment set, so "Reset to defaults" can return to it.
_DEFAULTS = {name: getattr(settings, name) for name in FIELDS}


def current() -> dict:
    return {name: getattr(settings, name) for name in FIELDS}


def _stored() -> dict:
    raw = db.get_setting(_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _apply(values: dict) -> None:
    from app.rag import llm  # local import: llm imports config, and this module is imported early

    temperature_before = settings.llm_temperature
    for name, value in values.items():
        setattr(settings, name, value)
    if settings.llm_temperature != temperature_before:
        llm.forget_models()


def apply_saved() -> None:
    """At startup: apply what was saved, skipping anything no longer valid."""
    valid = {}
    for name, value in _stored().items():
        if name not in FIELDS:
            continue
        try:
            checked = RuntimeSettings.model_validate({name: value})
        except ValidationError:
            logger.warning("Ignoring a saved setting that is no longer valid: %s", name)
            continue
        valid[name] = getattr(checked, name)
    with _lock:
        _apply(valid)


def update(changes: RuntimeSettings) -> dict:
    sent = changes.model_dump(exclude_none=True)
    with _lock:
        stored = _stored()
        stored.update(sent)
        db.set_setting(_KEY, json.dumps(stored))
        _apply(sent)
    return current()


def reset() -> dict:
    """Back to the environment's values."""
    with _lock:
        db.set_setting(_KEY, json.dumps({}))
        _apply(dict(_DEFAULTS))
    return current()


def restore_defaults_in_memory() -> None:
    """Undo applied changes without touching the database (tests share one settings object)."""
    with _lock:
        _apply(dict(_DEFAULTS))


def defaults() -> dict:
    return dict(_DEFAULTS)


def provider_for(user: dict | None) -> str:
    """The provider that answers this person: their own choice while it can answer, else the
    default an admin chose."""
    if user and user.get("id") and settings.people_choose_models:
        from app.services import accounts  # local import: accounts is loaded after this module

        chosen = accounts.preferences(user["id"]).get("provider")
        if chosen in llm.PROVIDERS and llm.provider_status(chosen)[0]:
            return chosen
    return llm.active_provider()
