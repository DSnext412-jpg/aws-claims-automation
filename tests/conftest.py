from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.processor import build_processor
from app.storage import seed_store


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        backend="local",
        use_mock_models=True,
        region="us-east-1",
        bucket="claim-documents-poc-test",
        local_root=tmp_path / "data",
        max_document_chars=20000,
    )


@pytest.fixture()
def processor(settings):
    proc = build_processor(settings)
    seed_store(proc.store, settings)
    return proc


@pytest.fixture()
def sample_claim_key() -> str:
    return "claims/CLM-2026-0001_auto_collision.txt"
