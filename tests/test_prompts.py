from __future__ import annotations

import pytest

from app.prompts import PromptError, PromptTemplate, PromptTemplateManager
from app.schema import EXTRACTION_SCHEMA_JSON


@pytest.fixture()
def manager():
    return PromptTemplateManager("app/prompt_templates")


def test_all_expected_templates_are_loaded(manager):
    assert set(manager.names) == {
        "assess_coverage",
        "classify_document",
        "extract_claim_info",
        "summarize_claim",
    }


def test_render_extraction_prompt_keeps_json_braces(manager):
    prompt = manager.render(
        "extract_claim_info",
        schema=EXTRACTION_SCHEMA_JSON,
        document_text="Claimant: Jane Doe",
    )
    assert "Claimant: Jane Doe" in prompt
    assert '"claim_reference": "string"' in prompt
    assert "$document_text" not in prompt
    assert "JSON" in prompt


def test_missing_variable_raises(manager):
    with pytest.raises(PromptError, match="Missing variables"):
        manager.render("extract_claim_info", schema=EXTRACTION_SCHEMA_JSON)


def test_unexpected_variable_raises(manager):
    with pytest.raises(PromptError, match="Unexpected variables"):
        manager.render(
            "classify_document",
            doc_types="auto",
            document_text="x",
            extra="nope",
        )


def test_undeclared_placeholder_is_rejected(manager):
    manager.register(
        PromptTemplate(
            name="bad",
            version="0.0.1",
            task="test",
            template="Hello $name, $undeclared",
            required_vars=["name"],
        )
    )
    with pytest.raises(PromptError, match="undeclared"):
        manager.render("bad", name="x")


def test_render_with_metadata_is_stable(manager):
    first = manager.render_with_metadata(
        "classify_document", doc_types="auto", document_text="hello"
    )
    second = manager.render_with_metadata(
        "classify_document", doc_types="auto", document_text="hello"
    )
    assert first["prompt_hash"] == second["prompt_hash"]
    assert first["version"] == "1.1.0"
    assert first["system"]


def test_catalogue_exposes_governance_fields(manager):
    catalogue = {row["name"]: row for row in manager.catalogue()}
    assert catalogue["extract_claim_info"]["owner"] == "claims-automation"
    assert catalogue["extract_claim_info"]["output_format"] == "json"
    assert "document_text" in catalogue["extract_claim_info"]["required_vars"]
