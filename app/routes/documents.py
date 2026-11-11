"""Document endpoints: upload, add from URL, list, view, delete."""

from typing import Annotated

from fastapi import APIRouter, File, Path, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from app.config import settings
from app.errors import ForbiddenError, PayloadTooLargeError
from app.limiter import limiter
from app.models.schemas import (
    ChunkOut,
    DocumentList,
    DocumentOut,
    DocumentProgressList,
    DocumentUsageList,
    GraphOut,
    UrlIn,
)
from app.routes.deps import CurrentUser, DocumentIdPath, WorkspaceId, WritableDocumentId, WritableWorkspaceId
from app.services import access, audit, documents, graph, summaries

router = APIRouter()

PageNumber = Annotated[int, Path(ge=1, le=100000)]
ChunkIndex = Annotated[int, Path(ge=0, le=1000000)]
_READ_BLOCK = 1024 * 1024


def _read_limited(file: UploadFile) -> bytes:
    """Read an upload without ever holding more than the size limit in memory."""
    buf = bytearray()
    while block := file.file.read(_READ_BLOCK):
        buf += block
        if len(buf) > settings.max_upload_bytes:
            raise PayloadTooLargeError(f"File exceeds the {settings.max_upload_size_mb} MB limit")
    return bytes(buf)


def _record(action: str, user: dict, doc: dict) -> None:
    detail = {"filename": doc["filename"], "workspace": doc["workspace_id"]}
    audit.record(action, user_id=user["id"], target_type="document", target_id=doc["id"], detail=detail)


@router.get("/workspaces/{workspace_id}/documents", response_model=DocumentList)
def list_documents(workspace_id: WorkspaceId, user: CurrentUser) -> DocumentList:
    """Each says whether the person asking may remove it (managers, or whoever added it)."""
    manager = access.has_role(user, workspace_id, "manager")
    return DocumentList(
        documents=[
            {**d, "can_remove": documents.may_remove(user, d, manager=manager)}
            for d in documents.list_documents(workspace_id)
        ]
    )


@router.get("/workspaces/{workspace_id}/documents/progress", response_model=DocumentProgressList)
def documents_progress(workspace_id: WorkspaceId) -> DocumentProgressList:
    """Only the documents being read or summarised, for the page to poll."""
    return DocumentProgressList(documents=documents.progress(workspace_id))


@router.get("/workspaces/{workspace_id}/document-usage", response_model=DocumentUsageList)
def document_usage(workspace_id: WorkspaceId) -> DocumentUsageList:
    return DocumentUsageList(documents=documents.usage(workspace_id))


@router.get("/workspaces/{workspace_id}/graph", response_model=GraphOut)
@limiter.limit("30/minute")
def workspace_graph(request: Request, workspace_id: WorkspaceId, user: CurrentUser) -> GraphOut:
    """Documents, your conversations and the tasks, and how they link (no model call)."""
    return GraphOut(**graph.build(workspace_id, user["id"]))


@router.post(
    "/workspaces/{workspace_id}/documents",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("300/minute")  # adding a folder of files; each is size-checked and queued
def upload_document(
    request: Request,
    workspace_id: WritableWorkspaceId,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> DocumentOut:
    """Checked at once (type, size, already here), then read in the background: poll the
    document list for its status."""
    data = _read_limited(file)
    doc = documents.add_upload(workspace_id, file.filename or "document", data, created_by=user["id"])
    _record("document.added", user, doc)
    return DocumentOut(**doc)


@router.post(
    "/workspaces/{workspace_id}/documents/url",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("30/minute")
def add_url(
    request: Request,
    workspace_id: WritableWorkspaceId,
    body: UrlIn,
    user: CurrentUser,
) -> DocumentOut:
    doc = documents.add_url(workspace_id, body.url, created_by=user["id"])
    _record("document.added", user, doc)
    return DocumentOut(**doc)


@router.post(
    "/documents/{document_id}/version", response_model=DocumentOut, status_code=status.HTTP_201_CREATED
)
@limiter.limit("10/minute")
def add_version(
    request: Request, document_id: WritableDocumentId, user: CurrentUser, file: UploadFile = File(...)
) -> DocumentOut:
    """A new version of a document (managers, or whoever added it). Once read, it replaces the
    old one, and the tasks citing it are checked: changed passages are flagged on them."""
    if not documents.may_remove(user, documents.get_document(document_id)):
        raise ForbiddenError("Only a manager, or whoever added it, can replace this document.")
    data = _read_limited(file)
    old = documents.get_document(document_id)
    doc = documents.add_version(document_id, file.filename or "document", data, user)
    audit.record(
        "document.versioned",
        user_id=user["id"],
        target_type="document",
        target_id=doc["id"],
        detail={"filename": doc["filename"], "name": old["filename"], "workspace": doc["workspace_id"]},
    )
    return DocumentOut(**doc)


@router.post("/documents/{document_id}/retry", response_model=DocumentOut)
@limiter.limit("20/minute")
def retry_document(request: Request, document_id: WritableDocumentId, user: CurrentUser) -> DocumentOut:
    """Read a document that failed again."""
    doc = documents.retry(document_id)
    _record("document.retried", user, doc)
    return DocumentOut(**doc)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: WritableDocumentId, user: CurrentUser) -> Response:
    doc = documents.get_document(document_id)
    if not documents.may_remove(user, doc):
        raise ForbiddenError("Only a manager, or whoever added it, can remove this document.")
    documents.delete_document(document_id)
    _record("document.removed", user, doc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/documents/{document_id}/summary", response_model=DocumentOut)
@limiter.limit("20/minute")
def regenerate_summary(request: Request, document_id: WritableDocumentId) -> DocumentOut:
    documents.ensure_ready(document_id)
    return DocumentOut(**summaries.summarize_document(document_id))


@router.get("/documents/{document_id}/file")
def get_file(document_id: DocumentIdPath) -> FileResponse:
    """The stored original, always as a download: uploaded files never render on the app's origin."""
    path, media_type, filename = documents.file_for_download(document_id)
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        content_disposition_type="attachment",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/documents/{document_id}/pages/{page}/image")
@limiter.limit("240/minute")  # rendering holds the PDF lock: one person can't hog it
def get_page_image(request: Request, document_id: DocumentIdPath, page: PageNumber) -> Response:
    png = documents.page_image(document_id, page)
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/documents/{document_id}/chunks/{index}", response_model=ChunkOut)
def get_chunk(document_id: DocumentIdPath, index: ChunkIndex) -> ChunkOut:
    return ChunkOut(**documents.chunk_detail(document_id, index))
