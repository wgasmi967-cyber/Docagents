from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator

SERVICE_ROOT = Path(__file__).resolve().parents[2]


def service_path(value: str) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else SERVICE_ROOT / path).resolve()

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVICE_ROOT / ".env", extra="ignore")
    database_url: str = "sqlite:///./storage/docagent.sqlite3"
    groq_api_key: str | None = Field(default=None, repr=False)
    groq_model: str = "openai/gpt-oss-20b"
    tavily_api_key: str | None = Field(default=None, repr=False)
    docagent_storage_dir: str = "./storage"
    docagent_faiss_dir: str | None = None
    embedding_model_id: Literal["intfloat/multilingual-e5-small"] = "intfloat/multilingual-e5-small"
    embedding_dimension: int = 384
    hf_home: str | None = None
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"
    session_ttl_hours: int = 24
    max_upload_mb: int = 10
    max_pdf_pages: int = 20
    max_extracted_tokens: int = 30000
    max_verified_claims_per_run: int = 10
    max_research_searches: int = 6
    max_external_sources: int = 12
    max_external_concurrency: int = 2
    max_llm_calls_per_run: int = 20
    run_timeout_seconds: int = 120
    max_schema_repair_retries: int = 1
    max_run_attempts: int = 3
    worker_poll_seconds: float = 2.0
    extraction_timeout_seconds: int = 15
    max_decompressed_mb: int = 40
    max_llm_tokens_per_run: int = 90000
    max_llm_output_tokens: int = 6000
    lease_seconds: int = 45
    max_runs_per_hour: int = 30
    museum_template: dict = Field(default_factory=lambda: {
        "required": ["title", "achievement_period", "description", "human_impact"],
        "optional": ["references"],
    })

    @property
    def storage_path(self) -> Path:
        return service_path(self.docagent_storage_dir)

    @property
    def faiss_path(self) -> Path:
        return service_path(self.docagent_faiss_dir) if self.docagent_faiss_dir else self.storage_path / "faiss"

    @property
    def sqlite_path(self) -> Path:
        from sqlalchemy.engine import make_url
        if self.database_url == "sqlite:///./storage/docagent.sqlite3":
            return self.storage_path / "docagent.sqlite3"
        return service_path(make_url(self.database_url).database)

    @property
    def hf_cache_path(self) -> Path | None:
        return service_path(self.hf_home) if self.hf_home else None

    @model_validator(mode="after")
    def validate_limits(self):
        if self.embedding_dimension != 384:
            raise ValueError("EMBEDDING_DIMENSION must remain 384 for multilingual-e5-small")
        if not self.database_url.startswith("sqlite:///"):
            raise ValueError("DATABASE_URL must use local SQLite")
        for name in ("session_ttl_hours", "max_upload_mb", "max_pdf_pages", "max_extracted_tokens",
                     "max_verified_claims_per_run", "max_research_searches", "max_external_sources",
                     "max_external_concurrency", "max_llm_calls_per_run", "run_timeout_seconds",
                     "max_llm_tokens_per_run", "max_llm_output_tokens", "lease_seconds",
                     "max_runs_per_hour", "max_run_attempts", "extraction_timeout_seconds", "max_decompressed_mb",
                     "worker_poll_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not 0 <= self.max_schema_repair_retries <= 1:
            raise ValueError("Schema repair retries must be 0 or 1")
        return self


@lru_cache
def settings() -> Settings:
    return Settings()
