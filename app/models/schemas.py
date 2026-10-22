"""Pydantic models for request/response validation."""
from typing import List, Optional
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    session_id: Optional[str] = Field(None, pattern=r"^[a-f0-9]{32}$")


class SourceSnippet(BaseModel):
    document: str
    page: Optional[int] = None
    snippet: str
    score: Optional[float] = None


class ChatResponse(BaseModel):
    answer: str
    sources: List[SourceSnippet]
    session_id: str


class UploadResponse(BaseModel):
    success: bool
    document_id: str
    filename: str
    chunks: int
    message: str


class HealthResponse(BaseModel):
    status: str
    environment: str
    llm_model: str
    embedding_model: str


class ErrorResponse(BaseModel):
    detail: str
