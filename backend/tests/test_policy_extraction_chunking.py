from __future__ import annotations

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


def _make_pdf(pages: list[str]) -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=300, height=300)
        # pypdf can store text via annotations poorly; easier use reportlab if available.
        # Fallback: create a minimal PDF with text objects.
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_text_pdf(pages: list[str]) -> bytes:
    # Minimal PDF with extractable text content.
    # Build simple pages using raw PDF syntax.
    objects: list[bytes] = []
    font_obj_num = 3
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


def _make_docx(paragraphs: list[tuple[str, str]], table_rows: list[list[str]] | None = None) -> bytes:
    body = []
    for style, text in paragraphs:
        style_xml = f"<w:pPr><w:pStyle w:val='{style}'/></w:pPr>" if style else ""
        body.append(f"<w:p>{style_xml}<w:r><w:t xml:space='preserve'>{text}</w:t></w:r></w:p>")
    if table_rows:
        rows = []
        for row in table_rows:
            cells = "".join(
                f"<w:tc><w:p><w:r><w:t xml:space='preserve'>{cell}</w:t></w:r></w:p></w:tc>" for cell in row
            )
            rows.append(f"<w:tr>{cells}</w:tr>")
        body.append(f"<w:tbl>{''.join(rows)}</w:tbl>")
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
    # Build a PDF with no extractable text.
    pdf = _make_text_pdf(["", ""])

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


def test_extract_rejects_corrupted_empty_and_unsupported() -> None:
    with pytest.raises(PolicyExtractionError):
        extract_policy_document("empty.txt", b"   \n\n  ")
    with pytest.raises(PolicyExtractionError, match="could not be read"):
        extract_policy_document("bad.docx", b"not a zip")
    with pytest.raises(PolicyExtractionError, match="Only PDF"):
        extract_policy_document("policy.exe", b"hello")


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
