"""Document parsers (ADR-009) — unit tests.

Each format is round-tripped: build a minimal real file in memory with its
library, then assert ``parse_document`` extracts the text back. Dispatch errors
(unsupported extension, missing optional dep) are covered directly.
"""

from __future__ import annotations

from io import BytesIO

import pytest

from pesto_core.document import parsers
from pesto_core.document.parsers import (
    MissingDependencyError,
    UnsupportedDocumentError,
    parse_document,
)


def test_plain_text_is_decoded():
    assert parse_document("notes.txt", b"hello world") == "hello world"


def test_markdown_is_decoded():
    assert parse_document("readme.md", b"# Title\n\nbody") == "# Title\n\nbody"


def test_unsupported_extension_raises():
    with pytest.raises(UnsupportedDocumentError):
        parse_document("data.xyz", b"...")


def test_pdf_round_trip():
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    # pypdf can't easily lay out text; assert the parser runs and returns a str
    # over a real PDF byte stream (text extraction of a blank page is "").
    buf = BytesIO()
    writer.write(buf)
    out = parse_document("doc.pdf", buf.getvalue())
    assert isinstance(out, str)


def test_docx_round_trip():
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("First paragraph.")
    document.add_paragraph("Second paragraph.")
    buf = BytesIO()
    document.save(buf)
    out = parse_document("doc.docx", buf.getvalue())
    assert "First paragraph." in out
    assert "Second paragraph." in out


def test_pptx_round_trip():
    pptx = pytest.importorskip("pptx")
    presentation = pptx.Presentation()
    blank = presentation.slide_layouts[6]
    slide = presentation.slides.add_slide(blank)
    box = slide.shapes.add_textbox(0, 0, 100, 100)
    box.text_frame.text = "Slide bullet point."
    buf = BytesIO()
    presentation.save(buf)
    out = parse_document("deck.pptx", buf.getvalue())
    assert "Slide bullet point." in out


def test_missing_dependency_raises_clear_error(monkeypatch):
    # Simulate pypdf not installed: importing it raises ImportError.
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pypdf":
            raise ImportError("no pypdf")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(MissingDependencyError):
        parsers._parse_pdf(b"%PDF-1.4")
