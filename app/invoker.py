"""Model invocation layer.

A single ``invoke()`` contract hides the differences between the Bedrock
Converse API, legacy text-completion models and the deterministic offline mock.
Every call returns a ``Completion`` with tokens, latency, estimated cost and a
``simulated`` flag for auditability.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

from .config import Settings
from .models import get_spec

log = logging.getLogger(__name__)

LEGACY_MODELS = ("anthropic.claude-v2", "anthropic.claude-instant", "anthropic.claude-v1")


class InvokerError(RuntimeError):
    """Raised when a model call cannot be completed."""


@dataclass
class Completion:
    text: str
    model_id: str
    latency_ms: float
    input_tokens: int
    output_tokens: int
    stop_reason: str = "end_turn"
    simulated: bool = False
    meta: dict = field(default_factory=dict)

    @property
    def cost_usd(self) -> float:
        spec = get_spec(self.model_id)
        return spec.estimate_cost(self.input_tokens, self.output_tokens)

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "model_label": get_spec(self.model_id).label,
            "latency_ms": round(self.latency_ms, 1),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "stop_reason": self.stop_reason,
            "simulated": self.simulated,
        }


class BedrockInvoker:
    """Real Amazon Bedrock client using the Converse API."""

    simulated = False

    def __init__(self, region: str, client=None):
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise InvokerError("boto3 is required for the AWS backend") from exc
        self.region = region
        self._client = client or boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(
                retries={"max_attempts": 3, "mode": "standard"},
                read_timeout=120,
                connect_timeout=10,
            ),
        )

    def invoke(
        self,
        prompt: str,
        *,
        model_id: str,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1000,
        task: str | None = None,
    ) -> Completion:
        if any(legacy in model_id for legacy in LEGACY_MODELS):
            return self._invoke_legacy(prompt, model_id, temperature, max_tokens)
        return self._invoke_converse(
            prompt, model_id, system, temperature, max_tokens
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vectors.append(self._embed_one(text))
        return vectors

    def _invoke_converse(
        self,
        prompt: str,
        model_id: str,
        system: str | None,
        temperature: float,
        max_tokens: int,
    ) -> Completion:
        from botocore.exceptions import BotoCoreError, ClientError

        request: dict = {
            "modelId": model_id,
            "messages": [{"role": "user", "content": [{"text": prompt}]}],
            "inferenceConfig": {
                "temperature": max(0.0, min(1.0, temperature)),
                "maxTokens": max_tokens,
            },
        }
        if system:
            request["system"] = [{"text": system}]

        start = time.perf_counter()
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self._client.converse(**request)
                latency = (time.perf_counter() - start) * 1000
                blocks = response.get("output", {}).get("message", {}).get("content", [])
                text = "".join(block.get("text", "") for block in blocks).strip()
                usage = response.get("usage", {}) or {}
                return Completion(
                    text=text,
                    model_id=model_id,
                    latency_ms=round(latency, 1),
                    input_tokens=int(usage.get("inputTokens", 0)),
                    output_tokens=int(usage.get("outputTokens", 0)),
                    stop_reason=response.get("stopReason", "end_turn"),
                )
            except (ClientError, BotoCoreError) as exc:
                last_error = exc
                code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
                if code in {"ThrottlingException", "TooManyRequestsException", "ServiceUnavailableException"}:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise self._translate_error(exc, model_id) from exc
        raise self._translate_error(last_error, model_id)

    def _invoke_legacy(
        self, prompt: str, model_id: str, temperature: float, max_tokens: int
    ) -> Completion:
        """Keeps the classic Claude v2 code path working (course sample)."""

        from botocore.exceptions import ClientError

        body = json.dumps(
            {
                "prompt": f"\n\nHuman: {prompt}\n\nAssistant:",
                "temperature": temperature,
                "max_tokens_to_sample": max_tokens,
            }
        )
        start = time.perf_counter()
        try:
            response = self._client.invoke_model(modelId=model_id, body=body)
        except ClientError as exc:
            raise self._translate_error(exc, model_id) from exc
        latency = (time.perf_counter() - start) * 1000
        payload = json.loads(response["body"].read())
        completion = str(payload.get("completion", "")).strip()
        return Completion(
            text=completion,
            model_id=model_id,
            latency_ms=round(latency, 1),
            input_tokens=max(1, len(prompt) // 4),
            output_tokens=max(1, len(completion) // 4),
            stop_reason=payload.get("stop_reason", "stop_sequence"),
        )

    def _embed_one(self, text: str) -> list[float]:
        from botocore.exceptions import ClientError

        try:
            response = self._client.invoke_model(
                modelId="amazon.titan-embed-text-v2:0",
                body=json.dumps(
                    {"inputText": text[:8000], "dimensions": 512, "normalize": True}
                ),
            )
            return json.loads(response["body"].read())["embedding"]
        except ClientError as exc:
            raise self._translate_error(exc, "amazon.titan-embed-text-v2:0") from exc

    @staticmethod
    def _translate_error(exc: Exception | None, model_id: str) -> InvokerError:
        if exc is None:
            return InvokerError(f"Unknown failure invoking {model_id}")
        response = getattr(exc, "response", {}) or {}
        code = response.get("Error", {}).get("Code", "Unknown")
        message = response.get("Error", {}).get("Message", str(exc))
        hint = ""
        if code in {"AccessDeniedException", "ResourceNotFoundException", "ValidationException"}:
            hint = (
                " - check that model access for "
                f"'{model_id}' is enabled in the Bedrock console and that the "
                "region/role allows bedrock:InvokeModel."
            )
        elif code in {"ThrottlingException", "TooManyRequestsException"}:
            hint = " - request rate exceeded; retry with backoff."
        return InvokerError(f"Bedrock error [{code}] {message}{hint}")


def make_invoker(settings: Settings, mode: str):
    """Return the real invoker on AWS and the mock invoker for local mode."""

    if mode == "aws" and not settings.use_mock_models:
        return BedrockInvoker(settings.region)
    from .mock_engine import MockInvoker

    return MockInvoker(settings.region)


def probe_model(invoker, model_id: str, max_tokens: int = 16) -> dict:
    """Cheap connectivity/access check used by ``doctor`` and ``--live``."""

    try:
        completion = invoker.invoke(
            "Reply with the single word: OK",
            model_id=model_id,
            temperature=0.0,
            max_tokens=max_tokens,
            task="generic",
        )
        return {"model_id": model_id, "ok": True, "sample": completion.text[:40]}
    except Exception as exc:
        return {"model_id": model_id, "ok": False, "error": str(exc)}
