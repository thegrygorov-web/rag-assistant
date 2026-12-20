"""Stage 2: Knowledge base ingestion, cleaning, and Markdown-aware chunking.

Reads approved English Markdown files with YAML frontmatter from `knowledge/raw/`,
validates metadata, splits content while preserving heading hierarchy, lists,
tables, and fenced code blocks, and writes inspectable outputs to
`knowledge/prepared/`:
  - `chunks.jsonl`: one JSON record per chunk (ready for Stage 3 LangChain/Qdrant).
  - `manifest.json`: summary statistics and data-quality warnings.
  - `preview.md`: human-readable sample chunks across content types.

Run from project root:
    python -m app.rag.ingest
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

# Keep defaults sized comfortably below BAAI/bge-small-en-v1.5's 512-token limit.
# English prose averages ~4 characters per token, so 1600 chars ~= 400 tokens,
# leaving headroom for the prepended title/section breadcrumb and special tokens.
DEFAULT_RAW_DIR = Path("knowledge/raw")
DEFAULT_OUT_DIR = Path("knowledge/prepared")
DEFAULT_MIN_CHARS = 250
DEFAULT_TARGET_CHARS = 1200
DEFAULT_MAX_CHARS = 1600
DEFAULT_OVERLAP_CHARS = 180

ALLOWED_CONTENT_TYPES = frozenset(
    {
        "service_page",
        "solution_page",
        "case_study",
        "article",
        "transcript",
        "documentation",
    }
)

OPTIONAL_METADATA_FIELDS = (
    "tags",
    "industry",
    "solution_areas",
    "tech_stack",
    "technologies_mentioned",
    "primary_topic",
    "secondary_topics",
    "content_stage",
    "source_type",
    "description",
)

_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^```")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\ufeff\u202a-\u202e]")


@dataclass
class RawDocument:
    """Validated Markdown document loaded from `knowledge/raw/`."""

    path: Path
    source_id: str
    document_title: str
    content_type: str
    service_category: str
    language: str
    brand: str
    url: str | None
    updated_at: str | None
    extra_metadata: dict[str, Any]
    body: str


@dataclass
class MarkdownSection:
    """A contiguous slice of a document under one heading breadcrumb."""

    heading_path: list[str]
    heading_level: int
    heading: str
    text: str


@dataclass
class ChunkRecord:
    """Prepared chunk written to `chunks.jsonl` and consumed by Stage 3."""

    chunk_id: str
    source_id: str
    source_file: str
    document_title: str
    content_type: str
    service_category: str
    language: str
    brand: str
    url: str | None
    updated_at: str | None
    section_path: str
    section_heading: str
    chunk_index: int
    total_chunks: int
    char_count: int
    est_tokens: int
    content_hash: str
    text: str
    retrieval_text: str
    metadata: dict[str, Any] = field(default_factory=dict)


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 characters per token for English prose)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def sha256_text(text: str) -> str:
    """Return a short deterministic SHA-256 hex digest for idempotent indexing."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def clean_markdown_text(text: str) -> str:
    """Normalize line endings and invisible chars while preserving Markdown structure."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    text = _INVISIBLE_CHARS_RE.sub("", text)
    text = text.replace("\xa0", " ")

    lines = [line.rstrip() for line in text.split("\n")]
    cleaned = "\n".join(lines)
    # Collapse runs of 3+ blank lines to a single blank line separator.
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _as_str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def parse_markdown_document(path: Path) -> RawDocument:
    """Parse YAML frontmatter and body from a single Markdown file."""
    raw = path.read_text(encoding="utf-8")
    raw = raw.lstrip("\ufeff")

    match = _FRONTMATTER_RE.match(raw)
    if not match:
        raise ValueError(f"{path.name}: missing YAML frontmatter block")

    fm = yaml.safe_load(match.group(1))
    if not isinstance(fm, dict):
        raise ValueError(f"{path.name}: YAML frontmatter must be a mapping")

    source_id = _as_str_or_none(fm.get("source_id"))
    if not source_id:
        raise ValueError(f"{path.name}: missing required frontmatter field 'source_id'")

    document_title = _as_str_or_none(fm.get("document_title")) or _as_str_or_none(
        fm.get("title")
    )
    if not document_title:
        raise ValueError(
            f"{path.name}: missing required frontmatter field 'document_title'"
        )

    content_type = _as_str_or_none(fm.get("content_type"))
    if not content_type or content_type not in ALLOWED_CONTENT_TYPES:
        raise ValueError(
            f"{path.name}: invalid content_type={content_type!r}; "
            f"expected one of {sorted(ALLOWED_CONTENT_TYPES)}"
        )

    language = _as_str_or_none(fm.get("language")) or "en"
    service_category = (
        _as_str_or_none(fm.get("service_category"))
        or _as_str_or_none(fm.get("category"))
        or "general"
    )
    brand = _as_str_or_none(fm.get("brand")) or "DATAFOREST"
    url = _as_str_or_none(fm.get("url"))
    updated_at = _as_str_or_none(fm.get("updated_at"))

    extra: dict[str, Any] = {}
    for key in OPTIONAL_METADATA_FIELDS:
        if key in fm and fm[key] is not None and fm[key] != "":
            extra[key] = fm[key]

    body = clean_markdown_text(match.group(2))
    if not body:
        raise ValueError(f"{path.name}: document body is empty")

    return RawDocument(
        path=path,
        source_id=source_id,
        document_title=document_title,
        content_type=content_type,
        service_category=service_category,
        language=language,
        brand=brand,
        url=url,
        updated_at=updated_at,
        extra_metadata=extra,
        body=body,
    )


def load_documents(raw_dir: Path) -> tuple[list[RawDocument], list[str]]:
    """Load and validate all `.md` files from `raw_dir` (sorted for determinism)."""
    if not raw_dir.exists():
        raise FileNotFoundError(f"Raw knowledge directory not found: {raw_dir}")

    md_files = sorted(raw_dir.glob("*.md"))
    if not md_files:
        raise ValueError(f"No Markdown files found in {raw_dir}")

    documents: list[RawDocument] = []
    seen_ids: dict[str, str] = {}
    warnings: list[str] = []

    for path in md_files:
        doc = parse_markdown_document(path)
        if doc.source_id in seen_ids:
            raise ValueError(
                f"Duplicate source_id {doc.source_id!r} in {path.name} "
                f"(already used by {seen_ids[doc.source_id]})"
            )
        seen_ids[doc.source_id] = path.name
        if not doc.url:
            warnings.append(f"missing_url: {path.name}")
        if doc.language != "en":
            warnings.append(f"non_english_language({doc.language}): {path.name}")
        documents.append(doc)

    return documents, warnings


def split_by_headings(body: str, default_title: str) -> list[MarkdownSection]:
    """Split Markdown into sections while maintaining a heading breadcrumb stack.

    Fenced code blocks (``` ... ```) are ignored for heading detection so lines
    like `# comment` inside code never break section structure.
    """
    sections: list[MarkdownSection] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    in_code = False

    def flush() -> None:
        text = "\n".join(buffer).strip()
        buffer.clear()
        if not text:
            return
        if heading_stack:
            path = [title for _, title in heading_stack]
            level, heading = heading_stack[-1]
        else:
            path = [default_title]
            level, heading = 1, default_title
        sections.append(
            MarkdownSection(
                heading_path=path,
                heading_level=level,
                heading=heading,
                text=text,
            )
        )

    for line in body.split("\n"):
        if _FENCE_RE.match(line.strip()):
            in_code = not in_code
            buffer.append(line)
            continue

        if not in_code:
            hm = _HEADING_RE.match(line)
            if hm:
                flush()
                level = len(hm.group(1))
                title = hm.group(2).strip()
                # Pop headings at the same or deeper level before pushing the new one.
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))
                continue

        buffer.append(line)

    flush()
    return sections


def _split_into_blocks(text: str) -> list[str]:
    """Split section body into atomic Markdown blocks (paragraphs, lists, tables, code).

    Keeps fenced code blocks intact even if they contain blank lines.
    """
    blocks: list[str] = []
    current: list[str] = []
    in_code = False

    for line in text.split("\n"):
        if _FENCE_RE.match(line.strip()):
            in_code = not in_code
            current.append(line)
            continue

        if not in_code and not line.strip():
            if current:
                blocks.append("\n".join(current).strip())
                current.clear()
            continue

        current.append(line)

    if current:
        blocks.append("\n".join(current).strip())

    return [b for b in blocks if b]


def _is_markdown_table(block: str) -> bool:
    """Detect whether a block is a Markdown pipe table."""
    lines = [l.strip() for l in block.split("\n") if l.strip()]
    if len(lines) < 2:
        return False
    return (
        lines[0].startswith("|")
        and lines[0].endswith("|")
        and bool(re.match(r"^\|[\s:\-|]+\|$", lines[1]))
    )


def _split_large_table(block: str, max_chars: int, overlap_chars: int = 0) -> list[str]:
    """Split an oversized Markdown table by rows, repeating header+separator.

    If even header + a single row exceeds `max_chars` (e.g., wide layout cards),
    fall back to splitting by table cells / sentences so `max_chars` is always respected.
    """
    lines = [l.strip() for l in block.split("\n") if l.strip()]
    header = "\n".join(lines[:2])
    rows = lines[2:]
    pieces: list[str] = []
    current_rows: list[str] = []

    for row in rows:
        candidate = header + "\n" + "\n".join(current_rows + [row])
        if current_rows and len(candidate) > max_chars:
            pieces.append(header + "\n" + "\n".join(current_rows))
            current_rows = [row]
        else:
            current_rows.append(row)

    if current_rows:
        pieces.append(header + "\n" + "\n".join(current_rows))

    # Guarantee max_chars even when a single table row (or header) is wider than max_chars.
    bounded: list[str] = []
    for piece in pieces:
        if len(piece) <= max_chars:
            bounded.append(piece)
            continue
        # Flatten pipe cells into readable paragraphs, ignoring separator rows.
        cells: list[str] = []
        for row_line in piece.split("\n"):
            if re.match(r"^\|[\s:\-|]+\|$", row_line.strip()):
                continue
            parts = [c.strip() for c in row_line.strip().strip("|").split("|") if c.strip()]
            cells.extend(parts)
        cell_chunks: list[str] = []
        for cell in cells:
            if len(cell) <= max_chars:
                cell_chunks.append(cell)
            else:
                cell_chunks.extend(_hard_split(cell, max_chars, overlap_chars))
        bounded.extend(_pack_units(cell_chunks, sep="\n\n", max_chars=max_chars, overlap_chars=0))
    return bounded


def _split_long_block(block: str, max_chars: int, overlap_chars: int) -> list[str]:
    """Split a single block that exceeds `max_chars` cleanly."""
    if len(block) <= max_chars:
        return [block]

    if _is_markdown_table(block):
        return _split_large_table(block, max_chars, overlap_chars)

    # First try splitting by single newlines (e.g. long bullet lists).
    lines = [l for l in block.split("\n") if l.strip()]
    if len(lines) > 1 and all(len(l) <= max_chars for l in lines):
        return _pack_units(lines, sep="\n", max_chars=max_chars, overlap_chars=0)

    # Next try sentence boundaries for long prose paragraphs.
    sentences = _SENTENCE_SPLIT_RE.split(block)
    if len(sentences) > 1:
        packed: list[str] = []
        current = ""
        for sent in sentences:
            if len(sent) > max_chars:
                if current:
                    packed.append(current)
                    current = ""
                packed.extend(_hard_split(sent, max_chars, overlap_chars))
                continue
            candidate = f"{current} {sent}".strip() if current else sent
            if current and len(candidate) > max_chars:
                packed.append(current)
                tail = _overlap_tail(current, overlap_chars)
                if tail and len(f"{tail} {sent}") <= max_chars:
                    current = f"{tail} {sent}"
                else:
                    current = sent
            else:
                current = candidate
        if current:
            packed.append(current)
        return packed

    return _hard_split(block, max_chars, overlap_chars)


def _hard_split(text: str, max_chars: int, overlap_chars: int) -> list[str]:
    """Last-resort word-boundary split for text without sentence breaks."""
    words = text.split()
    if not words:
        return []
    pieces: list[str] = []
    current = ""
    for word in words:
        if len(word) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            step = max(1, max_chars - min(overlap_chars, max_chars // 2))
            for i in range(0, len(word), step):
                pieces.append(word[i : i + max_chars])
            continue
        candidate = f"{current} {word}".strip() if current else word
        if current and len(candidate) > max_chars:
            pieces.append(current)
            tail = _overlap_tail(current, overlap_chars)
            current = f"{tail} {word}".strip() if tail and len(tail) + len(word) + 1 <= max_chars else word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def _overlap_tail(text: str, overlap_chars: int) -> str:
    """Grab up to `overlap_chars` from the end of `text`, snapped to a word boundary."""
    if overlap_chars <= 0 or len(text) <= overlap_chars:
        return ""
    snippet = text[-overlap_chars:]
    space_idx = snippet.find(" ")
    if space_idx != -1 and space_idx < len(snippet) - 1:
        snippet = snippet[space_idx + 1 :]
    return snippet.strip()


def _pack_units(
    units: list[str],
    sep: str,
    max_chars: int,
    overlap_chars: int,
) -> list[str]:
    """Greedily pack text units into chunks <= `max_chars` with optional overlap."""
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for unit in units:
        add_len = len(unit) if not current else len(sep) + len(unit)
        if current and current_len + add_len > max_chars:
            chunk_text = sep.join(current)
            chunks.append(chunk_text)
            # Carry trailing unit(s) for overlap only if short enough to leave room.
            carry: list[str] = []
            if overlap_chars > 0:
                carry_len = 0
                for prev in reversed(current):
                    next_len = carry_len + len(prev) + (len(sep) if carry else 0)
                    if next_len <= overlap_chars and next_len + len(sep) + len(unit) <= max_chars:
                        carry.insert(0, prev)
                        carry_len = next_len
                    else:
                        break
            current = carry + [unit]
            current_len = len(sep.join(current))
        else:
            current.append(unit)
            current_len += add_len

    if current:
        chunks.append(sep.join(current))
    return chunks


def _common_path_prefix(paths: list[list[str]]) -> list[str]:
    """Return the shared leading heading breadcrumb across merged sections."""
    if not paths:
        return []
    prefix = list(paths[0])
    for p in paths[1:]:
        i = 0
        while i < len(prefix) and i < len(p) and prefix[i] == p[i]:
            i += 1
        prefix = prefix[:i]
    return prefix


def chunk_document(
    doc: RawDocument,
    *,
    min_chars: int = DEFAULT_MIN_CHARS,
    target_chars: int = DEFAULT_TARGET_CHARS,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[ChunkRecord]:
    """Convert a `RawDocument` into ordered, metadata-rich `ChunkRecord` objects.

    Strategy:
      1. Split by Markdown headings while tracking the breadcrumb stack.
      2. Keep small adjacent sections (like `#### Challenge` / `#### Solution` pairs)
         merged up to `target_chars` so embeddings never receive orphaned fragments.
      3. Split oversized sections at paragraph/list/table/sentence boundaries with
         modest overlap so every chunk fits well inside a 512-token embedding window.
    """
    sections = split_by_headings(doc.body, default_title=doc.document_title)

    # First pass: group tiny/related sections together when staying within target_chars.
    grouped_pieces: list[tuple[list[str], str, str]] = []  # (heading_path, heading, text)
    buf_sections: list[MarkdownSection] = []
    buf_len = 0

    def flush_group() -> None:
        nonlocal buf_len
        if not buf_sections:
            return
        if len(buf_sections) == 1:
            s = buf_sections[0]
            rendered = f"{'#' * min(6, s.heading_level)} {s.heading}\n\n{s.text}"
            grouped_pieces.append((s.heading_path, s.heading, rendered))
        else:
            common = _common_path_prefix([s.heading_path for s in buf_sections])
            if not common:
                common = [doc.document_title]
            heading_label = common[-1]
            rendered_parts = [
                f"{'#' * min(6, s.heading_level)} {s.heading}\n\n{s.text}"
                for s in buf_sections
            ]
            grouped_pieces.append((common, heading_label, "\n\n".join(rendered_parts)))
        buf_sections.clear()
        buf_len = 0

    for section in sections:
        rendered_len = len(section.heading) + 4 + len(section.text)

        # Standalone large section: flush any pending small sections first.
        if rendered_len > target_chars:
            flush_group()
            heading_line = f"{'#' * min(6, section.heading_level)} {section.heading}"
            blocks = _split_into_blocks(section.text)
            atomic_blocks: list[str] = []
            for block in blocks:
                atomic_blocks.extend(
                    _split_long_block(
                        block,
                        max_chars=max_chars,
                        overlap_chars=overlap_chars,
                    )
                )
            if atomic_blocks and len(heading_line) + 2 + len(atomic_blocks[0]) <= max_chars:
                atomic_blocks[0] = f"{heading_line}\n\n{atomic_blocks[0]}"
            packed = _pack_units(
                atomic_blocks,
                sep="\n\n",
                max_chars=max_chars,
                overlap_chars=overlap_chars,
            )
            for piece in packed:
                grouped_pieces.append((section.heading_path, section.heading, piece))
            continue

        # Decide whether to merge this section into the buffer.
        if not buf_sections:
            buf_sections.append(section)
            buf_len = rendered_len
            continue

        same_parent = (
            len(buf_sections[-1].heading_path) >= 2
            and len(section.heading_path) >= 2
            and buf_sections[-1].heading_path[:-1] == section.heading_path[:-1]
        )
        parent_is_child = (
            section.heading_path[: len(buf_sections[-1].heading_path)]
            == buf_sections[-1].heading_path
        )
        should_merge = (buf_len + 2 + rendered_len <= target_chars) and (
            buf_len < min_chars
            or rendered_len < min_chars
            or (same_parent and buf_len + rendered_len <= target_chars)
            or parent_is_child
        )

        if should_merge:
            buf_sections.append(section)
            buf_len += 2 + rendered_len
        else:
            flush_group()
            buf_sections.append(section)
            buf_len = rendered_len

    flush_group()

    # Final safety pass: merge any tiny chunk (< min_chars) into an adjacent chunk
    # when doing so stays within max_chars (prefers the same parent section).
    merged_pieces: list[tuple[list[str], str, str]] = []
    i = 0
    while i < len(grouped_pieces):
        curr_path, curr_heading, curr_text = grouped_pieces[i]
        if len(curr_text) < min_chars:
            # Prefer merging backward when it fits within max_chars.
            if merged_pieces and len(merged_pieces[-1][2]) + 2 + len(curr_text) <= max_chars:
                prev_path, _, prev_text = merged_pieces[-1]
                common = _common_path_prefix([prev_path, curr_path]) or prev_path
                merged_pieces[-1] = (common, common[-1], f"{prev_text}\n\n{curr_text}")
                i += 1
                continue
            # Otherwise merge forward into the next piece when it fits.
            if i + 1 < len(grouped_pieces) and len(curr_text) + 2 + len(grouped_pieces[i + 1][2]) <= max_chars:
                next_path, _, next_text = grouped_pieces[i + 1]
                common = _common_path_prefix([curr_path, next_path]) or next_path
                grouped_pieces[i + 1] = (common, common[-1], f"{curr_text}\n\n{next_text}")
                i += 1
                continue
        merged_pieces.append((curr_path, curr_heading, curr_text))
        i += 1
    grouped_pieces = merged_pieces

    # Build ChunkRecord instances with deterministic IDs and retrieval context.
    total = len(grouped_pieces)
    records: list[ChunkRecord] = []
    for idx, (hpath, heading, chunk_text) in enumerate(grouped_pieces):
        section_path = " > ".join(hpath) if hpath else doc.document_title
        # Prepend concise document + section context for embedding/retrieval quality.
        retrieval_header = f"Document: {doc.document_title}\nSection: {section_path}"
        retrieval_text = f"{retrieval_header}\n\n{chunk_text}"
        chunk_id = f"{doc.source_id}__chunk_{idx:04d}"

        records.append(
            ChunkRecord(
                chunk_id=chunk_id,
                source_id=doc.source_id,
                source_file=doc.path.name,
                document_title=doc.document_title,
                content_type=doc.content_type,
                service_category=doc.service_category,
                language=doc.language,
                brand=doc.brand,
                url=doc.url,
                updated_at=doc.updated_at,
                section_path=section_path,
                section_heading=heading,
                chunk_index=idx,
                total_chunks=total,
                char_count=len(chunk_text),
                est_tokens=estimate_tokens(retrieval_text),
                content_hash=sha256_text(retrieval_text),
                text=chunk_text,
                retrieval_text=retrieval_text,
                metadata=dict(doc.extra_metadata),
            )
        )
    return records


def build_manifest(
    documents: list[RawDocument],
    chunks: list[ChunkRecord],
    warnings: list[str],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Summarize corpus health, chunk size distribution, and per-document counts."""
    doc_type_counts = Counter(doc.content_type for doc in documents)
    chunk_type_counts = Counter(chunk.content_type for chunk in chunks)
    char_lengths = sorted(chunk.char_count for chunk in chunks)
    token_lengths = sorted(chunk.est_tokens for chunk in chunks)

    def percentile(values: list[int], pct: float) -> int:
        if not values:
            return 0
        pos = min(len(values) - 1, max(0, int(round((len(values) - 1) * pct))))
        return values[pos]

    per_doc: list[dict[str, Any]] = []
    chunks_by_source: dict[str, list[ChunkRecord]] = {}
    for c in chunks:
        chunks_by_source.setdefault(c.source_id, []).append(c)

    for doc in documents:
        doc_chunks = chunks_by_source.get(doc.source_id, [])
        per_doc.append(
            {
                "source_id": doc.source_id,
                "source_file": doc.path.name,
                "content_type": doc.content_type,
                "has_url": bool(doc.url),
                "body_chars": len(doc.body),
                "chunk_count": len(doc_chunks),
                "max_chunk_chars": max((c.char_count for c in doc_chunks), default=0),
                "max_est_tokens": max((c.est_tokens for c in doc_chunks), default=0),
            }
        )

    over_token_budget = sum(1 for c in chunks if c.est_tokens > 500)
    over_max_chars = sum(1 for c in chunks if c.char_count > config["max_chars"])
    tiny_chunks = sum(1 for c in chunks if c.char_count < config["min_chars"])

    return {
        "config": config,
        "summary": {
            "total_documents": len(documents),
            "total_chunks": len(chunks),
            "documents_by_content_type": dict(sorted(doc_type_counts.items())),
            "chunks_by_content_type": dict(sorted(chunk_type_counts.items())),
            "documents_with_url": sum(1 for d in documents if d.url),
            "documents_missing_url": sum(1 for d in documents if not d.url),
            "char_stats": {
                "min": min(char_lengths, default=0),
                "median": int(statistics.median(char_lengths)) if char_lengths else 0,
                "p95": percentile(char_lengths, 0.95),
                "max": max(char_lengths, default=0),
            },
            "est_token_stats": {
                "min": min(token_lengths, default=0),
                "median": int(statistics.median(token_lengths)) if token_lengths else 0,
                "p95": percentile(token_lengths, 0.95),
                "max": max(token_lengths, default=0),
            },
            "chunks_over_max_chars": over_max_chars,
            "chunks_over_500_est_tokens": over_token_budget,
            "chunks_below_min_chars": tiny_chunks,
        },
        "warnings": warnings,
        "documents": per_doc,
    }


def render_preview_markdown(
    chunks: list[ChunkRecord],
    manifest: dict[str, Any],
    samples_per_type: int = 2,
) -> str:
    """Create a concise human-readable Markdown preview of generated chunks."""
    s = manifest["summary"]
    lines = [
        "# Stage 2 Prepared Chunks Preview",
        "",
        "## Corpus Summary",
        "",
        f"- **Documents:** {s['total_documents']}",
        f"- **Total chunks:** {s['total_chunks']}",
        f"- **Chunk chars (min / median / p95 / max):** "
        f"{s['char_stats']['min']} / {s['char_stats']['median']} / "
        f"{s['char_stats']['p95']} / {s['char_stats']['max']}",
        f"- **Est. retrieval tokens (min / median / p95 / max):** "
        f"{s['est_token_stats']['min']} / {s['est_token_stats']['median']} / "
        f"{s['est_token_stats']['p95']} / {s['est_token_stats']['max']}",
        f"- **Chunks over max_chars:** {s['chunks_over_max_chars']}",
        f"- **Chunks over 500 est. tokens:** {s['chunks_over_500_est_tokens']}",
        f"- **Chunks below min_chars:** {s['chunks_below_min_chars']}",
        f"- **Documents with URL:** {s['documents_with_url']} / {s['total_documents']}",
        "",
        "## Sample Chunks by Content Type",
        "",
    ]

    grouped: dict[str, list[ChunkRecord]] = {}
    for c in chunks:
        bucket = grouped.setdefault(c.content_type, [])
        if len(bucket) < samples_per_type:
            bucket.append(c)

    for content_type in sorted(grouped):
        lines.append(f"### `{content_type}`")
        lines.append("")
        for c in grouped[content_type]:
            lines.extend(
                [
                    f"#### `{c.chunk_id}` ({c.char_count} chars, ~{c.est_tokens} tok)",
                    "",
                    f"- **Source:** `{c.source_file}`",
                    f"- **Section:** {c.section_path}",
                    f"- **URL:** {c.url or '*(missing)*'}",
                    f"- **Hash:** `{c.content_hash}`",
                    "",
                    "```markdown",
                    c.text,
                    "```",
                    "",
                ]
            )
    return "\n".join(lines).strip() + "\n"


def run_ingestion(
    raw_dir: Path = DEFAULT_RAW_DIR,
    out_dir: Path = DEFAULT_OUT_DIR,
    *,
    min_chars: int = DEFAULT_MIN_CHARS,
    target_chars: int = DEFAULT_TARGET_CHARS,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> dict[str, Any]:
    """Execute the full Stage 2 ingestion pipeline and persist output artifacts."""
    if not (0 < min_chars <= target_chars <= max_chars):
        raise ValueError(
            "Invalid chunk sizing: require 0 < min_chars <= target_chars <= max_chars"
        )
    if overlap_chars < 0 or overlap_chars >= max_chars:
        raise ValueError("Invalid overlap_chars: require 0 <= overlap_chars < max_chars")

    documents, warnings = load_documents(raw_dir)
    all_chunks: list[ChunkRecord] = []
    for doc in documents:
        all_chunks.extend(
            chunk_document(
                doc,
                min_chars=min_chars,
                target_chars=target_chars,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
            )
        )

    config = {
        "raw_dir": str(raw_dir),
        "out_dir": str(out_dir),
        "min_chars": min_chars,
        "target_chars": target_chars,
        "max_chars": max_chars,
        "overlap_chars": overlap_chars,
    }
    manifest = build_manifest(documents, all_chunks, warnings, config)

    out_dir.mkdir(parents=True, exist_ok=True)
    chunks_path = out_dir / "chunks.jsonl"
    manifest_path = out_dir / "manifest.json"
    preview_path = out_dir / "preview.md"

    with chunks_path.open("w", encoding="utf-8", newline="\n") as f:
        for chunk in all_chunks:
            f.write(json.dumps(asdict(chunk), ensure_ascii=False) + "\n")

    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    preview_path.write_text(
        render_preview_markdown(all_chunks, manifest),
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest knowledge/raw Markdown files into inspectable Stage 2 chunks."
    )
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--min-chars", type=int, default=DEFAULT_MIN_CHARS)
    parser.add_argument("--target-chars", type=int, default=DEFAULT_TARGET_CHARS)
    parser.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    parser.add_argument("--overlap-chars", type=int, default=DEFAULT_OVERLAP_CHARS)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    manifest = run_ingestion(
        raw_dir=args.raw_dir,
        out_dir=args.out_dir,
        min_chars=args.min_chars,
        target_chars=args.target_chars,
        max_chars=args.max_chars,
        overlap_chars=args.overlap_chars,
    )
    s = manifest["summary"]
    print(
        f"Ingested {s['total_documents']} documents -> {s['total_chunks']} chunks "
        f"(chars: min={s['char_stats']['min']}, median={s['char_stats']['median']}, "
        f"p95={s['char_stats']['p95']}, max={s['char_stats']['max']}; "
        f"est_tokens max={s['est_token_stats']['max']})"
    )
    print(f"Outputs written to: {args.out_dir}")
    if manifest["warnings"]:
        print(f"Warnings: {len(manifest['warnings'])} (see manifest.json)")


if __name__ == "__main__":
    main()
