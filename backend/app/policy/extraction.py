"""Policy document extraction utilities.

Adapted from reusable rag_pipeline extraction logic, but integrated for the
ops-exception policy ingestion path. This module does not call embeddings,
vector search, S3, or invoice-extraction code.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET


class PolicyExtractionError(ValueError):
    """Raised when a policy document cannot be safely extracted."""


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int | None
    text: str
    extraction_method: str
    section_hint: str | None = None


@dataclass(frozen=True)
class ExtractionResult:
    filename: str
    file_type: str
    pages: list[ExtractedPage]
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


_MIN_TEXT_CHARS = 40
_MIN_PDF_NATIVE_CHARS = 40


def _normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    # Collapse excessive blank lines but keep paragraph boundaries.
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def _is_probably_binary_text(content: bytes) -> bool:
    if not content:
        return False
    sample = content[:4096]
    if b"\x00" in sample:
        return True
    control = sum(1 for b in sample if b < 9 or (13 < b < 32))
    return control / max(len(sample), 1) > 0.10


def extract_text_document(filename: str, content: bytes, *, file_type: str) -> ExtractionResult:
    if _is_probably_binary_text(content):
        raise PolicyExtractionError("Policy text files must be valid UTF-8 text.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PolicyExtractionError("Policy text files must use UTF-8 encoding.") from exc
    text = _normalize_text(text)
    if len(text) < _MIN_TEXT_CHARS:
        raise PolicyExtractionError("The policy document contains too little extractable text.")
    return ExtractionResult(
        filename=filename,
        file_type=file_type,
        pages=[ExtractedPage(page_number=None, text=text, extraction_method=file_type)],
        text=text,
        metadata={"char_count": len(text)},
    )


def _looks_encrypted_pdf(exc: Exception) -> bool:
    message = str(exc).lower()
    return "encrypt" in message or "password" in message or "aes" in message and "decrypt" in message


def _ocr_pdf_bytes_page(content: bytes, page_number: int) -> tuple[str, str | None]:
    """Optional OCR fallback for scanned PDFs.

    Uses pymupdf + pytesseract/Pillow when available. Returns (text, error).
    """
    try:
        import pymupdf  # type: ignore
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
    except Exception as exc:
        return "", f"OCR unavailable: {exc.__class__.__name__}"

    try:
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            page = doc[page_number - 1]
            pixmap = page.get_pixmap(dpi=300, alpha=False)
            image = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
            text = pytesseract.image_to_string(image, lang="eng").strip()
            return _normalize_text(text), None
    except Exception as exc:
        return "", f"OCR failed: {exc.__class__.__name__}: {exc}"


def extract_pdf_document(filename: str, content: bytes) -> ExtractionResult:
    try:
        from pypdf import PdfReader
    except Exception as exc:  # pragma: no cover
        raise PolicyExtractionError("PDF extraction support is unavailable.") from exc

    try:
        reader = PdfReader(BytesIO(content))
        if getattr(reader, "is_encrypted", False):
            # Try empty password decrypt; if it fails, treat as encrypted.
            try:
                decrypted = reader.decrypt("")
            except Exception as exc:
                raise PolicyExtractionError("Encrypted PDFs are not supported.") from exc
            if not decrypted:
                raise PolicyExtractionError("Encrypted PDFs are not supported.")
        # touch pages to surface corruption early
        page_count = len(reader.pages)
    except PolicyExtractionError:
        raise
    except Exception as exc:
        if _looks_encrypted_pdf(exc):
            raise PolicyExtractionError("Encrypted PDFs are not supported.") from exc
        raise PolicyExtractionError("The uploaded PDF could not be read.") from exc

    pages: list[ExtractedPage] = []
    methods: set[str] = set()
    ocr_errors: list[str] = []
    for index in range(page_count):
        page_number = index + 1
        try:
            page = reader.pages[index]
            native_text = _normalize_text(page.extract_text() or "")
        except PolicyExtractionError:
            raise
        except Exception as exc:
            if _looks_encrypted_pdf(exc):
                raise PolicyExtractionError("Encrypted PDFs are not supported.") from exc
            raise PolicyExtractionError(f"PDF page {page_number} could not be read.") from exc

        if len(native_text) >= _MIN_PDF_NATIVE_CHARS:
            method = "pdf_native"
            text = native_text
        else:
            ocr_text, ocr_error = _ocr_pdf_bytes_page(content, page_number)
            if ocr_error:
                ocr_errors.append(f"page {page_number}: {ocr_error}")
            if ocr_text:
                method = "pdf_ocr"
                text = ocr_text
            else:
                method = "pdf_native"
                text = native_text

        methods.add(method)
        pages.append(ExtractedPage(page_number=page_number, text=text, extraction_method=method))

    non_empty_pages = [p for p in pages if p.text.strip()]
    combined = _normalize_text("\n\n".join(p.text for p in non_empty_pages))
    if len(combined) < _MIN_TEXT_CHARS:
        if ocr_errors:
            raise PolicyExtractionError(
                "The PDF contains too little extractable text. OCR fallback was attempted but could not extract readable text."
            )
        raise PolicyExtractionError("The policy document contains too little extractable text.")

    return ExtractionResult(
        filename=filename,
        file_type="pdf",
        pages=pages,
        text=combined,
        metadata={
            "page_count": len(pages),
            "non_empty_page_count": len(non_empty_pages),
            "extraction_methods": sorted(methods),
            "ocr_errors": ocr_errors,
            "char_count": len(combined),
        },
    )


_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_text_from_element(elem: ET.Element) -> str:
    parts: list[str] = []
    for node in elem.iter():
        if node.tag == _W_NS + "t":
            parts.append(node.text or "")
        elif node.tag == _W_NS + "tab":
            parts.append("\t")
        elif node.tag in {_W_NS + "br", _W_NS + "cr"}:
            parts.append("\n")
    return "".join(parts)


def _docx_table_to_text(table: ET.Element) -> str:
    rows: list[str] = []
    for row in table.findall(f".//{_W_NS}tr"):
        cells: list[str] = []
        for cell in row.findall(f"./{_W_NS}tc"):
            paras = []
            for para in cell.findall(f".//{_W_NS}p"):
                t = _normalize_text(_docx_text_from_element(para))
                if t:
                    paras.append(" ".join(t.split()))
            cell_text = " ".join(paras).strip()
            cells.append(cell_text)
        if any(cells):
            # collapse adjacent duplicate cells from merged spans representation
            compact: list[str] = []
            for c in cells:
                if not compact or c != compact[-1]:
                    compact.append(c)
            rows.append(" | ".join(compact).strip())
    return "\n".join(rows).strip()


def extract_docx_document(filename: str, content: bytes) -> ExtractionResult:
    try:
        with zipfile.ZipFile(BytesIO(content)) as zf:
            with zf.open("word/document.xml") as fh:
                xml = fh.read()
    except Exception as exc:
        raise PolicyExtractionError("The uploaded DOCX could not be read.") from exc

    try:
        root = ET.fromstring(xml)
    except Exception as exc:
        raise PolicyExtractionError("The uploaded DOCX could not be read.") from exc

    body = root.find(f".//{_W_NS}body")
    if body is None:
        raise PolicyExtractionError("The policy document contains too little extractable text.")

    pages: list[ExtractedPage] = []
    for child in list(body):
        if child.tag == _W_NS + "p":
            text = _normalize_text(_docx_text_from_element(child))
            if not text:
                continue
            style_name = ""
            ppr = child.find(f"./{_W_NS}pPr")
            if ppr is not None:
                pstyle = ppr.find(f"./{_W_NS}pStyle")
                if pstyle is not None:
                    style_name = pstyle.attrib.get(_W_NS + "val", "")
            section_hint = text[:255] if style_name.lower().startswith(("heading", "title")) else None
            pages.append(ExtractedPage(
                page_number=None,
                text=text,
                extraction_method="docx_paragraph",
                section_hint=section_hint,
            ))
        elif child.tag == _W_NS + "tbl":
            table_text = _normalize_text(_docx_table_to_text(child))
            if table_text:
                pages.append(ExtractedPage(
                    page_number=None,
                    text=table_text,
                    extraction_method="docx_table",
                    section_hint=None,
                ))

    combined = _normalize_text("\n\n".join(p.text for p in pages if p.text.strip()))
    if len(combined) < _MIN_TEXT_CHARS:
        raise PolicyExtractionError("The policy document contains too little extractable text.")

    return ExtractionResult(
        filename=filename,
        file_type="docx",
        pages=pages,
        text=combined,
        metadata={
            "block_count": len(pages),
            "paragraph_count": sum(1 for p in pages if p.extraction_method == "docx_paragraph"),
            "table_count": sum(1 for p in pages if p.extraction_method == "docx_table"),
            "char_count": len(combined),
        },
    )


def extract_policy_document(filename: str, content: bytes) -> ExtractionResult:
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf":
        return extract_pdf_document(filename, content)
    if suffix == ".docx":
        return extract_docx_document(filename, content)
    if suffix == ".txt":
        return extract_text_document(filename, content, file_type="txt")
    if suffix in {".md", ".markdown"}:
        return extract_text_document(filename, content, file_type="md")
    raise PolicyExtractionError("Only PDF, DOCX, TXT and Markdown policy documents are supported.")
