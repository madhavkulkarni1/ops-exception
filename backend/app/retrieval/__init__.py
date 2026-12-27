"""Retrieval primitives for policy/evidence search.

This package contains dependency-light ranking utilities (BM25, RRF) that can be
composed by higher-level policy retrieval services.
"""

from app.retrieval.bm25 import build_lexical_index, lexical_search, tokenize
from app.retrieval.fusion import rrf_fuse_rankings

__all__ = [
    "build_lexical_index",
    "lexical_search",
    "rrf_fuse_rankings",
    "tokenize",
]
