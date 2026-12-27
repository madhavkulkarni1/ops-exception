"""Deterministic investigation stages for the advisory Stage 5 workflow.

Business-critical findings, compliance outcomes, risk severity and
recommendations are calculated here from tenant-scoped records and
deterministic policy rules. Model output remains advisory and is validated in
``app.workflow.investigation`` before it reaches this module.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.policy.engine import sanitize_untrusted_text
from app.shared.config import redact_text, settings

_BANK_DETAIL_PATTERN = re.compile(
    r"(?i)\b(?:"
    r"(?:acct|account|iban|routing|sort)\s*(?:number|no\.?)?\s*[-_#:]?\s*"
    r"(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{6,}"
    r"|(?:acct|account|iban)\s*[-_#:]\s*[A-Za-z0-9-]{4,}"
    r")"
)

_STAGE_LABELS = {
    "context_retrieval": "Exception context retrieval",
    "policy_retrieval": "Policy retrieval",
    "evidence_analysis": "Evidence analysis",
    "compliance_assessment": "Compliance assessment",
    "risk_assessment": "Risk assessment",
    "recommendation_generation": "Recommendation generation",
    "human_review": "Human review",
}

_REASON_TEXT = {
    "duplicate_payload": "Invoice payload matches another invoice.",
    "unknown_vendor": "The vendor is not registered in this tenant.",
    "bank_change": "Submitted bank details differ from the registered vendor details.",
    "missing_po": "A matching purchase order was not found.",
    "po_not_open": "The purchase order is not open.",
    "currency_mismatch": "Invoice and purchase-order currencies differ.",
    "amount_drift": "Invoice amount is outside the permitted purchase-order tolerance.",
    "over_cap": "Invoice amount exceeds the automatic approval cap.",
}
_HIGH_REASONS = {"duplicate_payload", "bank_change", "over_cap"}
_MEDIUM_REASONS = {"amount_drift", "po_not_open", "currency_mismatch"}
_VIOLATION_REASONS = {"duplicate_payload", "bank_change", "over_cap"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sanitize_investigation_text(value: object, *, max_chars: int = 1500) -> str:
    """Redact secrets, bank-like tokens, paths, and injected instructions."""
    cleaned, _ = sanitize_untrusted_text(str(value or ""))
    cleaned = _BANK_DETAIL_PATTERN.sub("[REDACTED_BANK]", cleaned)
    return redact_text(cleaned)[:max_chars]


def sanitize_snapshot_payload(value: Any) -> Any:
    """Recursively sanitize every string in a snapshot before persistence."""
    if isinstance(value, str):
        return sanitize_investigation_text(value, max_chars=8000)
    if isinstance(value, list):
        return [sanitize_snapshot_payload(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): sanitize_snapshot_payload(item) for key, item in value.items()
        }
    return value


def _clean(value: object, *, max_chars: int = 400) -> str:
    return sanitize_investigation_text(value, max_chars=max_chars)


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def policy_requirement_for_reason(
    reason: str,
    drift_pct: Decimal | None = None,
    *,
    cap: Decimal | None = None,
) -> str:
    """Return the deterministic requirement text for a triggered rule code."""
    if reason == "amount_drift":
        if drift_pct is None:
            return "Policy §5.1: Variance exceeds the 5% tolerance and requires human review."
        if drift_pct > Decimal("10.00"):
            return (
                "Policy §5.1: Above 10% variance — "
                "Finance Manager approval and procurement justification required."
            )
        if drift_pct > Decimal("5.00"):
            return "Policy §5.1: Above 5%–10% variance — Procurement Manager approval required."
        return "Policy §5.1: Variance exceeds the 5% tolerance and requires human review."
    requirements = {
        "duplicate_payload": "A duplicate payload must not proceed without human verification.",
        "unknown_vendor": "The vendor must be registered in this tenant before approval.",
        "bank_change": "Changed bank details require human verification before approval.",
        "missing_po": "A matching purchase order is required before payment.",
        "po_not_open": "The purchase order must be open before approval.",
        "currency_mismatch": "Invoice and purchase-order currencies must match.",
        "over_cap": (
            f"Invoice amount exceeds the automatic approval cap of {cap}."
            if cap is not None
            else "Invoice amount exceeds the automatic approval cap."
        ),
    }
    return requirements.get(reason, "Deterministic policy review is required.")


def build_policy_query(reason_codes: list[str]) -> str:
    """Build one bounded tenant-scoped policy query from triggered rules."""
    topics: list[str] = []
    if "amount_drift" in reason_codes:
        topics.append("purchase order amount variance thresholds and required approval authority")
    if "duplicate_payload" in reason_codes:
        topics.append("duplicate invoice controls")
    if "bank_change" in reason_codes:
        topics.append("vendor bank account change verification")
    if "missing_po" in reason_codes:
        topics.append("purchase order requirement before payment")
    if "po_not_open" in reason_codes:
        topics.append("purchase order status controls")
    if "currency_mismatch" in reason_codes:
        topics.append("invoice and purchase order currency matching")
    if "over_cap" in reason_codes:
        topics.append("automatic approval cap and escalation authority")
    if "unknown_vendor" in reason_codes:
        topics.append("vendor registration and verification requirements")
    if not topics:
        topics.append("invoice exception handling and approval authority")
    return (
        "Accounts payable policy for "
        + "; ".join(topics)
        + f". Triggered reason codes: {', '.join(reason_codes)}."
    )


def _append_stage(
    state: dict[str, Any],
    stage: str,
    status: str,
    summary: str,
) -> list[dict[str, Any]]:
    stages = [
        dict(item)
        for item in (state.get("investigation_stages") or [])
        if isinstance(item, dict) and item.get("stage") != stage
    ]
    stages.append(
        {
            "stage": stage,
            "label": _STAGE_LABELS[stage],
            "status": status,
            "summary": _clean(summary, max_chars=400),
            "completed_at": utc_now_iso(),
        }
    )
    order = list(_STAGE_LABELS)
    stages.sort(key=lambda item: order.index(item["stage"]) if item.get("stage") in order else 99)
    return stages


def _evidence_items_from_bundle(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in bundle.get("evidence_items") or []:
        if not isinstance(item, dict) or not item.get("source_id"):
            continue
        items.append(
            {
                "source_type": _clean(item.get("source_type"), max_chars=40),
                "source_id": _clean(item.get("source_id"), max_chars=64),
                "detail": _clean(item.get("detail"), max_chars=600),
                "origin": "deterministic_rule",
            }
        )
    return items[:20]


def _valid_page(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _policy_citations(policy_evidence: list[dict[str, Any]], *, excerpt: bool = False) -> list[dict]:
    citations: list[dict] = []
    for item in policy_evidence[:8]:
        if not isinstance(item, dict):
            continue
        citation = _clean(item.get("citation"), max_chars=200)
        if not citation or not item.get("document_id") or not item.get("chunk_id"):
            continue
        pages = [
            page
            for page in (item.get("page_numbers") or [])
            if isinstance(page, int) and not isinstance(page, bool) and page > 0
        ]
        citations.append(
            {
                "citation": citation,
                "section": _clean(item.get("section"), max_chars=200),
                "excerpt": _clean(item.get("content"), max_chars=400) if excerpt else "",
                "document_id": _clean(item.get("document_id"), max_chars=64),
                "chunk_id": _clean(item.get("chunk_id"), max_chars=64),
                "page_start": pages[0] if pages else _valid_page(item.get("page_start")),
                "page_end": pages[-1] if pages else _valid_page(item.get("page_end")),
                "page_numbers": pages,
            }
        )
    return citations


def run_context_stage(state: dict[str, Any]) -> dict:
    bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
    items = _evidence_items_from_bundle(bundle)
    has_po = bool(bundle.get("purchase_order"))
    has_vendor = bool(bundle.get("vendor"))
    status = "ok" if items else "insufficient_evidence"
    summary = (
        f"Collected {len(items)} tenant-scoped record(s). "
        f"PO {'found' if has_po else 'not found'}; vendor {'found' if has_vendor else 'not found'}."
    )
    return {
        "investigation_stages": _append_stage(state, "context_retrieval", status, summary),
        "context_retrieval_status": status,
    }


def run_policy_stage(state: dict[str, Any]) -> dict:
    reasons = state.get("reason_codes") or []
    evidence = [item for item in (state.get("policy_evidence") or []) if isinstance(item, dict)]
    retrieval_status = str(state.get("policy_retrieval_status") or "")
    if not retrieval_status or retrieval_status == "pending":
        retrieval_status = (
            "not_applicable"
            if not reasons
            else ("sufficient" if evidence else "insufficient_evidence")
        )
    if retrieval_status == "unavailable":
        stage_status = "unavailable"
        summary = "Policy retrieval was unavailable. Deterministic checks remain authoritative."
    elif retrieval_status == "not_applicable":
        stage_status = "not_required"
        summary = "No deterministic policy rule was triggered; policy retrieval was not required."
    elif evidence:
        stage_status = "ok"
        summary = f"Retrieved {len(evidence)} policy evidence chunk(s) for triggered reason codes."
    else:
        stage_status = "insufficient_evidence"
        summary = "No indexed policy evidence matched the triggered reason codes."
    return {
        "investigation_stages": _append_stage(state, "policy_retrieval", stage_status, summary),
        "policy_retrieval_status": retrieval_status,
    }


def _confirmed_finding(
    text: str,
    *,
    rule_code: str | None = None,
    evidence: list[dict] | None = None,
) -> dict:
    return {
        "classification": "confirmed",
        "text": _clean(text, max_chars=500),
        "rule_code": rule_code,
        "evidence": evidence or [],
    }


def _inferred_finding(text: str, *, rule_code: str | None = None, evidence: list[dict] | None = None) -> dict:
    return {
        "classification": "inferred",
        "text": _clean(text, max_chars=500),
        "rule_code": rule_code,
        "evidence": evidence or [],
    }


def _unknown_finding(text: str, *, rule_code: str | None = None) -> dict:
    return {
        "classification": "unknown",
        "text": _clean(text, max_chars=500),
        "rule_code": rule_code,
        "evidence": [],
    }


def _ref(source_type: str, source_id: str, detail: str = "") -> dict:
    return {
        "source_type": _clean(source_type, max_chars=40),
        "source_id": _clean(source_id, max_chars=64),
        "detail": _clean(detail, max_chars=400),
        "origin": "deterministic_rule",
    }


def _refs_by_type(items: list[dict], source_type: str, *, limit: int = 3) -> list[dict]:
    return [dict(item) for item in items if item.get("source_type") == source_type][:limit]


def run_evidence_stage(state: dict[str, Any]) -> dict:
    bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
    evidence_items = _evidence_items_from_bundle(bundle)
    reasons = [str(code) for code in (state.get("reason_codes") or [])]
    invoice_id = str(state.get("invoice_id") or "")
    invoice_number = _clean(state.get("invoice_number"), max_chars=80) or invoice_id
    vendor_name = _clean(state.get("vendor_name"), max_chars=200)
    amount_str = _clean(state.get("amount_str"), max_chars=32)
    currency = _clean(state.get("currency"), max_chars=8)
    po_number = state.get("po_number")
    bundle_invoice = bundle.get("invoice") if isinstance(bundle.get("invoice"), dict) else {}
    invoice_ref = _ref("invoice", invoice_id, f"Invoice {invoice_number}") if invoice_id else None

    findings: list[dict] = []
    gaps: list[dict] = []
    invoice_status = _clean(bundle_invoice.get("status"), max_chars=32)
    findings.append(
        _confirmed_finding(
            f"Invoice {invoice_number} for {vendor_name or 'unknown vendor'} has amount "
            f"{amount_str} {currency} and status {invoice_status or 'unknown'}.",
            evidence=[invoice_ref] if invoice_ref else [],
        )
    )

    po = bundle.get("purchase_order") if isinstance(bundle.get("purchase_order"), dict) else None
    if po:
        po_id = _clean(po.get("po_number"), max_chars=64)
        po_evidence = [_ref("purchase_order", po_id, f"PO {po_id}")] if po_id else []
        findings.append(
            _confirmed_finding(
                f"Purchase order {po_id} has status {po.get('status')} and authorized amount "
                f"{po.get('authorized_amount')} {po.get('currency')}.",
                evidence=po_evidence,
            )
        )
    else:
        findings.append(
            _unknown_finding("No matching purchase order was found in this tenant.", rule_code="missing_po")
        )
        gaps.append(
            {
                "text": "Matching purchase order",
                "classification": "missing",
                "related_rule": "missing_po",
            }
        )

    vendor = bundle.get("vendor") if isinstance(bundle.get("vendor"), dict) else None
    if vendor:
        vendor_id = _clean(vendor.get("id"), max_chars=64)
        vendor_evidence = [_ref("vendor", vendor_id, f"Vendor {vendor.get('name')}")] if vendor_id else []
        findings.append(
            _confirmed_finding(
                f"Vendor {vendor.get('name')} is registered with verification status "
                f"{vendor.get('verification_status')} and status {vendor.get('status')}.",
                evidence=vendor_evidence,
            )
        )
    else:
        findings.append(
            _unknown_finding("No registered vendor matched this invoice in this tenant.", rule_code="unknown_vendor")
        )
        gaps.append(
            {
                "text": "Registered vendor record",
                "classification": "missing",
                "related_rule": "unknown_vendor",
            }
        )

    amount_difference = bundle.get("amount_difference")
    drift_pct = bundle.get("amount_drift_pct")
    if po and amount_difference is not None:
        findings.append(
            _confirmed_finding(
                f"Invoice amount differs from the PO authorized amount by {amount_difference} "
                f"{currency} (drift {drift_pct or 'unknown'}%).",
                rule_code="amount_drift",
                evidence=_refs_by_type(evidence_items, "purchase_order"),
            )
        )

    exception_records = bundle.get("exception_records") if isinstance(bundle.get("exception_records"), list) else []
    for row in exception_records[:5]:
        if not isinstance(row, dict):
            continue
        exc_id = _clean(row.get("id"), max_chars=64)
        findings.append(
            _confirmed_finding(
                f"Tenant exception record {row.get('exception_type')} has severity "
                f"{row.get('severity')} and status {row.get('status')}.",
                evidence=[_ref("exception_record", exc_id, str(row.get("summary_redacted") or ""))] if exc_id else [],
            )
        )
        exc_type = str(row.get("exception_type") or "").lower()
        if "conflict" in exc_type or "mismatch" in exc_type:
            gaps.append(
                {
                    "text": f"Conflicting record reported by exception {row.get('exception_type')}.",
                    "classification": "conflicting",
                    "related_rule": str(row.get("exception_type")),
                }
            )

    matching = bundle.get("matching") if isinstance(bundle.get("matching"), dict) else None
    if matching:
        matching_id = _clean(matching.get("id"), max_chars=64)
        findings.append(
            _confirmed_finding(
                f"Three-way matching status is {matching.get('status')} with reason codes "
                f"{', '.join(matching.get('reason_codes') or []) or 'none'}.",
                evidence=[_ref("matching_result", matching_id) ] if matching_id else [],
            )
        )
        if matching.get("status") == "exception":
            gaps.append(
                {
                    "text": "Three-way matching exception resolution.",
                    "classification": "missing",
                    "related_rule": ",".join(matching.get("reason_codes") or []) or None,
                }
            )

    policy_evidence = [item for item in (state.get("policy_evidence") or []) if isinstance(item, dict)]
    retrieval_status = str(state.get("policy_retrieval_status") or "")
    if reasons and not policy_evidence:
        findings.append(
            _unknown_finding("No indexed policy evidence was retrieved for the triggered reason codes.")
        )
        gaps.append(
            {
                "text": "Indexed policy evidence for the triggered reason codes",
                "classification": "missing",
                "related_rule": None,
            }
        )

    reflist = evidence_items
    if "duplicate_payload" in reasons:
        findings.append(
            _inferred_finding(
                "The invoice payload matches another invoice in this tenant. This may be a duplicate submission.",
                rule_code="duplicate_payload",
                evidence=_refs_by_type(reflist, "invoice"),
            )
        )
        gaps.append(
            {
                "text": "Evidence that the invoice is not a duplicate submission",
                "classification": "missing",
                "related_rule": "duplicate_payload",
            }
        )
    if "bank_change" in reasons:
        findings.append(
            _inferred_finding(
                "Submitted bank details differ from the registered vendor record. "
                "This may indicate a bank-detail change.",
                rule_code="bank_change",
                evidence=_refs_by_type(reflist, "vendor"),
            )
        )
        gaps.append(
            {
                "text": "Verification record for the changed bank details",
                "classification": "missing",
                "related_rule": "bank_change",
            }
        )
    if "amount_drift" in reasons:
        findings.append(
            _inferred_finding(
                "The invoice amount is outside the purchase-order tolerance. "
                "Additional approval authority may be required.",
                rule_code="amount_drift",
                evidence=_refs_by_type(reflist, "purchase_order"),
            )
        )
        gaps.append(
            {
                "text": "Finance or procurement justification for the amount variance",
                "classification": "missing",
                "related_rule": "amount_drift",
            }
        )
    if "po_not_open" in reasons and po:
        findings.append(
            _inferred_finding(
                f"Purchase order {po.get('po_number')} is not open. "
                "The invoice may need to wait for an open purchase order.",
                rule_code="po_not_open",
                evidence=_refs_by_type(reflist, "purchase_order"),
            )
        )
    if "over_cap" in reasons:
        findings.append(
            _inferred_finding(
                "The invoice exceeds the automatic approval cap. It cannot be auto-approved.",
                rule_code="over_cap",
                evidence=_refs_by_type(reflist, "invoice"),
            )
        )

    if retrieval_status == "unavailable":
        evidence_status = "unavailable"
    elif (reasons and not policy_evidence) or not po or not vendor:
        evidence_status = "insufficient_evidence"
    else:
        evidence_status = "sufficient"

    stage_status = "ok" if evidence_status == "sufficient" else evidence_status
    summary = (
        f"Built {len(findings)} structured finding(s) and {len(gaps)} evidence gap(s). "
        f"Evidence status: {evidence_status}."
    )
    return {
        "evidence_items": evidence_items,
        "findings": findings,
        "evidence_gaps": gaps,
        "evidence_status": evidence_status,
        "investigation_stages": _append_stage(state, "evidence_analysis", stage_status, summary),
    }


def _invoice_fact_for_reason(state: dict[str, Any], reason: str, *, cap: Decimal | None) -> str:
    bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
    po = bundle.get("purchase_order") if isinstance(bundle.get("purchase_order"), dict) else {}
    amount = _clean(state.get("amount_str"), max_chars=32)
    currency = _clean(state.get("currency"), max_chars=8)
    po_number = state.get("po_number") or "none"
    if reason == "amount_drift":
        return (
            f"Invoice amount {amount} {currency} differs from PO authorized amount "
            f"{po.get('authorized_amount')} by {bundle.get('amount_difference')} "
            f"({bundle.get('amount_drift_pct')}%)."
        )
    facts = {
        "duplicate_payload": "The invoice payload matches another invoice in this tenant.",
        "bank_change": "Submitted bank details differ from the registered vendor details.",
        "missing_po": f"No matching purchase order was found for PO number {po_number}.",
        "po_not_open": f"PO {po_number} status is {po.get('status') or 'unknown'}.",
        "currency_mismatch": (
            f"Invoice currency {currency} differs from PO currency {po.get('currency') or 'unknown'}."
        ),
        "unknown_vendor": "The invoice vendor is not registered in this tenant.",
        "over_cap": f"Invoice amount {amount} {currency} exceeds the automatic approval cap of {cap}.",
    }
    return facts.get(reason, _REASON_TEXT.get(reason, "A deterministic policy rule was triggered."))


def run_compliance_stage(state: dict[str, Any]) -> dict:
    reasons = [str(code) for code in (state.get("reason_codes") or [])]
    bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
    drift = _decimal(bundle.get("amount_drift_pct"))
    cap = _decimal(state.get("auto_approve_cap")) or settings.auto_approve_cap
    policy_evidence = [item for item in (state.get("policy_evidence") or []) if isinstance(item, dict)]
    citations = _policy_citations(policy_evidence, excerpt=True)
    evidence_status = str(state.get("evidence_status") or "sufficient")

    compliance: list[dict] = []
    insufficient_basis = False
    for reason in reasons:
        cited = bool(citations) and str(state.get("policy_retrieval_status") or "") == "sufficient"
        policy_basis_status = "cited" if cited else "insufficient_evidence"
        if not cited:
            insufficient_basis = True
        requirement = policy_requirement_for_reason(reason, drift, cap=cap)
        rationale = requirement
        if cited:
            rationale += " The finding is linked to retrieved tenant policy evidence."
        else:
            rationale += " No matching policy citation was retrieved; the deterministic rule remains authoritative."
        compliance.append(
            {
                "rule_code": reason,
                "classification": "confirmed",
                "outcome": "potential_violation" if reason in _VIOLATION_REASONS else "exception",
                "requirement": requirement,
                "fact": _invoice_fact_for_reason(state, reason, cap=cap),
                "rationale": rationale,
                "policy_basis_status": policy_basis_status,
                "policy_citations": citations if cited else [],
            }
        )

    if not reasons:
        compliance.append(
            {
                "rule_code": "no_policy_exception",
                "classification": "confirmed",
                "outcome": "compliant",
                "requirement": "No deterministic policy exception rule was triggered.",
                "fact": "The deterministic invoice policy evaluation returned no reason codes.",
                "rationale": "Deterministic policy checks did not flag this invoice.",
                "policy_basis_status": "not_applicable",
                "policy_citations": [],
            }
        )

    if evidence_status == "unavailable" or insufficient_basis:
        stage_status = "insufficient_evidence"
    else:
        stage_status = "ok"
    summary = (
        f"Assessed {len(compliance)} rule finding(s); "
        f"{sum(1 for item in compliance if item['policy_basis_status'] == 'cited')} linked to policy citations."
    )
    return {
        "compliance_findings": compliance,
        "investigation_stages": _append_stage(state, "compliance_assessment", stage_status, summary),
    }


def run_risk_stage(state: dict[str, Any]) -> dict:
    reasons = [str(code) for code in (state.get("reason_codes") or [])]
    bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
    amount = _decimal(state.get("amount_str"))
    currency = _clean(state.get("currency"), max_chars=8) or "USD"
    cap = _decimal(state.get("auto_approve_cap")) or settings.auto_approve_cap
    difference = _decimal(bundle.get("amount_difference"))
    drift = _decimal(bundle.get("amount_drift_pct"))
    gaps = state.get("evidence_gaps") or []

    if _HIGH_REASONS.intersection(reasons):
        severity = "high"
        matched = sorted(_HIGH_REASONS.intersection(reasons))
        rationale = (
            f"High severity because high-impact deterministic rule(s) triggered: {', '.join(matched)}."
        )
    elif _MEDIUM_REASONS.intersection(reasons):
        severity = "medium"
        matched = sorted(_MEDIUM_REASONS.intersection(reasons))
        rationale = (
            f"Medium severity because tolerance or process rule(s) triggered: {', '.join(matched)}."
        )
    elif reasons:
        severity = "low"
        rationale = (
            "Low severity because only lower-impact deterministic rule(s) triggered: "
            f"{', '.join(sorted(set(reasons)))}."
        )
    else:
        severity = "low"
        rationale = "Low severity because no deterministic policy exception rule was triggered."

    if drift is not None:
        rationale += f" Computed amount drift is {drift}%."
    if gaps:
        rationale += f" {len(gaps)} evidence gap(s) remain."

    impact_parts: list[str] = []
    if difference is not None and amount is not None:
        direction = "above" if difference > 0 else "below" if difference < 0 else "equal to"
        if direction != "equal to":
            impact_parts.append(
                f"Invoice amount is {abs(difference)} {currency} {direction} the authorized PO amount."
            )
    if amount is not None and amount > cap:
        impact_parts.append(
            f"Invoice amount exceeds the automatic approval cap by {amount - cap} {currency}."
        )
    if amount is not None and {"duplicate_payload", "bank_change"}.intersection(reasons):
        impact_parts.append(
            f"Payment exposure of {amount} {currency} remains until human review is complete."
        )

    implications_map = {
        "duplicate_payload": "Payment processing must pause until the duplicate check is cleared.",
        "bank_change": "Bank-detail changes require verification before payment release.",
        "missing_po": "Payment must not proceed without a matching purchase order.",
        "po_not_open": "Payment must not proceed while the purchase order is not open.",
        "currency_mismatch": "Currency mismatch must be resolved before approval.",
        "amount_drift": "The invoice requires the approval authority stated by the deterministic policy requirement.",
        "over_cap": "The invoice cannot be auto-approved under the configured cap.",
        "unknown_vendor": "The vendor must be registered and verified before approval.",
    }
    implications = [implications_map[reason] for reason in reasons if reason in implications_map]
    if state.get("injection_detected"):
        implications.append(
            "Instruction-like text in notes was removed; notes cannot change workflow routing."
        )
    if state.get("requires_hitl") and not implications:
        implications.append("Human review is required before any consequential action.")

    risk = {
        "severity": severity,
        "rationale": _clean(rationale, max_chars=700),
        "rule_codes": reasons,
        "financial_impact": _clean(" ".join(impact_parts), max_chars=600) or None,
        "process_implications": [_clean(item, max_chars=300) for item in dict.fromkeys(implications)],
        "origin": "deterministic_rule",
    }
    summary = f"Deterministic risk severity is {severity}. {rationale}"
    return {
        "risk_assessment": risk,
        "investigation_stages": _append_stage(state, "risk_assessment", "ok", summary),
    }


def _recommendation_evidence(
    state: dict[str, Any], source_types: tuple[str, ...]
) -> list[dict]:
    items = state.get("evidence_items")
    if not isinstance(items, list) or not items:
        bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
        items = _evidence_items_from_bundle(bundle)
    selected = [
        dict(item) for item in items if isinstance(item, dict) and item.get("source_type") in source_types
    ]
    return selected[:4]


def _confidence_for(state: dict[str, Any], *, cited: bool) -> str:
    evidence_status = str(state.get("evidence_status") or "sufficient")
    if evidence_status == "unavailable":
        return "low"
    if evidence_status == "insufficient_evidence" or not cited:
        return "medium" if evidence_status == "sufficient" else "low"
    return "high"


def run_recommendation_stage(state: dict[str, Any]) -> dict:
    reasons = [str(code) for code in (state.get("reason_codes") or [])]
    bundle = state.get("ai_evidence") if isinstance(state.get("ai_evidence"), dict) else {}
    drift = _decimal(bundle.get("amount_drift_pct"))
    policy_evidence = [item for item in (state.get("policy_evidence") or []) if isinstance(item, dict)]
    cited = bool(policy_evidence) and str(state.get("policy_retrieval_status") or "") == "sufficient"
    confidence = _confidence_for(state, cited=cited)
    recommendations: list[dict] = []
    seen: set[str] = set()

    def add(
        action: str,
        rationale: str,
        role: str,
        required_information: list[str],
        source_types: tuple[str, ...],
    ) -> None:
        if action in seen:
            return
        seen.add(action)
        recommendations.append(
            {
                "action": action,
                "rationale": _clean(rationale, max_chars=500),
                "responsible_role": role,
                "required_information": [_clean(item, max_chars=200) for item in required_information],
                "confidence": confidence,
                "evidence": _recommendation_evidence(state, source_types),
                "origin": "deterministic_rule",
            }
        )

    for reason in reasons:
        if reason == "amount_drift":
            if drift is not None and drift > Decimal("10.00"):
                add(
                    "Route to the Finance Manager for approval and obtain a procurement justification "
                    "before any payment action.",
                    policy_requirement_for_reason(reason, drift),
                    "Finance Manager",
                    ["Procurement justification", "Finance Manager approval record"],
                    ("invoice", "purchase_order"),
                )
            elif drift is not None and drift > Decimal("5.00"):
                add(
                    "Route to the Procurement Manager for approval before any payment action.",
                    policy_requirement_for_reason(reason, drift),
                    "Procurement Manager",
                    ["Procurement Manager approval record"],
                    ("invoice", "purchase_order"),
                )
            else:
                add(
                    "Review the amount variance and confirm the required approver before any payment action.",
                    policy_requirement_for_reason(reason, drift),
                    "AP Approver",
                    ["Approval record for the amount variance"],
                    ("invoice", "purchase_order"),
                )
        elif reason == "duplicate_payload":
            add(
                "Place the invoice on hold and confirm whether another invoice has the same payload.",
                "Duplicate payload rule triggered; a human must verify whether this is a duplicate.",
                "AP Approver",
                ["Duplicate check result", "Source document comparison"],
                ("invoice",),
            )
        elif reason == "bank_change":
            add(
                "Pause payment and verify the changed bank details with the registered vendor.",
                "Bank-change rule triggered; changed bank details require human verification.",
                "Vendor Management",
                ["Bank-detail verification record"],
                ("vendor", "invoice"),
            )
        elif reason == "missing_po":
            add(
                "Obtain a matching purchase order or route the invoice for exception approval.",
                "No matching purchase order was found in this tenant.",
                "Procurement Team",
                ["Matching purchase order"],
                ("invoice",),
            )
        elif reason == "po_not_open":
            add(
                "Ask Procurement to confirm or reopen the purchase order before approval.",
                "The matched purchase order is not open.",
                "Procurement Team",
                ["Open purchase order record or procurement confirmation"],
                ("purchase_order", "invoice"),
            )
        elif reason == "currency_mismatch":
            add(
                "Ask Procurement to resolve the invoice and purchase order currency mismatch.",
                "Invoice and purchase-order currencies differ.",
                "Procurement Team",
                ["Corrected purchase order or invoice record"],
                ("purchase_order", "invoice"),
            )
        elif reason == "unknown_vendor":
            add(
                "Verify and register the vendor in this tenant before approval.",
                "The invoice vendor is not registered in this tenant.",
                "Vendor Management",
                ["Vendor registration and verification record"],
                ("invoice",),
            )
        elif reason == "over_cap":
            add(
                "Route the invoice to an authorized human approver because it exceeds the automatic approval cap.",
                "The invoice amount exceeds the configured automatic approval cap.",
                "Finance Manager",
                ["Human approval record for amount above cap"],
                ("invoice",),
            )

    if state.get("injection_detected"):
        add(
            "Review the invoice notes manually; instruction-like text was removed.",
            "Untrusted instruction patterns were detected and stripped from the notes.",
            "AP Approver",
            ["Business justification outside untrusted notes"],
            ("invoice",),
        )

    if state.get("requires_hitl") and not recommendations:
        add(
            "Hold the invoice for authorized human review.",
            "A deterministic policy rule requires human review before any consequential action.",
            "AP Approver",
            ["Human review decision"],
            ("invoice",),
        )

    stage_status = "ok" if recommendations else "not_required"
    summary = (
        f"Generated {len(recommendations)} deterministic recommendation(s) with confidence {confidence}."
        if recommendations
        else "No additional recommendation was needed beyond normal processing."
    )
    return {
        "recommendations": recommendations,
        "investigation_stages": _append_stage(
            state, "recommendation_generation", stage_status, summary
        ),
    }


def run_human_review_stage(state: dict[str, Any], *, task=None) -> dict:
    pending_task = bool(task is not None and getattr(task, "status", None) == "pending")
    required = bool(state.get("requires_hitl") or pending_task)
    status = "human_review_required" if required else "human_review_not_required"
    summary = (
        "Human approval is required. Only an authorized reviewer can approve, reject or request information."
        if required
        else "No human approval task is required by the deterministic policy evaluation."
    )
    return {
        "human_review_required": required,
        "investigation_stages": _append_stage(state, "human_review", status, summary),
    }


def build_investigation_snapshot(
    state: dict[str, Any],
    *,
    task=None,
    ai_investigation: dict[str, Any] | None,
    investigation_summary: str,
    actor: str,
    started_at: str,
    completed_at: str,
    run_id: str,
    mode: str,
    version: int,
    correlation_id: str,
    invoice_status: str | None = None,
) -> dict:
    """Build one redacted, append-only snapshot for API and audit storage."""
    human = run_human_review_stage(state, task=task)
    stages = human["investigation_stages"]
    required = human["human_review_required"]
    policy_status = str(state.get("policy_retrieval_status") or "pending")
    if policy_status not in {
        "pending",
        "not_applicable",
        "sufficient",
        "insufficient_evidence",
        "unavailable",
    }:
        policy_status = "pending"
    evidence_status = str(state.get("evidence_status") or "sufficient")
    if evidence_status not in {"sufficient", "insufficient_evidence", "unavailable"}:
        evidence_status = "insufficient_evidence"
    model_status = str(state.get("investigation_status") or "pending")
    if model_status not in {"ok", "disabled", "pending", "fallback_deterministic", "failed"}:
        model_status = "failed"
    snapshot = {
        "run_id": _clean(run_id, max_chars=64),
        "mode": mode if mode in {"evaluation", "rerun"} else "rerun",
        "version": version,
        "actor": _clean(actor, max_chars=128),
        "started_at": started_at,
        "completed_at": completed_at,
        "correlation_id": _clean(correlation_id, max_chars=64),
        "investigation_status": model_status,
        "policy_retrieval_status": policy_status,
        "policy_retrieval_error": _clean(state.get("policy_retrieval_error"), max_chars=300) or None,
        "evidence_status": evidence_status,
        "stages": stages,
        "findings": [item for item in (state.get("findings") or []) if isinstance(item, dict)],
        "compliance_findings": [
            item for item in (state.get("compliance_findings") or []) if isinstance(item, dict)
        ],
        "risk_assessment": state.get("risk_assessment")
        if isinstance(state.get("risk_assessment"), dict)
        else None,
        "recommendations": [
            item for item in (state.get("recommendations") or []) if isinstance(item, dict)
        ],
        "evidence_gaps": [
            item for item in (state.get("evidence_gaps") or []) if isinstance(item, dict)
        ],
        "human_review_required": required,
        "approval_task_id": getattr(task, "id", None),
        "approval_task_status": getattr(task, "status", None),
        "invoice_status": _clean(invoice_status, max_chars=32) if invoice_status else None,
        "ai_investigation": ai_investigation,
        "investigation_summary": _clean(investigation_summary, max_chars=4000),
    }
    return sanitize_snapshot_payload(snapshot)
