"""Application configuration via environment variables."""
from __future__ import annotations

import json
from typing import List

from pydantic import field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Database
    database_url: str = "sqlite+aiosqlite:///./workflow.db"
    redis_url: str = "redis://localhost:6379/0"

    # LLM
    anthropic_api_key: str = ""

    # Auth: routes under /api/v1 need X-API-Key to match api_key. With no key set they
    # are refused, unless auth_disabled opts out (local development only).
    api_key: str = ""
    auth_disabled: bool = False

    # Outbound requests made by the http node. Hosts listed here ("host" or "host:port")
    # skip the public-address check, e.g. '["localhost:8000"]'.
    http_allowed_hosts: List[str] = []
    http_max_response_bytes: int = 1_000_000
    http_max_timeout_seconds: float = 30.0

    # API
    cors_origins: List[str] = ["http://localhost:3000"]
    log_level: str = "INFO"

    # Worker
    worker_max_jobs: int = 10
    job_timeout_seconds: int = 300

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str):
            return json.loads(v)
        return v

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
