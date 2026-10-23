import io
import socket
import zipfile

import pytest

from app.errors import PayloadTooLargeError, ValidationError
from app.security import (
    clean_query,
    detect_kind,
    sanitize_filename,
    validate_public_url,
)
from tests.builders import make_docx, make_pdf


class TestDetectKind:
    def test_accepts_pdf(self):
        assert detect_kind("report.PDF", make_pdf([["hi"]])) == "pdf"

    def test_accepts_docx(self):
        assert detect_kind("notes.docx", make_docx(["hello"])) == "docx"

    def test_accepts_txt_and_markdown(self):
        assert detect_kind("a.txt", b"plain text content") == "txt"
        assert detect_kind("b.md", "# Title\n\nUnicode \u00e9".encode()) == "md"
        assert detect_kind("c.markdown", b"text") == "md"

    def test_rejects_unknown_extension(self):
        with pytest.raises(ValidationError, match="Unsupported file type"):
            detect_kind("tool.exe", b"MZ" + b"\x00" * 200)

    def test_rejects_pdf_extension_with_wrong_bytes(self):
        with pytest.raises(ValidationError, match="not a valid PDF"):
            detect_kind("fake.pdf", b"<html>" * 50)

    def test_rejects_docx_that_is_not_a_word_file(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("hello.txt", "not word")
        with pytest.raises(ValidationError, match="not a valid Word"):
            detect_kind("fake.docx", buf.getvalue())

    def test_rejects_zip_bomb_docx(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", "<w:document/>")
            zf.writestr("word/big.bin", b"\x00" * (120 * 1024 * 1024))
        with pytest.raises(ValidationError, match="too large when unpacked"):
            detect_kind("bomb.docx", buf.getvalue())

    def test_rejects_binary_text_file(self):
        with pytest.raises(ValidationError, match="UTF-8"):
            detect_kind("data.txt", b"abc\x00def" * 20)

    def test_rejects_non_utf8_text(self):
        with pytest.raises(ValidationError, match="UTF-8"):
            detect_kind("latin.txt", "caf\u00e9".encode("latin-1") * 20)

    def test_rejects_empty_file(self):
        with pytest.raises(ValidationError, match="empty"):
            detect_kind("empty.txt", b"   ")

    def test_rejects_oversized_file(self, app_env):
        too_big = b"a" * (app_env.max_upload_bytes + 1)
        with pytest.raises(PayloadTooLargeError):
            detect_kind("big.txt", too_big)


class TestSanitizeFilename:
    def test_strips_directories(self):
        assert sanitize_filename("../../etc/passwd.pdf") == "passwd.pdf"
        assert sanitize_filename("C:\\Users\\x\\secret.pdf") == "secret.pdf"

    def test_replaces_unsafe_characters(self):
        assert sanitize_filename('a<b>"c".pdf') == "a_b__c_.pdf"

    def test_falls_back_when_empty(self):
        assert sanitize_filename("") == "document"


class TestCleanQuery:
    def test_strips_and_returns(self):
        assert clean_query("  what is this?  ") == "what is this?"

    def test_rejects_blank(self):
        with pytest.raises(ValidationError):
            clean_query("   ")

    def test_rejects_too_long(self):
        with pytest.raises(ValidationError):
            clean_query("x" * 2001)


class TestValidatePublicUrl:
    @pytest.fixture(autouse=True)
    def fake_dns(self, monkeypatch):
        table = {
            "example.com": "93.184.215.14",
            "internal.test": "10.0.0.5",
            "metadata.test": "169.254.169.254",
        }

        def fake_getaddrinfo(host, port, *args, **kwargs):
            if host in table:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], port))]
            raise socket.gaierror("not found")

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    def test_accepts_public_https(self):
        assert validate_public_url("https://example.com/page?a=1") == "https://example.com/page?a=1"

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://example.com/x",
            "javascript:alert(1)",
            "https://user:pass@example.com/",
            "http://127.0.0.1:8000/api/health",
            "http://localhost/",
            "http://[::1]/",
            "http://internal.test/",
            "http://metadata.test/latest/meta-data",
            "http://10.1.2.3/",
            "https://no-such-host.invalid/",
            "not a url",
            "https://example.com/a\nb",
        ],
    )
    def test_rejects_unsafe_or_invalid(self, url):
        with pytest.raises(ValidationError):
            validate_public_url(url)
