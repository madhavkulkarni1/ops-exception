"""Section-aware policy chunking.

Improves the existing ops-exception policy chunker by preserving section
boundaries, adding configurable overlap, and carrying page/section citation
metadata per chunk without changing the policy retrieval interface.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.policy.extraction import ExtractionResult

_DEFAULT_MAX_CHARS = 1800
_DEFAULT_OVERLAP = 200

# Markdown headings and titled section headings; numbered list items (which
# usually end in a period) must not be mistaken for new policy sections.
_HEADING_PATTERN = re.compile(
    r"(?mi)(?=^(?:\s*#{1,6}\s+[^\n]+"
    r"|\d+(?:\.\d+)*[.)]?\s+[A-Za-z][^\n]{1,120}(?<!\.)\s*"
    r"|(?:section|article)\s+\d+[.:]?\s+[A-Za-z][^\n]{1,120}(?<!\.)\s*)$)"
)


@dataclass(frozen=True)
class PolicyChunkDraft:
    chunk_index: int
    section: str | None
    content: str
    page_start: int | None
    page_end: int | None
    page_numbers: list[int]
    source_block_indexes: list[int]


def _clean_heading(line: str) -> str:
    cleaned = line.strip().lstrip("#").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:255]


def _is_heading_only(section: str) -> bool:
    stripped = section.strip()
    if not stripped:
        return False
    if "\n" in stripped:
        return False
    return bool(_HEADING_PATTERN.match(stripped))


def _chunk_sections(text: str, *, max_chars: int, overlap_chars: int) -> list[tuple[str | None, str]]:
    sections = [part.strip() for part in re.split(_HEADING_PATTERN, text) if part.strip()]
    merged: list[str] = []
    pending_headings: list[str] = []
    for section in reversed(sections):
        # Heading-only fragments carry no retrievable content on their own;
        # attach them to the following section. Preserve consecutive headings.
        if _is_heading_only(section):
            pending_headings.insert(0, section)
        else:
            merged.insert(0, "\n".join([*pending_headings, section]))
            pending_headings.clear()
    if pending_headings and merged:
        merged[0] = "\n".join([*pending_headings, merged[0]])
    elif pending_headings:
        merged = ["\n".join(pending_headings)]

    chunks: list[tuple[str | None, str]] = []
    for section in merged:
        lines = section.splitlines()
        first = lines[0].lstrip("#").strip() if lines else ""
        heading = (
            _clean_heading(first)
            if first and (len(lines) > 1 or bool(_HEADING_PATTERN.match(section))) and len(first) < 255
            else None
        )
        remaining = section
        while len(remaining) > max_chars:
            # Prefer paragraph boundary, then sentence boundary, then word boundary.
            cut = remaining.rfind("\n\n", 0, max_chars)
            if cut < max_chars // 2:
                cut = remaining.rfind(". ", 0, max_chars)
                if cut >= max_chars // 2:
                    cut += 1
            if cut < max_chars // 2:
                cut = remaining.rfind(" ", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            piece = remaining[:cut].strip()
            if piece:
                chunks.append((heading, piece))
            next_start = max(0, cut - overlap_chars)
            # Avoid infinite loop on pathological overlap.
            if next_start >= len(remaining):
                remaining = ""
                break
            remaining = remaining[next_start:].strip()
            if not remaining or remaining == piece:
                break
        if remaining:
            chunks.append((heading, remaining))
    return chunks


def _pages_for_chunk(content: str, page_texts: list[tuple[int, str]]) -> tuple[int | None, int | None, list[int]]:
    if not page_texts:
        return None, None, []
    # Find pages whose text appears in chunk or chunk appears in page.
    probe = re.sub(r"\s+", " ", content).strip()
    if len(probe) > 240:
        probe = probe[:240]
    probes = [p for p in [probe[:120], probe[-120:], probe] if p]
    matched: list[int] = []
    for page_number, page_text in page_texts:
        hay = re.sub(r"\s+", " ", page_text)
        if any(pr and pr in hay for pr in probes) or (len(probe) >= 40 and probe[:40] in hay):
            matched.append(page_number)
    if not matched:
        # Fallback: assign based on first page containing any distinctive token sequence.
        words = [w for w in re.findall(r"[A-Za-z0-9]{4,}", content)[:12]]
        for page_number, page_text in page_texts:
            lower = page_text.lower()
            hits = sum(1 for w in words if w.lower() in lower)
            if words and hits >= max(2, len(words) // 2):
                matched.append(page_number)
    if not matched and page_texts:
        # Last resort: don't guess wrong pages.
        return None, None, []
    unique = sorted(set(matched))
    return unique[0], unique[-1], unique


def chunk_policy_document(
    result: ExtractionResult,
    *,
    max_chars: int = _DEFAULT_MAX_CHARS,
    overlap_chars: int = _DEFAULT_OVERLAP,
) -> list[PolicyChunkDraft]:
    if max_chars < 200:
        raise ValueError("max_chars must be at least 200")
    if overlap_chars < 0:
        raise ValueError("overlap_chars must be non-negative")
    if overlap_chars >= max_chars:
        raise ValueError("overlap_chars must be smaller than max_chars")

    # Use full normalized extracted text for stable section-aware chunking.
    text = (result.text or "").strip()
    if not text:
        # fallback to joining page texts
        text = "\n\n".join(p.text.strip() for p in result.pages if p.text and p.text.strip()).strip()
    if not text:
        return []

    pairs = _chunk_sections(text, max_chars=max_chars, overlap_chars=overlap_chars)

    page_texts = [(p.page_number, p.text) for p in result.pages if p.page_number is not None and p.text]
    drafts: list[PolicyChunkDraft] = []
    for index, (section, content) in enumerate(pairs):
        page_start, page_end, page_numbers = _pages_for_chunk(content, page_texts)
        drafts.append(PolicyChunkDraft(
            chunk_index=index,
            section=section,
            content=content,
            page_start=page_start,
            page_end=page_end,
            page_numbers=page_numbers,
            source_block_indexes=[],
        ))
    return drafts
