"""Bedrock model catalogue used for selection, costing and comparison.

Prices are approximate on-demand list prices (USD per 1K tokens) and are used
only for relative cost estimates inside the POC. Always re-check the current
Amazon Bedrock pricing page before committing to a production budget.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    label: str
    family: str
    roles: tuple[str, ...]
    input_usd_per_1k: float
    output_usd_per_1k: float
    context_tokens: int
    strengths: str
    caveats: str

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        return round(
            (input_tokens / 1000) * self.input_usd_per_1k
            + (output_tokens / 1000) * self.output_usd_per_1k,
            6,
        )

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "label": self.label,
            "family": self.family,
            "roles": list(self.roles),
            "input_usd_per_1k": self.input_usd_per_1k,
            "output_usd_per_1k": self.output_usd_per_1k,
            "context_tokens": self.context_tokens,
            "strengths": self.strengths,
            "caveats": self.caveats,
        }


MODEL_CATALOGUE: dict[str, ModelSpec] = {
    "us.anthropic.claude-3-5-sonnet-20241022-v2:0": ModelSpec(
        model_id="us.anthropic.claude-3-5-sonnet-20241022-v2:0",
        label="Claude 3.5 Sonnet v2",
        family="Anthropic Claude 3.5",
        roles=("understanding", "extraction"),
        input_usd_per_1k=0.003,
        output_usd_per_1k=0.015,
        context_tokens=200_000,
        strengths="Best document reasoning and layout understanding; strong JSON adherence.",
        caveats="Highest cost of the shortlisted models; slower than Haiku/Lite.",
    ),
    "us.anthropic.claude-3-5-haiku-20241022-v1:0": ModelSpec(
        model_id="us.anthropic.claude-3-5-haiku-20241022-v1:0",
        label="Claude 3.5 Haiku",
        family="Anthropic Claude 3.5",
        roles=("extraction", "summary"),
        input_usd_per_1k=0.0008,
        output_usd_per_1k=0.004,
        context_tokens=200_000,
        strengths="Near-Sonnet extraction quality at roughly a quarter of the price.",
        caveats="Needs cross-region inference profile (us. prefix) in most regions.",
    ),
    "anthropic.claude-3-haiku-20240307-v1:0": ModelSpec(
        model_id="anthropic.claude-3-haiku-20240307-v1:0",
        label="Claude 3 Haiku",
        family="Anthropic Claude 3",
        roles=("summary", "extraction"),
        input_usd_per_1k=0.00025,
        output_usd_per_1k=0.00125,
        context_tokens=200_000,
        strengths="Cheapest Claude tier, low latency, good for short summaries.",
        caveats="Occasionally paraphrases instead of copying values verbatim.",
    ),
    "amazon.nova-pro-v1:0": ModelSpec(
        model_id="amazon.nova-pro-v1:0",
        label="Amazon Nova Pro",
        family="Amazon Nova",
        roles=("understanding", "extraction"),
        input_usd_per_1k=0.0008,
        output_usd_per_1k=0.0032,
        context_tokens=300_000,
        strengths="Strong multimodal reasoning, native AWS billing and guardrails.",
        caveats="JSON fidelity slightly behind Claude 3.5 on free-form forms.",
    ),
    "amazon.nova-lite-v1:0": ModelSpec(
        model_id="amazon.nova-lite-v1:0",
        label="Amazon Nova Lite",
        family="Amazon Nova",
        roles=("summary", "classification"),
        input_usd_per_1k=0.00006,
        output_usd_per_1k=0.00024,
        context_tokens=300_000,
        strengths="Very low cost and fast; ideal for classification and drafting.",
        caveats="May omit optional fields; not suited to complex layouts.",
    ),
    "amazon.titan-embed-text-v2:0": ModelSpec(
        model_id="amazon.titan-embed-text-v2:0",
        label="Titan Text Embeddings v2",
        family="Amazon Titan",
        roles=("embedding",),
        input_usd_per_1k=0.00002,
        output_usd_per_1k=0.0,
        context_tokens=8_192,
        strengths="Cheap multilingual embeddings for policy knowledge-base search.",
        caveats="Fixed 512/1024 dimensions; not a generative model.",
    ),
}


def get_spec(model_id: str) -> ModelSpec:
    """Return the catalogue entry, or a neutral placeholder for unknown IDs."""

    if model_id in MODEL_CATALOGUE:
        return MODEL_CATALOGUE[model_id]
    short = model_id.split(".", 1)[1] if model_id.startswith(("us.", "eu.", "apac.")) else model_id
    if short in MODEL_CATALOGUE:
        return MODEL_CATALOGUE[short]
    return ModelSpec(
        model_id=model_id,
        label=model_id,
        family="unknown",
        roles=(),
        input_usd_per_1k=0.001,
        output_usd_per_1k=0.003,
        context_tokens=0,
        strengths="Not in the local catalogue.",
        caveats="Cost figures are placeholders.",
    )


def models_for_role(role: str) -> list[ModelSpec]:
    return [s for s in MODEL_CATALOGUE.values() if role in s.roles]
