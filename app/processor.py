"""End-to-end claim processing pipeline.

    fetch -> classify -> extract -> validate -> retrieve policy -> coverage
          -> summarise -> validate -> decide -> persist

Every stage records model, tokens, cost and latency. All model output is treated
as untrusted: it must pass the JSON parser and the content validator before it
can influence the decision.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .invoker import Completion, make_invoker
from .models import get_spec
from .prompts import PromptTemplateManager
from .rag import PolicyKnowledgeBase
from .schema import (
    CLAIM_FIELD_ORDER,
    COVERAGE_SCHEMA_JSON,
    CRITICAL_FIELDS,
    DOC_TYPES,
    EXTRACTION_SCHEMA_JSON,
)
from .storage import DocumentStore, make_store
from .validator import ContentValidator, ValidationReport, extract_json, redact_pii

log = logging.getLogger(__name__)

PRODUCT_SOURCES: dict[str, tuple[str, ...]] = {
    "auto_collision": ("auto_policy.md",),
    "property_damage": ("property_policy.md",),
    "travel_medical": ("travel_medical_policy.md",),
}


class ProcessingError(RuntimeError):
    """Raised when a document cannot be processed at all."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _timed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


class ClaimProcessor:
    def __init__(
        self,
        settings: Settings,
        store: DocumentStore,
        invoker,
        prompts: PromptTemplateManager | None = None,
        kb: PolicyKnowledgeBase | None = None,
        validator: ContentValidator | None = None,
        mode: str = "local",
    ):
        self.settings = settings
        self.store = store
        self.invoker = invoker
        self.prompts = prompts or PromptTemplateManager(settings.prompts_dir)
        self.kb = kb or PolicyKnowledgeBase(settings.policies_dir)
        self.validator = validator or ContentValidator()
        self.mode = mode

    def fetch_document(self, key: str) -> str:
        if not key:
            raise ProcessingError("No document key supplied")
        try:
            data = self.store.get_bytes(key)
        except Exception as exc:
            raise ProcessingError(str(exc)) from exc
        return self.decode_document(key, data)

    @staticmethod
    def decode_document(key: str, data: bytes) -> str:
        suffix = Path(key).suffix.lower()
        if suffix == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError as exc:
                raise ProcessingError(
                    "PDF support requires `pip install pypdf` (optional extra)"
                ) from exc
            import io

            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
            if len(text.strip()) < 20:
                raise ProcessingError(
                    "PDF has no extractable text (scanned image?) - use Bedrock "
                    "document/vision understanding or Textract first."
                )
            return text

        if suffix == ".docx":
            try:
                import io

                import docx
            except ImportError as exc:
                raise ProcessingError(
                    "DOCX support requires `pip install python-docx` (optional extra)"
                ) from exc
            document = docx.Document(io.BytesIO(data))
            return "\n".join(p.text for p in document.paragraphs)

        text = data.decode("utf-8", errors="replace")
        printable = sum(1 for ch in text[:2000] if ch.isprintable() or ch in "\n\r\t")
        if text and printable / max(1, len(text[:2000])) < 0.7:
            raise ProcessingError(
                "Document does not look like text. Supported: .txt, .md, .pdf, .docx"
            )
        return text

    def process(
        self,
        key: str,
        *,
        model_overrides: dict[str, str] | None = None,
        save: bool = True,
        document_text: str | None = None,
    ) -> dict:
        overrides = model_overrides or {}
        audit_id = f"clm-{uuid.uuid4().hex[:12]}"
        started = time.perf_counter()
        timings: dict[str, float] = {}
        usage: list[dict] = []
        warnings: list[str] = []

        total_start = time.perf_counter()
        text = document_text if document_text is not None else self.fetch_document(key)
        timings["fetch"] = _timed(total_start)
        if not text or len(text.strip()) < 30:
            raise ProcessingError(f"Document '{key}' contains too little text")

        truncated = False
        doc_chars = len(text)
        if len(text) > self.settings.max_document_chars:
            text = text[: self.settings.max_document_chars]
            truncated = True
            warnings.append(
                f"Document truncated to {self.settings.max_document_chars} characters"
            )

        text, document_pii = redact_pii(text)
        if document_pii:
            warnings.append(
                f"PII redacted from document before prompting: {sorted(document_pii)}"
            )

        result: dict[str, Any] = {
            "audit_id": audit_id,
            "created_at": _utc_now(),
            "mode": self.mode,
            "models_simulated": getattr(self.invoker, "simulated", False),
            "document": {
                "key": key,
                "chars": doc_chars,
                "truncated": truncated,
                "content_type": "text/markdown" if key.endswith(".md") else "text/plain",
            },
            "pii": {"document_redactions": document_pii},
        }

        start = time.perf_counter()
        classification, cls_completion = self._classify(text, overrides)
        timings["classify"] = _timed(start)
        usage.append(self._usage_row("classification", cls_completion))
        result["classification"] = classification
        doc_type = classification.get("doc_type") or "other"

        start = time.perf_counter()
        extraction, extraction_report, ext_completion = self._extract(
            text, overrides
        )
        timings["extract"] = _timed(start)
        usage.append(self._usage_row("extraction", ext_completion))
        result["extraction"] = {
            "data": extraction,
            "validation": extraction_report.to_dict() if extraction_report else None,
        }

        start = time.perf_counter()
        product_sources = PRODUCT_SOURCES.get(doc_type)
        retrieval_query = self._retrieval_query(doc_type, extraction)
        policy_results = self.kb.search(
            retrieval_query, top_k=4, sources=product_sources
        )
        policy_context = self.kb.format_context(policy_results)
        citations = [r.to_citation() for r in policy_results]
        timings["retrieve"] = _timed(start)
        result["policy_context"] = {
            "query": retrieval_query,
            "retrieval": self.kb.stats()["retrieval"],
            "sources_filter": list(product_sources) if product_sources else "all",
            "citations": citations,
        }

        start = time.perf_counter()
        coverage, coverage_report, cov_completion = self._coverage(
            extraction, policy_context, citations, overrides
        )
        timings["coverage"] = _timed(start)
        if cov_completion:
            usage.append(self._usage_row("coverage", cov_completion))
        result["coverage"] = {
            "data": coverage,
            "validation": coverage_report.to_dict() if coverage_report else None,
        }

        start = time.perf_counter()
        summary_text, summary_report, sum_completion = self._summarise(
            extraction, coverage, policy_context, text, overrides
        )
        timings["summary"] = _timed(start)
        if sum_completion:
            usage.append(self._usage_row("summary", sum_completion))

        redacted_summary, pii_counts = redact_pii(summary_text)
        if pii_counts:
            warnings.append(f"PII redacted from summary: {sorted(pii_counts)}")
        result["summary"] = {
            "text": redacted_summary,
            "validation": summary_report.to_dict() if summary_report else None,
        }
        result.setdefault("pii", {})["summary_redactions"] = pii_counts

        reports = [r for r in (extraction_report, coverage_report, summary_report) if r]
        decision = self._decide(extraction, reports, warnings)
        result["decision"] = decision
        result["warnings"] = warnings

        result["usage"] = usage
        result["totals"] = {
            "latency_ms": _timed(started),
            "stage_latency_ms": timings,
            "input_tokens": sum(u["input_tokens"] for u in usage),
            "output_tokens": sum(u["output_tokens"] for u in usage),
            "cost_usd": round(sum(u["cost_usd"] for u in usage), 6),
        }
        result["policy_source"] = self.kb.stats()

        if save:
            result["storage"] = self.persist(result)
        log.info(
            "Processed %s (%s) decision=%s cost=$%.4f",
            key,
            doc_type,
            decision["status"],
            result["totals"]["cost_usd"],
        )
        return result

    def process_many(
        self, keys: list[str], *, model_overrides: dict[str, str] | None = None
    ) -> list[dict]:
        results = []
        for key in keys:
            try:
                results.append(
                    self.process(key, model_overrides=model_overrides)
                )
            except ProcessingError as exc:
                results.append(
                    {
                        "document": {"key": key},
                        "error": str(exc),
                        "decision": {"status": "failed", "reasons": [str(exc)]},
                    }
                )
        return results

    def _classify(self, text: str, overrides: dict) -> tuple[dict, Completion]:
        prompt = self.prompts.render(
            "classify_document",
            doc_types=", ".join(DOC_TYPES),
            document_text=text[:8000],
        )
        model_id = overrides.get("understanding") or self.settings.model_for("understanding")
        completion = self.invoker.invoke(
            prompt,
            model_id=model_id,
            system=self.prompts.get("classify_document").system,
            temperature=0.0,
            max_tokens=200,
            task="classification",
        )
        data, error = extract_json(completion.text)
        if data is None or data.get("doc_type") not in DOC_TYPES:
            return {
                "doc_type": "other",
                "confidence": 0.0,
                "rationale": f"Classification fallback ({error or 'invalid category'})",
                "parse_ok": False,
            }, completion
        data["parse_ok"] = True
        return data, completion

    def _extract(self, text: str, overrides: dict):
        prompt = self.prompts.render(
            "extract_claim_info",
            schema=EXTRACTION_SCHEMA_JSON,
            document_text=text,
        )
        model_id = overrides.get("extraction") or self.settings.model_for("extraction")
        completion = self.invoker.invoke(
            prompt,
            model_id=model_id,
            system=self.prompts.get("extract_claim_info").system,
            temperature=0.0,
            max_tokens=1200,
            task="extraction",
        )
        data, error = extract_json(completion.text)
        report = ValidationReport(target="extraction")
        if data is None:
            report.add("error", "INVALID_JSON", f"Extraction was not valid JSON: {error}")
            report.details["json_parse_ok"] = False
            return {}, report.finalise(), completion

        cleaned = {k: data.get(k) for k in CLAIM_FIELD_ORDER if k in data}
        extra = {k: v for k, v in data.items() if k not in CLAIM_FIELD_ORDER}
        if extra:
            cleaned.update(extra)
        report = self.validator.validate_extraction(cleaned, text)
        report.details["json_parse_ok"] = True
        report.details["fenced"] = completion.text.strip().startswith("```")
        return cleaned, report, completion

    def _coverage(
        self, extraction: dict, context: str, citations: list[dict], overrides: dict
    ):
        if not extraction:
            return {}, None, None
        prompt = self.prompts.render(
            "assess_coverage",
            claim_json=json.dumps(extraction, indent=2, ensure_ascii=False),
            policy_context=context,
            schema=COVERAGE_SCHEMA_JSON,
        )
        model_id = overrides.get("understanding") or self.settings.model_for("understanding")
        completion = self.invoker.invoke(
            prompt,
            model_id=model_id,
            system=self.prompts.get("assess_coverage").system,
            temperature=0.1,
            max_tokens=800,
            task="coverage",
        )
        data, error = extract_json(completion.text)
        report = ValidationReport(target="coverage")
        if data is None:
            report.add("error", "INVALID_JSON", f"Coverage assessment was not JSON: {error}")
            return {}, report.finalise(), completion

        report = self.validator.validate_coverage(
            data,
            [
                {"clause_id": c.get("clause_id"), "title": c.get("title")}
                for c in citations
            ],
        )
        return data, report, completion

    def _summarise(
        self,
        extraction: dict,
        coverage: dict,
        policy_context: str,
        source_text: str,
        overrides: dict,
    ):
        prompt = self.prompts.render(
            "summarize_claim",
            extracted_info=json.dumps(extraction, indent=2, ensure_ascii=False),
            coverage_assessment=json.dumps(coverage, indent=2, ensure_ascii=False),
            policy_context=policy_context,
        )
        model_id = overrides.get("summary") or self.settings.model_for("summary")
        completion = self.invoker.invoke(
            prompt,
            model_id=model_id,
            system=self.prompts.get("summarize_claim").system,
            temperature=0.3,
            max_tokens=500,
            task="summary",
        )
        report = self.validator.validate_summary(
            completion.text,
            reference_texts=[
                source_text,
                json.dumps(extraction, ensure_ascii=False),
                json.dumps(coverage, ensure_ascii=False),
                policy_context,
            ],
            claim_reference=extraction.get("claim_reference"),
        )
        return completion.text.strip(), report, completion

    @staticmethod
    def _retrieval_query(doc_type: str, extraction: dict) -> str:
        parts = [doc_type.replace("_", " ")]
        for field in ("policy_type", "incident_description"):
            value = extraction.get(field)
            if isinstance(value, str):
                parts.append(value[:400])
        parts.append("coverage benefit limit deductible")
        return " ".join(parts)

    @staticmethod
    def _decide(
        extraction: dict, reports: list[ValidationReport], warnings: list[str]
    ) -> dict:
        reasons: list[str] = []
        critical_missing = [
            f for f in CRITICAL_FIELDS if extraction.get(f) in (None, "", [], {})
        ]
        if not extraction:
            return {
                "status": "failed",
                "reasons": ["Extraction produced no usable data"],
                "review_triggers": ["invalid_extraction"],
            }
        if critical_missing:
            reasons.append(f"Missing critical fields: {', '.join(critical_missing)}")
        errors = [i for r in reports for i in r.errors]
        if errors:
            reasons.append(f"{len(errors)} validation error(s)")
        low_scores = [r for r in reports if r.score < 0.85]
        if low_scores:
            reasons.append(
                "Validation score below auto-approval threshold: "
                + ", ".join(f"{r.target}={r.score:.2f}" for r in low_scores)
            )

        status = "human_review" if reasons else "auto_approve"
        triggers = sorted({i.code for r in reports for i in r.issues if i.level == "error"})
        return {
            "status": status,
            "reasons": reasons or ["All guardrail checks passed"],
            "review_triggers": triggers,
            "auto_approval_threshold": 0.85,
        }

    @staticmethod
    def _usage_row(stage: str, completion: Completion | None) -> dict:
        if completion is None:
            return {"stage": stage}
        row = completion.to_dict()
        row["stage"] = stage
        return row

    def persist(self, result: dict) -> dict:
        key = result["document"]["key"]
        safe = key.replace("/", "__").replace("\\", "__")
        blob = json.dumps(result, indent=2, ensure_ascii=False).encode("utf-8")
        store_key = f"{self.settings.results_prefix}{safe}.json"
        self.store.put_bytes(store_key, blob, content_type="application/json")

        self.settings.results_dir.mkdir(parents=True, exist_ok=True)
        (self.settings.results_dir / f"{safe}.json").write_bytes(blob)
        return {
            "bucket": self.settings.bucket if self.mode == "aws" else "local",
            "result_key": store_key,
        }


def build_processor(settings: Settings) -> ClaimProcessor:
    store, mode = make_store(settings)
    invoker = make_invoker(settings, mode)
    embedder = invoker.embed if settings.use_embeddings else None
    kb = PolicyKnowledgeBase(settings.policies_dir, embedder=embedder)
    return ClaimProcessor(
        settings=settings,
        store=store,
        invoker=invoker,
        prompts=PromptTemplateManager(settings.prompts_dir),
        kb=kb,
        mode=mode,
    )
