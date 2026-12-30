"""General supplier PDF invoice extraction: deterministic first, OCR for scans,
optional LLM only for ambiguous/missing fields.

Every extracted value keeps its confidence, method and source page references.
Missing values are never invented; they stay ``None`` with zero confidence and
are flagged for human review.
"""

from __future__ import annotations

import io
import json
import logging
import re
import shutil
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pytesseract
from pypdf import PdfReader

from app.shared.config import redact_text, settings
from app.shared.ollama import OllamaClientError, chat_completion

logger = logging.getLogger("opsexception.invoice_extraction")
MANDATORY_FIELDS = (
    "supplier_invoice_number",
    "invoice_date",
    "supplier_name",
    "currency",
    "subtotal",
    "tax_amount",
    "total",
)
FIELD_NAMES = (
    "supplier_invoice_number",
    "invoice_date",
    "due_date",
    "supplier_name",
    "supplier_gstin",
    "buyer_name",
    "buyer_gstin",
    "po_number",
    "currency",
    "subtotal",
    "tax_amount",
    "total",
)

_GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")
_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}")
_MONEY_RE = re.compile(r"[-+]?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})|[-+]?\d+(?:\.\d{1,2})")
_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d{1,4})?")
_CURRENCY_SYMBOLS = {"₹": "INR", "Rs": "INR", "$": "USD", "€": "EUR", "£": "GBP"}
_MONEY_TOLERANCE = Decimal("0.05")
_LINE_TOLERANCE = Decimal("0.02")

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%m/%d/%Y",
)


class InvoiceExtractionError(ValueError):
    """Raised when a PDF cannot be read or is invalid."""


@dataclass(frozen=True)
class FieldValue:
    value: str | None = None
    confidence: float = 0.0
    method: str = "missing"
    page_refs: list[int] = field(default_factory=list)
    evidence: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ExtractedItemLine:
    line_number: int
    description: FieldValue = field(default_factory=FieldValue)
    item_code: FieldValue = field(default_factory=FieldValue)
    quantity: FieldValue = field(default_factory=FieldValue)
    unit_price: FieldValue = field(default_factory=FieldValue)
    tax_rate: FieldValue = field(default_factory=FieldValue)
    subtotal: FieldValue = field(default_factory=FieldValue)
    tax_amount: FieldValue = field(default_factory=FieldValue)
    line_total: FieldValue = field(default_factory=FieldValue)
    page_refs: list[int] = field(default_factory=list)
    confidence: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class InvoiceExtractionDraft:
    fields: dict[str, FieldValue] = field(default_factory=dict)
    lines: list[ExtractedItemLine] = field(default_factory=list)
    extraction_mode: str = "digital"
    provider: str = "deterministic"
    warnings: list[str] = field(default_factory=list)
    validation_errors: list[str] = field(default_factory=list)
    page_texts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.fields:
            self.fields = {name: FieldValue() for name in FIELD_NAMES}

    @property
    def overall_confidence(self) -> float:
        values = [self.fields[name].confidence for name in MANDATORY_FIELDS]
        if not values:
            return 0.0
        return round(sum(values) / len(values), 4)

    def to_dict(self) -> dict:
        return {
            "fields": {
                name: value.to_dict() if hasattr(value, "to_dict") else dict(value)
                for name, value in self.fields.items()
            },
            "lines": [
                line.to_dict() if hasattr(line, "to_dict") else dict(line)
                for line in self.lines
            ],
            "extraction_mode": self.extraction_mode,
            "provider": self.provider,
            "warnings": list(self.warnings),
            "validation_errors": list(self.validation_errors),
            "overall_confidence": self.overall_confidence,
        }

    @classmethod
    def from_dict(cls, data: dict) -> InvoiceExtractionDraft:
        """Rehydrate a draft from persisted JSON without losing field provenance."""
        field_names = set(FieldValue().to_dict())
        line_names = set(ExtractedItemLine(line_number=1).to_dict())
        line_field_keys = line_names - {"line_number", "page_refs", "confidence"}

        def field_from(value: object) -> FieldValue:
            raw = value if isinstance(value, dict) else {}
            return FieldValue(**{k: v for k, v in raw.items() if k in field_names})

        fields = {name: field_from(value) for name, value in data.get("fields", {}).items()}
        lines: list[ExtractedItemLine] = []
        for raw in data.get("lines", []):
            if isinstance(raw, ExtractedItemLine):
                lines.append(raw)
                continue
            if not isinstance(raw, dict):
                continue
            kwargs = {
                k: field_from(v) if isinstance(v, dict) and k in line_field_keys else v
                for k, v in raw.items()
                if k in line_names
            }
            kwargs.setdefault("line_number", len(lines) + 1)
            lines.append(ExtractedItemLine(**kwargs))
        return cls(
            fields=fields,
            lines=lines,
            extraction_mode=data.get("extraction_mode", "digital"),
            provider=data.get("provider", "deterministic"),
            warnings=list(data.get("warnings", [])),
            validation_errors=list(data.get("validation_errors", [])),
        )


def _tesseract_cmd() -> str | None:
    if settings.tesseract_cmd:
        return settings.tesseract_cmd
    found = shutil.which("tesseract")
    if found:
        return found
    windows_default = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    return windows_default if Path(windows_default).is_file() else None


def _validate_pdf(pdf_bytes: bytes) -> None:
    if not pdf_bytes.startswith(b"%PDF-"):
        raise InvoiceExtractionError("Uploaded file is not a PDF document.")
    if not pdf_bytes or len(pdf_bytes) > settings.max_upload_bytes:
        raise InvoiceExtractionError("PDF is empty or exceeds the configured upload size limit.")
    if b"%%EOF" not in pdf_bytes[-2048:]:
        raise InvoiceExtractionError("PDF trailer is missing.")
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted or not reader.pages:
            raise InvoiceExtractionError("PDF is encrypted or has no pages.")
        for page in reader.pages:
            page.extract_text()
    except InvoiceExtractionError:
        raise
    except Exception as exc:
        raise InvoiceExtractionError("PDF text extraction failed.") from exc


def _ocr_page(pdf_bytes: bytes, page_index: int) -> str | None:
    if not settings.ocr_enabled:
        return None
    cmd = _tesseract_cmd()
    if not cmd:
        return None
    pytesseract.pytesseract.tesseract_cmd = cmd
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(pdf_bytes)
        if page_index >= len(pdf):
            return None
        bitmap = pdf[page_index].render(scale=max(72, settings.ocr_dpi) / 72)
        image = bitmap.to_pil()
        return pytesseract.image_to_string(image, lang=settings.ocr_language, config="--psm 6")
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("OCR failed for page %d: %s", page_index + 1, type(exc).__name__)
        return None


def _page_lines(pdf_bytes: bytes) -> tuple[list[str], str, list[str]]:
    """Return page texts, extraction mode and warnings."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    page_texts: list[str] = []
    warnings: list[str] = []
    ocr_pages = 0
    for index, page in enumerate(reader.pages):
        digital = (page.extract_text() or "").strip()
        if len(digital) < settings.invoice_min_text_chars_per_page:
            ocr_text = (_ocr_page(pdf_bytes, index) or "").strip()
            if len(ocr_text) > len(digital):
                page_texts.append(ocr_text)
                ocr_pages += 1
            else:
                page_texts.append(digital)
        else:
            page_texts.append(digital)
    mode = "digital"
    if ocr_pages and ocr_pages == len(page_texts):
        mode = "ocr"
    elif ocr_pages:
        mode = "hybrid"
    if mode in ("ocr", "hybrid"):
        warnings.append("ocr_applied:scanned_or_low_text_pages")
    if settings.ocr_enabled and not _tesseract_cmd():
        warnings.append("ocr_unavailable:tesseract_not_installed")
    return page_texts, mode, warnings


def _numbered_lines(page_texts: list[str]) -> list[tuple[int, str]]:
    rows: list[tuple[int, str]] = []
    for page_no, text in enumerate(page_texts, start=1):
        for raw in text.splitlines():
            cleaned = re.sub(r"\s+", " ", raw).strip()
            if cleaned:
                rows.append((page_no, cleaned))
    return rows


def _parse_money(raw: str) -> str | None:
    cleaned = raw.replace(",", "").replace(" ", "")
    try:
        return str(Decimal(cleaned).quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        return None


def _parse_quantity(raw: str) -> str | None:
    try:
        return str(Decimal(raw.replace(",", "")).quantize(Decimal("0.001")))
    except (InvalidOperation, ValueError):
        return None


def _parse_date(raw: str) -> str | None:
    text = raw.strip().rstrip(".,")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _labeled_value(
    rows: list[tuple[int, str]], pattern: re.Pattern[str], *, confidence: float = 0.95
) -> FieldValue:
    for page_no, line in rows:
        match = pattern.search(line)
        if match:
            raw = match.group(1).strip(" :|-")
            return FieldValue(
                value=redact_text(raw)[:255],
                confidence=confidence,
                method="deterministic",
                page_refs=[page_no],
                evidence=redact_text(line)[:255],
            )
    return FieldValue()


def _extract_currency(rows: list[tuple[int, str]]) -> FieldValue:
    iso_pattern = re.compile(
        r"(?i)(?:currency|curr\.?|payable\s+in|amount\s+in)\s*[:#-]?\s*\b(USD|INR|EUR|GBP|AUD|CAD|SGD|JPY|CHF|AED)\b"
    )
    for page_no, line in rows:
        match = iso_pattern.search(line)
        if match:
            return FieldValue(
                value=match.group(1).upper(),
                confidence=0.98,
                method="deterministic",
                page_refs=[page_no],
                evidence=redact_text(line)[:255],
            )
    for page_no, line in rows:
        for symbol, code in _CURRENCY_SYMBOLS.items():
            if symbol in line:
                return FieldValue(
                    value=code,
                    confidence=0.82,
                    method="deterministic",
                    page_refs=[page_no],
                    evidence=redact_text(line)[:255],
                )
    return FieldValue()


def _extract_gstins(rows: list[tuple[int, str]]) -> tuple[FieldValue, FieldValue]:
    supplier = FieldValue()
    buyer = FieldValue()
    for page_no, line in rows:
        match = _GSTIN_RE.search(line)
        if not match:
            continue
        gstin = match.group(0)
        lowered = line.lower()
        value = FieldValue(
            value=gstin,
            confidence=0.97,
            method="deterministic",
            page_refs=[page_no],
            evidence=redact_text(line)[:255],
        )
        if "buyer" in lowered or "bill to" in lowered or "customer" in lowered or "consignee" in lowered:
            if buyer.value is None:
                buyer = value
        elif (
            ("supplier" in lowered or "vendor" in lowered or "sold by" in lowered or "bill from" in lowered)
            and supplier.value is None
        ):
            supplier = value
    if supplier.value is None or buyer.value is None:
        # Contextual assignment based on the position of the GSTIN relative to
        # supplier/buyer headers on the same page.
        context = "unknown"
        for page_no, line in rows:
            lowered = line.lower()
            if any(key in lowered for key in ("bill to", "buyer", "customer", "consignee", "sold to")):
                context = "buyer"
            elif any(key in lowered for key in ("supplier", "vendor", "sold by", "bill from", "from:")):
                context = "supplier"
            for gstin in _GSTIN_RE.findall(line):
                value = FieldValue(
                    value=gstin,
                    confidence=0.85,
                    method="deterministic",
                    page_refs=[page_no],
                    evidence=redact_text(line)[:255],
                )
                if context == "buyer" and buyer.value is None:
                    buyer = value
                elif context == "supplier" and supplier.value is None:
                    supplier = value
    return supplier, buyer


def _extract_fields(rows: list[tuple[int, str]]) -> dict[str, FieldValue]:
    fields: dict[str, FieldValue] = {name: FieldValue() for name in FIELD_NAMES}

    fields["supplier_invoice_number"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:supplier\s+)?(?:invoice|bill|inv)\s*(?:no\.?|number|#)\s*[:#=-]?\s*([A-Za-z0-9][A-Za-z0-9._/ -]{0,63})"
        ),
    )
    fields["po_number"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:p\.?\s*o\.?|purchase\s+order)\s*(?:no\.?|number|#|ref(?:erence)?)?\s*[:#=-]?\s*([A-Za-z0-9][A-Za-z0-9._/-]{0,63})"
        ),
    )
    fields["invoice_date"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:invoice|bill|issue|document)\s*date\s*[:#=-]?\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/ .]\d{1,2}[-/ .]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
        ),
    )
    fields["due_date"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:due|payment)\s*date\s*[:#=-]?\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/ .]\d{1,2}[-/ .]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
        ),
    )
    fields["supplier_name"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:supplier|vendor|sold\s+by|bill\s+from|from)\s*(?:name)?\s*[:|-]\s*(.+)"
        ),
        confidence=0.9,
    )
    fields["buyer_name"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:bill\s+to|buyer|customer|consignee|sold\s+to)\s*(?:name)?\s*[:|-]\s*(.+)"
        ),
        confidence=0.9,
    )
    fields["supplier_gstin"], fields["buyer_gstin"] = _extract_gstins(rows)
    fields["currency"] = _extract_currency(rows)

    fields["subtotal"] = _labeled_value(
        rows,
        re.compile(r"(?i)\b(?:sub\s*total|subtotal)\s*[:#=-]?\s*(" + _MONEY_RE.pattern + r")"),
    )
    fields["tax_amount"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:total\s*(?:tax|gst|vat)|tax\s*amount|gst\s*amount|vat\s*amount)\s*[:#=-]?\s*("
            + _MONEY_RE.pattern
            + r")"
        ),
    )
    fields["total"] = _labeled_value(
        rows,
        re.compile(
            r"(?i)\b(?:grand\s*total|invoice\s*total|total\s*(?:amount|payable|due)|amount\s*payable|balance\s*due|total)\s*[:#=-]?\s*("
            + _MONEY_RE.pattern
            + r")"
        ),
    )

    for name in ("invoice_date", "due_date"):
        item = fields[name]
        if item.value:
            parsed = _parse_date(item.value)
            fields[name] = replace(item, value=parsed, confidence=item.confidence if parsed else 0.0)
    for name in ("subtotal", "tax_amount", "total"):
        item = fields[name]
        if item.value:
            parsed = _parse_money(item.value)
            fields[name] = replace(item, value=parsed, confidence=item.confidence if parsed else 0.0)

    if fields["tax_amount"].value is None:
        components: list[Decimal] = []
        pages: list[int] = []
        evidences: list[str] = []
        pattern = re.compile(
            r"(?i)\b(?:cgst|sgst|igst|gst|vat|tax)\b[^0-9]{0,30}(" + _MONEY_RE.pattern + r")"
        )
        for page_no, line in rows:
            match = pattern.search(line)
            if match:
                parsed = _parse_money(match.group(1))
                if parsed is not None:
                    components.append(Decimal(parsed))
                    pages.append(page_no)
                    evidences.append(redact_text(line)[:255])
        if components:
            fields["tax_amount"] = FieldValue(
                value=str(sum(components, Decimal("0.00")).quantize(Decimal("0.01"))),
                confidence=0.8,
                method="deterministic_derived",
                page_refs=sorted(set(pages)),
                evidence=" | ".join(evidences[:3])[:255],
            )
    return fields


_HEADER_QTY_RE = re.compile(r"(?i)\b(?:qty|quantity|units?)\b")
_HEADER_PRICE_RE = re.compile(r"(?i)\b(?:rate|unit\s*price|price|unit\s*cost)\b")
_HEADER_AMOUNT_RE = re.compile(r"(?i)\b(?:amount|total|line\s*total|net\s*amount)\b")
_TOTALS_LINE_RE = re.compile(
    r"(?i)\b(?:sub\s*total|subtotal|grand\s*total|total\s*tax|tax\s*amount|amount\s*payable|balance\s*due|bank|terms|signature|authorized)\b"
)


def _split_row(line: str) -> list[str]:
    if "|" in line:
        return [part.strip() for part in line.split("|") if part.strip()]
    return [part.strip() for part in re.split(r"\s{2,}|\t+", line) if part.strip()]


_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "description": ("description", "item", "product", "particulars", "details"),
    "item_code": ("sku", "item_code", "item code", "code", "part_no", "part no"),
    "quantity": ("qty", "quantity", "units", "uom"),
    "unit_price": ("rate", "unit price", "price", "unit cost", "rate/unit"),
    "tax_rate": ("tax %", "tax%", "tax rate", "tax", "gst %", "gst%", "gst rate", "gst", "vat %", "vat"),
    "tax_amount": ("tax amt", "tax amount", "gst amt", "gst amount", "cgst", "sgst", "igst"),
    "subtotal": ("amount", "subtotal", "net amount", "line amount"),
    "line_total": ("total", "line total", "total amount", "grand total"),
}
_NUMERIC_COLUMNS = ("quantity", "unit_price", "tax_rate", "tax_amount", "subtotal", "line_total")


def _map_column(header: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", header).strip().lower().rstrip(":")
    for canonical, aliases in _COLUMN_ALIASES.items():
        if cleaned == canonical or cleaned in aliases:
            return canonical
    return None


def _extract_lines(rows: list[tuple[int, str]], fields: dict[str, FieldValue]) -> list[ExtractedItemLine]:
    header_index: int | None = None
    pipe_mode = False
    header_map: dict[str, int] = {}
    for index, (_, line) in enumerate(rows):
        if (
            _HEADER_QTY_RE.search(line)
            and (_HEADER_PRICE_RE.search(line) or _HEADER_AMOUNT_RE.search(line))
            and len(line) < 300
        ):
            header_index = index
            pipe_mode = "|" in line
            tokens = (
                [part.strip() for part in line.split("|") if part.strip()]
                if pipe_mode
                else line.split()
            )
            for position, token in enumerate(tokens):
                canonical = _map_column(token.strip(" :"))
                if canonical and canonical not in header_map:
                    header_map[canonical] = position
            break

    candidates: list[tuple[int, str]] = []
    if header_index is not None:
        for page_no, line in rows[header_index + 1 :]:
            if _TOTALS_LINE_RE.search(line):
                break
            if _HEADER_QTY_RE.search(line) and (
                _HEADER_PRICE_RE.search(line) or _HEADER_AMOUNT_RE.search(line)
            ):
                continue
            candidates.append((page_no, line))
    else:
        candidates = [
            (page_no, line)
            for page_no, line in rows
            if not _TOTALS_LINE_RE.search(line) and len(_NUM_RE.findall(line)) >= 3
        ]

    lines: list[ExtractedItemLine] = []
    for page_no, line in candidates:
        if header_map:
            tokens = (
                [part.strip() for part in line.split("|") if part.strip()]
                if pipe_mode
                else line.split()
            )
            parsed = _parse_mapped_row(tokens, header_map, page_no, pipe_mode)
        else:
            parsed = _parse_freeform_row(line, page_no)
        if parsed is not None:
            lines.append(replace(parsed, line_number=len(lines) + 1))
    return lines


def _number_field(raw: str | None, page_no: int, *, scale: int, confidence: float = 0.9) -> FieldValue:
    if raw is None:
        return FieldValue()
    cleaned = raw.strip().rstrip("%").replace(",", "")
    try:
        value = str(Decimal(cleaned).quantize(Decimal(1).scaleb(-scale)))
    except (InvalidOperation, ValueError):
        return FieldValue()
    return FieldValue(value=value, confidence=confidence, method="deterministic", page_refs=[page_no])


def _parse_mapped_row(
    tokens: list[str], header_map: dict[str, int], page_no: int, pipe_mode: bool
) -> ExtractedItemLine | None:
    numeric_order = sorted(
        ((name, position) for name, position in header_map.items() if name in _NUMERIC_COLUMNS),
        key=lambda entry: entry[1],
    )
    values: dict[str, str | None] = {}
    if pipe_mode:
        for name, position in header_map.items():
            values[name] = tokens[position] if position < len(tokens) else None
    else:
        # Space-delimited rows may wrap description words; align numeric columns
        # from the right, then treat the remaining prefix as the description.
        numeric_positions = [
            index for index, token in enumerate(tokens) if _NUM_RE.fullmatch(token.strip().rstrip("%"))
        ]
        if len(numeric_positions) < len(numeric_order):
            return None
        numeric_positions = numeric_positions[-len(numeric_order) :]
        for (name, _), position in zip(numeric_order, numeric_positions, strict=True):
            values[name] = tokens[position]
        values["description"] = " ".join(tokens[: numeric_positions[0]]) or None
        values["item_code"] = None

    qty = _number_field(values.get("quantity"), page_no, scale=3)
    unit_price = _number_field(values.get("unit_price"), page_no, scale=2)
    if qty.value is None or unit_price.value is None:
        return None
    subtotal = _number_field(values.get("subtotal"), page_no, scale=2)
    if subtotal.value is None:
        subtotal = FieldValue(
            value=str((Decimal(qty.value) * Decimal(unit_price.value)).quantize(Decimal("0.01"))),
            confidence=0.8,
            method="deterministic_derived",
            page_refs=[page_no],
        )
    tax_rate = _number_field(values.get("tax_rate"), page_no, scale=3)
    if tax_rate.value is None:
        tax_rate = FieldValue(value="0.000", confidence=0.6, method="deterministic_derived", page_refs=[page_no])
    tax_amount = _number_field(values.get("tax_amount"), page_no, scale=2)
    if tax_amount.value is None:
        tax_amount = FieldValue(
            value=str((Decimal(subtotal.value) * Decimal(tax_rate.value) / Decimal(100)).quantize(Decimal("0.01"))),
            confidence=0.7,
            method="deterministic_derived",
            page_refs=[page_no],
        )
    line_total = _number_field(values.get("line_total"), page_no, scale=2)
    if line_total.value is None:
        line_total = FieldValue(
            value=str((Decimal(subtotal.value) + Decimal(tax_amount.value)).quantize(Decimal("0.01"))),
            confidence=0.8,
            method="deterministic_derived",
            page_refs=[page_no],
        )
    description_raw = values.get("description")
    description = FieldValue(
        value=redact_text(description_raw)[:255] if description_raw else None,
        confidence=0.85 if description_raw else 0.0,
        method="deterministic",
        page_refs=[page_no],
    )
    code_raw = values.get("item_code")
    if not code_raw and description_raw:
        match = re.search(r"\b(?:SKU|ITEM)[- ]?([A-Za-z0-9._-]{2,32})\b", description_raw, re.IGNORECASE)
        code_raw = match.group(0) if match else None
    item_code = (
        FieldValue(value=code_raw, confidence=0.8, method="deterministic", page_refs=[page_no])
        if code_raw
        else FieldValue()
    )
    return _line_with_confidence(
        ExtractedItemLine(
            line_number=1,
            description=description,
            item_code=item_code,
            quantity=qty,
            unit_price=unit_price,
            tax_rate=tax_rate,
            subtotal=subtotal,
            tax_amount=tax_amount,
            line_total=line_total,
            page_refs=[page_no],
        )
    )


def _parse_freeform_row(line: str, page_no: int) -> ExtractedItemLine | None:
    numeric_tokens = list(_NUM_RE.finditer(line))
    if len(numeric_tokens) < 3:
        return None
    matches = [match.group(0) for match in numeric_tokens]
    qty_raw = matches[0]
    unit_price_raw = matches[1]
    total_raw = matches[-1]
    tax_rate = FieldValue(value="0.000", confidence=0.6, method="deterministic_derived", page_refs=[page_no])
    for match in numeric_tokens:
        if "%" in line[match.end() : match.end() + 2]:
            tax_rate = _number_field(match.group(0), page_no, scale=3, confidence=0.85)
            break
    qty = _number_field(qty_raw, page_no, scale=3)
    unit_price = _number_field(unit_price_raw, page_no, scale=2)
    line_total = _number_field(total_raw, page_no, scale=2)
    if qty.value is None or unit_price.value is None or line_total.value is None:
        return None
    subtotal = FieldValue(
        value=str((Decimal(qty.value) * Decimal(unit_price.value)).quantize(Decimal("0.01"))),
        confidence=0.8,
        method="deterministic_derived",
        page_refs=[page_no],
    )
    tax_amount = FieldValue(
        value=str((Decimal(subtotal.value) * Decimal(tax_rate.value) / Decimal(100)).quantize(Decimal("0.01"))),
        confidence=0.7,
        method="deterministic_derived",
        page_refs=[page_no],
    )
    description_text = line[: numeric_tokens[0].start()].strip(" |:-")
    description = FieldValue(
        value=redact_text(description_text)[:255] or None,
        confidence=0.75 if description_text else 0.0,
        method="deterministic",
        page_refs=[page_no],
    )
    code_match = re.search(r"\b(?:SKU|ITEM)[- ]?([A-Za-z0-9._-]{2,32})\b", description_text, re.IGNORECASE)
    item_code = (
        FieldValue(value=code_match.group(0), confidence=0.8, method="deterministic", page_refs=[page_no])
        if code_match
        else FieldValue()
    )
    return _line_with_confidence(
        ExtractedItemLine(
            line_number=1,
            description=description,
            item_code=item_code,
            quantity=qty,
            unit_price=unit_price,
            tax_rate=tax_rate,
            subtotal=subtotal,
            tax_amount=tax_amount,
            line_total=line_total,
            page_refs=[page_no],
        )
    )


def _line_with_confidence(line: ExtractedItemLine) -> ExtractedItemLine:
    values = [
        line.quantity.confidence,
        line.unit_price.confidence,
        line.subtotal.confidence,
        line.line_total.confidence,
    ]
    return replace(line, confidence=round(sum(values) / len(values), 4))


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _grounded_in_pages(value: str, page_texts: list[str]) -> list[int]:
    needle = _normalize_text(value)
    if not needle:
        return []
    return [index for index, text in enumerate(page_texts, start=1) if needle in _normalize_text(text)]


async def _llm_fill_ambiguous(draft: InvoiceExtractionDraft) -> None:
    """Ask the configured chat model only for missing/low-confidence fields."""
    if not settings.invoice_llm_fallback_enabled:
        return
    targets = [
        name
        for name in FIELD_NAMES
        if draft.fields[name].value is None or draft.fields[name].confidence < 0.7
    ]
    if not targets:
        return
    combined = "\n".join(draft.page_texts)[:12000]
    system = (
        "You extract structured data from supplier invoice text. Return only a JSON object "
        "with keys for the requested fields. Copy values verbatim from the document. "
        "If a field is not explicitly present in the document, return null. "
        "Never guess, infer or invent values. Dates must use YYYY-MM-DD; numbers must be plain decimals."
    )
    user = (
        "Requested fields: " + ", ".join(targets) + ".\n"
        "Invoice text:\n" + redact_text(combined) + "\n"
        "Return JSON only."
    )
    try:
        content = await chat_completion(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            json_mode=True,
        )
        proposed = json.loads(content)
    except (OllamaClientError, ValueError, TypeError) as exc:
        draft.warnings.append("llm_fallback_unavailable:" + type(exc).__name__)
        return
    if not isinstance(proposed, dict):
        draft.warnings.append("llm_fallback_invalid_response")
        return
    for name in targets:
        raw = proposed.get(name)
        if raw is None or isinstance(raw, (dict, list, bool)):
            continue
        value = str(raw).strip()
        if not value or value.lower() in ("null", "none", "n/a", "unknown"):
            continue
        if name in ("invoice_date", "due_date"):
            value = _parse_date(value) or ""
        elif name in ("subtotal", "tax_amount", "total"):
            value = _parse_money(value) or ""
        if not value:
            continue
        pages = _grounded_in_pages(value, draft.page_texts)
        if not pages:
            # Never accept LLM output that cannot be traced to source text.
            continue
        current = draft.fields[name]
        if current.value is not None and current.confidence >= 0.7:
            continue
        draft.fields[name] = FieldValue(
            value=value,
            confidence=0.6,
            method="llm",
            page_refs=pages,
            evidence=redact_text(value)[:255],
        )
        draft.provider = "llm_assisted"


def validate_extraction(draft: InvoiceExtractionDraft) -> list[str]:
    """Validate mandatory fields and arithmetic on extracted/reviewed values."""
    errors: list[str] = []
    fields = draft.fields
    for name in MANDATORY_FIELDS:
        if fields.get(name, FieldValue()).value is None:
            errors.append(f"missing_field:{name}")
    if not draft.lines:
        errors.append("missing_field:lines")

    def dec(name: str) -> Decimal | None:
        raw = fields.get(name, FieldValue()).value
        try:
            return Decimal(raw) if raw is not None else None
        except InvalidOperation:
            errors.append(f"invalid_decimal:{name}")
            return None

    subtotal, tax_amount, total = dec("subtotal"), dec("tax_amount"), dec("total")
    line_subtotals: list[Decimal] = []
    line_taxes: list[Decimal] = []

    for index, line in enumerate(draft.lines, start=1):
        try:
            qty = Decimal(line.quantity.value) if line.quantity.value else None
            unit = Decimal(line.unit_price.value) if line.unit_price.value else None
            rate = Decimal(line.tax_rate.value or "0")
            sub = Decimal(line.subtotal.value) if line.subtotal.value else None
            tax = Decimal(line.tax_amount.value) if line.tax_amount.value else None
            line_total = Decimal(line.line_total.value) if line.line_total.value else None
        except InvalidOperation:
            errors.append(f"line_{index}:invalid_decimal")
            continue
        if qty is None or unit is None or sub is None or line_total is None:
            errors.append(f"line_{index}:missing_numeric_field")
            continue
        if qty <= 0 or unit < 0 or rate < 0:
            errors.append(f"line_{index}:invalid_quantity_or_price")
        expected_sub = (qty * unit).quantize(Decimal("0.01"))
        if abs(sub - expected_sub) > _LINE_TOLERANCE:
            errors.append(f"line_{index}:subtotal_mismatch")
        expected_tax = (sub * rate / Decimal(100)).quantize(Decimal("0.01"))
        if tax is None:
            errors.append(f"line_{index}:missing_tax_amount")
        elif abs(tax - expected_tax) > _LINE_TOLERANCE:
            errors.append(f"line_{index}:tax_mismatch")
        if abs(line_total - sub - (tax or Decimal("0.00"))) > _LINE_TOLERANCE:
            errors.append(f"line_{index}:line_total_mismatch")
        line_subtotals.append(sub)
        line_taxes.append(tax or Decimal("0.00"))

    if subtotal is not None and line_subtotals and abs(subtotal - sum(line_subtotals, Decimal("0.00"))) > _MONEY_TOLERANCE:
        errors.append("subtotal_mismatch")
    if tax_amount is not None and line_taxes and abs(tax_amount - sum(line_taxes, Decimal("0.00"))) > _MONEY_TOLERANCE:
        errors.append("tax_mismatch")
    if (
        subtotal is not None
        and tax_amount is not None
        and total is not None
        and abs(total - (subtotal + tax_amount)) > _MONEY_TOLERANCE
    ):
        errors.append("total_mismatch")
    return list(dict.fromkeys(errors))


async def extract_invoice_document(pdf_bytes: bytes) -> InvoiceExtractionDraft:
    """Extract a general supplier invoice PDF with provenance and validation."""
    _validate_pdf(pdf_bytes)
    page_texts, mode, warnings = _page_lines(pdf_bytes)
    rows = _numbered_lines(page_texts)
    fields = _extract_fields(rows)
    lines = _extract_lines(rows, fields)
    draft = InvoiceExtractionDraft(
        fields=fields,
        lines=lines,
        extraction_mode=mode,
        warnings=warnings,
        page_texts=page_texts,
    )
    await _llm_fill_ambiguous(draft)
    draft.validation_errors = validate_extraction(draft)
    return draft
