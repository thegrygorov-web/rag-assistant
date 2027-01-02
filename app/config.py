"""Application configuration loaded from environment variables and .env."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for the Dataforest RAG Assistant."""

    app_name: str = "Dataforest RAG Assistant"
    app_env: str = "local"
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    # Local Embedding Model (Stage 3)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    hf_home: str = "./.hf_cache"
    qdrant_mode: str = "local"
    qdrant_path: str = "./qdrant_data"
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "dataforest_kb"
    retrieval_top_k: int = 5
    similarity_threshold: float = 0.74
    # Нижній поріг (Stage 8.5): усе, що нижче нього — повний офтоп (бот-радар); між off_topic і similarity — LOW_RELEVANCE (Calendly).
    off_topic_threshold: float = 0.55

    # Sessions & State Machine (Stage 6 & 8.5)
    sqlite_db_path: str = "./data/rag_assistant.db"
    session_inactivity_timeout_minutes: int = 10
    session_recovery_window_minutes: int = 30
    max_qualification_turns: int = 3
    soft_funnel_turn: int = 3

    # Web Widget & CORS (Stage 7)
    cors_origins: str = "*"

    # Lead Magnet & Email Delivery (Stage 8)
    email_provider: str = "mock"  # "mock", "smtp", або "resend"
    email_from: str = "assistant@dataforest.ai"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    resend_api_key: str = ""
    lead_magnet_path: str = "resources/lead_magnets/pain_to_solution_guide.pdf"

    # Analytics & Tracing (Stage 9)
    tracing_enabled: bool = True
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
