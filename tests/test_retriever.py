"""Unit and integration tests for Stage 4 retrieval status separation and evaluation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient

from app.rag.evaluate import (
    CaseRun,
    EvalCase,
    compute_topk_metrics,
    load_eval_cases,
    recommend_threshold,
    sweep_thresholds,
)
from app.rag.retriever import RetrievalStatus, retrieve_context
from app.rag.vectorstore import SearchResult, get_vector_store, index_chunks
from tests.test_vectorstore import DeterministicKeywordEmbeddings, _sample_chunk


def _build_test_store(tmp_path: Path):
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    embeddings = DeterministicKeywordEmbeddings()
    chunks = [
        _sample_chunk(
            "c_eng",
            content_type="documentation",
            text="DATAFOREST engagement models: Retainer and Fixed Budget.",
        ),
        _sample_chunk(
            "c_health",
            content_type="case_study",
            service_category="healthcare",
            text="Healthcare AI platform for operational visibility.",
        ),
    ]
    index_chunks(chunks, client=client, embeddings=embeddings, collection_name="test_kb")
    store = get_vector_store(client, "test_kb", embeddings)
    return client, store


def test_retrieve_context_returns_sufficient_and_filters_below_threshold(
    tmp_path: Path,
) -> None:
    client, store = _build_test_store(tmp_path)
    try:
        outcome = retrieve_context(
            "engagement models",
            vector_store=store,
            top_k=5,
            similarity_threshold=0.70,
        )
        assert outcome.status == RetrievalStatus.SUFFICIENT
        assert outcome.is_grounded is True
        assert len(outcome.hits) == 1
        assert outcome.hits[0].chunk_id == "c_eng"
        assert outcome.best_score is not None and outcome.best_score >= 0.70
        assert outcome.raw_hits_count == 2
        assert len(outcome.below_threshold_hits) == 1
        assert outcome.below_threshold_hits[0].chunk_id == "c_health"
    finally:
        client.close()


def test_retrieve_context_returns_low_relevance_with_empty_hits(
    tmp_path: Path,
) -> None:
    client, store = _build_test_store(tmp_path)
    try:
        outcome = retrieve_context(
            "unrelated chocolate cake recipe",
            vector_store=store,
            top_k=5,
            similarity_threshold=0.99,
        )
        assert outcome.status == RetrievalStatus.LOW_RELEVANCE
        assert outcome.is_grounded is False
        assert outcome.hits == []
        assert outcome.best_score is not None and outcome.best_score < 0.99
        assert outcome.raw_hits_count == 2
        assert len(outcome.below_threshold_hits) == 2
    finally:
        client.close()


def test_retrieve_context_returns_no_context_on_filter_miss_and_blank_query(
    tmp_path: Path,
) -> None:
    client, store = _build_test_store(tmp_path)
    try:
        filter_miss = retrieve_context(
            "engagement models",
            vector_store=store,
            top_k=5,
            similarity_threshold=0.74,
            content_type="nonexistent_type",
        )
        assert filter_miss.status == RetrievalStatus.NO_CONTEXT
        assert filter_miss.is_grounded is False
        assert filter_miss.hits == []
        assert filter_miss.best_score is None
        assert filter_miss.raw_hits_count == 0

        blank_query = retrieve_context(
            "   ",
            vector_store=store,
            top_k=5,
            similarity_threshold=0.74,
        )
        assert blank_query.status == RetrievalStatus.NO_CONTEXT
        assert blank_query.is_grounded is False
    finally:
        client.close()


def test_retrieve_context_never_masks_technical_error_as_no_context() -> None:
    class BrokenVectorStore:
        def similarity_search_with_score(self, **_kwargs: Any) -> list[Any]:
            raise ConnectionError("Qdrant connection refused")

    outcome = retrieve_context(
        "engagement models",
        vector_store=BrokenVectorStore(),  # type: ignore[arg-type]
        top_k=5,
        similarity_threshold=0.74,
    )
    assert outcome.status == RetrievalStatus.TECHNICAL_ERROR
    assert outcome.is_grounded is False
    assert outcome.hits == []
    assert outcome.error_type == "ConnectionError"
    assert "Qdrant connection refused" in (outcome.error_message or "")


def test_retrieve_context_validates_arguments(tmp_path: Path) -> None:
    client, store = _build_test_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="top_k"):
            retrieve_context("test", vector_store=store, top_k=0)
        with pytest.raises(ValueError, match="similarity_threshold"):
            retrieve_context("test", vector_store=store, similarity_threshold=1.5)
    finally:
        client.close()


def _make_hit(source_id: str, score: float) -> SearchResult:
    return SearchResult(
        score=score,
        chunk_id=f"{source_id}__chunk_0000",
        source_id=source_id,
        document_title=source_id,
        content_type="service_page",
        service_category="data_engineering",
        section_path="Overview",
        url="https://dataforest.ai",
        text="Sample text",
        retrieval_text="Sample text",
        metadata={},
    )


def test_evaluate_metrics_and_threshold_recommendation() -> None:
    runs = [
        CaseRun(
            case=EvalCase("q1", "service_page", "SUFFICIENT", "q1", ["src_a"]),
            raw_hits=[_make_hit("src_a", 0.85), _make_hit("src_b", 0.70)],
            best_score=0.85,
            status_at_zero=RetrievalStatus.SUFFICIENT,
        ),
        CaseRun(
            case=EvalCase("q2", "service_page", "SUFFICIENT", "q2", ["src_b"]),
            raw_hits=[_make_hit("src_x", 0.80), _make_hit("src_b", 0.78)],
            best_score=0.80,
            status_at_zero=RetrievalStatus.SUFFICIENT,
        ),
        CaseRun(
            case=EvalCase("oos1", "out_of_scope", "LOW_RELEVANCE", "oos1", []),
            raw_hits=[_make_hit("src_x", 0.62)],
            best_score=0.62,
            status_at_zero=RetrievalStatus.SUFFICIENT,
        ),
    ]

    topk = compute_topk_metrics(runs, k_values=(1, 2))
    assert topk[0].hit_rate == 0.5
    assert topk[0].mrr == 0.5
    assert topk[1].hit_rate == 1.0
    assert topk[1].mrr == 0.75

    sweep = sweep_thresholds(runs, top_k=2, thresholds=[0.60, 0.74, 0.82])
    assert sweep[0].out_of_scope_fpr == 1.0
    assert sweep[1].relevant_hit_tpr == 1.0
    assert sweep[1].out_of_scope_tnr == 1.0
    assert sweep[1].balanced_accuracy == 1.0

    rec = recommend_threshold(sweep)
    assert rec is not None
    assert rec.threshold == 0.74


def test_eval_dataset_loads_cleanly() -> None:
    cases = load_eval_cases(Path("eval/retrieval_eval_set.json"))
    assert len(cases) == 30
    statuses = {c.expected_status for c in cases}
    assert statuses == {"SUFFICIENT", "LOW_RELEVANCE", "NO_CONTEXT"}
