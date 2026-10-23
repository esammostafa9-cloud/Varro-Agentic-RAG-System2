"""Input validation: uploaded files, URLs, queries and filenames.

Every check here works on the actual bytes or resolved addresses, never on what the client
claims (file extension, MIME type or hostname alone).
"""

import io
import ipaddress
import re
import socket
import zipfile
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from app.config import settings
from app.errors import PayloadTooLargeError, ValidationError

MAX_QUERY_CHARS = 2000
ID_PATTERN = r"^[a-f0-9]{32}$"

EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
}
ACCEPTED_EXTENSIONS = sorted(EXTENSIONS)

PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"
MAX_DOCX_UNPACKED_BYTES = 100 * 1024 * 1024
MAX_DOCX_ENTRIES = 5000


def _extension(filename: str) -> str:
    name = sanitize_filename(filename).lower()
    for ext in sorted(EXTENSIONS, key=len, reverse=True):
        if name.endswith(ext):
            return ext
    return ""


def detect_kind(filename: str, data: bytes) -> str:
    """Validate an upload and return its kind: 'pdf', 'docx', 'txt' or 'md'."""
    ext = _extension(filename)
    if not ext:
        raise ValidationError(f"Unsupported file type. Upload one of: {', '.join(ACCEPTED_EXTENSIONS)}")
    if len(data) > settings.max_upload_bytes:
        raise PayloadTooLargeError(f"File exceeds the {settings.max_upload_size_mb} MB limit")
    if not data.strip():
        raise ValidationError("The file is empty")

    kind = EXTENSIONS[ext]
    if kind == "pdf":
        if not data.startswith(PDF_MAGIC):
            raise ValidationError("This file is not a valid PDF")
    elif kind == "docx":
        _validate_docx(data)
    else:
        _validate_text(data)
    return kind


def _validate_docx(data: bytes) -> None:
    if not data.startswith(ZIP_MAGIC):
        raise ValidationError("This file is not a valid Word document (.docx)")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise ValidationError("This Word document is too large when unpacked")
            if sum(i.file_size for i in infos) > MAX_DOCX_UNPACKED_BYTES:
                raise ValidationError("This Word document is too large when unpacked")
            if "word/document.xml" not in zf.namelist():
                raise ValidationError("This file is not a valid Word document (.docx)")
    except zipfile.BadZipFile as exc:
        raise ValidationError("This file is not a valid Word document (.docx)") from exc


def _validate_text(data: bytes) -> None:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("Text files must be UTF-8 encoded") from exc
    if "\x00" in text:
        raise ValidationError("Text files must be UTF-8 encoded (this one looks binary)")


def sanitize_filename(filename: str) -> str:
    """A safe display name. Drops any directory part (Windows or POSIX) and odd characters."""
    if not filename:
        return "document"
    name = PureWindowsPath(PurePosixPath(filename).name).name
    name = re.sub(r"[^\w\s.\-()\[\]]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:200] or "document"


def clean_query(query: str) -> str:
    query = (query or "").strip()
    if not query:
        raise ValidationError("Question cannot be empty")
    if len(query) > MAX_QUERY_CHARS:
        raise ValidationError(f"Question is too long (max {MAX_QUERY_CHARS} characters)")
    return query


def validate_public_url(url: str) -> str:
    """Allow only http(s) URLs whose host resolves exclusively to public internet addresses.

    Blocks file://, credentials in URLs, localhost, private ranges and cloud metadata
    addresses (SSRF). Re-run this for every redirect hop.
    """
    return resolve_public_url(url)[0]


def resolve_public_url(url: str) -> tuple[str, str]:
    """Validate like `validate_public_url` and return (url, checked IP address).

    Connect to that IP rather than the host name: a second DNS lookup could return a private
    address (DNS rebinding).
    """
    url = (url or "").strip()
    if not url.isprintable():
        raise ValidationError("That doesn't look like a valid web address")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ValidationError("That doesn't look like a valid web address") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationError("Only http:// and https:// web addresses are supported")
    if parts.username or parts.password:
        raise ValidationError("Web addresses with a username or password are not allowed")

    host = parts.hostname
    port = port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        raise ValidationError(f"Could not find the website {host}") from exc

    addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    for ip in addresses:
        if not ip.is_global or ip.is_multicast:
            raise ValidationError("That address points to a private or local network, which is not allowed")
    if not addresses:
        raise ValidationError(f"Could not find the website {host}")
    return url, str(addresses[0])
