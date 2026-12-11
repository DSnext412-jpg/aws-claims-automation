"""Central configuration for the claims automation POC.

Everything is environment driven so the same code runs against real AWS or
against a fully local sandbox (used for development, CI and offline demos).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(PROJECT_ROOT / ".env", override=False)


_load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


DEFAULT_ROLE_MODELS: dict[str, str] = {
    "understanding": "us.anthropic.claude-3-5-sonnet-20241022-v2:0",
    "extraction": "us.anthropic.claude-3-5-haiku-20241022-v1:0",
    "summary": "anthropic.claude-3-haiku-20240307-v1:0",
    "embedding": "amazon.titan-embed-text-v2:0",
}


@dataclass(frozen=True)
class Settings:
    """Runtime settings. Construct directly in tests or via ``load_settings``."""

    region: str = field(default_factory=lambda: os.getenv("AWS_REGION", "us-east-1"))
    bucket: str = field(
        default_factory=lambda: os.getenv("CLAIM_BUCKET", "claim-documents-poc-dp")
    )
    backend: str = field(
        default_factory=lambda: os.getenv("CLAIM_BACKEND", "auto").strip().lower()
    )
    local_root: Path = field(
        default_factory=lambda: Path(os.getenv("CLAIM_DATA_DIR", PROJECT_ROOT / "data"))
    )
    use_mock_models: bool = field(
        default_factory=lambda: _env_bool("CLAIM_MOCK_MODELS", False)
    )
    use_embeddings: bool = field(
        default_factory=lambda: _env_bool("CLAIM_USE_EMBEDDINGS", False)
    )
    max_document_chars: int = field(
        default_factory=lambda: int(os.getenv("CLAIM_MAX_DOC_CHARS", "20000"))
    )
    role_models: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_ROLE_MODELS)
    )
    claims_prefix: str = "claims/"
    policies_prefix: str = "policies/"
    uploads_prefix: str = "uploads/"
    results_prefix: str = "results/"

    @property
    def results_dir(self) -> Path:
        return self.local_root / "results"

    @property
    def store_dir(self) -> Path:
        return self.local_root / "store"

    @property
    def policies_dir(self) -> Path:
        return PROJECT_ROOT / "policies"

    @property
    def samples_dir(self) -> Path:
        return PROJECT_ROOT / "samples"

    @property
    def prompts_dir(self) -> Path:
        return PROJECT_ROOT / "app" / "prompt_templates"

    def model_for(self, role: str) -> str:
        env_key = f"CLAIM_MODEL_{role.upper()}"
        return os.getenv(env_key, self.role_models.get(role, DEFAULT_ROLE_MODELS[role]))

    @property
    def comparison_models(self) -> list[str]:
        raw = os.getenv("CLAIM_COMPARE_MODELS")
        if raw:
            return [m.strip() for m in raw.split(",") if m.strip()]
        return [
            "us.anthropic.claude-3-5-sonnet-20241022-v2:0",
            "us.anthropic.claude-3-5-haiku-20241022-v1:0",
            "anthropic.claude-3-haiku-20240307-v1:0",
            "amazon.nova-pro-v1:0",
            "amazon.nova-lite-v1:0",
        ]


def load_settings(**overrides) -> Settings:
    """Build settings from the environment, applying explicit overrides."""

    base = Settings()
    if not overrides:
        return base
    data = {f: getattr(base, f) for f in base.__dataclass_fields__}
    data.update(overrides)
    if "role_models" not in overrides:
        data["role_models"] = dict(DEFAULT_ROLE_MODELS)
    return Settings(**data)
