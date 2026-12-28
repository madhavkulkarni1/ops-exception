"""Section-aware policy chunking.

Improves the existing ops-exception policy chunker by preserving section
boundaries, adding configurable overlap, and carrying page/section citation
metadata per chunk without changing the policy retrieval interface.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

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


def _split_large_text(text: str, *, max_chars: int, overlap_chars: int) -> list[str]:
    remaining = text.strip()
    if not remaining:
        return []
    pieces: list[str] = []
    while len(remaining) > max_chars:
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
            pieces.append(piece)
        next_start = max(0, cut - overlap_chars)
        if next_start >= len(remaining):
            break
        next_remaining = remaining[next_start:].strip()
        if not next_remaining or next_remaining == remaining:
            break
        remaining = next_remaining
    if remaining:
        pieces.append(remaining)
    return pieces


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
        for piece in _split_large_text(section, max_chars=max_chars, overlap_chars=overlap_chars):
            chunks.append((heading, piece))
    return chunks


def _block_to_sections(block: Any) -> list[tuple[str | None, str]]:
    """Return section-like units for a source block.

    DOCX heading-styled paragraphs (section_hint) become explicit section starts
    even when unnumbered (e.g. "Policy Purpose"), preserving section metadata and
    boundaries.
    """
    text = (block.text or "").strip()
    if not text:
        return []

    hint = (getattr(block, "section_hint", None) or "").strip()
    if hint:
        # Treat the styled heading as a heading line followed by any remaining body.
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        remaining: list[str] = []
        consumed = False
        for ln in lines:
            if not consumed and re.sub(r"\s+", " ", ln).strip().lower() == re.sub(r"\s+", " ", hint).strip().lower():
                consumed = True
                continue
            remaining.append(ln)
        body = "\n".join(remaining).strip()
        if body:
            return [(hint[:255], f"{hint}\n{body}".strip())]
        return [(hint[:255], hint[:255])]

    # For normal blocks, detect heading lines inside text (markdown/numbered/etc.).
    if _HEADING_PATTERN.search(text):
        pairs = _chunk_sections(text, max_chars=10_000_000, overlap_chars=0)
        out: list[tuple[str | None, str]] = []
        for section, content in pairs:
            content = content.strip()
            if content:
                out.append((section, content))
        if out:
            return out

    return [(None, text)]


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

    # Build section-aware units from source blocks in order. This preserves DOCX
    # heading-style section hints and gives us reliable source block provenance.
    units: list[dict[str, Any]] = []
    for block_index, block in enumerate(result.pages):
        for section, content in _block_to_sections(block):
            content = (content or "").strip()
            if not content:
                continue
            units.append(
                {
                    "section": section,
                    "content": content,
                    "block_index": block_index,
                    "page_number": getattr(block, "page_number", None),
                }
            )

    if not units:
        text = (result.text or "").strip()
        if not text:
            return []
        units = [{"section": None, "content": text, "block_index": 0, "page_number": None}]

    chunks: list[PolicyChunkDraft] = []
    current_parts: list[str] = []
    current_units: list[dict[str, Any]] = []
    current_section: str | None = None

    def flush() -> None:
        nonlocal current_parts, current_units, current_section
        content = "\n\n".join(p for p in current_parts if p and p.strip()).strip()
        if not content:
            current_parts, current_units = [], []
            return
        page_numbers = sorted({int(u["page_number"]) for u in current_units if u.get("page_number") is not None})
        page_start = page_numbers[0] if page_numbers else None
        page_end = page_numbers[-1] if page_numbers else None
        # Do not guess page numbers; only use explicit source page numbers.
        # (PDF page numbers come from extraction; DOCX/MD/TXT have none.)
        source_block_indexes = sorted({int(u["block_index"]) for u in current_units if u.get("block_index") is not None})
        chunks.append(PolicyChunkDraft(
            chunk_index=len(chunks),
            section=current_section,
            content=content,
            page_start=page_start,
            page_end=page_end,
            page_numbers=page_numbers,
            source_block_indexes=source_block_indexes,
        ))
        current_parts, current_units = [], []

    def overlap_prefix() -> tuple[list[str], list[dict[str, Any]]]:
        """Return at most overlap_chars of trailing text from the current chunk.

        The overlap is bounded from the tail so a long previous section is never
        pulled wholesale into the following section's chunk.
        """
        if overlap_chars <= 0 or not current_parts:
            return [], []
        selected_parts: list[str] = []
        selected_units: list[dict[str, Any]] = []
        total = 0
        for part, unit in zip(reversed(current_parts), reversed(current_units)):
            p = part.strip()
            if not p:
                continue
            separator = 2 if selected_parts else 0
            remaining = overlap_chars - total - separator
            if remaining <= 0:
                break
            if len(p) > remaining:
                tail = p[-remaining:].lstrip()
                if tail:
                    selected_parts.insert(0, tail)
                    selected_units.insert(0, unit)
                break
            selected_parts.insert(0, p)
            selected_units.insert(0, unit)
            total += separator + len(p)
            if total >= overlap_chars:
                break
        return selected_parts, selected_units

    for unit in units:
        section = unit["section"] or current_section
        content = unit["content"]
        is_new_section = bool(unit["section"]) and (unit["section"] != current_section)

        # Split oversized units first.
        pieces = _split_large_text(content, max_chars=max_chars, overlap_chars=overlap_chars) or [content]

        for piece in pieces:
            # New explicit section starts a fresh chunk (preserves section boundary).
            if is_new_section and current_parts:
                # Never carry overlap across a section boundary: doing so would
                # label previous-section text with the new section's citation.
                flush()
                current_section = section
                is_new_section = False  # only first piece triggers boundary
            if not current_parts:
                current_section = section

            candidate = "\n\n".join([*current_parts, piece]).strip() if current_parts else piece
            if len(candidate) <= max_chars:
                current_parts.append(piece)
                current_units.append({**unit, "content": piece, "section": section})
                continue

            # Flush and retry with overlap.
            prefix_parts, prefix_units = overlap_prefix()
            flush()
            current_section = section
            current_parts = list(prefix_parts)
            current_units = list(prefix_units)
            candidate2 = "\n\n".join([*current_parts, piece]).strip() if current_parts else piece
            if len(candidate2) <= max_chars:
                current_parts.append(piece)
                current_units.append({**unit, "content": piece, "section": section})
            else:
                # Very long single piece: emit directly (already split by _split_large_text).
                current_parts = [piece]
                current_units = [{**unit, "content": piece, "section": section}]
                flush()
                current_section = section

    flush()

    # Stable reindex.
    return [
        PolicyChunkDraft(
            chunk_index=i,
            section=c.section,
            content=c.content,
            page_start=c.page_start,
            page_end=c.page_end,
            page_numbers=c.page_numbers,
            source_block_indexes=c.source_block_indexes,
        )
        for i, c in enumerate(chunks)
    ]
