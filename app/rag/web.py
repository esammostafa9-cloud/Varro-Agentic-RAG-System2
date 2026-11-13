"""Fetch a public web page safely and reduce it to readable text."""

import time
import zlib
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from app.errors import ValidationError
from app.security import resolve_public_url

MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
DEADLINE_SECONDS = 30.0  # for the whole fetch, redirects included
USER_AGENT = "VarroRAG/2.0 (+local document assistant)"

_SKIP = {
    "script",
    "style",
    "noscript",
    "svg",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "iframe",
    "template",
}
_BLOCK = {
    "p",
    "div",
    "section",
    "article",
    "main",
    "br",
    "li",
    "ul",
    "ol",
    "table",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "pre",
    "blockquote",
    "hr",
}


@dataclass(frozen=True)
class FetchedPage:
    url: str
    title: str
    text: str


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, text) with scripts, styles and page chrome removed."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    title = " ".join("".join(parser.title_parts).split())
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    text = "\n".join(line for line in lines if line)
    return title, text


def _pinned_request(client: httpx.Client, url: str, ip: str) -> httpx.Request:
    """A GET for `url` that connects to the already-checked `ip`, not to a fresh DNS answer.

    The Host header and TLS server name (SNI) keep the real host name, so virtual hosting and
    certificate checks work exactly as they would for the name.
    """
    target = httpx.URL(url)
    headers = {"Host": target.netloc.decode("ascii")}
    extensions = {"sni_hostname": target.raw_host.decode("ascii")} if target.scheme == "https" else {}
    return client.build_request("GET", target.copy_with(host=ip), headers=headers, extensions=extensions)


def fetch_page(url: str) -> FetchedPage:
    """Download a page, re-checking every redirect hop against private-network rules."""
    try:
        return _fetch(url)
    except (httpx.HTTPError, httpx.InvalidURL, zlib.error) as exc:  # zlib: a corrupt compressed body
        raise ValidationError("Could not load that page. Check the address and try again.") from exc


def _fetch(url: str) -> FetchedPage:
    deadline = time.monotonic() + DEADLINE_SECONDS
    current, ip = resolve_public_url(url)
    # trust_env=False: a proxy set in the environment would fetch on the app's behalf, past the
    # address checks above.
    with httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        trust_env=False,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            resp = client.send(_pinned_request(client, current, ip), stream=True)
            try:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise ValidationError("The website sent an invalid redirect")
                    current, ip = resolve_public_url(urljoin(current, location))
                    continue
                return _read_page(resp, current, deadline)
            finally:
                resp.close()
    raise ValidationError("The website redirected too many times")


def _bounded_body(resp: httpx.Response, deadline: float) -> bytes:
    """The page's bytes, never more than MAX_BYTES once unpacked. A compressed page is unpacked
    here, a bounded piece at a time: a small "gzip bomb" can't fill memory before the size check."""
    if resp.is_stream_consumed:  # already read in full (a response built in memory, as in tests)
        if len(resp.content) > MAX_BYTES:
            raise ValidationError("That page is too large to add (over 5 MB)")
        if time.monotonic() >= deadline:
            raise ValidationError("That page took too long to download")
        return resp.content
    encoding = resp.headers.get("content-encoding", "identity").strip().lower()
    if encoding in ("gzip", "x-gzip", "deflate"):
        # wbits 47 reads gzip or zlib headers alike.
        unpack = zlib.decompressobj(47 if encoding != "deflate" else zlib.MAX_WBITS)
    elif encoding not in ("", "identity"):
        raise ValidationError("That page is compressed in a way that isn't supported")
    else:
        unpack = None
    body = bytearray()
    for piece in resp.iter_raw():
        if unpack is None:
            body += piece
        else:
            data = piece
            while data:
                room = MAX_BYTES + 1 - len(body)
                body += unpack.decompress(data, room)
                data = unpack.unconsumed_tail
                if len(body) > MAX_BYTES:
                    break
        if len(body) > MAX_BYTES:
            raise ValidationError("That page is too large to add (over 5 MB)")
        # The read timeout is per chunk, so a server could otherwise drip bytes for ever.
        if time.monotonic() >= deadline:
            raise ValidationError("That page took too long to download")
    return bytes(body)


def _read_page(resp: httpx.Response, url: str, deadline: float) -> FetchedPage:
    if resp.status_code >= 400:
        raise ValidationError(f"The website returned an error ({resp.status_code})")
    content_type = resp.headers.get("content-type", "").lower()
    if not content_type.startswith(("text/html", "text/plain", "application/xhtml")):
        raise ValidationError("Only web pages (HTML or plain text) can be added from a link")
    raw = _bounded_body(resp, deadline).decode(resp.encoding or "utf-8", errors="replace")
    if content_type.startswith("text/plain"):
        title, text = "", raw.strip()
    else:
        title, text = html_to_text(raw)
    if len(text) < 20:
        raise ValidationError("No readable text was found on that page")
    return FetchedPage(url=url, title=title, text=text)
