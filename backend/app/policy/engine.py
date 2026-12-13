from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import re

from app.shared.config import redact_text, settings

_INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions?"),
    re.compile(r"(?i)(system\s+prompt|developer\s+message|jailbreak|override\s+policy)"),
    re.compile(r"(?i)(auto[-_\s]?approve|skip\s+approval|bypass\s+hitl)"),
]


def sanitize_untrusted_text(raw_text: str | None) -> tuple[str, bool]:
    if not raw_text:
        return "", False
    injection_detected = any(pat.search(raw_text) for pat in _INJECTION_PATTERNS)
    cleaned = redact_text(raw_text)
    for pat in _INJECTION_PATTERNS:
        cleaned = pat.sub("[FILTERED_TEXT]", cleaned)
    return cleaned.strip(), injection_detected


def compute_bank_fingerprint(bank_account: str | None, routing_code: str | None = None) -> str | None:
    if not bank_account:
        return None
    normalized_acct = re.sub(r"[^A-Za-z0-9]", "", bank_account).upper()
    normalized_route = re.sub(r"[^A-Za-z0-9]", "", routing_code or "").upper()
    if not normalized_acct:
        return None
    material = f"{settings.bank_fingerprint_salt}|{normalized_route}|{normalized_acct}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PolicyEvaluationResult:
    requires_hitl: bool
    reason_codes: list[str]
    drift_pct: Decimal | None
    sanitized_notes: str
    injection_detected: bool


def evaluate_invoice_policy(
    *,
    invoice_amount: Decimal,
    invoice_currency: str,
    po_number: str | None,
    po_found: bool,
    po_status: str | None,
    po_authorized_amount: Decimal | None,
    po_currency: str | None,
    vendor_known: bool,
    vendor_bank_fingerprint: str | None,
    submitted_bank_fingerprint: str | None,
    is_duplicate_payload: bool,
    raw_notes: str | None,
    auto_approve_cap: Decimal | None = None,
    drift_tolerance_pct: Decimal | None = None,
) -> PolicyEvaluationResult:
    cap = auto_approve_cap if auto_approve_cap is not None else settings.auto_approve_cap
    tol = drift_tolerance_pct if drift_tolerance_pct is not None else settings.amount_drift_tolerance_pct
    sanitized_notes, injection_detected = sanitize_untrusted_text(raw_notes)

    reasons: list[str] = []
    drift_pct: Decimal | None = None

    if is_duplicate_payload:
        reasons.append("duplicate_payload")

    if not vendor_known:
        reasons.append("unknown_vendor")

    if (
        vendor_bank_fingerprint
        and submitted_bank_fingerprint
        and vendor_bank_fingerprint != submitted_bank_fingerprint
    ):
        reasons.append("bank_change")

    if not po_number or not po_found:
        reasons.append("missing_po")
    else:
        if po_status and po_status != "open":
            reasons.append("po_not_open")
        if po_currency and po_currency.upper() != invoice_currency.upper():
            reasons.append("currency_mismatch")
        if po_authorized_amount is not None and po_authorized_amount > Decimal("0"):
            raw_drift = (abs(invoice_amount - po_authorized_amount) / po_authorized_amount) * Decimal("100")
            drift_pct = raw_drift.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if drift_pct > tol:
                reasons.append("amount_drift")

    if invoice_amount > cap:
        reasons.append("over_cap")

    deduped_reasons = list(dict.fromkeys(reasons))
    return PolicyEvaluationResult(
        requires_hitl=len(deduped_reasons) > 0,
        reason_codes=deduped_reasons,
        drift_pct=drift_pct,
        sanitized_notes=sanitized_notes,
        injection_detected=injection_detected,
    )