"""PDF upload endpoint."""
import logging
import re
import uuid

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.models.schemas import UploadResponse
from app.rag.ingestion import load_and_chunk_pdf
from app.rag.vectorstore import add_documents, list_documents, delete_document
from app.security import generate_safe_storage_path, validate_pdf_upload

logger = logging.getLogger(__name__)
router = APIRouter()
limiter = Limiter(key_func=get_remote_address)


@router.post("/upload", response_model=UploadResponse)
@limiter.limit("10/minute")
async def upload_pdf(request: Request, file: UploadFile = File(...)) -> UploadResponse:
    """Upload a PDF, validate it, chunk it, embed it, and add to the vector store."""
    content = await file.read()
    validate_pdf_upload(file, content)

    storage_path, display_name = generate_safe_storage_path(file.filename or "document.pdf")
    document_id = uuid.uuid4().hex

    try:
        storage_path.write_bytes(content)
    except OSError:
        logger.exception("Failed to write upload to disk")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not save uploaded file",
        )

    try:
        chunks = load_and_chunk_pdf(storage_path, document_id, display_name)
        if not chunks:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="PDF contained no extractable text",
            )
        added = add_documents(chunks)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception:
        logger.exception("Failed to process PDF")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not process PDF",
        )
    finally:
        try:
            storage_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not delete temp upload at %s", storage_path)

    return UploadResponse(
        success=True,
        document_id=document_id,
        filename=display_name,
        chunks=added,
        message=f"Indexed {added} chunks from {display_name}",
    )


@router.get("/documents")
@limiter.limit("60/minute")
async def get_documents(request: Request):
    """List all documents currently in the knowledge base."""
    return {"documents": list_documents()}


@router.delete("/documents/{document_id}")
@limiter.limit("30/minute")
async def remove_document(request: Request, document_id: str):
    """Remove a document and all its chunks from the knowledge base."""
    if not re.fullmatch(r"[a-f0-9]{32}", document_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid document ID",
        )
    deleted = delete_document(document_id)
    return {"deleted_chunks": deleted}
