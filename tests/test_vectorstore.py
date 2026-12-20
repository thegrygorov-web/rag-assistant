"""Unit and integration tests for Stage 3 embeddings config and Qdrant store."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.embeddings import Embeddings
from qdrant_client import QdrantClient, models

from app.rag.embeddings import configure_hf_cache
from app.rag.vectorstore import (
    chunk_to_point_id,
    ensure_collection,
    get_vector_store,
    index_chunks,
    search_similar,
)


class DeterministicKeywordEmbeddings(Embeddings):
    """Lightweight normalized 4D embeddings for fast, offline Qdrant tests."""

    _KEYWORDS = ("engagement", "healthcare", "pipeline", "ecommerce")

    def _embed(self, text: str) -> list[float]:
        lowered = text.lower()
        vec = [1.0 if kw in lowered else 0.05 for kw in self._KEYWORDS]
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def _sample_chunk(
    chunk_id: str,
    *,
    content_type: str = "service_page",
    service_category: str = "data_engineering",
    text: str = "Data pipeline engineering.",
    content_hash: str = "hash_v1",
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "source_id": f"src_{chunk_id}",
        "source_file": f"{chunk_id}.md",
        "document_title": f"Title {chunk_id}",
        "content_type": content_type,
        "service_category": service_category,
        "language": "en",
        "brand": "DATAFOREST",
        "url": f"https://dataforest.ai/{chunk_id}",
        "updated_at": "2026-12-20",
        "section_path": "Overview > Details",
        "section_heading": "Details",
        "chunk_index": 0,
        "total_chunks": 1,
        "char_count": len(text),
        "est_tokens": max(1, len(text) // 4),
        "content_hash": content_hash,
        "text": text,
        "retrieval_text": f"Document: Title {chunk_id}\nSection: Overview > Details\n\n{text}",
        "metadata": {"tags": [service_category]},
    }


def test_configure_hf_cache_sets_env_and_creates_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HF_HOME", raising=False)
    target = tmp_path / "custom_hf_cache"
    resolved = configure_hf_cache(target)
    assert resolved == target.resolve()
    assert resolved.is_dir()
    assert os.environ["HF_HOME"] == str(resolved)


def test_index_chunks_is_idempotent_and_syncs_updates_and_deletes(
    tmp_path: Path,
) -> None:
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    embeddings = DeterministicKeywordEmbeddings()
    collection = "test_kb"

    initial = [
        _sample_chunk("c1", text="Engagement models: Retainer and Fixed Budget."),
        _sample_chunk("c2", content_type="case_study", text="Healthcare AI platform."),
        _sample_chunk("c3", text="Real-time data pipeline architecture."),
    ]

    try:
        report1 = index_chunks(
            initial,
            client=client,
            embeddings=embeddings,
            collection_name=collection,
        )
        assert report1.created_collection is True
        assert report1.added == 3
        assert report1.updated == 0
        assert report1.skipped_unchanged == 0
        assert report1.deleted_stale == 0
        assert report1.collection_count == 3

        # Re-running with identical chunks should skip all embeddings/upserts.
        report2 = index_chunks(
            initial,
            client=client,
            embeddings=embeddings,
            collection_name=collection,
        )
        assert report2.created_collection is False
        assert report2.added == 0
        assert report2.updated == 0
        assert report2.skipped_unchanged == 3
        assert report2.deleted_stale == 0
        assert report2.collection_count == 3

        # Modify c1, keep c2, remove c3, add c4.
        updated_batch = [
            _sample_chunk(
                "c1",
                text="Updated engagement models.",
                content_hash="hash_v2",
            ),
            initial[1],
            _sample_chunk("c4", text="Ecommerce portal development."),
        ]
        report3 = index_chunks(
            updated_batch,
            client=client,
            embeddings=embeddings,
            collection_name=collection,
        )
        assert report3.added == 1
        assert report3.updated == 1
        assert report3.skipped_unchanged == 1
        assert report3.deleted_stale == 1
        assert report3.collection_count == 3
    finally:
        client.close()


def test_ensure_collection_rejects_mismatched_vector_size(tmp_path: Path) -> None:
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    try:
        assert ensure_collection(client, "kb_dim", vector_size=4) is True
        with pytest.raises(ValueError, match="vector size 4, expected 384"):
            ensure_collection(client, "kb_dim", vector_size=384)
    finally:
        client.close()


def test_search_similar_returns_top_match_and_applies_filters(
    tmp_path: Path,
) -> None:
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    embeddings = DeterministicKeywordEmbeddings()
    collection = "test_search"

    chunks = [
        _sample_chunk(
            "eng_doc",
            content_type="documentation",
            service_category="general",
            text="Engagement models include Retainer and Time & Material.",
        ),
        _sample_chunk(
            "hc_case",
            content_type="case_study",
            service_category="ai",
            text="Healthcare insights platform for clinics.",
        ),
        _sample_chunk(
            "pipe_srv",
            content_type="service_page",
            service_category="data_engineering",
            text="Scalable data pipeline engineering.",
        ),
    ]

    try:
        index_chunks(
            chunks,
            client=client,
            embeddings=embeddings,
            collection_name=collection,
        )
        store = get_vector_store(client, collection, embeddings)

        hits = search_similar("healthcare", vector_store=store, top_k=2)
        assert len(hits) == 2
        assert hits[0].chunk_id == "hc_case"
        assert hits[0].score > hits[1].score
        assert hits[0].url == "https://dataforest.ai/hc_case"

        filtered = search_similar(
            "healthcare",
            vector_store=store,
            top_k=5,
            content_type="service_page",
        )
        assert len(filtered) == 1
        assert filtered[0].chunk_id == "pipe_srv"
    finally:
        client.close()


def test_chunk_to_point_id_is_deterministic() -> None:
    assert chunk_to_point_id("doc__chunk_0000") == chunk_to_point_id("doc__chunk_0000")
    assert chunk_to_point_id("doc__chunk_0000") != chunk_to_point_id("doc__chunk_0001")
