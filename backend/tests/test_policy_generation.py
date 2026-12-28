import json

import pytest
from pydantic import SecretStr

from app.policy import generation
from app.policy.generation import (
    PolicyGenerationError,
    PolicyGenerationUnavailable,
    _parse_answer,
    generate_policy_answer,
)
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
        '{"answer":"Invoices above tolerance require review [E1].","evidence_ids":["E1"],"insufficient_evidence":false}',
        _evidence(),
        "test-model",
    )

    assert "Accounts Payable Policy v2.0" in result["answer"]
    assert result["citations"][0]["chunk_id"] == "pch_1"
    assert result["citations"][0]["page_numbers"] == [4]
    assert result["status"] == "answered"


def test_parse_answer_accepts_qwen_reasoning_and_json_wrappers() -> None:
    result = _parse_answer(
        '<think>Let me inspect the policy evidence.</think>\\n'
        'Here is the requested result:\\n'
        '```json\\n'
        '{"answer":"Invoices above tolerance require procurement review [E1].",'
        '"evidence_ids":["E1"],"insufficient_evidence":false}'
        '\\n```',
        _evidence(),
        "qwen3.5:4b-fast",
    )

    assert result["status"] == "answered"
    assert "Accounts Payable Policy v2.0" in result["answer"]
    assert result["citations"][0]["chunk_id"] == "pch_1"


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



def test_generation_calls_configured_chat_endpoint_with_bearer_token(monkeypatch) -> None:
    monkeypatch.setattr(settings, "investigation_model_provider", "local_http")
    monkeypatch.setattr(settings, "investigation_model_base_url", "https://llm.example/v1/chat/completions")
    monkeypatch.setattr(settings, "investigation_model_name", "qwen3.5:4b-fast")
    monkeypatch.setattr(settings, "investigation_model_api_key", SecretStr("test-secret"))

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self) -> bytes:
            content = json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "answer": "The policy requires procurement review [E1].",
                            "evidence_ids": ["E1"],
                        })
                    }
                }]
            })
            return content.encode()

    def fake_urlopen(request, timeout):
        assert request.full_url == "https://llm.example/v1/chat/completions"
        assert request.get_header("Authorization") == "Bearer test-secret"
        request_payload = json.loads(request.data)
        assert request_payload["reasoning_effort"] == "none"
        assert request_payload["think"] is False
        assert request_payload["max_tokens"] == 768
        assert timeout == settings.investigation_timeout_seconds
        return FakeResponse()

    monkeypatch.setattr(generation, "urlopen", fake_urlopen)
    result = generate_policy_answer("What is the approval rule?", _evidence())

    assert result["status"] == "answered"
    assert result["model"] == "qwen3.5:4b-fast"
    assert result["citations"][0]["chunk_id"] == "pch_1"


def test_generation_requires_model_when_retrieval_has_evidence(monkeypatch) -> None:
    monkeypatch.setattr(settings, "investigation_model_provider", None)
    with pytest.raises(PolicyGenerationUnavailable, match="not configured"):
        generate_policy_answer("What is the policy?", _evidence())



def test_model_can_abstain_when_retrieved_chunks_are_not_relevant() -> None:
    result = _parse_answer(
        '{"answer":"The retrieved passages do not specify this approval rule.","evidence_ids":[],"insufficient_evidence":true}',
        _evidence(),
        "test-model",
    )

    assert result["insufficient_evidence"] is True
    assert result["citations"] == []
    assert result["status"] == "insufficient_evidence"


def test_insufficient_answer_with_contradictory_citations_is_safe_abstention() -> None:
    result = _parse_answer(
        '{"answer":"No evidence [E1].","evidence_ids":["E1"],"insufficient_evidence":true}',
        _evidence(),
        "test-model",
    )

    assert result["insufficient_evidence"] is True
    assert result["citations"] == []
    assert result["status"] == "insufficient_evidence"
    assert "[E1]" not in result["answer"]
    assert "couldn't find enough relevant information" in result["answer"]
