"""Content validation and guardrails.

Three jobs:
1. Parse model output into JSON even when it is wrapped in prose/fences.
2. Enforce the claim data contract and detect ungrounded (hallucinated) values.
3. Redact personal data before anything is stored, displayed or summarised.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .schema import (
    CLAIM_FIELD_ORDER,
    COVERAGE_STATUSES,
    CRITICAL_FIELDS,
    REQUIRED_FIELDS,
)

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "SSN": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "EMAIL": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", re.IGNORECASE),
    "PHONE": re.compile(
        r"(?<![\d/])(?:"
        r"\+\d{1,3}[ -]\d{2,4}[ -]\d{3,4}[ -]\d{3,4}"
        r"|\(\d{2,4}\)[ -]?\d{3,4}[ -]\d{3,4}"
        r"|(?:\+?\d{1,3}[ -]?)?\d{3}[ -]\d{3}[ -]\d{3,4}"
        r")(?!\d)"
    ),
    "CARD": re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b"),
}

DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
)

CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}
CURRENCY_CODES = {"USD", "EUR", "GBP", "INR", "JPY", "CAD", "AUD", "CHF", "SGD", "AED"}

BANNED_PHRASES = (
    "as an ai",
    "i cannot",
    "i'm sorry",
    "language model",
    "here is the summary",
    "here's the summary",
    "```",
)


@dataclass
class Issue:
    level: str
    code: str
    message: str
    field: str | None = None

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "code": self.code,
            "message": self.message,
            "field": self.field,
        }


@dataclass
class ValidationReport:
    target: str
    score: float = 1.0
    issues: list[Issue] = field(default_factory=list)
    details: dict = field(default_factory=dict)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def add(self, level: str, code: str, message: str, field_name: str | None = None) -> None:
        self.issues.append(Issue(level, code, message, field_name))

    def finalise(self) -> "ValidationReport":
        penalty = 0.30 * len(self.errors) + 0.05 * len(self.warnings)
        self.score = round(max(0.0, min(1.0, 1.0 - penalty)), 3)
        return self

    def to_dict(self) -> dict:
        return {
            "target": self.target,
            "ok": self.ok,
            "score": self.score,
            "issues": [i.to_dict() for i in self.issues],
            "details": self.details,
        }


def extract_json(text: str) -> tuple[dict | None, str | None]:
    """Best-effort JSON extraction from an LLM response.

    Handles markdown fences, leading commentary and trailing prose.
    Returns ``(data, error)`` where exactly one of the two is None.
    """

    if not text or not text.strip():
        return None, "empty response"

    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", candidate, re.DOTALL | re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()

    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            return None, "no JSON object found in response"
        try:
            data = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError as exc:
            return None, f"invalid JSON: {exc.msg} at position {exc.pos}"

    if not isinstance(data, dict):
        return None, "JSON root is not an object"
    return data, None


def parse_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(value: Any) -> tuple[float | None, str | None]:
    """Return ``(value, currency)`` from a dict or a free-text amount."""

    if isinstance(value, dict):
        raw_value = value.get("value")
        currency = str(value.get("currency") or "").strip().upper()
        try:
            number = float(raw_value)
        except (TypeError, ValueError):
            return None, currency or None
        return number, currency or None

    if isinstance(value, (int, float)):
        return float(value), None
    if not isinstance(value, str):
        return None, None

    text = value.strip()
    currency = None
    for symbol, code in CURRENCY_SYMBOLS.items():
        if symbol in text:
            currency = code
            break
    if currency is None:
        match = re.search(r"\b([A-Z]{3})\b", text)
        if match and match.group(1) in CURRENCY_CODES:
            currency = match.group(1)
    number_match = re.search(r"-?\d[\d,]*(?:\.\d+)?", text)
    if not number_match:
        return None, currency
    try:
        return float(number_match.group(0).replace(",", "")), currency
    except ValueError:
        return None, currency


def _norm(text: str) -> str:
    text = text.casefold().replace("\u2019", "'").replace("\u2013", "-")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _date_variants(value: date) -> list[str]:
    out = {
        value.isoformat(),
        value.strftime("%d/%m/%Y"),
        value.strftime("%d-%m-%Y"),
        value.strftime("%d.%m.%Y"),
        value.strftime("%d %B %Y"),
        value.strftime("%d %b %Y"),
        value.strftime("%B %d, %Y"),
        value.strftime("%b %d, %Y"),
        value.strftime("%Y/%m/%d"),
    }
    return [v.casefold() for v in out]


def redact_pii(text: str) -> tuple[str, dict[str, int]]:
    """Replace personal identifiers with typed placeholders."""

    counts: dict[str, int] = {}
    redacted = text
    for label, pattern in PII_PATTERNS.items():
        redacted, n = pattern.subn(f"[REDACTED-{label}]", redacted)
        if n:
            counts[label] = n
    return redacted, counts


class ContentValidator:
    """Deterministic guardrails around probabilistic model output."""

    def validate_extraction(self, data: dict, source_text: str) -> ValidationReport:
        report = ValidationReport(target="extraction")
        source_norm = _norm(source_text)
        source_digits = _digits(source_text)

        for field_name in REQUIRED_FIELDS:
            value = data.get(field_name)
            if value in (None, "", [], {}):
                level = "error" if field_name in CRITICAL_FIELDS else "warning"
                report.add(
                    level,
                    "MISSING_FIELD",
                    f"Required field '{field_name}' is missing",
                    field_name,
                )

        unexpected = [k for k in data if k not in CLAIM_FIELD_ORDER]
        if unexpected:
            report.add(
                "warning",
                "UNEXPECTED_FIELD",
                f"Fields outside the contract were returned: {unexpected}",
            )

        name = data.get("claimant_name")
        if isinstance(name, str):
            if len(name.strip()) < 2 or re.fullmatch(r"[\d\W]+", name.strip()):
                report.add("error", "BAD_NAME", "Claimant name is not plausible", "claimant_name")
            elif _norm(name) not in source_norm:
                report.add(
                    "warning",
                    "UNGROUNDED_NAME",
                    "Claimant name does not appear verbatim in the source document",
                    "claimant_name",
                )

        policy = data.get("policy_number")
        if isinstance(policy, str) and policy.strip():
            if not re.fullmatch(r"[A-Za-z]{2,6}(?:[-/][A-Za-z0-9]{2,}){1,4}", policy.strip()):
                report.add(
                    "warning",
                    "POLICY_FORMAT",
                    f"Unusual policy number format: {policy}",
                    "policy_number",
                )
            if _norm(policy) not in source_norm:
                report.add(
                    "warning",
                    "UNGROUNDED_POLICY",
                    "Policy number does not appear in the source document",
                    "policy_number",
                )

        incident = data.get("incident_date")
        if incident:
            parsed = parse_date(incident)
            if parsed is None:
                report.add(
                    "error",
                    "BAD_DATE",
                    f"Incident date '{incident}' is not a recognised date",
                    "incident_date",
                )
            else:
                if not isinstance(incident, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", incident):
                    report.add(
                        "warning",
                        "DATE_FORMAT",
                        f"Date '{incident}' should be normalised to YYYY-MM-DD",
                        "incident_date",
                    )
                if not any(v in source_norm for v in _date_variants(parsed)):
                    report.add(
                        "warning",
                        "UNGROUNDED_DATE",
                        "Incident date does not appear in the source document",
                        "incident_date",
                    )

        amount = data.get("claim_amount")
        if amount not in (None, "", {}):
            value, currency = parse_amount(amount)
            if value is None:
                report.add("error", "BAD_AMOUNT", "Claim amount is not numeric", "claim_amount")
            else:
                if value <= 0:
                    report.add("error", "BAD_AMOUNT", "Claim amount must be positive", "claim_amount")
                if value > 10_000_000:
                    report.add(
                        "warning",
                        "AMOUNT_OUTLIER",
                        f"Claim amount {value:,.2f} exceeds the POC threshold",
                        "claim_amount",
                    )
                if currency is None:
                    report.add(
                        "warning",
                        "MISSING_CURRENCY",
                        "Claim amount has no ISO currency code",
                        "claim_amount",
                    )
                elif currency not in CURRENCY_CODES:
                    report.add(
                        "warning",
                        "BAD_CURRENCY",
                        f"Unrecognised currency '{currency}'",
                        "claim_amount",
                    )
                amount_digits = _digits(str(int(value)) if float(value).is_integer() else f"{value:.2f}")
                if amount_digits not in source_digits:
                    report.add(
                        "warning",
                        "UNGROUNDED_AMOUNT",
                        f"Claim amount {value:,.2f} does not appear in the source document",
                        "claim_amount",
                    )

        description = data.get("incident_description")
        if isinstance(description, str) and len(description.strip()) < 20:
            report.add(
                "warning",
                "SHORT_DESCRIPTION",
                "Incident description looks truncated",
                "incident_description",
            )

        docs = data.get("documents_provided")
        if docs is not None and not isinstance(docs, list):
            report.add(
                "warning",
                "BAD_DOC_LIST",
                "documents_provided should be an array",
                "documents_provided",
            )
        confidence = data.get("confidence")
        if confidence is not None:
            try:
                conf = float(confidence)
                if not 0.0 <= conf <= 1.0:
                    raise ValueError
                report.details["confidence"] = conf
                if conf < 0.6:
                    report.add(
                        "warning",
                        "LOW_CONFIDENCE",
                        f"Model self-reported low confidence ({conf:.2f})",
                    )
            except (TypeError, ValueError):
                report.add(
                    "warning",
                    "BAD_CONFIDENCE",
                    "confidence must be a number between 0 and 1",
                    "confidence",
                )

        report.details.update(
            {
                "fields_present": sum(
                    1 for f in CLAIM_FIELD_ORDER if data.get(f) not in (None, "", [], {})
                ),
                "fields_expected": len(CLAIM_FIELD_ORDER),
            }
        )
        return report.finalise()

    def validate_coverage(
        self, data: dict, citation_rows: list[dict]
    ) -> ValidationReport:
        report = ValidationReport(target="coverage")
        status = str(data.get("coverage_status", "")).strip().lower()
        if status not in COVERAGE_STATUSES:
            report.add(
                "error",
                "BAD_COVERAGE_STATUS",
                f"coverage_status must be one of {sorted(COVERAGE_STATUSES)}",
                "coverage_status",
            )

        citation_ids = {row.get("clause_id") for row in citation_rows if row.get("clause_id")}
        clauses = data.get("applicable_clauses")
        if not isinstance(clauses, list):
            report.add(
                "error",
                "BAD_CLAUSES",
                "applicable_clauses must be an array",
                "applicable_clauses",
            )
            clauses = []

        cited: list[str] = []
        for clause in clauses:
            if not isinstance(clause, dict):
                report.add("warning", "BAD_CLAUSE_ITEM", "Clause entry is not an object")
                continue
            clause_id = str(clause.get("clause_id", "")).strip()
            reason = str(clause.get("reason", "")).strip()
            if not clause_id:
                report.add("warning", "EMPTY_CLAUSE_ID", "Clause entry has no clause_id")
                continue
            cited.append(clause_id)
            if clause_id not in citation_ids:
                report.add(
                    "error",
                    "UNKNOWN_CLAUSE",
                    f"Clause {clause_id} was not in the retrieved policy context",
                    "applicable_clauses",
                )
            if len(reason) < 10:
                report.add(
                    "warning",
                    "WEAK_CLAUSE_REASON",
                    f"Clause {clause_id} has no meaningful justification",
                )

        if status in {"covered", "partially_covered"} and not cited:
            report.add(
                "error",
                "NO_CLAUSES",
                "A positive coverage position requires at least one policy clause",
                "applicable_clauses",
            )
        if status == "needs_review" and not data.get("missing_information"):
            report.add(
                "warning",
                "NO_MISSING_INFO",
                "needs_review should state what information is missing",
            )

        report.details["cited_clauses"] = cited
        return report.finalise()

    def validate_summary(
        self,
        text: str,
        reference_texts: list[str],
        claim_reference: str | None = None,
        min_words: int = 45,
        max_words: int = 160,
    ) -> ValidationReport:
        report = ValidationReport(target="summary")
        if not text or not text.strip():
            report.add("error", "EMPTY_SUMMARY", "Summary is empty")
            return report.finalise()

        words = re.findall(r"\b[\w'-]+\b", text)
        report.details["word_count"] = len(words)
        if len(words) < min_words:
            report.add(
                "warning",
                "SUMMARY_TOO_SHORT",
                f"Summary has {len(words)} words (expected >= {min_words})",
            )
        if len(words) > max_words:
            report.add(
                "warning",
                "SUMMARY_TOO_LONG",
                f"Summary has {len(words)} words (expected <= {max_words})",
            )

        lowered = text.casefold()
        for phrase in BANNED_PHRASES:
            if phrase in lowered:
                report.add(
                    "error",
                    "BANNED_PHRASE",
                    f"Summary contains boilerplate/filler: '{phrase}'",
                )

        refs_norm = " ".join(_norm(t) for t in reference_texts)
        refs_digits = _digits(refs_norm)
        ungrounded: list[str] = []
        for token in re.findall(r"\d[\d,]*(?:\.\d+)?", text):
            token_digits = _digits(token)
            if token_digits and token_digits not in refs_digits:
                ungrounded.append(token)
        if ungrounded:
            report.add(
                "warning",
                "UNGROUNDED_NUMBER",
                f"Numbers not present in the source/context: {ungrounded[:5]}",
            )

        if claim_reference and claim_reference.casefold() not in lowered:
            report.add(
                "warning",
                "MISSING_CLAIM_REF",
                f"Summary does not mention the claim reference {claim_reference}",
            )

        for label, pattern in PII_PATTERNS.items():
            if pattern.search(text):
                report.add(
                    "error",
                    "PII_IN_OUTPUT",
                    f"Summary contains {label} data - must be redacted",
                )

        return report.finalise()

    def redact(self, text: str) -> tuple[str, dict[str, int]]:
        return redact_pii(text)


def summarise_issues(reports: list[ValidationReport]) -> dict:
    return {
        "errors": sum(len(r.errors) for r in reports),
        "warnings": sum(len(r.warnings) for r in reports),
        "min_score": min((r.score for r in reports), default=1.0),
    }
