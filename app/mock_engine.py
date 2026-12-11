"""Deterministic offline stand-ins for Bedrock.

This is what lets the POC be exercised (tests, CI, demos, this evaluation run)
without AWS credentials. It is *not* a model: extraction is regex-based, the
summary is templated, and per-model "quality" profiles are synthetic. Every
result produced in this mode is flagged ``mode: "local"`` and
``simulated: true`` so it can never be mistaken for live model output.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, field

from .schema import DOC_TYPES
from .validator import parse_amount, parse_date

TASK_MARKERS = (
    ("classify the claim document", "classification"),
    ("extract the claim fields", "extraction"),
    ("assess whether this claim", "coverage"),
    ("write a concise claim summary", "summary"),
)


@dataclass(frozen=True)
class MockProfile:
    quality: float
    latency_base_ms: int
    quirks: tuple[str, ...] = ()


MOCK_PROFILES: dict[str, MockProfile] = {
    "us.anthropic.claude-3-5-sonnet-20241022-v2:0": MockProfile(0.98, 2600),
    "us.anthropic.claude-3-5-haiku-20241022-v1:0": MockProfile(0.95, 950),
    "anthropic.claude-3-haiku-20240307-v1:0": MockProfile(0.90, 620, ("date_dmy",)),
    "amazon.nova-pro-v1:0": MockProfile(0.94, 1300, ("fence",)),
    "amazon.nova-lite-v1:0": MockProfile(
        0.84, 400, ("fence", "drop_policy_type", "truncate_description")
    ),
}
DEFAULT_PROFILE = MockProfile(0.92, 900)


def profile_for(model_id: str) -> MockProfile:
    if model_id in MOCK_PROFILES:
        return MOCK_PROFILES[model_id]
    short = model_id.split(".", 1)[1] if model_id.startswith(("us.", "eu.", "apac.")) else model_id
    return MOCK_PROFILES.get(short, DEFAULT_PROFILE)


def _seed(model_id: str, text: str) -> random.Random:
    digest = hashlib.sha256(f"{model_id}|{text[:400]}".encode("utf-8")).hexdigest()
    return random.Random(int(digest[:12], 16))


def infer_task(prompt: str) -> str:
    lowered = prompt.casefold()
    for marker, task in TASK_MARKERS:
        if marker in lowered:
            return task
    return "generic"


FIELD_PATTERNS = {
    "claim_reference": r"(?im)^\s*(?:claim reference|claim id|reference(?: number)?|claim no\.?)\s*:\s*([A-Za-z0-9-]+)",
    "claimant_name": r"(?im)^\s*(?:claimant|insured|patient|policyholder|member)\s*:\s*([^\n]+)",
    "policy_number": r"(?im)^\s*policy (?:number|no\.?)\s*:\s*([A-Za-z0-9-]+)",
    "policy_type": r"(?im)^\s*policy type\s*:\s*([^\n]+)",
    "incident_date": r"(?im)^\s*(?:incident date|date of (?:loss|incident)|loss date|treatment date|event date)\s*:\s*([^\n]+)",
    "claimed_amount": r"(?im)^\s*(?:claim amount|amount claimed|total claimed|claim value)\s*:\s*([^\n]+)",
    "deductible": r"(?im)^\s*deductible\s*:\s*([^\n]+)",
}

DESCRIPTION_RE = re.compile(
    r"(?im)^[ \t]*(?:incident description|description of incident|incident summary)"
    r"[ \t]*:?[ \t]*\n+([\s\S]+?)(?:\n[ \t]*\n|\Z)"
)
DOCS_RE = re.compile(
    r"(?im)^[ \t]*documents provided[ \t]*:?[ \t]*\n+"
    r"((?:[ \t]*[-*\u2022][^\n]*\n?)+)"
)


def _document_section(prompt: str) -> str:
    match = re.search(r"<<<\s*\n?([\s\S]*?)\n?>>>", prompt)
    return match.group(1) if match else prompt


def _first(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1).strip() if match else None


def rule_extract(document_text: str) -> dict:
    data: dict = {}
    for field_name, pattern in FIELD_PATTERNS.items():
        value = _first(pattern, document_text)
        if field_name == "claimed_amount" and value:
            number, currency = parse_amount(value)
            data["claim_amount"] = (
                {"value": number, "currency": currency or "USD"}
                if number is not None
                else None
            )
            continue
        if field_name == "deductible":
            continue
        data[field_name] = value

    description = DESCRIPTION_RE.search(document_text)
    if description:
        data["incident_description"] = re.sub(r"\s+", " ", description.group(1)).strip()

    docs_block = DOCS_RE.search(document_text)
    if docs_block:
        docs = [
            re.sub(r"^\s*[-*\u2022]\s*", "", line).strip()
            for line in docs_block.group(1).splitlines()
            if line.strip()
        ]
        data["documents_provided"] = [d for d in docs if d]
    else:
        data["documents_provided"] = []

    if isinstance(data.get("incident_date"), str):
        parsed = parse_date(data["incident_date"])
        if parsed:
            data["incident_date"] = parsed.isoformat()

    return data


def _apply_quirks(data: dict, quirks: tuple[str, ...], rng: random.Random) -> dict:
    out = dict(data)
    if "drop_policy_type" in quirks:
        out["policy_type"] = None
    if "truncate_description" in quirks and out.get("incident_description"):
        out["incident_description"] = out["incident_description"][:70].rstrip() + "..."
    if "date_dmy" in quirks and isinstance(out.get("incident_date"), str):
        try:
            out["incident_date"] = parse_date(out["incident_date"]).strftime("%d/%m/%Y")
        except (AttributeError, ValueError):
            pass
    return out


def _confidence(profile: MockProfile, rng: random.Random) -> float:
    return round(min(0.99, max(0.5, profile.quality - 0.02 + rng.uniform(-0.03, 0.03))), 2)


def simulate_extraction(prompt: str, profile: MockProfile, rng: random.Random) -> str:
    document = _document_section(prompt)
    data = rule_extract(document)
    data = _apply_quirks(data, profile.quirks, rng)
    data["confidence"] = _confidence(profile, rng)
    text = json.dumps(data, indent=2, ensure_ascii=False)
    if "fence" in profile.quirks:
        text = f"```json\n{text}\n```"
    return text


def simulate_classification(document: str, profile: MockProfile, rng: random.Random) -> str:
    lowered = document.casefold()

    def mentions(*words: str) -> bool:
        return any(re.search(rf"\b{re.escape(w)}\b", lowered) for w in words)

    if mentions("auto", "collision", "vehicle", "rear-ended", "bumper", "car"):
        doc_type = "auto_collision"
    elif mentions("homeowners", "home", "property", "pipe", "roof", "flood"):
        doc_type = "property_damage"
    elif mentions("travel", "medical", "hospital", "appendicitis", "flight", "patient"):
        doc_type = "travel_medical"
    elif "other" in DOC_TYPES:
        doc_type = "other"
    else:
        doc_type = DOC_TYPES[0]
    payload = {
        "doc_type": doc_type,
        "confidence": _confidence(profile, rng),
        "rationale": "Matched the policy type and incident narrative.",
    }
    return json.dumps(payload, indent=2)


CITATION_RE = re.compile(
    r"^\[(\d+)\]\s+(\S+)\s+[\u2014-]\s+(.+?)\s+\(source:\s*([^,]+),\s*score\s+([\d.]+)\)",
    re.MULTILINE,
)


def _parse_citations(prompt: str) -> list[dict]:
    return [
        {
            "clause_id": m.group(2),
            "title": m.group(3).strip(),
            "source": m.group(4).strip(),
            "score": float(m.group(5)),
        }
        for m in CITATION_RE.finditer(prompt)
        if m.group(2) not in {"POLICY"}
    ]


def _first_sentence_with(text: str, needle: str, limit: int = 220) -> str | None:
    """Find prose containing ``needle``, skipping citation header lines."""

    for line in text.splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("[") or " (source:" in cleaned:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", cleaned):
            if needle in sentence.casefold():
                return sentence.strip()[:limit]
    return None


def simulate_coverage(prompt: str, profile: MockProfile, rng: random.Random) -> str:
    citations = _parse_citations(prompt)
    lowered = prompt.casefold()
    missing: list[str] = []
    match = re.search(r'"policy_number"\s*:\s*null', prompt)
    if match:
        missing.append("Policy number is not present on the submission")
    if '"claimant_name": null' in prompt:
        missing.append("Claimant name is missing")

    status = "covered"
    if not citations:
        status = "needs_review"
        missing.append("No matching policy clause was retrieved")
    elif '"policy_number": null' in prompt:
        status = "needs_review"
    elif "flood" in lowered and any("flood" in c["title"].casefold() for c in citations):
        status = "not_covered"
    elif "appendicitis" in lowered and (
        "pre-authorisation" in lowered or "pre-authorization" in lowered
    ):
        status = "partially_covered"

    usable = [c for c in citations if "exclusion" not in c["title"].casefold()]
    clauses = [
        {
            "clause_id": c["clause_id"],
            "title": c["title"],
            "reason": f"{c['title']} is the closest matching clause for this incident.",
        }
        for c in (usable or citations)[:2]
    ]
    if status == "not_covered" and clauses:
        clauses = clauses[:1]

    deductible = None
    if "deductible" in lowered:
        deductible = _first_sentence_with(prompt, "deductible")

    payload = {
        "coverage_status": status,
        "applicable_clauses": clauses,
        "deductible_note": deductible,
        "missing_information": missing,
        "recommended_action": (
            "Assign to a claims adjuster to confirm coverage and request outstanding documents."
            if status != "covered"
            else "Assign to a claims adjuster for damage assessment and settlement review."
        ),
        "confidence": _confidence(profile, rng),
    }
    return json.dumps(payload, indent=2)


def _section(prompt: str, start: str, end: str) -> str:
    match = re.search(
        re.escape(start) + r"\s*\n([\s\S]*?)\n\s*" + re.escape(end), prompt
    )
    return match.group(1) if match else ""


def simulate_summary(prompt: str, profile: MockProfile, rng: random.Random) -> str:
    extraction_raw = _section(prompt, "EXTRACTED CLAIM DATA (validated):", "COVERAGE TRIAGE:")
    coverage_raw = _section(prompt, "COVERAGE TRIAGE:", "POLICY EXTRACTS:")
    try:
        data = json.loads(extraction_raw)
    except json.JSONDecodeError:
        data = rule_extract(_document_section(prompt))
    try:
        coverage = json.loads(coverage_raw)
    except json.JSONDecodeError:
        coverage = {}

    name = data.get("claimant_name") or "The claimant"
    ref = data.get("claim_reference") or "the claim"
    when = data.get("incident_date") or "an unrecorded date"
    amount = data.get("claim_amount") or {}
    if isinstance(amount, dict) and amount.get("value") is not None:
        amount_text = f"{amount.get('currency') or 'USD'} {float(amount['value']):,.2f}"
    else:
        amount_text = "an unstated amount"
    description = re.sub(r"\s+", " ", str(data.get("incident_description") or "")).strip()
    description = description.rstrip(".")
    first_sentence = description.split(". ")[0] if description else "an incident described in the submission"
    status = str(coverage.get("coverage_status") or "needs_review")
    status_text = {
        "covered": "covered",
        "partially_covered": "partially covered",
        "not_covered": "not covered",
        "needs_review": "in need of review",
    }.get(status, "in need of review")
    clause = (coverage.get("applicable_clauses") or [{}])[0]
    clause_text = (
        f"under {clause.get('clause_id')} ({clause.get('title')})"
        if clause.get("clause_id")
        else "with no clause conclusively identified"
    )
    action = coverage.get("recommended_action") or "Assign the claim to an adjuster for review."

    paragraphs = [
        f"{name} submitted claim {ref} on {when}, seeking {amount_text} following "
        f'an incident described as "{first_sentence}". '
        f"The submission listed {len(data.get('documents_provided') or [])} "
        f"supporting items.",
        f"Coverage triage indicates the claim is {status_text} {clause_text}. "
        f"{'A deductible applies per the policy schedule. ' if coverage.get('deductible_note') else ''}"
        f"This is a triage indication only and not a final coverage decision.",
        f"Next action: {action}",
    ]
    return "\n\n".join(paragraphs)


class MockEmbedder:
    """Hashed bag-of-words embedding - deterministic and dependency free."""

    def __init__(self, dimensions: int = 384):
        self.dimensions = dimensions

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in re.findall(r"[a-z0-9]+", text.casefold()):
            digest = hashlib.md5(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = sum(v * v for v in vector) ** 0.5
        return [v / norm for v in vector] if norm else vector


class MockInvoker:
    """Drop-in replacement for :class:`app.invoker.BedrockInvoker`."""

    simulated = True

    def __init__(self, region: str = "local"):
        self.region = region

    def embed(self, texts: list[str]) -> list[list[float]]:
        return MockEmbedder()(texts)

    def invoke(
        self,
        prompt: str,
        *,
        model_id: str,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1000,
        task: str | None = None,
    ):
        from .invoker import Completion

        task = task or infer_task(prompt)
        profile = profile_for(model_id)
        rng = _seed(model_id, prompt)

        if task == "extraction":
            text = simulate_extraction(prompt, profile, rng)
        elif task == "classification":
            text = simulate_classification(_document_section(prompt), profile, rng)
        elif task == "coverage":
            text = simulate_coverage(prompt, profile, rng)
        elif task == "summary":
            text = simulate_summary(prompt, profile, rng)
        else:
            text = "Simulated response."

        latency = profile.latency_base_ms * (0.9 + rng.random() * 0.25)
        latency += len(text) / 4 * 1.2
        return Completion(
            text=text,
            model_id=model_id,
            latency_ms=round(latency, 1),
            input_tokens=max(1, len(prompt) // 4),
            output_tokens=max(1, len(text) // 4),
            stop_reason="end_turn",
            simulated=True,
            meta={"profile_quality": profile.quality, "quirks": list(profile.quirks)},
        )
