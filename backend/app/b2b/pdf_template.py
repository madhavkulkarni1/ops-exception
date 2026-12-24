"""Fixed-version supplier PDF invoice template: generation, extraction and validation.

Only this single fixed template layout is accepted. Variable values and line
counts are supported; unknown templates, malformed fields and arithmetic errors
are rejected and flagged for human review.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from pypdf import PdfReader

from app.b2b.seeds import PRODUCT_SKUS, VENDOR_CODES
from app.shared.config import redact_text, settings

TEMPLATE_HEADER = "SUPPLIER INVOICE"
SUPPORTED_TEMPLATE_VERSIONS = frozenset({"B2B-SUPPLIER-INVOICE-V1"})
CURRENT_TEMPLATE_VERSION = "B2B-SUPPLIER-INVOICE-V1"

_REQUIRED_FIELDS = (
    "TEMPLATE_VERSION",
    "SUPPLIER_INVOICE_NUMBER",
    "VENDOR_CODE",
    "VENDOR_NAME",
    "PO_NUMBER",
    "INVOICE_DATE",
    "CURRENCY",
    "LINES",
    "SUBTOTAL",
    "TAX_AMOUNT",
    "TOTAL",
)
_MONEY_2 = Decimal("0.01")
_QTY_3 = Decimal("0.001")
_TAX_RATE_3 = Decimal("0.001")
_NUMERIC_RE = re.compile(r"^-?\d+(?:\.(\d+))?$")
_CODE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PdfValidationError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = redact_text(detail)
        super().__init__(self.detail)


@dataclass(frozen=True)
class ExtractedLine:
    line_number: int
    sku: str
    quantity: Decimal
    unit_price: Decimal
    tax_rate: Decimal
    subtotal: Decimal
    tax_amount: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class ExtractedInvoice:
    template_version: str
    supplier_invoice_number: str
    vendor_code: str
    vendor_name: str
    po_number: str
    invoice_date: date
    currency: str
    lines: list[ExtractedLine] = field(default_factory=list)
    subtotal: Decimal = Decimal("0.00")
    tax_amount: Decimal = Decimal("0.00")
    total: Decimal = Decimal("0.00")


def _parse_decimal(raw: str, *, scale: int, field_name: str) -> Decimal:
    match = _NUMERIC_RE.match(raw)
    if not match or len(match.group(1) or "") > scale:
        raise PdfValidationError("field_format_error", f"Invalid decimal format for {field_name}.")
    try:
        return Decimal(raw).quantize(Decimal(1).scaleb(-scale))
    except InvalidOperation as exc:
        raise PdfValidationError("field_format_error", f"Invalid decimal for {field_name}.") from exc


def _parse_int(raw: str, *, field_name: str) -> int:
    if not re.match(r"^\d+$", raw):
        raise PdfValidationError("field_format_error", f"Invalid integer for {field_name}.")
    return int(raw)


def extract_invoice_pdf(pdf_bytes: bytes, *, strict: bool = True) -> ExtractedInvoice:
    """Extract and validate field format and arithmetic from the fixed PDF template.

    With ``strict=False`` the fixed layout and field formats are still enforced,
    but arithmetic mismatches are returned for authorized human correction.
    """
    if not pdf_bytes.startswith(b"%PDF-"):
        raise PdfValidationError("invalid_pdf", "Uploaded file is not a PDF document.")
    if len(pdf_bytes) > settings.max_upload_bytes:
        raise PdfValidationError("file_too_large", "PDF exceeds the configured upload size limit.")
    if b"%%EOF" not in pdf_bytes[-2048:]:
        raise PdfValidationError("invalid_pdf", "PDF trailer is missing.")

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted or not reader.pages:
            raise PdfValidationError("invalid_pdf", "PDF is encrypted or has no pages.")
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except PdfValidationError:
        raise
    except Exception as exc:
        raise PdfValidationError("extraction_failed", "PDF text extraction failed.") from exc

    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not raw_lines or raw_lines[0] != TEMPLATE_HEADER:
        raise PdfValidationError("unsupported_template", "Missing fixed supplier invoice header.")

    fields: dict[str, str] = {}
    line_rows: list[str] = []
    for raw in raw_lines[1:]:
        if raw.startswith("LINE|"):
            line_rows.append(raw)
            continue
        if "=" not in raw:
            raise PdfValidationError("field_format_error", "Unexpected line in fixed PDF template.")
        key, value = raw.split("=", 1)
        key = key.strip()
        if key not in _REQUIRED_FIELDS:
            raise PdfValidationError("field_format_error", "Unknown field in fixed PDF template.")
        if key in fields:
            raise PdfValidationError("field_format_error", "Duplicate field in fixed PDF template.")
        fields[key] = value.strip()

    missing = set(_REQUIRED_FIELDS) - set(fields)
    if missing:
        raise PdfValidationError(
            "missing_required_field", f"Missing required fields: {', '.join(sorted(missing))}."
        )

    version = fields["TEMPLATE_VERSION"]
    if version not in SUPPORTED_TEMPLATE_VERSIONS:
        raise PdfValidationError("unsupported_template", "Unsupported invoice template version.")

    vendor_code = fields["VENDOR_CODE"]
    if vendor_code not in VENDOR_CODES:
        raise PdfValidationError("field_format_error", "Unknown vendor code in invoice.")
    vendor_name = fields["VENDOR_NAME"]
    if not vendor_name or len(vendor_name) > 200 or "\n" in vendor_name:
        raise PdfValidationError("field_format_error", "Invalid vendor name in invoice.")
    supplier_invoice_number = fields["SUPPLIER_INVOICE_NUMBER"]
    po_number = fields["PO_NUMBER"]
    if not _CODE_RE.match(supplier_invoice_number) or not _CODE_RE.match(po_number):
        raise PdfValidationError("field_format_error", "Invalid supplier invoice or PO reference format.")
    currency = fields["CURRENCY"]
    if not re.match(r"^[A-Z]{3}$", currency):
        raise PdfValidationError("field_format_error", "Invalid currency format.")

    invoice_date_raw = fields["INVOICE_DATE"]
    if not _DATE_RE.match(invoice_date_raw):
        raise PdfValidationError("field_format_error", "Invalid invoice date format.")
    try:
        invoice_date = date.fromisoformat(invoice_date_raw)
    except ValueError as exc:
        raise PdfValidationError("field_format_error", "Invalid invoice date.") from exc

    declared_line_count = _parse_int(fields["LINES"], field_name="LINES")
    if declared_line_count < 1 or declared_line_count > 50:
        raise PdfValidationError("line_count_mismatch", "Invalid number of invoice lines.")
    if len(line_rows) != declared_line_count:
        raise PdfValidationError("line_count_mismatch", "Declared line count does not match PDF lines.")

    lines: list[ExtractedLine] = []
    seen_skus: set[str] = set()
    for expected_no, raw in enumerate(line_rows, start=1):
        parts = raw.split("|")
        if len(parts) != 9:
            raise PdfValidationError("field_format_error", "Invalid fixed line-item format.")
        try:
            line_no = _parse_int(parts[1], field_name="LINE_NUMBER")
        except PdfValidationError as exc:
            raise PdfValidationError("field_format_error", "Invalid line number.") from exc
        if line_no != expected_no:
            raise PdfValidationError("line_count_mismatch", "Invoice line numbers are not sequential.")
        sku = parts[2]
        if sku not in PRODUCT_SKUS:
            raise PdfValidationError("unknown_sku", "Invoice references an unknown SKU.")
        if sku in seen_skus:
            raise PdfValidationError("duplicate_line_sku", "Duplicate SKU in invoice lines.")
        seen_skus.add(sku)

        quantity = _parse_decimal(parts[3], scale=3, field_name="quantity")
        unit_price = _parse_decimal(parts[4], scale=2, field_name="unit_price")
        tax_rate = _parse_decimal(parts[5], scale=3, field_name="tax_rate")
        subtotal = _parse_decimal(parts[6], scale=2, field_name="subtotal")
        tax_amount = _parse_decimal(parts[7], scale=2, field_name="tax_amount")
        line_total = _parse_decimal(parts[8], scale=2, field_name="line_total")

        if quantity <= 0 or unit_price < 0 or tax_rate < 0:
            raise PdfValidationError("field_format_error", "Invalid quantity, price or tax rate.")
        if strict:
            expected_subtotal = (quantity * unit_price).quantize(_MONEY_2)
            expected_tax = (subtotal * tax_rate / Decimal(100)).quantize(_MONEY_2)
            if (
                subtotal != expected_subtotal
                or tax_amount != expected_tax
                or line_total != subtotal + tax_amount
            ):
                raise PdfValidationError("line_arithmetic_error", "Line arithmetic does not balance.")

        lines.append(
            ExtractedLine(
                line_number=line_no,
                sku=sku,
                quantity=quantity,
                unit_price=unit_price,
                tax_rate=tax_rate,
                subtotal=subtotal,
                tax_amount=tax_amount,
                line_total=line_total,
            )
        )

    subtotal = _parse_decimal(fields["SUBTOTAL"], scale=2, field_name="SUBTOTAL")
    tax_amount = _parse_decimal(fields["TAX_AMOUNT"], scale=2, field_name="TAX_AMOUNT")
    total = _parse_decimal(fields["TOTAL"], scale=2, field_name="TOTAL")
    if strict:
        sum_subtotal = sum((line.subtotal for line in lines), Decimal("0.00"))
        sum_tax = sum((line.tax_amount for line in lines), Decimal("0.00"))
        if subtotal != sum_subtotal:
            raise PdfValidationError("subtotal_mismatch", "Invoice subtotal does not match line items.")
        if tax_amount != sum_tax:
            raise PdfValidationError("tax_mismatch", "Invoice tax does not match line items.")
        if total != subtotal + tax_amount:
            raise PdfValidationError("total_mismatch", "Invoice total does not equal subtotal plus tax.")

    return ExtractedInvoice(
        template_version=version,
        supplier_invoice_number=supplier_invoice_number,
        vendor_code=vendor_code,
        vendor_name=vendor_name,
        po_number=po_number,
        invoice_date=invoice_date,
        currency=currency,
        lines=lines,
        subtotal=subtotal,
        tax_amount=tax_amount,
        total=total,
    )


def validate_invoice_identity(
    extracted: ExtractedInvoice,
    *,
    vendor_code: str,
    vendor_name: str,
    po_number: str,
    po_vendor_id: str,
    vendor_id: str,
    po_currency: str,
    po_skus: set[str],
) -> list[str]:
    """Validate identity, PO linkage, bill number and SKU membership."""
    errors: list[str] = []
    if extracted.vendor_code != vendor_code or extracted.vendor_name != vendor_name:
        errors.append("identity_mismatch")
    if extracted.po_number != po_number or vendor_id != po_vendor_id:
        errors.append("po_mismatch")
    if extracted.currency != po_currency:
        errors.append("currency_mismatch")
    if any(line.sku not in po_skus for line in extracted.lines):
        errors.append("sku_not_in_po")
    return errors


def generate_invoice_pdf(invoice: ExtractedInvoice) -> bytes:
    """Generate a PDF conforming to the fixed template (development and test helper)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    y = 800
    step = 16

    def write(text: str) -> None:
        nonlocal y
        pdf.drawString(40, y, text)
        y -= step

    write(TEMPLATE_HEADER)
    write(f"TEMPLATE_VERSION={invoice.template_version}")
    write(f"SUPPLIER_INVOICE_NUMBER={invoice.supplier_invoice_number}")
    write(f"VENDOR_CODE={invoice.vendor_code}")
    write(f"VENDOR_NAME={invoice.vendor_name}")
    write(f"PO_NUMBER={invoice.po_number}")
    write(f"INVOICE_DATE={invoice.invoice_date.isoformat()}")
    write(f"CURRENCY={invoice.currency}")
    write(f"LINES={len(invoice.lines)}")
    for line in invoice.lines:
        write(
            f"LINE|{line.line_number}|{line.sku}|{line.quantity:.3f}|{line.unit_price:.2f}|"
            f"{line.tax_rate:.3f}|{line.subtotal:.2f}|{line.tax_amount:.2f}|{line.line_total:.2f}"
        )
    write(f"SUBTOTAL={invoice.subtotal:.2f}")
    write(f"TAX_AMOUNT={invoice.tax_amount:.2f}")
    write(f"TOTAL={invoice.total:.2f}")
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
