"""Security utilities: file validation, sanitization, rate limiting."""
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, UploadFile, status

from app.config import settings


# PDF magic bytes
PDF_MAGIC = b"%PDF-"


def validate_pdf_upload(file: UploadFile, content: bytes) -> None:
    """
    Validate an uploaded PDF. Raises HTTPException on failure.

    Checks:
    - Filename present and reasonable
    - Content-Type is application/pdf
    - Size within limits
    - First bytes match PDF magic number (defense in depth — extension/MIME can be spoofed)
    """
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No filename provided",
        )

    if len(file.filename) > 255:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename too long",
        )

    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PDF files are accepted",
        )

    if file.content_type and file.content_type != "application/pdf":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid content type — must be application/pdf",
        )

    if len(content) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds {settings.max_upload_size_mb}MB limit",
        )

    if len(content) < 100:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File appears to be empty or corrupted",
        )

    if not content.startswith(PDF_MAGIC):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File is not a valid PDF (magic bytes mismatch)",
        )


def sanitize_filename(filename: str) -> str:
    """Return a safe display name for a user-provided filename."""
    if not filename:
        return "document.pdf"
    name = Path(filename).name
    name = re.sub(r"[^\w\s.\-()]", "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name[:255] or "document.pdf"


def generate_safe_storage_path(original_filename: str) -> tuple[Path, str]:
    """
    Generate a UUID-based storage path. Server-side filename is never
    user-controlled — eliminates path traversal entirely.
    """
    safe_display = sanitize_filename(original_filename)
    storage_name = f"{uuid.uuid4().hex}.pdf"
    storage_path = settings.upload_dir / storage_name
    if not str(storage_path.resolve()).startswith(str(settings.upload_dir.resolve())):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid storage path",
        )
    return storage_path, safe_display


def validate_query(query: str) -> str:
    """Validate a chat query. Length-bound, stripped, non-empty."""
    if not query or not query.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query cannot be empty",
        )
    query = query.strip()
    if len(query) > 2000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query too long (max 2000 chars)",
        )
    return query


def validate_session_id(session_id: Optional[str]) -> str:
    """Validate or generate a session ID. 32-char hex only."""
    if not session_id:
        return uuid.uuid4().hex
    if not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session ID format",
        )
    return session_id
