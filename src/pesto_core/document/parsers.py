"""Document parsers: file bytes -> text (ADR-009).

Runs at the request edge (``POST /documents``), never in the durable worker —
turning PDF/DOCX/PPTX bytes into text needs the uploaded file, and parsing is a
pure, synchronous, cheap step. The extracted text is what gets enqueued as a
``kind='document'`` work item for recursive decomposition.

PDF/DOCX/PPTX parsing needs optional dependencies (``pdm sync -G documents``
from the source checkout); a missing one raises a clear ``MissingDependencyError``
rather than an opaque ImportError. Plain text/markdown need nothing.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

#: Extensions ``parse_document`` can handle.
SUPPORTED_EXTENSIONS = frozenset({".txt", ".md", ".pdf", ".docx", ".pptx"})


class UnsupportedDocumentError(ValueError):
    """The file extension is not one we parse."""


class MissingDependencyError(RuntimeError):
    """A parser's optional dependency is not installed."""


def parse_document(filename: str, data: bytes) -> str:
    """Extract plain text from ``data`` based on ``filename``'s extension.

    Raises ``UnsupportedDocumentError`` for unknown extensions and
    ``MissingDependencyError`` when the format's optional dep is absent.
    """
    ext = Path(filename).suffix.lower()
    if ext in (".txt", ".md"):
        return data.decode("utf-8", errors="replace")
    if ext == ".pdf":
        return _parse_pdf(data)
    if ext == ".docx":
        return _parse_docx(data)
    if ext == ".pptx":
        return _parse_pptx(data)
    raise UnsupportedDocumentError(
        f"Unsupported document type {ext!r}; supported: "
        f"{', '.join(sorted(SUPPORTED_EXTENSIONS))}"
    )


def _parse_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover - exercised via monkeypatch
        raise MissingDependencyError(
            "PDF parsing needs 'pypdf' — run pdm sync -G documents in the checkout"
        ) from e
    reader = PdfReader(BytesIO(data))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    return "\n\n".join(p for p in pages if p)


def _parse_docx(data: bytes) -> str:
    try:
        from docx import Document
    except ImportError as e:  # pragma: no cover
        raise MissingDependencyError(
            "DOCX parsing needs 'python-docx' — "
            "run pdm sync -G documents in the checkout"
        ) from e
    document = Document(BytesIO(data))
    paras = [p.text.strip() for p in document.paragraphs]
    return "\n\n".join(p for p in paras if p)


def _parse_pptx(data: bytes) -> str:
    try:
        from pptx import Presentation
    except ImportError as e:  # pragma: no cover
        raise MissingDependencyError(
            "PPTX parsing needs 'python-pptx' — "
            "run pdm sync -G documents in the checkout"
        ) from e
    presentation = Presentation(BytesIO(data))
    chunks: list[str] = []
    for slide in presentation.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                text = shape.text_frame.text.strip()
                if text:
                    chunks.append(text)
    return "\n\n".join(chunks)
