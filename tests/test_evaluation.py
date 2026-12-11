from __future__ import annotations

import json
from pathlib import Path

from app.evaluation import run_comparison, score_extraction

GOLD = {
    "claim_reference": "CLM-2026-0001",
    "claimant_name": "Maria Gonzalez",
    "policy_number": "POL-88421",
    "policy_type": "Personal Auto",
    "incident_date": "2026-02-14",
    "claim_amount": {"value": 4850.0, "currency": "USD"},
    "incident_description_keywords": ["rear-ended", "bumper"],
}


def test_perfect_prediction_scores_one():
    prediction = {
        "claim_reference": "CLM-2026-0001",
        "claimant_name": "maria gonzalez",
        "policy_number": "POL-88421",
        "policy_type": "Personal Auto",
        "incident_date": "2026-02-14",
        "claim_amount": {"value": "4850", "currency": "usd"},
        "incident_description": "Rear-ended at a light, bumper damaged.",
    }
    scores = score_extraction(prediction, GOLD)
    assert scores["accuracy"] == 1.0
    assert scores["critical_accuracy"] == 1.0


def test_partial_prediction_is_penalised():
    prediction = {
        "claim_reference": "CLM-2026-0001",
        "claimant_name": "M. Gonzalez",
        "policy_number": None,
        "policy_type": "Personal Auto",
        "incident_date": "14/02/2026",
        "claim_amount": {"value": 4800.0, "currency": "USD"},
        "incident_description": "Car accident.",
    }
    scores = score_extraction(prediction, GOLD)
    assert scores["accuracy"] < 0.7
    assert scores["fields"]["policy_number"] is False
    assert scores["fields"]["claim_amount"] is False


def test_run_comparison_writes_reports(processor, settings, sample_claim_key):
    comparison = run_comparison(
        processor,
        ["amazon.nova-lite-v1:0", "us.anthropic.claude-3-5-sonnet-20241022-v2:0"],
        [sample_claim_key],
        settings.samples_dir / "gold_labels.json",
        settings.results_dir,
    )
    assert comparison["simulated"] is True
    assert "SIMULATED" in comparison["note"]
    assert len(comparison["models"]) == 2
    assert comparison["models"][0]["documents"] == 1

    for name in (
        "model_comparison.json",
        "model_comparison.csv",
        "model_comparison.md",
        "evaluation_report.html",
    ):
        path = Path(settings.results_dir) / name
        assert path.is_file(), name
        assert path.stat().st_size > 0

    payload = json.loads(
        (Path(settings.results_dir) / "model_comparison.json").read_text(encoding="utf-8")
    )
    assert payload["mode"] == "local"
