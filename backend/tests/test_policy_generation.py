import pytest

from app.policy.generation import PolicyGenerationError, _parse_answer, generate_policy_answer
from app.shared.config import settings


def _evidence() -> list[dict]:
    return [{
        "document_id": "pdoc_1",
        "chunk_id": "pch_1",
        "title": "Accounts Payable Policy",
        "version": "2.0",
        "filename": "ap-policy.pdf",
        "section": "Invoice approval",
        "page_numbers": [4],
        "citation": "Accounts Payable Policy v2.0, Invoice approval, page 4",
        "content": "Invoices above the PO tolerance require procurement review.",
    }]


def test_parse_answer_resolves_only_allowlisted_citations() -> None:
    result = _parse_answer(
        '{"answer":"Invoices above tolerance require review [E1].","evidence_ids":["E1"]}',
        _evidence(),
        "test-model",
    )

    assert "Accounts Payable Policy v2.0" in result["answer"]
    assert result["citations"][0]["chunk_id"] == "pch_1"
    assert result["citations"][0]["page_numbers"] == [4]
    assert result["status"] == "answered"


def test_parse_answer_rejects_fabricated_evidence_id() -> None:
    with pytest.raises(PolicyGenerationError, match="not retrieved"):
        _parse_answer(
            '{"answer":"Approve it [E9].","evidence_ids":["E9"]}',
            _evidence(),
            "test-model",
        )


def test_parse_answer_rejects_inline_id_not_in_selected_citations() -> None:
    with pytest.raises(PolicyGenerationError, match="unsupported inline"):
        _parse_answer(
            '{"answer":"This is required [E1].","evidence_ids":[]}',
            _evidence(),
            "test-model",
        )


def test_no_evidence_returns_abstention_without_model_configuration(monkeypatch) -> None:
    monkeypatch.setattr(settings, "investigation_model_provider", None)
    result = generate_policy_answer("What is the policy?", [])

    assert result["insufficient_evidence"] is True
    assert result["citations"] == []
    assert result["status"] == "insufficient_evidence"
