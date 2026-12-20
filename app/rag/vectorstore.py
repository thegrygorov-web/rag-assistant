"""Stage 3: Qdrant vector store setup, idempotent indexing, and top-K search.

Consumes prepared chunks from `knowledge/prepared/chunks.jsonl`, maps each
chunk to a deterministic UUIDv5 point ID, and performs idempotent sync
(add new, update changed, skip unchanged, delete stale) into Qdrant.

Run from project root:
    python -m app.rag.vectorstore index
    python -m app.rag.vectorstore search "What engagement models do you offer?"
"""

from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient, models

from app.config import Settings, get_settings
from app.rag.embeddings import get_embedding_dimension, get_embeddings

DEFAULT_CHUNKS_PATH = Path("knowledge/prepared/chunks.jsonl")
DEFAULT_BATCH_SIZE = 64

CORE_PAYLOAD_FIELDS = (
    "chunk_id",
    "source_id",
    "source_file",
    "document_title",
    "content_type",
    "service_category",
    "language",
    "brand",
    "url",
    "updated_at",
    "section_path",
    "section_heading",
    "chunk_index",
    "total_chunks",
    "char_count",
    "est_tokens",
    "content_hash",
    "text",
)


@dataclass
class IndexingReport:
    """Summary of an idempotent chunk-to-Qdrant sync run."""

    collection_name: str
    total_chunks: int
    created_collection: bool
    added: int
    updated: int
    skipped_unchanged: int
    deleted_stale: int
    collection_count: int


@dataclass
class SearchResult:
    """Structured vector search hit returned by `search_similar`."""

    score: float
    chunk_id: str
    source_id: str
    document_title: str
    content_type: str
    service_category: str
    section_path: str
    url: str | None
    text: str
    retrieval_text: str
    metadata: dict[str, Any]


def chunk_to_point_id(chunk_id: str) -> str:
    """Derive a deterministic UUIDv5 Qdrant point ID from `chunk_id`."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"dataforest-rag:{chunk_id}"))


def load_prepared_chunks(chunks_path: Path = DEFAULT_CHUNKS_PATH) -> list[dict[str, Any]]:
    """Load and validate prepared chunks from `chunks.jsonl`."""
    if not chunks_path.exists():
        raise FileNotFoundError(
            f"Prepared chunks file not found: {chunks_path}. "
            "Run `python -m app.rag.ingest` first."
        )

    chunks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    with chunks_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            record = json.loads(line)
            for required in ("chunk_id", "content_hash", "retrieval_text"):
                if not record.get(required):
                    raise ValueError(
                        f"Missing required field '{required}' at {chunks_path}:{line_no}"
                    )
            cid = str(record["chunk_id"])
            if cid in seen_ids:
                raise ValueError(f"Duplicate chunk_id '{cid}' in {chunks_path}")
            seen_ids.add(cid)
            chunks.append(record)
    return chunks


def chunk_to_document(chunk: dict[str, Any]) -> Document:
    """Convert a prepared chunk dict into a LangChain `Document` with Qdrant payload."""
    metadata: dict[str, Any] = {}
    for field_name in CORE_PAYLOAD_FIELDS:
        if field_name in chunk and chunk[field_name] is not None:
            metadata[field_name] = chunk[field_name]

    extra = chunk.get("metadata") or {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            if value is not None and key not in metadata:
                metadata[key] = value

    return Document(
        page_content=str(chunk["retrieval_text"]),
        metadata=metadata,
    )


def get_qdrant_client(settings: Settings | None = None) -> QdrantClient:
    """Create a QdrantClient in local file mode or remote HTTP mode."""
    cfg = settings or get_settings()
    mode = cfg.qdrant_mode.strip().lower()
    if mode == "local":
        qdrant_dir = Path(cfg.qdrant_path)
        qdrant_dir.mkdir(parents=True, exist_ok=True)
        return QdrantClient(path=str(qdrant_dir))
    if mode in {"server", "remote", "http"}:
        return QdrantClient(url=cfg.qdrant_url)
    raise ValueError(
        f"Unsupported QDRANT_MODE '{cfg.qdrant_mode}'. Expected 'local' or 'server'."
    )


def ensure_collection(
    client: QdrantClient,
    collection_name: str,
    vector_size: int,
    distance: models.Distance = models.Distance.COSINE,
) -> bool:
    """Create the Qdrant collection if missing, or validate its vector config."""
    if not client.collection_exists(collection_name):
        client.create_collection(
            collection_name=collection_name,
            vectors_config=models.VectorParams(size=vector_size, distance=distance),
        )
        return True

    info = client.get_collection(collection_name)
    vectors_cfg = info.config.params.vectors
    if isinstance(vectors_cfg, models.VectorParams):
        if vectors_cfg.size != vector_size:
            raise ValueError(
                f"Collection '{collection_name}' has vector size {vectors_cfg.size}, "
                f"expected {vector_size}."
            )
        if vectors_cfg.distance != distance:
            raise ValueError(
                f"Collection '{collection_name}' uses distance {vectors_cfg.distance}, "
                f"expected {distance}."
            )
    return False


def get_vector_store(
    client: QdrantClient,
    collection_name: str,
    embeddings: Embeddings,
) -> QdrantVectorStore:
    """Return a LangChain `QdrantVectorStore` bound to an existing collection."""
    return QdrantVectorStore(
        client=client,
        collection_name=collection_name,
        embedding=embeddings,
        distance=models.Distance.COSINE,
    )


def _fetch_existing_hashes(
    client: QdrantClient,
    collection_name: str,
) -> dict[str, str]:
    """Scroll existing Qdrant points and return `{point_id: content_hash}`."""
    existing: dict[str, str] = {}
    offset: Any = None
    while True:
        records, next_offset = client.scroll(
            collection_name=collection_name,
            limit=256,
            offset=offset,
            with_payload=["metadata.content_hash"],
            with_vectors=False,
        )
        for point in records:
            payload = point.payload or {}
            meta = payload.get("metadata") or {}
            existing[str(point.id)] = str(meta.get("content_hash", ""))
        if next_offset is None:
            break
        offset = next_offset
    return existing


def index_chunks(
    chunks: list[dict[str, Any]],
    *,
    client: QdrantClient,
    embeddings: Embeddings,
    collection_name: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> IndexingReport:
    """Idempotently sync prepared chunks into Qdrant."""
    vector_size = get_embedding_dimension(embeddings)
    created_collection = ensure_collection(
        client=client,
        collection_name=collection_name,
        vector_size=vector_size,
        distance=models.Distance.COSINE,
    )

    existing_hashes = _fetch_existing_hashes(client, collection_name)

    target_ids: set[str] = set()
    to_upsert_docs: list[Document] = []
    to_upsert_ids: list[str] = []
    added = 0
    updated = 0
    skipped_unchanged = 0

    for chunk in chunks:
        point_id = chunk_to_point_id(str(chunk["chunk_id"]))
        target_ids.add(point_id)
        new_hash = str(chunk["content_hash"])
        old_hash = existing_hashes.get(point_id)

        if old_hash is None:
            added += 1
            to_upsert_docs.append(chunk_to_document(chunk))
            to_upsert_ids.append(point_id)
        elif old_hash != new_hash:
            updated += 1
            to_upsert_docs.append(chunk_to_document(chunk))
            to_upsert_ids.append(point_id)
        else:
            skipped_unchanged += 1

    vector_store = get_vector_store(client, collection_name, embeddings)
    for start in range(0, len(to_upsert_docs), batch_size):
        batch_docs = to_upsert_docs[start : start + batch_size]
        batch_ids = to_upsert_ids[start : start + batch_size]
        vector_store.add_documents(documents=batch_docs, ids=batch_ids)

    stale_ids = [pid for pid in existing_hashes if pid not in target_ids]
    for start in range(0, len(stale_ids), batch_size):
        batch_stale = stale_ids[start : start + batch_size]
        client.delete(
            collection_name=collection_name,
            points_selector=models.PointIdsList(points=batch_stale),
        )

    collection_count = client.count(collection_name=collection_name, exact=True).count
    return IndexingReport(
        collection_name=collection_name,
        total_chunks=len(chunks),
        created_collection=created_collection,
        added=added,
        updated=updated,
        skipped_unchanged=skipped_unchanged,
        deleted_stale=len(stale_ids),
        collection_count=collection_count,
    )


def build_metadata_filter(
    *,
    content_type: str | None = None,
    service_category: str | None = None,
) -> models.Filter | None:
    """Build an optional Qdrant metadata filter for retrieval queries."""
    conditions: list[models.Condition] = []
    if content_type:
        conditions.append(
            models.FieldCondition(
                key="metadata.content_type",
                match=models.MatchValue(value=content_type),
            )
        )
    if service_category:
        conditions.append(
            models.FieldCondition(
                key="metadata.service_category",
                match=models.MatchValue(value=service_category),
            )
        )
    if not conditions:
        return None
    return models.Filter(must=conditions)


def search_similar(
    query: str,
    *,
    vector_store: QdrantVectorStore,
    top_k: int = 5,
    score_threshold: float | None = None,
    content_type: str | None = None,
    service_category: str | None = None,
) -> list[SearchResult]:
    """Run top-K cosine similarity search against Qdrant and return structured hits."""
    qdrant_filter = build_metadata_filter(
        content_type=content_type,
        service_category=service_category,
    )
    hits = vector_store.similarity_search_with_score(
        query=query,
        k=top_k,
        filter=qdrant_filter,
        score_threshold=score_threshold,
    )

    results: list[SearchResult] = []
    for doc, score in hits:
        meta = dict(doc.metadata or {})
        results.append(
            SearchResult(
                score=float(score),
                chunk_id=str(meta.get("chunk_id", "")),
                source_id=str(meta.get("source_id", "")),
                document_title=str(meta.get("document_title", "")),
                content_type=str(meta.get("content_type", "")),
                service_category=str(meta.get("service_category", "")),
                section_path=str(meta.get("section_path", "")),
                url=meta.get("url"),
                text=str(meta.get("text") or doc.page_content),
                retrieval_text=doc.page_content,
                metadata=meta,
            )
        )
    return results


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stage 3: Index prepared chunks into Qdrant and test vector search."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    idx = sub.add_parser("index", help="Idempotently index chunks.jsonl into Qdrant.")
    idx.add_argument(
        "--chunks-path",
        type=Path,
        default=DEFAULT_CHUNKS_PATH,
        help="Path to prepared chunks.jsonl.",
    )
    idx.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help="Upsert/delete batch size.",
    )

    srch = sub.add_parser("search", help="Run a top-K vector search against Qdrant.")
    srch.add_argument("query", type=str, help="Natural language search query.")
    srch.add_argument("--top-k", type=int, default=None, help="Number of results.")
    srch.add_argument(
        "--content-type",
        type=str,
        default=None,
        help="Optional metadata filter on content_type.",
    )
    srch.add_argument(
        "--service-category",
        type=str,
        default=None,
        help="Optional metadata filter on service_category.",
    )
    return parser


def main() -> None:
    args = _build_arg_parser().parse_args()
    settings = get_settings()
    embeddings = get_embeddings(settings)
    client = get_qdrant_client(settings)

    try:
        if args.command == "index":
            chunks = load_prepared_chunks(args.chunks_path)
            report = index_chunks(
                chunks,
                client=client,
                embeddings=embeddings,
                collection_name=settings.qdrant_collection,
                batch_size=args.batch_size,
            )
            print(
                f"Indexed '{report.collection_name}': "
                f"total={report.total_chunks}, "
                f"created_collection={report.created_collection}, "
                f"added={report.added}, "
                f"updated={report.updated}, "
                f"skipped={report.skipped_unchanged}, "
                f"deleted_stale={report.deleted_stale}, "
                f"collection_count={report.collection_count}"
            )
        elif args.command == "search":
            top_k = args.top_k or settings.retrieval_top_k
            store = get_vector_store(client, settings.qdrant_collection, embeddings)
            results = search_similar(
                args.query,
                vector_store=store,
                top_k=top_k,
                content_type=args.content_type,
                service_category=args.service_category,
            )
            print(f"Query: {args.query!r} (top_k={top_k}, hits={len(results)})")
            for idx, hit in enumerate(results, start=1):
                snippet = hit.text.replace("\n", " ")[:180]
                print(
                    f"[{idx}] score={hit.score:.4f} | {hit.content_type} | "
                    f"{hit.chunk_id}\n"
                    f"    title: {hit.document_title}\n"
                    f"    section: {hit.section_path}\n"
                    f"    url: {hit.url}\n"
                    f"    text: {snippet}..."
                )
    finally:
        client.close()


if __name__ == "__main__":
    main()
