"""Unit and integration tests for Stage 2 knowledge base ingestion."""

import json
from pathlib import Path

import pytest

from app.rag.ingest import (
    DEFAULT_RAW_DIR,
    chunk_document,
    parse_markdown_document,
    run_ingestion,
    split_by_headings,
)


def _write_md(path: Path, frontmatter: str, body: str) -> Path:
    path.write_text(f"---\n{frontmatter}\n---\n\n{body}\n", encoding="utf-8")
    return path


def test_parse_markdown_document_valid(tmp_path: Path) -> None:
    doc_path = _write_md(
        tmp_path / "sample.md",
        """source_id: service_page_sample
document_title: Sample Service
content_type: service_page
service_category: data_engineering
language: en
url: https://dataforest.ai/sample
tags:
  - etl
  - pipelines""",
        "# Sample Service\n\nWe build reliable pipelines.",
    )
    doc = parse_markdown_document(doc_path)
    assert doc.source_id == "service_page_sample"
    assert doc.document_title == "Sample Service"
    assert doc.content_type == "service_page"
    assert doc.url == "https://dataforest.ai/sample"
    assert doc.extra_metadata["tags"] == ["etl", "pipelines"]
    assert "We build reliable pipelines." in doc.body


def test_parse_markdown_document_rejects_missing_frontmatter(tmp_path: Path) -> None:
    doc_path = tmp_path / "no_fm.md"
    doc_path.write_text("# No Frontmatter\n\nText only.", encoding="utf-8")
    with pytest.raises(ValueError, match="missing YAML frontmatter"):
        parse_markdown_document(doc_path)


def test_parse_markdown_document_rejects_invalid_content_type(tmp_path: Path) -> None:
    doc_path = _write_md(
        tmp_path / "bad_type.md",
        """source_id: bad_doc
document_title: Bad Type
content_type: podcast_episode
language: en""",
        "# Bad\n\nBody text.",
    )
    with pytest.raises(ValueError, match="invalid content_type"):
        parse_markdown_document(doc_path)


def test_duplicate_source_id_raises(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    fm = """source_id: dup_id
document_title: Doc A
content_type: article
language: en"""
    _write_md(raw / "a.md", fm, "# A\n\nBody A.")
    _write_md(raw / "b.md", fm, "# B\n\nBody B.")
    with pytest.raises(ValueError, match="Duplicate source_id"):
        run_ingestion(raw_dir=raw, out_dir=tmp_path / "out")


def test_split_by_headings_tracks_breadcrumbs_and_ignores_code_comments() -> None:
    body = """# Top

Intro paragraph.

## Section A

Text A.

```python
# Not a heading
x = 1
```

### Sub A1

Text A1.

## Section B

Text B."""
    sections = split_by_headings(body, default_title="Default")
    assert [s.heading_path for s in sections] == [
        ["Top"],
        ["Top", "Section A"],
        ["Top", "Section A", "Sub A1"],
        ["Top", "Section B"],
    ]
    assert "# Not a heading" in sections[1].text


def test_chunk_document_merges_small_challenge_solution_pairs(tmp_path: Path) -> None:
    doc_path = _write_md(
        tmp_path / "case.md",
        """source_id: case_study_voice
document_title: Voice Agent Case
content_type: case_study
language: en""",
        """# Voice Agent Case

Overview of the project.

### Challenges & solutions

#### Challenge

Build a low-latency voice bot.

#### Solution

Used streaming VAD and optimized inference under 450 ms.

#### Challenge

Handle noisy phone lines.

#### Solution

Built an adaptive noise suppression pipeline.""",
    )
    doc = parse_markdown_document(doc_path)
    chunks = chunk_document(doc, min_chars=250, target_chars=1200, max_chars=1600, overlap_chars=180)
    assert len(chunks) == 1
    assert "#### Challenge" in chunks[0].text
    assert "#### Solution" in chunks[0].text
    assert chunks[0].chunk_id == "case_study_voice__chunk_0000"
    assert chunks[0].retrieval_text.startswith("Document: Voice Agent Case\nSection:")


def test_chunk_document_splits_large_table_preserving_header(tmp_path: Path) -> None:
    rows = "\n".join(
        f"| Feature {i} | Description of capability number {i} with extra details | High |"
        for i in range(1, 20)
    )
    body = (
        "# Comparison\n\n"
        "| Feature | Description | Priority |\n"
        "| --- | --- | --- |\n"
        f"{rows}"
    )
    doc_path = _write_md(
        tmp_path / "table.md",
        """source_id: article_table
document_title: Table Article
content_type: article
language: en""",
        body,
    )
    doc = parse_markdown_document(doc_path)
    chunks = chunk_document(doc, min_chars=100, target_chars=500, max_chars=600, overlap_chars=80)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert "| Feature | Description | Priority |" in chunk.text
        assert chunk.char_count <= 600


def test_chunk_document_splits_long_section_within_max_chars(tmp_path: Path) -> None:
    long_para = " ".join(
        f"Sentence number {i} explains how governed data pipelines improve AI accuracy and reliability."
        for i in range(1, 35)
    )
    doc_path = _write_md(
        tmp_path / "long.md",
        """source_id: article_long
document_title: Long Article
content_type: article
language: en""",
        f"# Long Section\n\n{long_para}",
    )
    doc = parse_markdown_document(doc_path)
    chunks = chunk_document(doc, min_chars=200, target_chars=800, max_chars=900, overlap_chars=120)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert chunk.char_count <= 900
        assert chunk.est_tokens <= 500


def test_run_ingestion_is_deterministic_on_real_kb(tmp_path: Path) -> None:
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"

    manifest1 = run_ingestion(raw_dir=DEFAULT_RAW_DIR, out_dir=out1)
    manifest2 = run_ingestion(raw_dir=DEFAULT_RAW_DIR, out_dir=out2)

    assert manifest1["summary"] == manifest2["summary"]
    assert manifest1["summary"]["total_documents"] == 37
    assert manifest1["summary"]["total_chunks"] > 37
    assert manifest1["summary"]["chunks_over_max_chars"] == 0

    lines1 = (out1 / "chunks.jsonl").read_text(encoding="utf-8")
    lines2 = (out2 / "chunks.jsonl").read_text(encoding="utf-8")
    assert lines1 == lines2

    records = [json.loads(line) for line in lines1.splitlines()]
    assert len(records) == manifest1["summary"]["total_chunks"]
    assert len({r["chunk_id"] for r in records}) == len(records)
