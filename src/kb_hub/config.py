"""Application settings for Verifiable KB Hub."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KB_HUB_",
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8770
    runtime_dir: str = "data/runtime"
    seed_dir: str = "data/seed"

    admin_token: str = "demo-admin-token"
    editor_token: str = "demo-editor-token"
    viewer_token: str = "demo-viewer-token"
    mcp_key: str = ""

    llm_provider: str = "mock"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"

    @property
    def runtime_path(self) -> Path:
        p = Path(self.runtime_dir)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def seed_path(self) -> Path:
        p = Path(self.seed_dir)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def db_path(self) -> Path:
        self.runtime_path.mkdir(parents=True, exist_ok=True)
        return self.runtime_path / "kb_hub.db"


settings = Settings()
