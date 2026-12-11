from __future__ import annotations

from app.mock_engine import MockEmbedder
from app.rag import PolicyKnowledgeBase


def test_policy_kb_indexes_clauses():
    kb = PolicyKnowledgeBase("policies")
    stats = kb.stats()
    assert stats["documents"] == 4
    assert stats["clauses"] >= 30
    assert stats["retrieval"] == "bm25"


def test_collision_query_retrieves_collision_clause():
    kb = PolicyKnowledgeBase("policies")
    results = kb.search("collision damage deductible repair", top_k=3, sources=("auto_policy.md",))
    clause_ids = [r.chunk.clause_id for r in results]
    assert "AUT-3.2" in clause_ids
    assert all(r.chunk.source.endswith("auto_policy.md") for r in results)


def test_source_filter_prevents_cross_product_citations():
    kb = PolicyKnowledgeBase("policies")
    results = kb.search("emergency medical hospital appendicitis", top_k=3, sources=("travel_medical_policy.md",))
    assert results
    assert all(r.chunk.source.endswith("travel_medical_policy.md") for r in results)


def test_format_context_contains_citable_headers():
    kb = PolicyKnowledgeBase("policies")
    results = kb.search("escape of water sudden pipe", top_k=2, sources=("property_policy.md",))
    context = kb.format_context(results)
    assert context.startswith("[1] PRP")
    assert "(source: policies/property_policy.md" in context
    assert "score" in context


def test_embedding_retrieval_path():
    kb = PolicyKnowledgeBase("policies", embedder=MockEmbedder())
    assert kb.stats()["retrieval"] == "embedding"
    results = kb.search("water pipe leak kitchen", top_k=3)
    assert results
    assert results[0].score > 0


def test_empty_query_returns_nothing():
    kb = PolicyKnowledgeBase("policies")
    assert kb.search("") == []
