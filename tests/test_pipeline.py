from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.processor import ProcessingError


def test_auto_claim_is_straight_through(processor, sample_claim_key):
    result = processor.process(sample_claim_key)

    assert result["decision"]["status"] == "auto_approve"
    assert result["classification"]["doc_type"] == "auto_collision"
    assert result["mode"] == "local"
    assert result["models_simulated"] is True

    data = result["extraction"]["data"]
    assert data["claim_reference"] == "CLM-2026-0001"
    assert data["claim_amount"] == {"value": 4850.0, "currency": "USD"}
    assert data["incident_date"] == "2026-02-14"
    assert len(data["documents_provided"]) == 3

    assert result["extraction"]["validation"]["score"] == 1.0
    assert [c["clause_id"] for c in result["policy_context"]["citations"]][0] == "AUT-3.2"
    assert result["coverage"]["data"]["coverage_status"] == "covered"
    assert "AUT-3.2" in [c["clause_id"] for c in result["coverage"]["data"]["applicable_clauses"]]

    assert len(result["usage"]) == 4
    assert result["totals"]["cost_usd"] > 0
    assert len(result["summary"]["text"].split()) >= 45
    assert result["summary"]["validation"]["score"] >= 0.85

    stored = Path(processor.settings.results_dir) / (
        sample_claim_key.replace("/", "__") + ".json"
    )
    assert stored.is_file()
    assert json.loads(stored.read_text(encoding="utf-8"))["audit_id"] == result["audit_id"]


def test_missing_policy_number_forces_human_review(processor):
    result = processor.process("claims/CLM-2026-0002_property_water_damage.txt")
    assert result["decision"]["status"] == "human_review"
    assert result["extraction"]["data"]["policy_number"] is None
    assert any("policy_number" in reason for reason in result["decision"]["reasons"])
    assert result["coverage"]["data"]["coverage_status"] == "needs_review"
    assert any(i["code"] == "MISSING_FIELD" for i in result["extraction"]["validation"]["issues"])


def test_travel_claim_normalises_date_and_currency(processor):
    result = processor.process("claims/CLM-2026-0003_travel_medical.txt")
    data = result["extraction"]["data"]
    assert data["incident_date"] == "2026-03-12"
    assert data["claim_amount"] == {"value": 2150.75, "currency": "EUR"}
    assert result["classification"]["doc_type"] == "travel_medical"
    assert all(
        c["clause_id"].startswith("TRV") for c in result["policy_context"]["citations"]
    )
    assert result["pii"]["document_redactions"] == {"SSN": 1, "EMAIL": 1, "PHONE": 1}
    assert "512-88-9043" not in result["summary"]["text"]
    assert result["summary"]["validation"]["ok"]


def test_unknown_key_raises_processing_error(processor):
    with pytest.raises(ProcessingError):
        processor.process("claims/does-not-exist.txt")


def test_tiny_document_is_rejected(processor):
    processor.store.put_bytes("claims/tiny.txt", b"Claimant: X")
    with pytest.raises(ProcessingError, match="too little text"):
        processor.process("claims/tiny.txt")


def test_process_many_isolates_failures(processor, sample_claim_key):
    results = processor.process_many([sample_claim_key, "claims/missing.txt"])
    assert results[0]["decision"]["status"] == "auto_approve"
    assert results[1]["decision"]["status"] == "failed"


def test_model_override_changes_extraction_model(processor, sample_claim_key):
    result = processor.process(
        sample_claim_key, model_overrides={"extraction": "amazon.nova-lite-v1:0"}
    )
    extraction_usage = next(u for u in result["usage"] if u["stage"] == "extraction")
    assert extraction_usage["model_id"] == "amazon.nova-lite-v1:0"
    assert result["models_simulated"] is True
