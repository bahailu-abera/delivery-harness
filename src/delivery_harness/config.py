from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # Harness
    harness_name: str = "delivery-harness"
    harness_version: str = "0.1.0"
    port: int = 8000
    data_dir: Path = Path("/data")
    log_level: str = "INFO"

    # Sim Hours
    simhours_base_url: str = "https://simhours.10academy.org"
    simhours_transport: Literal["relay", "https"] = "relay"
    simhours_relay_key: SecretStr | None = None
    simhours_signing_secret: SecretStr | None = None

    # LLM
    llm_provider: str = "gemini"
    gemini_api_key: SecretStr | None = None
    builder_model: str | None = None
    examiner_model: str | None = None

    # Persistence
    database_path: Path = Path("/data/state/harness.db")

    # Repository
    github_token: SecretStr | None = None
    github_owner: str | None = None

    # Deployment
    deployment_backend: Literal["docker", "process"] | None = None

    app_startup_timeout: int = 30
    app_request_timeout: int = 45
    app_shutdown_timeout: int = 5

    # Execution limits
    max_discovery_questions: int = Field(
        default=60, ge=1, le=60
    )
    max_build_attempts: int = Field(default=3, ge=1)

    @property
    def relay_url(self) -> str:
        return f"{self.simhours_base_url.rstrip('/')}/api/mcp/relay"

    @property
    def products_dir(self) -> Path:
        return self.data_dir / "products"

    @property
    def holdouts_dir(self) -> Path:
        return self.data_dir / "holdouts"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    def initialize_directories(self) -> None:
        for directory in (
            self.products_dir,
            self.holdouts_dir,
            self.logs_dir,
            self.database_path.parent,
        ):
            directory.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
