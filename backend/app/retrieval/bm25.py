"""Dependency-light BM25 lexical scoring.

Adapted from the rag_pipeline retrieval baseline, but kept independent of that
project's application scaffold. This module is pure Python and has no database
or embedding-provider dependencies.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

DEFAULT_BM25_K1 = 1.5
DEFAULT_BM25_B = 0.75
TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset(
    [
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "do",
        "does", "for", "from", "has", "have", "how", "in", "into", "is",
        "it", "its", "may", "must", "of", "on", "or", "our", "should",
        "that", "the", "their", "them", "there", "these", "this", "to",
        "was", "were", "what", "when", "where", "which", "who", "whom",
        "why", "will", "with", "would", "you", "your",
    ]
)


def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase BM25 terms.

    The tokenizer is intentionally small and deterministic: alphanumeric terms,
    lowercased, stopwords removed, and single-character tokens ignored.
    """

    return [
        token
        for token in TOKEN_PATTERN.findall(text.lower())
        if token not in STOPWORDS and len(token) > 1
    ]


def build_lexical_index(
    documents: Sequence[Mapping[str, Any]],
    *,
    text_field: str = "text",
    k1: float = DEFAULT_BM25_K1,
    b: float = DEFAULT_BM25_B,
) -> dict[str, Any]:
    """Build an in-memory BM25 index over document mappings.

    Each document must expose ``text_field``. The original mapping is retained
    and returned in search results so callers can carry domain metadata (such as
    policy chunk IDs or citations) without this module knowing the schema.
    """

    if k1 <= 0:
        raise ValueError("BM25 k1 must be positive.")
    if not 0.0 <= b <= 1.0:
        raise ValueError("BM25 b must be between 0 and 1.")

    doc_count = len(documents)
    tokenized: list[list[str]] = []
    document_frequency: Counter[str] = Counter()
    total_terms = 0

    for index, document in enumerate(documents):
        if text_field not in document:
            raise ValueError(f"Document at index {index} is missing {text_field!r}.")
        text = document[text_field]
        if not isinstance(text, str):
            raise TypeError(f"Document at index {index} field {text_field!r} must be a string.")
        terms = tokenize(text)
        tokenized.append(terms)
        total_terms += len(terms)
        document_frequency.update(set(terms))

    average_length = (total_terms / doc_count) if doc_count else 0.0
    return {
        "documents": list(documents),
        "tokenized": tokenized,
        "doc_frequency": document_frequency,
        "doc_count": doc_count,
        "avgdl": average_length,
        "k1": k1,
        "b": b,
    }


def lexical_search(
    query: str,
    index: Mapping[str, Any],
    *,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """Rank indexed documents against a query using BM25.

    Results are ordered by descending BM25 score, then by original document
    order for deterministic ties/near-ties. Documents with zero score are not
    returned.
    """

    if top_k <= 0:
        return []

    documents: Sequence[Mapping[str, Any]] = index["documents"]
    tokenized: Sequence[Sequence[str]] = index["tokenized"]
    doc_frequency: Mapping[str, int] = index["doc_frequency"]
    doc_count = int(index["doc_count"])
    avgdl = float(index["avgdl"]) or 1.0
    k1 = float(index["k1"])
    b = float(index["b"])

    query_terms = tokenize(query)
    if not query_terms or doc_count == 0:
        return []

    scores: list[tuple[float, int]] = []
    for position, terms in enumerate(tokenized):
        if not terms:
            continue
        term_counts = Counter(terms)
        doc_length = len(terms)
        score = 0.0
        for term in query_terms:
            frequency = term_counts.get(term)
            if not frequency:
                continue
            df = doc_frequency.get(term, 0)
            idf = math.log(1.0 + ((doc_count - df + 0.5) / (df + 0.5)))
            numerator = frequency * (k1 + 1.0)
            denominator = frequency + k1 * (1.0 - b + b * (doc_length / avgdl))
            score += idf * (numerator / denominator)
        if score > 0.0:
            scores.append((score, position))

    scores.sort(key=lambda item: (-item[0], item[1]))
    return [
        {"document": documents[position], "score": float(score), "rank": rank}
        for rank, (score, position) in enumerate(scores[:top_k], start=1)
    ]
