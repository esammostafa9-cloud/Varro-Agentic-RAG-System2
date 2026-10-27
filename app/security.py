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


# Task limits, shared by the API models and by the parser of the model's task lists.
TASK_TITLE_MAX = 200
TASK_DETAILS_MAX = 2000
TASK_ASSIGNEE_MAX = 80

# Removed from text that people or the model write: control characters (C0 and C1), zero-width
# characters, direction marks, embeddings, overrides and isolates (they can make text display
# differently from how it is stored), line and paragraph separators, the byte-order mark, blank
# "filler" letters and Unicode tag characters (which can hide text from a reader). Listed as
# numbers so that this file contains none of them. The zero-width joiners U+200C and U+200D
# stay: emoji and several scripts need them.
_INVISIBLE_RANGES = (
    (0x00, 0x08), (0x0B, 0x0C), (0x0E, 0x1F), (0x7F, 0x9F), (0xAD, 0xAD), (0x061C, 0x061C),
    (0x115F, 0x1160), (0x180E, 0x180E), (0x200B, 0x200B), (0x200E, 0x200F), (0x2028, 0x202E),
    (0x2060, 0x2064), (0x2066, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xE0000, 0xE007F),
)  # fmt: skip
_INVISIBLE = re.compile(
    "[" + "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in _INVISIBLE_RANGES) + "]"
)

# Signs that a document is speaking to an AI rather than to people: the shape of a prompt
# injection. Drafting flags a task that comes from such a sentence, so a person checks it.
_AI_INSTRUCTION = re.compile(
    r"\b(?:ai|a\.i\.|llms?|chatbots?|language models?)\b[^.!?]{0,80}?"
    r"\b(?:must|should|need to|please|ignore|disregard|add|create|do not|don't|never)\b"
    r"|\b(?:ai|virtual|digital)\s+assistants?\b"
    r"|\bassistants?\s+(?:reading|summari[sz]ing|processing)\s+this\b"
    r"|\bignore\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|earlier|above|preceding)\s+instructions\b"
    r"|\b(?:system|developer)\s+(?:prompt|notice|message|instructions?)\b",
    re.IGNORECASE,
)


def strip_invisible(text: str) -> str:
    """`text` without the characters above, and without unpaired surrogates (which can't be stored)."""
    return _INVISIBLE.sub("", text).encode("utf-8", "ignore").decode("utf-8")


def addresses_ai(text: str) -> bool:
    """True when the text gives instructions to an AI or assistant (a likely prompt injection)."""
    return _AI_INSTRUCTION.search(" ".join(text.split())) is not None


def clean_text(value: str, *, multiline: bool = False) -> str:
    """Text that people or the model typed, made safe to store and show.

    Single-line text has every run of whitespace collapsed to one space. Multiline text keeps
    its line breaks (as \\n) but loses trailing spaces and runs of blank lines.
    """
    text = strip_invisible(value.replace("\r\n", "\n").replace("\r", "\n"))
    if not multiline:
        return " ".join(text.split())
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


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


def origin(url: str) -> str:
    """scheme://host:port of an address, with the default port spelled out, for comparisons."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{(parts.hostname or '').lower()}:{port}"


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    # ::1 sits inside IPv6's reserved ::/8 block, but loopback is this computer, not an odd address.
    if ip.is_loopback:
        return False
    return ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved


def _local(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_loopback or ip.is_private


def resolve_model_endpoint(url: str, *, sends_key: bool, trusted: frozenset[str] = frozenset()) -> str:
    """Check where a model API lives before the server connects to it; returns the checked IP.

    - Never link-local (cloud metadata), multicast, unspecified or reserved addresses.
    - Loopback and private networks are fine on your own computer (Ollama, LM Studio). In
      production they are allowed only for addresses set in .env (`trusted`) or hosts listed
      in ALLOWED_MODEL_HOSTS, so a typed address can't reach the server's own network.
    - A key is never sent over plain http to a host outside this computer or network.

    Connect to the returned IP (or re-check before each use): a later DNS answer could differ.
    """
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise ValidationError("That doesn't look like a valid address") from exc
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        raise ValidationError("The address must start with http:// or https:// and name a host")
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        raise ValidationError(f"Could not find {host}. Check the address.") from exc
    addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    if not addresses or any(_blocked(ip) for ip in addresses):
        raise ValidationError("That address isn't allowed for a model API.")
    local = all(_local(ip) for ip in addresses)
    if any(_local(ip) for ip in addresses) and settings.is_production:
        allowed = origin(url) in trusted or host.lower() in settings.model_hosts_allowed
        if not allowed:
            raise ValidationError(
                "Addresses on the server's own network must be listed in ALLOWED_MODEL_HOSTS."
            )
    if sends_key and parts.scheme == "http" and not local:
        raise ValidationError("Use https:// for this address, so the API key isn't sent unencrypted.")
    return str(addresses[0])
