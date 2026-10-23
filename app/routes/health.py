"""Health check and language-model selection."""

from fastapi import APIRouter

from app import __version__
from app.config import settings
from app.errors import ValidationError
from app.models.schemas import HealthOut, LLMInfo, ModelsOut, ProviderOut, SetProviderIn
from app.rag import llm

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


def _models() -> ModelsOut:
    providers = []
    for p in llm.PROVIDERS:
        ok, reason = llm.provider_status(p)
        providers.append(
            ProviderOut(
                id=p,
                label=llm.provider_label(p),
                model=llm.provider_model(p),
                available=ok,
                reason=reason,
            )
        )
    return ModelsOut(active=llm.active_provider(), providers=providers)


@router.get("/models", response_model=ModelsOut)
def list_models() -> ModelsOut:
    return _models()


@router.put("/models/active", response_model=ModelsOut)
def set_model(body: SetProviderIn) -> ModelsOut:
    ok, reason = llm.provider_status(body.provider)
    if not ok:
        raise ValidationError(reason)
    llm.set_active_provider(body.provider)
    return _models()
