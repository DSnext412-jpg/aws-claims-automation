from __future__ import annotations

import pytest

from app.validator import (
    ContentValidator,
    extract_json,
    parse_amount,
    parse_date,
    redact_pii,
)

SOURCE = """CLAIM SUBMISSION FORM
Claim reference: CLM-2026-0001
Claimant: Maria Gonzalez
Policy number: POL-88421
Policy type: Personal Auto
Incident date: 2026-02-14
Claim amount: USD 4,850.00

INCIDENT DESCRIPTION

Rear-ended while stopped at a traffic light on Highway 101 near San Jose.
The third-party vehicle struck the rear bumper and tailgate.
"""

GOOD = {
    "claim_reference": "CLM-2026-0001",
    "claimant_name": "Maria Gonzalez",
    "policy_number": "POL-88421",
    "policy_type": "Personal Auto",
    "incident_date": "2026-02-14",
    "claim_amount": {"value": 4850.0, "currency": "USD"},
    "incident_description": "Rear-ended while stopped at a traffic light on Highway 101.",
    "documents_provided": [],
    "confidence": 0.92,
}


def test_extract_json_handles_fences_and_prose():
    fenced, err = extract_json('```json\n{"a": 1}\n```')
    assert err is None and fenced == {"a": 1}

    prose, err = extract_json('Here you go:\n{"a": 2}\nHope that helps.')
    assert err is None and prose == {"a": 2}

    bad, err = extract_json("not json at all")
    assert bad is None and "no JSON" in err


def test_parse_helpers():
    assert parse_date("2026-02-14").isoformat() == "2026-02-14"
    assert parse_date("14/02/2026").isoformat() == "2026-02-14"
    assert parse_date("14 February 2026").isoformat() == "2026-02-14"
    assert parse_date("14/13/2026") is None

    value, currency = parse_amount("USD 4,850.00")
    assert value == 4850.0 and currency == "USD"
    value, currency = parse_amount({"value": "2150.75", "currency": "eur"})
    assert value == 2150.75 and currency == "EUR"


def test_good_extraction_passes():
    report = ContentValidator().validate_extraction(GOOD, SOURCE)
    assert report.ok, report.to_dict()
    assert report.score == 1.0


def test_missing_critical_field_is_an_error():
    data = dict(GOOD, policy_number=None)
    report = ContentValidator().validate_extraction(data, SOURCE)
    assert not report.ok
    assert any(i.code == "MISSING_FIELD" and i.field == "policy_number" for i in report.issues)
    assert report.score < 1.0


def test_ungrounded_amount_is_flagged():
    data = dict(GOOD, claim_amount={"value": 9999.0, "currency": "USD"})
    report = ContentValidator().validate_extraction(data, SOURCE)
    assert any(i.code == "UNGROUNDED_AMOUNT" for i in report.issues)


def test_bad_date_and_currency_are_flagged():
    data = dict(GOOD, incident_date="not-a-date", claim_amount={"value": 4850.0, "currency": "XYZ"})
    report = ContentValidator().validate_extraction(data, SOURCE)
    codes = {i.code for i in report.issues}
    assert {"BAD_DATE", "BAD_CURRENCY"} <= codes


def test_pii_redaction():
    text = "SSN 512-88-9043, email aisha@example.com, phone +44 20 7946 0912"
    redacted, counts = redact_pii(text)
    assert "512-88-9043" not in redacted
    assert "aisha@example.com" not in redacted
    assert set(counts) >= {"SSN", "EMAIL", "PHONE"}


def test_summary_validation_catches_pii_and_ungrounded_numbers():
    validator = ContentValidator()
    text = (
        "Claim CLM-2026-0001 for Maria Gonzalez is assessed for USD 4,850.00. "
        "Call +44 20 7946 0912 to confirm. A further USD 77,777.00 is unsupported."
    )
    report = validator.validate_summary(
        text,
        reference_texts=[SOURCE],
        claim_reference="CLM-2026-0001",
        min_words=5,
        max_words=200,
    )
    codes = {i.code for i in report.issues}
    assert "PII_IN_OUTPUT" in codes
    assert "UNGROUNDED_NUMBER" in codes


def test_clean_summary_passes():
    text = (
        "Maria Gonzalez submitted claim CLM-2026-0001 on 2026-02-14, seeking "
        "USD 4,850.00 after a rear-end collision on Highway 101 near San Jose. "
        "The vehicle was struck at a traffic light and the rear bumper and tailgate "
        "were damaged. Coverage triage indicates the claim is covered under AUT-3.2 "
        "with a USD 500 deductible. Next action: assign the claim to a claims adjuster "
        "for damage assessment and settlement review."
    )
    report = ContentValidator().validate_summary(
        text, reference_texts=[SOURCE], claim_reference="CLM-2026-0001"
    )
    assert report.ok, report.to_dict()
    assert report.details["word_count"] >= 45


def test_coverage_citation_must_exist_in_context():
    data = {
        "coverage_status": "covered",
        "applicable_clauses": [
            {"clause_id": "AUT-9.9", "title": "Imaginary cover", "reason": "Because it matched the incident."}
        ],
        "missing_information": [],
    }
    report = ContentValidator().validate_coverage(
        data, [{"clause_id": "AUT-3.2", "title": "Collision coverage"}]
    )
    assert not report.ok
    assert any(i.code == "UNKNOWN_CLAUSE" for i in report.issues)


@pytest.mark.parametrize("status", ["partial", "", "covers"])
def test_invalid_coverage_status_is_an_error(status):
    data = {"coverage_status": status, "applicable_clauses": []}
    report = ContentValidator().validate_coverage(data, [])
    assert any(i.code == "BAD_COVERAGE_STATUS" for i in report.issues)
