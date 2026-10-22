"""Fetch a public web page safely and reduce it to readable text."""

from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from app.errors import ValidationError
from app.security import validate_public_url

MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
USER_AGENT = "SentinelRAG/2.0 (+local document assistant)"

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


def fetch_page(url: str) -> FetchedPage:
    """Download a page, re-checking every redirect hop against private-network rules."""
    current = validate_public_url(url)
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            with client.stream("GET", current) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise ValidationError("The website sent an invalid redirect")
                    current = validate_public_url(urljoin(current, location))
                    continue
                if resp.status_code >= 400:
                    raise ValidationError(f"The website returned an error ({resp.status_code})")
                content_type = resp.headers.get("content-type", "").lower()
                if not content_type.startswith(("text/html", "text/plain", "application/xhtml")):
                    raise ValidationError("Only web pages (HTML or plain text) can be added from a link")
                body = bytearray()
                for piece in resp.iter_bytes():
                    body += piece
                    if len(body) > MAX_BYTES:
                        raise ValidationError("That page is too large to add (over 5 MB)")
                raw = bytes(body).decode(resp.encoding or "utf-8", errors="replace")
                if content_type.startswith("text/plain"):
                    title, text = "", raw.strip()
                else:
                    title, text = html_to_text(raw)
                if len(text) < 20:
                    raise ValidationError("No readable text was found on that page")
                return FetchedPage(url=current, title=title, text=text)
    raise ValidationError("The website redirected too many times")
