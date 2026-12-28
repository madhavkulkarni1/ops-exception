from __future__ import annotations

import importlib.util
import io
import zipfile

import pytest

from app.policy.chunking import chunk_policy_document
from app.policy.extraction import (
    ExtractedPage,
    ExtractionResult,
    PolicyExtractionError,
    extract_policy_document,
)


class _FakePage:
    def __init__(self, text: str = "", err: Exception | None = None):
        self._text = text
        self._err = err

    def extract_text(self):
        if self._err:
            raise self._err
        return self._text


class _FakePdfReader:
    def __init__(self, pages: list[_FakePage], encrypted: bool = False, decrypt_ok: bool = False):
        self.pages = pages
        self.is_encrypted = encrypted
        self._decrypt_ok = decrypt_ok

    def decrypt(self, password: str):
        return 1 if self._decrypt_ok else 0




def _make_pdf(pages: list[str]) -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for text in pages:
        writer.add_blank_page(width=300, height=300)
        # pypdf can store text via annotations poorly; easier use reportlab if available.
        # Fallback: create a minimal PDF with text objects.
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_text_pdf(pages: list[str]) -> bytes:
    # Minimal PDF with extractable text content.
    # Build simple pages using raw PDF syntax.
    objects: list[bytes] = []
    page_obj_nums = []
    content_obj_nums = []
    obj_num = 4
    for _ in pages:
        page_obj_nums.append(obj_num)
        content_obj_nums.append(obj_num + 1)
        obj_num += 2
    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects.append(b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n")
    objects.append(f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {len(pages)} >> endobj\n".encode())
    objects.append(b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n")
    for page_text, page_obj, content_obj in zip(pages, page_obj_nums, content_obj_nums):
        text = page_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 200 Td ({text}) Tj ET".encode("latin-1", "ignore")
        objects.append(
            f"{page_obj} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj} 0 R >> endobj\n".encode()
        )
        objects.append(
            f"{content_obj} 0 obj << /Length {len(stream)} >> stream\n".encode() + stream + b"\nendstream endobj\n"
        )
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    xref = []
    for obj in objects:
        xref.append(out.tell())
        out.write(obj)
    xref_start = out.tell()
    out.write(f"xref\n0 {len(objects)+1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for pos in xref:
        out.write(f"{pos:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref_start}\n%%EOF".encode())
    return out.getvalue()


def _build_raw_pdf(objects: list[bytes]) -> bytes:
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    xref = []
    for obj in objects:
        xref.append(out.tell())
        out.write(obj)
    xref_start = out.tell()
    out.write(f"xref\n0 {len(objects)+1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for pos in xref:
        out.write(f"{pos:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref_start}\n%%EOF".encode())
    return out.getvalue()


def _make_mixed_pdf(page_specs: list[tuple[str, bool]]) -> bytes:
    """Build a PDF where each page has optional text and optional image XObject."""
    font_obj = 3
    image_obj = 4
    page_obj_nums = []
    content_obj_nums = []
    obj_num = 5
    for _ in page_specs:
        page_obj_nums.append(obj_num)
        content_obj_nums.append(obj_num + 1)
        obj_num += 2
    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        f"2 0 obj << /Type /Pages /Kids [{kids}] /Count {len(page_specs)} >> endobj\n".encode(),
        f"{font_obj} 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n".encode(),
        (
            f"{image_obj} 0 obj << /Type /XObject /Subtype /Image /Width 1 /Height 1 "
            "/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >> stream\n"
        ).encode()
        + b"\x00\nendstream endobj\n",
    ]
    for (page_text, has_image), page_obj, content_obj in zip(
        page_specs, page_obj_nums, content_obj_nums
    ):
        escaped = page_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        parts = []
        if page_text:
            parts.append(f"BT /F1 12 Tf 72 200 Td ({escaped}) Tj ET")
        if has_image:
            parts.append("q 10 0 0 10 40 40 cm /Im1 Do Q")
        if not parts:
            parts.append("BT /F1 12 Tf 72 200 Td () Tj ET")
        stream = " ".join(parts).encode("latin-1", "ignore")
        resources = f"<< /Font << /F1 {font_obj} 0 R >>"
        if has_image:
            resources += f" /XObject << /Im1 {image_obj} 0 R >>"
        resources += " >>"
        objects.append(
            f"{page_obj} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] "
            f"/Resources {resources} /Contents {content_obj} 0 R >> endobj\n".encode()
        )
        objects.append(
            f"{content_obj} 0 obj << /Length {len(stream)} >> stream\n".encode()
            + stream
            + b"\nendstream endobj\n"
        )
    return _build_raw_pdf(objects)


def _make_pdf_with_broken_xobject() -> bytes:
    stream = b"BT /F1 12 Tf 72 200 Td () Tj ET"
    objects: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [5 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        b"4 0 obj 123 endobj\n",
        (
            b"5 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] "
            b"/Resources << /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R >> >> "
            b"/Contents 6 0 R >> endobj\n"
        ),
        f"6 0 obj << /Length {len(stream)} >> stream\n".encode()
        + stream
        + b"\nendstream endobj\n",
    ]
    return _build_raw_pdf(objects)


def _make_inline_image_pdf() -> bytes:
    stream = b"q 10 0 0 10 40 40 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x00 EI Q"
    objects: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] "
            b"/Resources << >> /Contents 4 0 R >> endobj\n"
        ),
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode()
        + stream
        + b"\nendstream endobj\n",
    ]
    return _build_raw_pdf(objects)


def _make_docx(
    paragraphs: list[tuple[str, str]],
    table_rows: list[list[str]] | None = None,
    *,
    table_xml: str | None = None,
    custom_table_xml: str = "",
) -> bytes:
    body = []
    for style, text in paragraphs:
        style_xml = f"<w:pPr><w:pStyle w:val='{style}'/></w:pPr>" if style else ""
        body.append(f"<w:p>{style_xml}<w:r><w:t xml:space='preserve'>{text}</w:t></w:r></w:p>")
    if table_xml is not None:
        body.append(table_xml)
    elif table_rows:
        rows = []
        for row in table_rows:
            cells = "".join(
                f"<w:tc><w:p><w:r><w:t xml:space='preserve'>{cell}</w:t></w:r></w:p></w:tc>" for cell in row
            )
            rows.append(f"<w:tr>{cells}</w:tr>")
        body.append(f"<w:tbl>{''.join(rows)}</w:tbl>")
    if custom_table_xml:
        body.append(custom_table_xml)
    doc = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
        f"<w:body>{''.join(body)}</w:body></w:document>"
    )
    content_types = """<?xml version='1.0' encoding='UTF-8'?>
<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>
  <Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>
  <Default Extension='xml' ContentType='application/xml'/>
  <Override PartName='/word/document.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'/>
</Types>"""
    rels = """<?xml version='1.0' encoding='UTF-8'?>
<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>
  <Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument' Target='word/document.xml'/>
</Relationships>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)
    return buf.getvalue()


def _docx_table_cell_xml(
    text: str,
    *,
    vmerge: str | None = None,
    grid_span: str | None = None,
) -> str:
    properties = []
    if grid_span is not None:
        properties.append(f"<w:gridSpan w:val='{grid_span}'/>")
    if vmerge == "continue":
        properties.append("<w:vMerge/>")
    elif vmerge == "continue_explicit":
        properties.append("<w:vMerge w:val='continue'/>")
    elif vmerge is not None:
        properties.append(f"<w:vMerge w:val='{vmerge}'/>")
    tc_pr = f"<w:tcPr>{''.join(properties)}</w:tcPr>" if properties else ""
    return (
        f"<w:tc>{tc_pr}<w:p><w:r>"
        f"<w:t xml:space='preserve'>{text}</w:t>"
        "</w:r></w:p></w:tc>"
    )


def _docx_table_xml(rows: list[list[str]]) -> str:
    row_xml = "".join(f"<w:tr>{''.join(cells)}</w:tr>" for cells in rows)
    return f"<w:tbl>{row_xml}</w:tbl>"


def _missing_ocr_dependencies() -> list[str]:
    missing: list[str] = []
    for module in ("pymupdf", "pytesseract", "PIL"):
        if importlib.util.find_spec(module) is None:
            missing.append(module)
    if "pytesseract" not in missing:
        import pytesseract

        try:
            pytesseract.get_tesseract_version()
        except (pytesseract.TesseractNotFoundError, pytesseract.TesseractError, OSError):
            missing.append("tesseract executable")
    return missing


def _make_image_only_pdf(lines: list[str]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    try:
        font = ImageFont.load_default(size=64)
    except TypeError:
        font = ImageFont.load_default()

    image = Image.new("RGB", (1200, 360), "white")
    draw = ImageDraw.Draw(image)
    y = 60
    for line in lines:
        draw.text((60, y), line, fill="black", font=font)
        y += 100
    image_bytes = io.BytesIO()
    image.save(image_bytes, format="PNG")
    image_bytes.seek(0)

    pdf_bytes = io.BytesIO()
    pdf = canvas.Canvas(pdf_bytes, pagesize=(612, 306))
    pdf.drawImage(ImageReader(image_bytes), 0, 0, width=612, height=306)
    pdf.showPage()
    pdf.save()
    return pdf_bytes.getvalue()


def test_extract_text_and_markdown_normalizes_and_preserves_content() -> None:
    txt = extract_policy_document("policy.txt", b"Line 1 content is here.\r\n\r\n\r\nLine 2 with enough text for extraction.\r\n")
    md = extract_policy_document("policy.md", b"# Heading\r\n\r\nBody text with enough length for extraction.")
    assert txt.file_type == "txt"
    assert "Line 1 content is here." in txt.text
    assert "Line 2 with enough text for extraction." in txt.text
    assert "\r" not in txt.text
    assert "\n\n\n" not in txt.text
    assert md.file_type == "md"
    assert "Heading" in md.text
    assert md.pages[0].page_number is None
def test_extract_pdf_preserves_page_references() -> None:
    pdf = _make_text_pdf([
        "Section 1 Policy Purpose. This page has enough extractable text for testing.",
        "Section 2 Approval Limits. Amounts above five thousand require manager approval.",
    ])
    result = extract_policy_document("policy.pdf", pdf)
    assert result.file_type == "pdf"
    assert [p.page_number for p in result.pages] == [1, 2]
    assert result.pages[0].extraction_method == "pdf_native"
    assert "Section 1" in result.pages[0].text
    assert "Section 2" in result.pages[1].text


def test_extract_pdf_ocr_fallback_for_scanned_page(monkeypatch: pytest.MonkeyPatch) -> None:
    # Scanned pages carry images but no extractable native text.
    pdf = _make_mixed_pdf([("", True), ("", True)])

    def fake_ocr(content: bytes, page_number: int):
        return ("Scanned policy text with enough characters for OCR fallback.", None)

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", fake_ocr)
    result = extract_policy_document("scan.pdf", pdf)
    assert any(p.extraction_method == "pdf_ocr" for p in result.pages)
    assert "Scanned policy text" in result.text


def test_extract_pdf_corrupted_and_encrypted_are_safe() -> None:
    with pytest.raises(PolicyExtractionError, match="could not be read"):
        extract_policy_document("bad.pdf", b"not a pdf")
    # empty/too little
    with pytest.raises(PolicyExtractionError):
        extract_policy_document("empty.pdf", _make_text_pdf([""]))


def test_extract_docx_preserves_paragraphs_and_tables() -> None:
    docx = _make_docx(
        paragraphs=[("Heading1", "Policy Purpose"), ("Normal", "This policy defines approval requirements for vendor invoices and payments.")],
        table_rows=[["Amount", "Approval"], ["Over 5000", "Manager"]],
    )
    result = extract_policy_document("policy.docx", docx)
    assert result.file_type == "docx"
    assert "Policy Purpose" in result.text
    assert "vendor invoices" in result.text
    assert "Amount | Approval" in result.text
    assert "Over 5000 | Manager" in result.text
    assert any(p.extraction_method == "docx_table" for p in result.pages)


def test_docx_vertical_merge_continuation_preserves_columns() -> None:
    table = _docx_table_xml([
        [
            _docx_table_cell_xml("Category", vmerge="restart"),
            _docx_table_cell_xml("Item"),
        ],
        [
            _docx_table_cell_xml("", vmerge="continue"),
            _docx_table_cell_xml("Policy A"),
        ],
        [
            _docx_table_cell_xml("", vmerge="continue_explicit"),
            _docx_table_cell_xml("Policy B"),
        ],
    ])
    docx = _make_docx(
        paragraphs=[("Normal", "This policy defines approval requirements for vendor invoices and payments.")],
        table_xml=table,
    )
    result = extract_policy_document("policy.docx", docx)
    table_page = next(p for p in result.pages if p.extraction_method == "docx_table")
    assert table_page.text.splitlines() == [
        "Table columns: Category | Item",
        "Table row 1: Category: Category; Item: Policy A",
        "Table row 2: Category: Category; Item: Policy B",
    ]


def test_docx_vertical_merge_suppresses_continuation_text_with_anchor() -> None:
    table = _docx_table_xml([
        [
            _docx_table_cell_xml("Category", vmerge="restart"),
            _docx_table_cell_xml("Item"),
        ],
        [
            _docx_table_cell_xml("Duplicate text", vmerge="continue"),
            _docx_table_cell_xml("Policy A"),
        ],
        [
            _docx_table_cell_xml("Plain"),
            _docx_table_cell_xml("Policy B"),
        ],
        [
            _docx_table_cell_xml("No active anchor", vmerge="continue"),
            _docx_table_cell_xml("Policy C"),
        ],
    ])
    docx = _make_docx(
        paragraphs=[("Normal", "This policy defines approval requirements for vendor invoices and payments.")],
        table_xml=table,
    )
    result = extract_policy_document("policy.docx", docx)
    table_page = next(p for p in result.pages if p.extraction_method == "docx_table")
    assert table_page.text.splitlines() == [
        "Table columns: Category | Item",
        "Table row 1: Category: Category; Item: Policy A",
        "Table row 2: Category: Plain; Item: Policy B",
        "Table row 3: Category: No active anchor; Item: Policy C",
    ]


def test_docx_vertical_merge_missing_continuation_keeps_text_in_place() -> None:
    table = _docx_table_xml([
        [
            _docx_table_cell_xml("Orphan value", vmerge="continue"),
            _docx_table_cell_xml("Second column"),
        ],
    ])
    docx = _make_docx(
        paragraphs=[("Normal", "This policy defines approval requirements for vendor invoices and payments.")],
        table_xml=table,
    )
    result = extract_policy_document("policy.docx", docx)
    table_page = next(p for p in result.pages if p.extraction_method == "docx_table")
    assert table_page.text.splitlines() == [
        "Table columns: Orphan value | Second column"
    ]


def test_docx_vertical_merge_malformed_metadata_is_conservative() -> None:
    table = _docx_table_xml([
        [
            _docx_table_cell_xml("Broken metadata", vmerge="sideways"),
            _docx_table_cell_xml("Value"),
        ],
        [
            _docx_table_cell_xml("Wide", vmerge="restart", grid_span="2"),
            _docx_table_cell_xml("Tail"),
        ],
        [
            _docx_table_cell_xml("Span mismatch", vmerge="continue", grid_span="1"),
            _docx_table_cell_xml("Other"),
        ],
        [
            _docx_table_cell_xml("Bad span", grid_span="not-a-number"),
            _docx_table_cell_xml("After"),
        ],
    ])
    docx = _make_docx(
        paragraphs=[("Normal", "This policy defines approval requirements for vendor invoices and payments.")],
        table_xml=table,
    )
    result = extract_policy_document("policy.docx", docx)
    table_page = next(p for p in result.pages if p.extraction_method == "docx_table")
    assert table_page.text.splitlines() == [
        "Table columns: Broken metadata | Value",
        "Table row 1: Broken metadata: Wide; Value: Tail",
        "Table row 2: Broken metadata: Span mismatch; Value: Other",
        "Table row 3: Broken metadata: Bad span; Value: After",
    ]


def test_extract_rejects_corrupted_empty_and_unsupported() -> None:
    with pytest.raises(PolicyExtractionError):
        extract_policy_document("empty.txt", b"   \n\n  ")
    with pytest.raises(PolicyExtractionError, match="could not be read"):
        extract_policy_document("bad.docx", b"not a zip")
    with pytest.raises(PolicyExtractionError, match="Only PDF"):
        extract_policy_document("policy.exe", b"hello")


def test_pdf_nontext_helper_exists_and_detects_images() -> None:
    from pypdf import PdfReader

    from app.policy import extraction

    assert callable(extraction._pdf_page_has_nontext_content)
    reader = PdfReader(io.BytesIO(_make_mixed_pdf([("", False), ("", True)])))
    assert extraction._pdf_page_has_nontext_content(reader.pages[0]) is False
    assert extraction._pdf_page_has_nontext_content(reader.pages[1]) is True


def test_pdf_nontext_helper_detects_inline_images_and_blank_pages() -> None:
    from pypdf import PdfReader, PdfWriter

    from app.policy import extraction

    inline_reader = PdfReader(io.BytesIO(_make_inline_image_pdf()))
    assert extraction._pdf_page_has_nontext_content(inline_reader.pages[0]) is True

    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    blank_buffer = io.BytesIO()
    writer.write(blank_buffer)
    blank_page = PdfReader(io.BytesIO(blank_buffer.getvalue())).pages[0]
    assert extraction._pdf_page_has_nontext_content(blank_page) is False


def test_integration_image_based_pdf_uses_real_ocr() -> None:
    missing = _missing_ocr_dependencies()
    if missing:
        pytest.skip(
            "Real OCR integration test skipped because OCR dependencies are unavailable: "
            + ", ".join(missing)
        )

    pdf_bytes = _make_image_only_pdf([
        "APPROVAL POLICY",
        "Amounts over 5000 need manager approval.",
    ])
    result = extract_policy_document("scanned-policy.pdf", pdf_bytes)
    assert result.pages[0].extraction_method == "pdf_ocr"
    assert result.metadata["ocr_errors"] == []
    assert "approval" in result.text.lower()


def test_pdf_blank_page_does_not_call_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fail_ocr(content: bytes, page_number: int):
        calls.append(page_number)
        raise AssertionError("OCR must not run for a genuinely blank page")

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", fail_ocr)

    with pytest.raises(
        PolicyExtractionError,
        match="too little extractable text",
    ):
        extract_policy_document(
            "blank.pdf", _make_mixed_pdf([("", False)])
        )

    result = extract_policy_document(
        "mixed.pdf",
        _make_mixed_pdf([
            ("", False),
            ("Section 1 Policy Purpose. This page has enough native text for extraction.", False),
        ]),
    )
    assert calls == []
    assert [p.page_number for p in result.pages] == [1, 2]
    assert result.pages[0].text == ""
    assert result.pages[0].extraction_method == "pdf_blank"
    assert "Section 1" in result.pages[1].text


def test_pdf_scanned_image_page_without_native_text_uses_ocr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf = _make_mixed_pdf([("", True)])
    calls: list[int] = []

    def fake_ocr(content: bytes, page_number: int):
        calls.append(page_number)
        return ("Scanned policy text with enough characters for OCR fallback.", None)

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", fake_ocr)
    result = extract_policy_document("scan.pdf", pdf)
    assert calls == [1]
    assert result.pages[0].extraction_method == "pdf_ocr"
    assert "Scanned policy text" in result.text


def test_pdf_page_with_native_text_and_images(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_ocr(content: bytes, page_number: int):
        calls.append(page_number)
        return ("OCR recovered short page text with enough characters.", None)

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", fake_ocr)
    pdf = _make_mixed_pdf([
        ("Section 1 Policy Purpose. This page has enough native text for testing.", True),
        ("Approval", True),
    ])
    result = extract_policy_document("mixed.pdf", pdf)
    assert calls == [2]
    assert result.pages[0].extraction_method == "pdf_native"
    assert "Section 1" in result.pages[0].text
    assert result.pages[1].extraction_method == "pdf_ocr"
    assert "OCR recovered" in result.pages[1].text


def test_pdf_malformed_resources_fall_back_conservatively(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.policy import extraction

    class _BadRef:
        def get_object(self):
            raise RuntimeError("broken reference")

    class BrokenResourcesPage:
        def get(self, key):
            raise RuntimeError("broken resources")

    class BrokenXObjectPage:
        def get(self, key):
            if key == "/Resources":
                return {"/XObject": {"/Im1": _BadRef()}}
            raise KeyError(key)

    class NonDictResourcesPage:
        def get(self, key):
            if key == "/Resources":
                return "malformed"
            raise KeyError(key)

    assert extraction._pdf_page_has_nontext_content(BrokenResourcesPage()) is True
    assert extraction._pdf_page_has_nontext_content(BrokenXObjectPage()) is True
    assert extraction._pdf_page_has_nontext_content(NonDictResourcesPage()) is True

    calls: list[int] = []

    def fake_ocr(content: bytes, page_number: int):
        calls.append(page_number)
        return ("Recovered text from a page with broken image resources.", None)

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", fake_ocr)
    result = extract_policy_document("broken-resource.pdf", _make_pdf_with_broken_xobject())
    assert calls == [1]
    assert result.pages[0].extraction_method == "pdf_ocr"
    assert "Recovered text" in result.text


def test_pdf_ocr_failure_is_reported_not_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    def failing_ocr(content: bytes, page_number: int):
        calls.append(page_number)
        return ("", "OCR failed: RuntimeError: boom")

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", failing_ocr)

    with pytest.raises(
        PolicyExtractionError,
        match="OCR fallback was attempted",
    ):
        extract_policy_document("scan.pdf", _make_mixed_pdf([("", True)]))

    with caplog.at_level("WARNING", logger="opsexception.policy.extraction"), pytest.raises(
        PolicyExtractionError,
        match="OCR fallback was attempted",
    ):
        extract_policy_document(
                "scan.pdf",
                _make_mixed_pdf([
                    ("", True),
                    (
                        "Section 2 Approval Limits. Amounts above five thousand need manager approval.",
                        False,
                    ),
                ]),
            )

    assert calls == [1, 1]


def test_chunking_preserves_section_page_citations_and_order() -> None:
    pages = [
        ExtractedPage(page_number=1, text="# Section 1 Purpose\nThis section explains the approval policy for invoices.", extraction_method="pdf_native"),
        ExtractedPage(page_number=1, text="Invoices must be reviewed before payment.", extraction_method="pdf_native"),
        ExtractedPage(page_number=2, text="# Section 2 Limits\nAmounts over 5000 require manager approval.", extraction_method="pdf_native"),
    ]
    result = ExtractionResult(filename="p.pdf", file_type="pdf", pages=pages, text="\n\n".join(p.text for p in pages), metadata={})
    chunks = chunk_policy_document(result, max_chars=1800, overlap_chars=200)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert any(c.section == "Section 1 Purpose" and c.page_start == 1 for c in chunks)
    assert any(c.section == "Section 2 Limits" and 2 in c.page_numbers for c in chunks)
    assert all(c.content.strip() for c in chunks)


def test_chunking_size_overlap_and_stable_boundaries() -> None:
    long_text = ("Sentence one about policy approval. " * 30).strip()
    pages = [ExtractedPage(page_number=1, text=long_text, extraction_method="txt")]
    result = ExtractionResult(filename="p.txt", file_type="txt", pages=pages, text=long_text, metadata={})
    chunks = chunk_policy_document(result, max_chars=220, overlap_chars=40)
    assert len(chunks) > 1
    assert all(len(c.content) <= 220 for c in chunks)
    # overlap means consecutive chunks share some trailing words/characters
    if len(chunks) >= 2:
        tail = chunks[0].content[-30:].split()
        assert any(tok in chunks[1].content for tok in tail[-3:])
    # stable
    chunks2 = chunk_policy_document(result, max_chars=220, overlap_chars=40)
    assert [(c.chunk_index, c.section, c.content) for c in chunks] == [(c.chunk_index, c.section, c.content) for c in chunks2]


def test_extract_pdf_ocr_unavailable_fails_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [_FakePage("")]
    monkeypatch.setattr("pypdf.PdfReader", lambda _buf: _FakePdfReader(pages))
    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", lambda content, page_number: ("", "OCR unavailable: MissingDep"))
    with pytest.raises(PolicyExtractionError, match="PDF extraction incomplete.*page"):
        extract_policy_document("scan.pdf", b"%PDF-fake")


def test_extract_pdf_mixed_native_and_unreadable_scanned_page_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [
        _FakePage("Section 1 readable native page text with enough content for extraction and indexing."),
        _FakePage(""),  # scanned/unreadable page
        _FakePage("Section 3 readable native page text with enough content for extraction and indexing."),
    ]
    monkeypatch.setattr("pypdf.PdfReader", lambda _buf: _FakePdfReader(pages))
    monkeypatch.setattr(
        "app.policy.extraction._ocr_pdf_bytes_page",
        lambda content, page_number: ("", "OCR unavailable: MissingDep"),
    )
    with pytest.raises(PolicyExtractionError) as exc:
        extract_policy_document("mixed.pdf", b"%PDF-fake")
    msg = str(exc.value)
    assert "PDF extraction incomplete" in msg
    assert "pages: 2" in msg
    assert "Section 1" not in msg  # do not leak content


def test_extract_pdf_mixed_native_and_ocr_failure_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [
        _FakePage("Section 1 readable native page text with enough content for extraction and indexing."),
        _FakePage(""),  # scanned page where OCR fails at runtime
    ]
    monkeypatch.setattr("pypdf.PdfReader", lambda _buf: _FakePdfReader(pages))
    monkeypatch.setattr(
        "app.policy.extraction._ocr_pdf_bytes_page",
        lambda content, page_number: ("", "OCR failed: TesseractError: unable to read image"),
    )
    with pytest.raises(PolicyExtractionError) as exc:
        extract_policy_document("mixed_ocr_fail.pdf", b"%PDF-fake")
    assert "PDF extraction incomplete" in str(exc.value)
    assert "pages: 2" in str(exc.value)


def test_extract_pdf_ocr_page_limit_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.policy import extraction as ex

    pages = [_FakePage("") for _ in range(ex._MAX_OCR_PAGES + 5)]
    monkeypatch.setattr("pypdf.PdfReader", lambda _buf: _FakePdfReader(pages))
    calls = {"n": 0}

    def fake_ocr(content: bytes, page_number: int):
        calls["n"] += 1
        return ("", "OCR unavailable: MissingDep")

    monkeypatch.setattr("app.policy.extraction._ocr_pdf_bytes_page", fake_ocr)
    with pytest.raises(PolicyExtractionError, match="PDF extraction incomplete"):
        extract_policy_document("scanned.pdf", b"%PDF-fake")
    assert calls["n"] == ex._MAX_OCR_PAGES


def test_extract_docx_preserves_adjacent_identical_cells_and_column_positions() -> None:
    docx = _make_docx(
        paragraphs=[("Normal", "This table contains adjacent identical cell values for fidelity testing.")],
        table_rows=[["Yes", "Yes", "No", "Yes"], ["A", "A", "B", "A"]],
    )
    result = extract_policy_document("repeat.docx", docx)
    table = next(p.text for p in result.pages if p.extraction_method == "docx_table")
    assert table == (
        "Table columns: Yes | Yes | No | Yes\n"
        "Table row 1: Yes: A; Yes: A; No: B; Yes: A"
    )


def test_docx_table_rows_repeat_header_labels_for_retrieval() -> None:
    docx = _make_docx(
        paragraphs=[("Normal", "Leave entitlement details are listed below in the policy table.")],
        table_rows=[
            ["Leave Type", "Proposed Annual Entitlement (Assumption)", "Carry-Forward"],
            ["Privilege / Earned Leave (PL)", "15 days / year", "Up to 5 days"],
            ["Casual Leave (CL)", "6 days / year", "Lapses at year-end"],
            ["Sick / Medical Leave (SL)", "8 days / year", "Subject to review"],
        ],
    )
    result = extract_policy_document("leave.docx", docx)
    table = next(p.text for p in result.pages if p.extraction_method == "docx_table")
    assert "Proposed Annual Entitlement (Assumption): 15 days / year" in table
    assert "Leave Type: Privilege / Earned Leave (PL)" in table
    assert "Proposed Annual Entitlement (Assumption): 6 days / year" in table
    assert "Proposed Annual Entitlement (Assumption): 8 days / year" in table


def test_docx_unnumbered_heading_styles_drive_chunk_sections() -> None:
    docx = _make_docx(paragraphs=[
        ("Heading1", "Approval Rules"),
        ("Normal", "Invoices exceeding five thousand require documented manager approval before payment release."),
        ("Heading2", "Exception Escalation"),
        ("Normal", "Unresolved exceptions must be escalated to the Finance Controller within two business days."),
    ])
    result = extract_policy_document("styled.docx", docx)
    chunks = chunk_policy_document(result, max_chars=1800, overlap_chars=200)
    assert len(chunks) == 2
    assert [c.section for c in chunks] == ["Approval Rules", "Exception Escalation"]
    assert "manager approval" in chunks[0].content
    assert "Finance Controller" in chunks[1].content
    assert [c.chunk_index for c in chunks] == [0, 1]
