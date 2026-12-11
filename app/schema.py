"""Single source of truth for the claim data contract.

The exact same schema text is injected into the extraction prompt and used by
the validator, so the model and the guardrails can never drift apart.
"""

from __future__ import annotations

import json

CLAIM_FIELD_ORDER = [
    "claim_reference",
    "claimant_name",
    "policy_number",
    "policy_type",
    "incident_date",
    "claim_amount",
    "incident_description",
    "documents_provided",
    "confidence",
]

REQUIRED_FIELDS = [
    "claim_reference",
    "claimant_name",
    "policy_number",
    "policy_type",
    "incident_date",
    "claim_amount",
    "incident_description",
]

CRITICAL_FIELDS = [
    "claimant_name",
    "policy_number",
    "incident_date",
    "claim_amount",
]

FIELD_HINTS = {
    "claim_reference": "Insurer claim/reference id, copied exactly (e.g. CLM-2026-0001)",
    "claimant_name": "Full name of the person making the claim",
    "policy_number": "Policy identifier exactly as printed (e.g. POL-88421)",
    "policy_type": "Product line, e.g. Personal Auto, Homeowners, Travel Medical",
    "incident_date": "Date the incident happened, normalised to YYYY-MM-DD",
    "claim_amount": 'Object {"value": number, "currency": "ISO-4217 code"}',
    "incident_description": "2-6 sentence factual description in the claimant's words",
    "documents_provided": "Array of documents/evidence listed in the submission",
    "confidence": "Your confidence 0.0-1.0 for the extraction",
}

EXTRACTION_SCHEMA = {
    "claim_reference": "string",
    "claimant_name": "string",
    "policy_number": "string",
    "policy_type": "string",
    "incident_date": "string (YYYY-MM-DD)",
    "claim_amount": {"value": "number", "currency": "string (ISO-4217)"},
    "incident_description": "string",
    "documents_provided": ["string"],
    "confidence": "number 0.0-1.0",
}

EXTRACTION_SCHEMA_JSON = json.dumps(EXTRACTION_SCHEMA, indent=2)

COVERAGE_SCHEMA_JSON = json.dumps(
    {
        "coverage_status": "covered | partially_covered | not_covered | needs_review",
        "applicable_clauses": [
            {"clause_id": "string", "title": "string", "reason": "string"}
        ],
        "deductible_note": "string or null",
        "missing_information": ["string"],
        "recommended_action": "string",
        "confidence": "number 0.0-1.0",
    },
    indent=2,
)

DOC_TYPES = [
    "auto_collision",
    "property_damage",
    "travel_medical",
    "other",
]

COVERAGE_STATUSES = {
    "covered",
    "partially_covered",
    "not_covered",
    "needs_review",
}
