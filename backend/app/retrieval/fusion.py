"""Reciprocal Rank Fusion for independent retrieval rankings.

The fusion is rank-only: raw scores are retained for diagnostics but do not
influence the fused score. This makes it safe to combine systems with
incompatible score scales (e.g. cosine similarity and BM25).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def rrf_fuse_rankings(
    rankings: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    rrf_k: int = 60,
    weights: Mapping[str, float] | None = None,
    id_field: str = "chunk_id",
) -> list[dict[str, Any]]:
    """Fuse ranked result lists with Reciprocal Rank Fusion.

    Each ranking item must contain a document mapping under ``document`` and a
    numeric ``score`` (diagnostic only). The document must contain ``id_field``.

    Returns fused rows sorted by descending RRF score, then best rank, then id.
    """

    if rrf_k <= 0:
        raise ValueError("RRF k must be positive.")

    active_weights = dict(weights) if weights is not None else {name: 1.0 for name in rankings}
    unknown = set(active_weights) - set(rankings)
    if unknown:
        raise ValueError(f"Weights contain a source that has no ranking: {sorted(unknown)!r}.")
    if any(weight < 0 for weight in active_weights.values()):
        raise ValueError("RRF weights must be non-negative.")
    if not any(weight > 0 for weight in active_weights.values()):
        raise ValueError("At least one RRF weight must be positive.")

    fused: dict[str, dict[str, Any]] = {}
    for source, items in rankings.items():
        weight = float(active_weights.get(source, 0.0))
        if weight <= 0.0:
            continue

        seen_in_source: set[str] = set()
        for rank, item in enumerate(items, start=1):
            if "document" not in item:
                raise ValueError(f"Ranking item in {source!r} is missing 'document'.")
            if "score" not in item:
                raise ValueError(f"Ranking item in {source!r} is missing 'score'.")
            document = item["document"]
            if not isinstance(document, Mapping):
                raise TypeError(f"Ranking item in {source!r} has a non-mapping document.")
            if id_field not in document:
                raise ValueError(f"Ranking item in {source!r} document is missing {id_field!r}.")
            item_id = document[id_field]
            if not isinstance(item_id, str) or not item_id:
                raise ValueError(f"Ranking item in {source!r} has an invalid {id_field!r}.")
            if item_id in seen_in_source:
                raise ValueError(f"Duplicate {id_field!r} {item_id!r} in ranking source {source!r}.")

            seen_in_source.add(item_id)
            row = fused.setdefault(
                item_id,
                {
                    "document": dict(document),
                    "rrf_score": 0.0,
                    "source_scores": {},
                    "ranks": {},
                    "best_rank": rank,
                },
            )
            row["source_scores"][source] = float(item["score"])
            row["ranks"][source] = rank
            row["best_rank"] = min(int(row["best_rank"]), rank)
            row["rrf_score"] += weight / (rrf_k + rank)

    rows = list(fused.values())
    rows.sort(
        key=lambda row: (
            -float(row["rrf_score"]),
            int(row["best_rank"]),
            str(row["document"][id_field]),
        )
    )
    return rows
