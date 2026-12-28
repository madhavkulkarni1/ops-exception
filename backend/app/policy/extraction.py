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
    block_index: int | None = None


@dataclass(frozen=True)
class ExtractionResult:
    filename: str
    file_type: str
    pages: list[ExtractedPage]
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


_MIN_TEXT_CHARS = 40
_MIN_PDF_NATIVE_CHARS = 40
# Bounded OCR to avoid unbounded rendering/CPU cost on large PDFs.
_MAX_PDF_PAGES = 200
_MAX_OCR_PAGES = 20
_OCR_DPI = 200
_OCR_MAX_PIXELS = 8_000_000  # ~8MP guardrail per page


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
        pages=[ExtractedPage(page_number=None, text=text, extraction_method=file_type, block_index=0)],
        text=text,
        metadata={"char_count": len(text)},
    )


def _looks_encrypted_pdf(exc: Exception) -> bool:
    message = str(exc).lower()
    return "encrypt" in message or "password" in message or ("aes" in message and "decrypt" in message)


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
    Resource usage is bounded (DPI/pixel cap) to avoid runaway rendering cost.
    """
    try:
        import pymupdf  # type: ignore
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
    except (ImportError, OSError) as exc:
        return "", f"OCR unavailable: {exc.__class__.__name__}"

    try:
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            page = doc[page_number - 1]
            # Compute a safe scale from page dimensions BEFORE rendering. This
            # prevents allocating an oversized pixmap and only then downscaling it.
            rect = page.rect
            width_pt, height_pt = float(rect.width), float(rect.height)
            if width_pt <= 0 or height_pt <= 0:
                return "", "OCR failed: invalid page dimensions"
            scale = _OCR_DPI / 72.0
            estimated_pixels = width_pt * height_pt * scale * scale
            if estimated_pixels > _OCR_MAX_PIXELS:
                scale *= (_OCR_MAX_PIXELS / estimated_pixels) ** 0.5
            pixmap = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale),
                colorspace=pymupdf.csRGB,
                alpha=False,
            )
            width, height = int(pixmap.width), int(pixmap.height)
            if width <= 0 or height <= 0 or width * height > _OCR_MAX_PIXELS:
                return "", "OCR failed: rendered page exceeds pixel limit"
            image = Image.frombytes("RGB", [width, height], pixmap.samples)
            text = pytesseract.image_to_string(image, lang="eng").strip()
            return _normalize_text(text), None
    except (
        OSError,
        ValueError,
        TypeError,
        IndexError,
        RuntimeError,
        pytesseract.TesseractNotFoundError,
        pytesseract.TesseractError,
    ) as exc:
        return "", f"OCR failed: {exc.__class__.__name__}"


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

    if page_count > _MAX_PDF_PAGES:
        raise PolicyExtractionError(
            f"PDF has too many pages ({page_count}); maximum supported is {_MAX_PDF_PAGES}."
        )

    pages: list[ExtractedPage] = []
    methods: set[str] = set()
    ocr_errors: list[str] = []
    failed_pages: list[int] = []
    ocr_pages_used = 0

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
        elif not native_text and not _pdf_page_has_nontext_content(page):
            # A truly empty page is not an extraction failure and needs no OCR.
            method = "pdf_blank"
            text = ""
        else:
            if ocr_pages_used >= _MAX_OCR_PAGES:
                ocr_error = f"OCR skipped: page limit {_MAX_OCR_PAGES} reached"
                ocr_errors.append(f"page {page_number}: OCR page limit reached")
                logger.warning("Policy PDF OCR skipped on page %d: page limit reached", page_number)
                text = ""
                method = "pdf_ocr_failed"
            else:
                ocr_pages_used += 1
                ocr_text, ocr_error = _ocr_pdf_bytes_page(content, page_number)
                if ocr_error:
                    # Keep diagnostics content-free; exception messages can contain document data.
                    safe_error = ocr_error.split(":", 2)[1].strip() if ":" in ocr_error else "OCR error"
                    ocr_errors.append(f"page {page_number}: {safe_error}")
                    logger.warning("Policy PDF OCR issue on page %d (%s)", page_number, safe_error)
                if ocr_text:
                    method = "pdf_ocr"
                    text = ocr_text
                else:
                    method = "pdf_ocr_failed"
                    text = ""

        methods.add(method)
        pages.append(ExtractedPage(page_number=page_number, text=text, extraction_method=method, block_index=index))
        if method == "pdf_ocr_failed":
            failed_pages.append(page_number)

    # Do not silently index partially extracted policies when page extraction failed.
    if failed_pages:
        sample = ", ".join(str(p) for p in failed_pages[:5])
        suffix = "" if len(failed_pages) <= 5 else f" (+{len(failed_pages) - 5} more)"
        raise PolicyExtractionError(
            "PDF extraction incomplete: unreadable scanned/image page(s) could not be extracted "
            f"(pages: {sample}{suffix}). OCR fallback was attempted where available. "
            "Upload a text-based PDF or provide a PDF with readable scanned pages/OCR support."
        )

    non_empty_pages = [p for p in pages if p.text.strip()]
    combined = _normalize_text("\n\n".join(p.text for p in non_empty_pages))
    if len(combined) < _MIN_TEXT_CHARS:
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
            "ocr_pages_used": ocr_pages_used,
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
    """Serialize DOCX tables as self-describing, row-oriented retrieval text.

    Repeating the column labels on every data row prevents a chunk boundary
    from separating a numeric value from the meaning of its column.
    """
    rows: list[list[str]] = []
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
                    cells.append(anchor[1])
                    next_vmerge_active[column] = anchor
                else:
                    cells.append(text)
            else:
                cells.append(text)
            column += span
        vmerge_active = next_vmerge_active
        if any(cells):
            rows.append(cells)

    if not rows:
        return ""
    headers = [cell.strip() for cell in rows[0]]
    if len(rows) == 1 or not any(headers):
        return "\n".join(" | ".join(row).strip() for row in rows).strip()

    rendered = ["Table columns: " + " | ".join(headers)]
    for row_number, row in enumerate(rows[1:], start=1):
        fields = []
        for index, value in enumerate(row):
            value = value.strip()
            if not value:
                continue
            label = headers[index] if index < len(headers) and headers[index] else f"Column {index + 1}"
            fields.append(f"{label}: {value}")
        if fields:
            rendered.append(f"Table row {row_number}: " + "; ".join(fields))
    return "\n".join(rendered).strip()


def extract_docx_document(filename: str, content: bytes) -> ExtractionResult:
    try:
        with zipfile.ZipFile(BytesIO(content)) as zf, zf.open("word/document.xml") as fh:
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
    block_index = 0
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
                    style_name = pstyle.attrib.get(_W_NS + "val", "") or ""
            style_lower = style_name.lower()
            is_heading = style_lower.startswith(("heading", "title", "subtitle"))
            section_hint = text[:255] if is_heading else None
            pages.append(ExtractedPage(
                page_number=None,
                text=text,
                extraction_method="docx_paragraph",
                section_hint=section_hint,
                block_index=block_index,
            ))
            block_index += 1
        elif child.tag == _W_NS + "tbl":
            table_text = _normalize_text(_docx_table_to_text(child))
            if table_text:
                pages.append(ExtractedPage(
                    page_number=None,
                    text=table_text,
                    extraction_method="docx_table",
                    section_hint=None,
                    block_index=block_index,
                ))
                block_index += 1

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
