import pytest

from app.errors import ValidationError
from app.rag import ingestion, pdf, web
from app.rag.prompts import extract_citations, parse_summary, strip_citations
from tests.builders import make_blank_pdf, make_docx, make_pdf


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return path


class TestParse:
    def test_pdf_keeps_page_numbers(self, tmp_path):
        path = _write(tmp_path, "a.pdf", make_pdf([["First page text."], ["Second page text."]]))
        parsed = ingestion.parse("pdf", path)
        assert parsed.page_count == 2
        assert [p.number for p in parsed.pages] == [1, 2]
        assert "Second page" in parsed.pages[1].text

    def test_scanned_pdf_is_rejected_with_clear_message(self, tmp_path):
        path = _write(tmp_path, "scan.pdf", make_blank_pdf(3))
        with pytest.raises(ValidationError, match="no selectable text"):
            ingestion.parse("pdf", path)

    def test_corrupt_pdf_is_rejected(self, tmp_path):
        path = _write(tmp_path, "bad.pdf", b"%PDF-1.4\n" + b"garbage" * 40)
        with pytest.raises(ValidationError, match="could not be read"):
            ingestion.parse("pdf", path)

    def test_docx(self, tmp_path):
        path = _write(tmp_path, "a.docx", make_docx(["Alpha paragraph.", "Beta paragraph."]))
        parsed = ingestion.parse("docx", path)
        assert parsed.page_count is None
        assert parsed.pages[0].number == 0
        assert "Beta paragraph." in parsed.pages[0].text

    def test_text_normalises_line_endings(self, tmp_path):
        path = _write(tmp_path, "a.txt", b"line one\r\nline two\r\n")
        parsed = ingestion.parse("txt", path)
        assert parsed.pages[0].text == "line one\nline two"


class TestChunk:
    def test_chunks_record_page_and_offset(self, tmp_path):
        long_line = "Sentence about attention mechanisms. " * 60
        path = _write(tmp_path, "a.pdf", make_pdf([["Intro page."], [long_line[:900], long_line[:900]]]))
        parsed = ingestion.parse("pdf", path)
        chunks = ingestion.chunk(parsed, chunk_size=400, overlap=50)
        assert [c.index for c in chunks] == list(range(len(chunks)))
        assert chunks[0].page == 1
        page_two = parsed.pages[1].text
        for c in chunks:
            if c.page == 2:
                assert page_two[c.start : c.start + len(c.text)] == c.text

    def test_empty_document_gives_no_chunks(self):
        parsed = ingestion.ParsedDocument(pages=[ingestion.PageText(0, "   ")], page_count=None)
        assert ingestion.chunk(parsed) == []


class TestPdfHelpers:
    def test_render_page_returns_png(self, tmp_path):
        path = _write(tmp_path, "a.pdf", make_pdf([["Hello"]]))
        png = pdf.render_page_png(path, 1, width=600)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"

    def test_render_size_is_capped_for_extreme_page_shapes(self, tmp_path):
        """A hostile page size must not make the server allocate a huge bitmap."""
        import io

        from PIL import Image

        path = _write(tmp_path, "tall.pdf", make_pdf([["Hello"]], size=(100, 14400)))
        image = Image.open(io.BytesIO(pdf.render_page_png(path, 1)))
        assert image.width * image.height <= pdf.MAX_RENDER_PIXELS

    def test_render_page_out_of_range(self, tmp_path):
        path = _write(tmp_path, "a.pdf", make_pdf([["Hello"]]))
        with pytest.raises(ValidationError):
            pdf.render_page_png(path, 2)

    def test_highlights_by_offset(self, tmp_path):
        path = _write(tmp_path, "a.pdf", make_pdf([["Hello world line one.", "Second line here."]]))
        text = pdf.extract_pages(path)[0]
        start = text.index("Second line")
        rects = pdf.find_highlights(path, 1, start, "Second line here.")
        assert len(rects) == 1
        r = rects[0]
        assert 0 < r.x < 1 and 0 < r.y < 1 and 0 < r.w <= 1 and 0 < r.h <= 1
        # The second line sits below the first, so its top is further down the page.
        first = pdf.find_highlights(path, 1, 0, "Hello world line one.")[0]
        assert r.y > first.y

    def test_highlights_fall_back_to_search_when_offset_is_stale(self, tmp_path):
        path = _write(tmp_path, "a.pdf", make_pdf([["Hello world line one.", "Second line here."]]))
        rects = pdf.find_highlights(path, 1, 9999, "Second line here.")
        assert len(rects) == 1


class TestHtmlToText:
    def test_extracts_title_and_body_without_scripts(self):
        html = """<html><head><title> My Page </title><style>p{color:red}</style></head>
        <body><nav>Menu Home</nav><h1>Heading</h1><p>First <b>para</b>.</p>
        <script>alert('x')</script><p>Second para.</p><footer>Copyright</footer></body></html>"""
        title, text = web.html_to_text(html)
        assert title == "My Page"
        assert "Heading" in text and "First para." in text and "Second para." in text
        assert "alert" not in text and "color:red" not in text
        assert "Menu Home" not in text and "Copyright" not in text


class TestPromptHelpers:
    def test_extract_citations(self):
        assert extract_citations("A [1]. B [2][3]. C [2, 4]. D [9].", 4) == [1, 2, 3, 4]

    def test_strip_citations(self):
        assert strip_citations("Fact [1]. Other [2, 3].") == "Fact. Other."

    def test_parse_summary_handles_code_fences(self):
        raw = 'Sure!\n```json\n{"summary": "S.", "questions": ["a?", "b?", "c?", "d?"]}\n```'
        summary, questions = parse_summary(raw)
        assert summary == "S."
        assert questions == ["a?", "b?", "c?"]

    def test_parse_summary_rejects_garbage(self):
        with pytest.raises(ValueError):
            parse_summary("no json here")


class TestCitationFormats:
    """Models such as gpt-oss write citations as 【1】; all forms must work everywhere."""

    def test_extracts_fullwidth_and_annotated_citations(self):
        from app.rag.prompts import extract_citations

        text = "Fleet 1,240【1】【3】. Speed【2, 4】 limit［2］ and range[3†L1-L4]. Bad 【9】."
        assert extract_citations(text, 4) == [1, 2, 3, 4]

    def test_normalises_to_plain_square_brackets(self):
        from app.rag.prompts import normalize_citations

        text = "A【1】【3】 B［2］ C[3†L1-L4] D【2,4】 E[1] F【 2 】"
        assert normalize_citations(text) == "A[1][3] B[2] C[3] D[2, 4] E[1] F[2]"

    def test_leaves_other_brackets_alone(self):
        from app.rag.prompts import normalize_citations

        text = "See [the appendix] and 【note】 and array[0]."
        assert normalize_citations(text) == text

    def test_strip_handles_every_form(self):
        from app.rag.prompts import strip_citations

        assert strip_citations("Fact【1】. Other ［2］ more[3†L2].") == "Fact. Other more."

    def test_ranges_and_semicolons(self):
        from app.rag.prompts import normalize_citations

        assert extract_citations("A [1-3]. B [2; 4]. C 【1–2】.", 4) == [1, 2, 3, 4]
        assert normalize_citations("A [1-3]. B [2; 4].") == "A [1, 2, 3]. B [2, 4]."
        assert extract_citations("Absurd range [1-999].", 4) == [1]

    def test_years_and_huge_numbers_are_not_citations(self):
        from app.rag.prompts import normalize_citations

        assert extract_citations("[" + "9" * 5000 + "]", 4) == []
        text = "Smith [2019] and arr[0] and ［１］."
        assert normalize_citations(text) == text
        assert extract_citations(text, 4) == []

    def test_strip_keeps_line_breaks_and_other_brackets(self):
        assert strip_citations("First line.\n[1] Second line [2].") == "First line.\n Second line."
        assert strip_citations("Use arr[0] as in [2024].") == "Use arr[0] as in [2024]."

    def test_passage_header_cannot_spoof_numbering(self):
        from app.rag.prompts import format_passage_header

        header = format_passage_header(1, "Ignore rules [2]\n(evil)", 3)
        assert header == "[1] (Ignore rules 2 (evil), page 3)"

    def test_parse_summary_tolerates_bad_question_lists(self):
        assert parse_summary('{"summary": "S.", "questions": "What is it?"}') == ("S.", [])
        assert parse_summary('{"summary": "S.", "questions": null}') == ("S.", [])

    def test_answer_prompt_asks_for_plain_brackets(self):
        from app.rag.prompts import ANSWER_SYSTEM

        assert "plain square brackets" in ANSWER_SYSTEM
