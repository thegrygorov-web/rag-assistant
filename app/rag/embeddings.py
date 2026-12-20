"""Stage 3: Local HuggingFace embedding model configuration and loader.

Ensures `HF_HOME` is pointed to the workspace cache directory (e.g. `./.hf_cache`
on drive D:) before loading `BAAI/bge-small-en-v1.5` via `langchain-huggingface`.
"""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.embeddings import Embeddings
from langchain_huggingface import HuggingFaceEmbeddings

from app.config import Settings, get_settings


def configure_hf_cache(hf_home: str | Path) -> Path:
    """Ensure HuggingFace caches download into the configured directory."""
    cache_dir = Path(hf_home).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(cache_dir)
    return cache_dir


def _is_model_cached(cache_dir: Path, model_name: str) -> bool:
    """Return True if a HuggingFace model repo directory exists in `cache_dir`."""
    repo_dir_name = f"models--{model_name.replace('/', '--')}"
    return (cache_dir / repo_dir_name).is_dir() or (
        cache_dir / "hub" / repo_dir_name
    ).is_dir()


def get_embeddings(
    settings: Settings | None = None,
    *,
    model_name: str | None = None,
    cache_dir: str | Path | None = None,
    device: str = "cpu",
    show_progress: bool = False,
) -> HuggingFaceEmbeddings:
    """Create a normalized local HuggingFaceEmbeddings instance."""
    cfg = settings or get_settings()
    resolved_cache = configure_hf_cache(cache_dir or cfg.hf_home)
    resolved_model = model_name or cfg.embedding_model

    model_kwargs: dict[str, object] = {"device": device}
    if _is_model_cached(resolved_cache, resolved_model):
        model_kwargs["local_files_only"] = True

    # BAAI/bge-* models are trained for cosine similarity with L2-normalized vectors.
    encode_kwargs = {"normalize_embeddings": True}
    return HuggingFaceEmbeddings(
        model_name=resolved_model,
        cache_folder=str(resolved_cache),
        model_kwargs=model_kwargs,
        encode_kwargs=encode_kwargs,
        query_encode_kwargs=encode_kwargs,
        show_progress=show_progress,
    )


def get_embedding_dimension(embeddings: Embeddings) -> int:
    """Determine vector dimensionality dynamically from an Embeddings instance."""
    probe = embeddings.embed_query("dimension probe")
    if not probe:
        raise ValueError("Embedding model returned an empty vector.")
    return len(probe)
