"""Health check endpoint."""
from fastapi import APIRouter

from app.config import settings
from app.models.schemas import HealthResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        environment=settings.environment,
        llm_model=settings.llm_model,
        embedding_model=settings.embedding_model,
    )
