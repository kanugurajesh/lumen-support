"""Runtime configuration. All settings can be overridden with SUPPORT_* environment variables
or a backend/.env file. Defaults run fully locally against Ollama (no external cost)."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SUPPORT_", env_file=BACKEND_DIR / ".env", extra="ignore")

    # Chat model — any OpenAI-compatible endpoint (Ollama, OpenAI, vLLM, LM Studio, gateways).
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen2.5:3b"
    llm_temperature: float = 0.1
    llm_timeout_s: float = 90.0
    llm_max_retries: int = 1

    # Embeddings — also OpenAI-compatible. Prefixes are model-specific (nomic-embed-text needs them).
    embeddings_enabled: bool = True
    embed_model: str = "nomic-embed-text"
    embed_query_prefix: str = "search_query: "
    embed_doc_prefix: str = "search_document: "

    db_path: Path = BACKEND_DIR / "data" / "support.db"
    kb_dir: Path = BACKEND_DIR / "knowledge_base"
    frontend_dist: Path = BACKEND_DIR.parent / "frontend" / "dist"

    # Agent behaviour
    max_agent_steps: int = 6
    history_window: int = 30
    retrieval_top_k: int = 4
    max_message_chars: int = 2000

    # Business policy knobs (mirrored in the knowledge base articles)
    refund_auto_approve_limit: float = 500.0

    # Abuse protection
    rate_limit_per_minute: int = 20
    session_ttl_hours: int = 24

    # CORS for the Vite dev server
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
