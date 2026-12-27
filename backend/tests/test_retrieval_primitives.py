from __future__ import annotations

import pytest

from app.retrieval.bm25 import build_lexical_index, lexical_search, tokenize
from app.retrieval.fusion import rrf_fuse_rankings


def _chunk(chunk_id: str, text: str) -> dict[str, str]:
    return {"chunk_id": chunk_id, "text": text}


def test_tokenize_is_lowercased_deterministic_and_filters_stopwords() -> None:
    text = "The Policy, policy! and ACCESS-control for the invoice."
    assert tokenize(text) == ["policy", "policy", "access", "control", "invoice"]
    assert tokenize(text) == tokenize(text)


def test_bm25_ranks_relevant_document_and_is_deterministic() -> None:
    docs = [
        _chunk("a", "vendor bank change requires review and approval"),
        _chunk("b", "purchase order variance requires procurement manager approval"),
        _chunk("c", "duplicate invoice numbers must be held"),
    ]
    index = build_lexical_index(docs)

    first = lexical_search("purchase order variance approval", index, top_k=3)
    second = lexical_search("purchase order variance approval", index, top_k=3)

    assert [row["document"]["chunk_id"] for row in first] == ["b", "a"]
    assert [row["document"]["chunk_id"] for row in first] == [
        row["document"]["chunk_id"] for row in second
    ]
    assert first[0]["rank"] == 1
    assert first[0]["score"] > first[1]["score"]


def test_bm25_empty_inputs_and_zero_scores_return_empty() -> None:
    docs = [_chunk("a", "invoice approval policy"), _chunk("b", "vendor onboarding")]
    index = build_lexical_index(docs)

    assert lexical_search("", index) == []
    assert lexical_search("   ", index) == []
    assert lexical_search("unrelated galaxy term", index) == []
    assert lexical_search("invoice", index, top_k=0) == []

    empty_index = build_lexical_index([])
    assert lexical_search("invoice", empty_index) == []


def test_bm25_parameter_and_document_validation() -> None:
    with pytest.raises(ValueError, match="k1 must be positive"):
        build_lexical_index([_chunk("a", "text")], k1=0)
    with pytest.raises(ValueError, match="b must be between 0 and 1"):
        build_lexical_index([_chunk("a", "text")], b=1.5)
    with pytest.raises(ValueError, match="missing 'text'"):
        build_lexical_index([{"chunk_id": "a"}])


def test_rrf_fuses_rankings_by_rank_not_raw_score() -> None:
    a = _chunk("a", "variance policy")
    b = _chunk("b", "variance approval")
    c = _chunk("c", "duplicate policy")

    fused = rrf_fuse_rankings(
        {
            # Raw scores are intentionally incompatible across sources.
            "semantic": [
                {"document": a, "score": 0.99},
                {"document": b, "score": 0.20},
            ],
            "bm25": [
                {"document": b, "score": 1000.0},
                {"document": c, "score": 1.0},
            ],
        },
        rrf_k=60,
    )

    assert [row["document"]["chunk_id"] for row in fused] == ["b", "a", "c"]
    assert fused[0]["ranks"] == {"semantic": 2, "bm25": 1}
    assert fused[0]["source_scores"]["bm25"] == 1000.0
    # RRF score is based on ranks only: 1/(60+2) + 1/(60+1)
    assert fused[0]["rrf_score"] == pytest.approx((1 / 62) + (1 / 61))


def test_rrf_tie_break_is_deterministic() -> None:
    # a and b have identical ranks/scores across sources; tie breaks by id.
    a = _chunk("a", "same")
    b = _chunk("b", "same")
    fused = rrf_fuse_rankings(
        {
            "semantic": [{"document": b, "score": 0.5}, {"document": a, "score": 0.5}],
            "bm25": [{"document": a, "score": 1.0}, {"document": b, "score": 1.0}],
        }
    )
    assert [row["document"]["chunk_id"] for row in fused] == ["a", "b"]


def test_rrf_rejects_duplicate_candidates_within_same_source() -> None:
    a = _chunk("a", "same")
    with pytest.raises(ValueError, match="Duplicate"):
        rrf_fuse_rankings(
            {"bm25": [{"document": a, "score": 2.0}, {"document": a, "score": 1.0}]}
        )


def test_rrf_validation_and_weighting() -> None:
    a = _chunk("a", "policy")
    with pytest.raises(ValueError, match="positive"):
        rrf_fuse_rankings({"bm25": [{"document": a, "score": 1.0}]}, rrf_k=0)
    with pytest.raises(ValueError, match="non-negative"):
        rrf_fuse_rankings({"bm25": [{"document": a, "score": 1.0}]}, weights={"bm25": -1})
    with pytest.raises(ValueError, match="At least one RRF weight"):
        rrf_fuse_rankings({"bm25": [{"document": a, "score": 1.0}]}, weights={"bm25": 0})
    with pytest.raises(ValueError, match="no ranking"):
        rrf_fuse_rankings({"bm25": [{"document": a, "score": 1.0}]}, weights={"lexical": 1})

    # Zero-weight source is ignored.
    fused = rrf_fuse_rankings(
        {
            "semantic": [{"document": a, "score": 0.1}],
            "bm25": [{"document": _chunk("b", "other"), "score": 5.0}],
        },
        weights={"semantic": 1.0, "bm25": 0.0},
    )
    assert [row["document"]["chunk_id"] for row in fused] == ["a"]
