from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest

# Import-isolation for minimal local envs only: app.policy.rag imports ORM
# models at module import time. In the supported CI/dev env the real models are
# importable and must NOT be stubbed (stubbing would poison other tests).
if "app.shared.models" not in sys.modules:
    try:
        import app.shared.models as _models  # noqa: F401
    except Exception:
        fake_models = types.ModuleType("app.shared.models")

        class _Fake:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        fake_models.PolicyChunk = _Fake
        fake_models.PolicyDocument = _Fake
        fake_models.new_id = lambda prefix="id": f"{prefix}_test"
        sys.modules["app.shared.models"] = fake_models

from app.policy import rag


def _chunk(chunk_id: str, text: str, section: str = "Section") -> SimpleNamespace:
    return SimpleNamespace(
        id=chunk_id,
        tenant_id="tenant_a",
        document_id="pdoc_1",
        chunk_index=0,
        section=section,
        content=text,
        embedding=[1.0, 0.0],
    )


def _doc() -> SimpleNamespace:
    return SimpleNamespace(
        id="pdoc_1",
        tenant_id="tenant_a",
        title="AP Policy",
        original_filename="ap.txt",
        sha256="a" * 64,
        version="1.0",
        status="indexed",
        uploaded_by="admin@test.example",
    )


def test_lexical_candidates_use_policy_chunk_content_field() -> None:
    doc = _doc()
    rows = [
        SimpleNamespace(
            chunk_id="a", document_id=doc.id, title=doc.title, version=doc.version,
            filename=doc.original_filename, section="S", chunk_index=0,
            content="vendor bank change requires verification",
        ),
        SimpleNamespace(
            chunk_id="b", document_id=doc.id, title=doc.title, version=doc.version,
            filename=doc.original_filename, section="S", chunk_index=1,
            content="purchase order variance requires procurement manager approval",
        ),
    ]

    ranked = rag._lexical_candidates(rows, query="purchase order variance approval", limit=5)

    assert [item["document"]["chunk_id"] for item in ranked] == ["b"]
    assert ranked[0]["document"]["content"].startswith("purchase order variance")
    # Lexical projection should not require/carry embedding vectors.
    assert "embedding" not in ranked[0]["document"]


def test_fused_results_preserve_citation_and_semantic_similarity() -> None:
    doc = _doc()
    row = _chunk("a", "variance policy", section="5.1 Amount Variance")
    candidate = rag._candidate_from_row(row, doc)

    results = rag._fused_policy_results(
        semantic=[{"document": candidate, "score": 0.87654}],
        lexical=[{"document": candidate, "score": 12.0}],
        limit=5,
    )

    assert len(results) == 1
    result = results[0]
    assert result["citation"] == "AP Policy v1.0, 5.1 Amount Variance"
    assert result["similarity"] == 0.8765
    assert result["semantic_score"] == 0.8765
    assert result["lexical_score"] == 12.0
    assert result["rrf_score"] > 0
    assert result["retrieval_sources"] == ["semantic", "lexical"]
    assert result["match_source"] == "semantic+lexical"


def test_fused_results_are_deterministic_for_equal_ranks() -> None:
    doc = _doc()
    a = rag._candidate_from_row(_chunk("a", "alpha policy", section="A"), doc)
    b = rag._candidate_from_row(_chunk("b", "beta policy", section="B"), doc)

    # Equal reciprocal-rank contributions -> deterministic tie break by chunk_id.
    semantic = [{"document": b, "score": 0.9}, {"document": a, "score": 0.9}]
    lexical = [{"document": a, "score": 3.0}, {"document": b, "score": 3.0}]

    first = rag._fused_policy_results(semantic=semantic, lexical=lexical, limit=5)
    second = rag._fused_policy_results(semantic=semantic, lexical=lexical, limit=5)

    assert [r["chunk_id"] for r in first] == ["a", "b"]
    assert [r["chunk_id"] for r in first] == [r["chunk_id"] for r in second]


def test_fused_results_handle_empty_candidate_sets() -> None:
    doc = _doc()
    candidate = rag._candidate_from_row(_chunk("a", "variance policy"), doc)

    semantic_only = rag._fused_policy_results(
        semantic=[{"document": candidate, "score": 0.5}],
        lexical=[],
        limit=5,
    )
    lexical_only = rag._fused_policy_results(
        semantic=[],
        lexical=[{"document": candidate, "score": 4.2}],
        limit=5,
    )

    assert [r["chunk_id"] for r in semantic_only] == ["a"]
    assert semantic_only[0]["lexical_score"] is None
    assert semantic_only[0]["retrieval_sources"] == ["semantic"]
    assert semantic_only[0]["match_source"] == "semantic"
    assert [r["chunk_id"] for r in lexical_only] == ["a"]
    assert lexical_only[0]["semantic_score"] is None
    # Backward-compatible numeric field; explicit source prevents ambiguity.
    assert lexical_only[0]["similarity"] == 0.0
    assert lexical_only[0]["retrieval_sources"] == ["lexical"]
    assert lexical_only[0]["match_source"] == "lexical"
    assert rag._fused_policy_results(semantic=[], lexical=[], limit=5) == []


def test_lexical_candidate_limit_is_bounded() -> None:
    assert rag._lexical_candidate_limit(1) == 3
    assert rag._lexical_candidate_limit(5) == 15
    assert rag._lexical_candidate_limit(10) == 30
    assert rag._lexical_candidate_limit(50) == 30
