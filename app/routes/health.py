"""Health check, the server's configuration, and language-model selection."""

from fastapi import APIRouter, Request

from app import __version__, crypto
from app.config import settings
from app.errors import ForbiddenError, ValidationError
from app.limiter import limiter
from app.models.schemas import (
    HealthOut,
    IngestionSettingsOut,
    LLMInfo,
    ModelsOut,
    MyModelIn,
    ProviderId,
    ProviderIn,
    ProviderModelsOut,
    ProviderOut,
    RuntimeSettingsOut,
    SetProviderIn,
    SettingsOut,
    UsageOut,
)
from app.rag import llm, ocr
from app.routes.deps import AdminUser, CurrentUser
from app.services import access, accounts, audit, preferences, usage

router = APIRouter()


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    provider = llm.active_provider()
    return HealthOut(
        status="ok",
        version=__version__,
        environment=settings.environment,
        llm=LLMInfo(
            provider=provider,
            model=llm.provider_model(provider),
            configured=llm.provider_status(provider)[0],
        ),
        embedding_model=settings.embedding_model,
        max_upload_mb=settings.max_upload_size_mb,
    )


def _settings() -> SettingsOut:
    return SettingsOut(
        version=__version__,
        environment=settings.environment,
        password_protected=settings.app_password is not None,
        rerank_model=settings.rerank_model,
        runtime=RuntimeSettingsOut(**preferences.current()),
        defaults=RuntimeSettingsOut(**preferences.defaults()),
        ingestion=IngestionSettingsOut(
            embedding_model=settings.embedding_model,
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
            max_upload_mb=settings.max_upload_size_mb,
            ocr_available=ocr.available(),
            max_ocr_pages=settings.max_ocr_pages,
        ),
    )


@router.get("/settings", response_model=SettingsOut)
def get_settings() -> SettingsOut:
    return _settings()


@router.patch("/settings", response_model=SettingsOut)
@limiter.limit("30/minute")
def change_settings(request: Request, body: preferences.RuntimeSettings, admin: AdminUser) -> SettingsOut:
    """Change how answers are found, for everyone. Only the fields sent change; they apply at once."""
    preferences.update(body)
    audit.record(
        "settings.changed", user_id=admin["id"], detail={"fields": sorted(body.model_dump(exclude_none=True))}
    )
    return _settings()


@router.post("/settings/reset", response_model=SettingsOut)
@limiter.limit("10/minute")
def reset_settings(request: Request, admin: AdminUser) -> SettingsOut:
    preferences.reset()
    audit.record("settings.reset", user_id=admin["id"])
    return _settings()


def _provider_out(p: str, admin: bool) -> ProviderOut:
    """How a provider is set up. Its address and key details are for admins only."""
    ok, reason = llm.provider_status(p)
    cfg = llm.config(p)
    return ProviderOut(
        id=p,
        label=llm.provider_label(p),
        model=cfg.model,
        available=ok,
        reason=reason,
        planned=p in llm.PLANNED,
        has_key=cfg.api_key is not None,
        key_source=cfg.key_source if admin else None,
        key_hint=crypto.hint(cfg.api_key) if cfg.api_key and admin else None,
        base_url=cfg.base_url if admin and p != "groq" else None,
    )


def _models(user: dict | None = None) -> ModelsOut:
    mine = accounts.preferences(user["id"]).get("provider") if user else None
    return ModelsOut(
        active=llm.active_provider(),
        providers=[_provider_out(p, bool(user) and access.is_admin(user)) for p in llm.PROVIDERS],
        mine=mine,
        choosable=settings.people_choose_models,
        answering=preferences.provider_for(user) if user else None,
    )


@router.get("/usage", response_model=UsageOut)
def model_usage(admin: AdminUser) -> UsageOut:
    """Tokens the models used: today, each of the last seven days, and each model. Counts only."""
    return UsageOut(**usage.summary())


@router.get("/models", response_model=ModelsOut)
def list_models(user: CurrentUser) -> ModelsOut:
    return _models(user)


@router.put("/me/model", response_model=ModelsOut)
@limiter.limit("30/minute")
def choose_my_model(request: Request, body: MyModelIn, user: CurrentUser) -> ModelsOut:
    """Choose which of the set-up providers answers you (null: the default). Setting a provider
    up stays with admins, who can also turn choosing off."""
    if body.provider is not None and not settings.people_choose_models:
        raise ForbiddenError("An admin has set one model for everyone.")
    if body.provider is not None:
        ok, reason = llm.provider_status(body.provider)
        if not ok:
            raise ValidationError(reason)
    accounts.set_preference(user["id"], "provider", body.provider)
    return _models(user)


@router.put("/models/active", response_model=ModelsOut)
def set_model(body: SetProviderIn, admin: AdminUser) -> ModelsOut:
    """Switch the model everyone's answers use."""
    ok, reason = llm.provider_status(body.provider)
    if not ok:
        raise ValidationError(reason)
    llm.set_active_provider(body.provider)
    audit.record("provider.activated", user_id=admin["id"], detail={"provider": body.provider})
    return _models(admin)


@router.put("/providers/{provider}", response_model=ModelsOut)
@limiter.limit("10/minute")
def save_provider(request: Request, provider: ProviderId, body: ProviderIn, admin: AdminUser) -> ModelsOut:
    """Test a key, model or address with the provider, then save it. Nothing is saved on failure."""
    llm.save_provider(
        provider,
        api_key=body.api_key,
        model=body.model,
        base_url=body.base_url,
        activate=body.activate,
    )
    # Which fields changed, never their values: the key in particular stays out of the log.
    fields = sorted(k for k in ("api_key", "model", "base_url") if getattr(body, k) is not None)
    audit.record("provider.saved", user_id=admin["id"], detail={"provider": provider, "fields": fields})
    return _models(admin)


@router.delete("/providers/{provider}/key", response_model=ModelsOut)
@limiter.limit("10/minute")
def forget_provider_key(request: Request, provider: ProviderId, admin: AdminUser) -> ModelsOut:
    llm.forget_key(provider)
    audit.record("provider.key_removed", user_id=admin["id"], detail={"provider": provider})
    return _models(admin)


@router.get("/providers/{provider}/models", response_model=ProviderModelsOut)
@limiter.limit("20/minute")
def provider_models(request: Request, provider: ProviderId, admin: AdminUser) -> ProviderModelsOut:
    """The models the provider offers with the saved settings (costs no tokens)."""
    return ProviderModelsOut(models=llm.remote_models(provider))
