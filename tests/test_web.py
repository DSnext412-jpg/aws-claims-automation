from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.storage import seed_store
from app.web import create_app

SAMPLE = "claims/CLM-2026-0001_auto_collision.txt"


@pytest.fixture()
def app(settings):
    application = create_app(settings)
    seed_store(application.config["PROCESSOR"].store, settings)
    application.config.update(TESTING=True)
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


def test_index_lists_samples(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"CLM-2026-0001_auto_collision.txt" in response.data
    assert b"Process a claim" in response.data


def test_health_endpoint(client):
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] == "ok"
    assert payload["mode"] == "local"


def test_process_sample_renders_result(app, client):
    response = client.post("/process", data={"document_key": SAMPLE})
    assert response.status_code == 200
    body = response.data.decode("utf-8")
    assert "Maria Gonzalez" in body
    assert "auto_approve" in body
    assert "AUT-3.2" in body

    results = list(Path(app.config["SETTINGS"].results_dir).glob("*.json"))
    assert results, "result should be persisted"
    assert any("CLM-2026-0001" in p.name for p in results)


def test_upload_is_stored_and_processed(app, client):
    from io import BytesIO

    upload = (BytesIO(b"Claim reference: CLM-2026-9999\nClaimant: Test User\n"
                       b"Policy number: POL-10000\nPolicy type: Personal Auto\n"
                       b"Incident date: 2026-04-01\nClaim amount: USD 1,200.00\n\n"
                       b"INCIDENT DESCRIPTION\n\nA minor collision in a car park.\n"),
              "claim.txt")
    response = client.post(
        "/process",
        data={"document": upload, "document_key": ""},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert "Test User" in response.data.decode("utf-8")
    uploads = app.config["PROCESSOR"].store.list("uploads/")
    assert len(uploads) == 1


def test_missing_document_shows_error(client):
    response = client.post("/process", data={"document_key": ""}, follow_redirects=True)
    assert response.status_code == 200
    assert b"Choose a sample claim" in response.data


def test_feedback_is_persisted(app, client):
    response = client.post(
        "/feedback",
        data={
            "audit_id": "clm-test",
            "document_key": SAMPLE,
            "rating": "down",
            "comment": "Deductible was omitted.",
            "corrected_summary": "Corrected text.",
        },
    )
    assert response.status_code == 200
    assert b"Feedback recorded" in response.data

    path = Path(app.config["SETTINGS"].local_root) / "feedback.jsonl"
    assert path.is_file()
    entry = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["rating"] == "down"
    assert entry["audit_id"] == "clm-test"


def test_invalid_rating_is_rejected(client):
    response = client.post(
        "/feedback", data={"rating": "maybe"}, follow_redirects=True
    )
    assert b"Please choose helpful" in response.data
