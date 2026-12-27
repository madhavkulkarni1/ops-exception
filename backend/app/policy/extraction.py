"""Policy document extraction utilities.

Adapted from reusable rag_pipeline extraction logic, but integrated for the
ops-exception policy ingestion path. This module does not call embeddings,
vector search, S3, or invoice-extraction code.
"""

from __future__ import annotations

import logging
import re
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

logger = logging.getLogger("opsexception.policy.extraction")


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


def _pdf_page_has_nontext_content(page: Any) -> bool:
    """Return True when a PDF page likely holds meaningful non-text content.

    Scanned pages are represented as embedded images (image XObjects, inline
    images or image annotation appearances), so image detection separates them
    from genuinely blank pages. Any inspection failure returns True: an
    unreadable page must never be treated as blank, so callers preserve it and
    may attempt OCR instead of silently dropping its content.
    """
    from pypdf.errors import PyPdfError

    try:
        resources = page.get("/Resources")
        if resources is None:
            inherited = getattr(page, "get_inherited", None)
            if callable(inherited):
                resources = inherited("/Resources")
        if resources is not None:
            if hasattr(resources, "get_object"):
                resources = resources.get_object()
            if not hasattr(resources, "get"):
                return True
            xobjects = resources.get("/XObject")
            if xobjects is not None:
                if hasattr(xobjects, "get_object"):
                    xobjects = xobjects.get_object()
                if not hasattr(xobjects, "values"):
                    return True
                for xobject in xobjects.values():
                    if hasattr(xobject, "get_object"):
                        xobject = xobject.get_object()
                    if not hasattr(xobject, "get"):
                        return True
                    if xobject.get("/Subtype") == "/Image":
                        return True
        annots = page.get("/Annots")
        if annots is not None:
            if hasattr(annots, "get_object"):
                annots = annots.get_object()
            for annot in annots:
                if hasattr(annot, "get_object"):
                    annot = annot.get_object()
                if not hasattr(annot, "get"):
                    return True
                if annot.get("/Subtype") == "/Image":
                    return True
                appearance = annot.get("/AP")
                if appearance is not None:
                    if hasattr(appearance, "get_object"):
                        appearance = appearance.get_object()
                    if hasattr(appearance, "get"):
                        normal = appearance.get("/N")
                        if normal is not None:
                            if hasattr(normal, "get_object"):
                                normal = normal.get_object()
                            if not hasattr(normal, "get"):
                                return True
                            if normal.get("/Subtype") == "/Image":
                                return True
                            ap_resources = normal.get("/Resources")
                            if ap_resources is not None:
                                if hasattr(ap_resources, "get_object"):
                                    ap_resources = ap_resources.get_object()
                                if not hasattr(ap_resources, "get"):
                                    return True
                                ap_xobjects = ap_resources.get("/XObject")
                                if ap_xobjects is not None:
                                    if hasattr(ap_xobjects, "get_object"):
                                        ap_xobjects = ap_xobjects.get_object()
                                    if not hasattr(ap_xobjects, "values"):
                                        return True
                                    for xobject in ap_xobjects.values():
                                        if hasattr(xobject, "get_object"):
                                            xobject = xobject.get_object()
                                        if not hasattr(xobject, "get"):
                                            return True
                                        if xobject.get("/Subtype") == "/Image":
                                            return True
        contents = page.get_contents()
        if contents is not None:
            data = contents.get_data() if hasattr(contents, "get_data") else bytes(contents)
            # Inline image starts with BI, image dict and ID binary data.
            if re.search(rb"(?:^|\s)BI\s+/[A-Za-z0-9]+\s", data):
                return True
        return False
    except (PyPdfError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError):
        return True


def _ocr_pdf_bytes_page(content: bytes, page_number: int) -> tuple[str, str | None]:
    """Optional OCR fallback for scanned PDFs.

    Uses pymupdf + pytesseract/Pillow when available. Returns (text, error).
    """
    try:
        import pymupdf  # type: ignore
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
        from pytesseract import TesseractError, TesseractNotFoundError  # type: ignore
    except ImportError as exc:
        return "", f"OCR unavailable: {exc.__class__.__name__}"

    try:
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            page = doc[page_number - 1]
            pixmap = page.get_pixmap(dpi=300, alpha=False)
            image = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
            text = pytesseract.image_to_string(image, lang="eng").strip()
            return _normalize_text(text), None
    except (TesseractError, TesseractNotFoundError, RuntimeError, ValueError, OSError, IndexError) as exc:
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

        has_nontext = _pdf_page_has_nontext_content(page)
        if len(native_text) >= _MIN_PDF_NATIVE_CHARS or not has_nontext:
            method = "pdf_native"
            text = native_text
        else:
            ocr_text, ocr_error = _ocr_pdf_bytes_page(content, page_number)
            if ocr_error:
                ocr_errors.append(f"page {page_number}: {ocr_error}")
                logger.warning(
                    "OCR fallback failed for PDF page %d: %s",
                    page_number,
                    ocr_error,
                )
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


def _docx_cell_text(cell: ET.Element) -> str:
    paras = []
    for para in cell.findall(f".//{_W_NS}p"):
        t = _normalize_text(_docx_text_from_element(para))
        if t:
            paras.append(" ".join(t.split()))
    return " ".join(paras).strip()


def _docx_cell_grid_span(cell: ET.Element) -> int:
    tcpr = cell.find(f"./{_W_NS}tcPr")
    if tcpr is None:
        return 1
    grid_span = tcpr.find(f"./{_W_NS}gridSpan")
    if grid_span is None:
        return 1
    raw = grid_span.attrib.get(_W_NS + "val")
    try:
        span = int(raw) if raw is not None else 1
    except (TypeError, ValueError):
        return 1
    return span if span > 0 else 1


def _docx_cell_vmerge(cell: ET.Element) -> str | None:
    """Return 'restart', 'continue' or None for a cell's vertical merge metadata.

    A missing value means 'continue' per OOXML. Unknown values are malformed
    metadata and are ignored so the cell keeps its own text in its own column.
    """
    tcpr = cell.find(f"./{_W_NS}tcPr")
    if tcpr is None:
        return None
    vmerge = tcpr.find(f"./{_W_NS}vMerge")
    if vmerge is None:
        return None
    raw = vmerge.attrib.get(_W_NS + "val")
    if raw is None:
        return "continue"
    value = raw.strip().lower()
    if value in {"restart", "continue"}:
        return value
    return None


def _docx_table_to_text(table: ET.Element) -> str:
    rows: list[str] = []
    # Grid column -> (grid span, anchor text) for vertical merges that are
    # active from the previous row.
    vmerge_active: dict[int, tuple[int, str]] = {}
    for row in table.findall(f".//{_W_NS}tr"):
        cells: list[str] = []
        next_vmerge_active: dict[int, tuple[int, str]] = {}
        column = 0
        for cell in row.findall(f"./{_W_NS}tc"):
            text = _docx_cell_text(cell)
            span = _docx_cell_grid_span(cell)
            vmerge = _docx_cell_vmerge(cell)
            if vmerge == "restart":
                cells.append(text)
                next_vmerge_active[column] = (span, text)
            elif vmerge == "continue":
                anchor = vmerge_active.get(column)
                if anchor is not None and anchor[0] == span:
                    # Valid continuation: suppress this cell's own text and
                    # keep the column filled with the active anchor value.
                    cells.append(anchor[1])
                    next_vmerge_active[column] = anchor
                else:
                    # Missing or mismatched merge metadata: keep the cell's
                    # own text at its column instead of suppressing it.
                    cells.append(text)
            else:
                cells.append(text)
            column += span
        vmerge_active = next_vmerge_active
        if any(cells):
            rows.append(" | ".join(cells).strip())
    return "\n".join(rows).strip()


def extract_docx_document(filename: str, content: bytes) -> ExtractionResult:
    try:
        with (
            zipfile.ZipFile(BytesIO(content)) as zf,
            zf.open("word/document.xml") as fh,
        ):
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
