# Architecture and design decisions

## 1. Goal

Automate the first pass of claim handling so adjusters spend their time on
judgement rather than re-keying data:

1. A claim document lands in Amazon S3.
2. Foundation models classify it, extract the claim fields and draft a summary.
3. The draft is grounded in the company's actual policy wording (RAG).
4. Deterministic guardrails decide whether the claim can go straight through or
   must be reviewed by a person.
5. Every artefact — prompt version, model id, tokens, cost, validation result —
   is stored for audit and model evaluation.

Out of scope for the POC: final coverage decisions, payments, fraud scoring,
document OCR for scanned images, and the production review UI.

## 2. Context diagram

```mermaid
flowchart LR
    A[Claimant / broker] -->|upload| S3[(Amazon S3<br/>claims/, uploads/)]
    S3 -->|event| WF[Processing workflow<br/>Step Functions + Lambda]
    WF -->|Converse API| BR[Amazon Bedrock]
    BR -->|completion + usage| WF
    P[(Policy corpus<br/>S3 policies/)] --> KB[Policy RAG<br/>chunks + clause ids]
    KB -->|top-k clauses + citations| WF
    WF --> V{Validation &<br/>guardrails}
    V -->|score >= 0.85<br/>no errors| AA[auto_approve]
    V -->|missing fields, errors, PII| HR[human_review]
    AA --> R[(results/ JSON)]
    HR --> R
    R --> UI[Adjuster UI / API]
    UI -->|rating + corrected summary| FB[(feedback JSONL)]
    FB --> EV[Evaluation harness<br/>golden set + regression]
    EV -->|promote or block| WF
```

Rendered version: [`architecture.svg`](architecture.svg). The offline POC
replaces Step Functions/Lambda with a Python process and S3 with a local folder,
but the component boundaries are the same.

## 3. Components and responsibilities

| Component | Responsibility | POC implementation | Production option |
|---|---|---|---|
| Document storage | Durable, encrypted, versioned claim and policy objects | S3 (`claim-documents-poc-<initials>`) | S3 + KMS CMK + Object Lock, lifecycle to Glacier |
| Ingestion | Authenticated upload, size/type validation | Flask upload → `uploads/` prefix | API Gateway + Cognito, pre-signed POST |
| Workflow | Orchestration, retries, idempotency, stage timing | `ClaimProcessor.process()` | Step Functions state machine, per-stage Lambda or ECS task |
| Document understanding | Classify product line / intent | Claude 3.5 Sonnet v2 | Same, plus Bedrock Data Automation / Textract for scans |
| Extraction | Schema-constrained field extraction | Claude 3.5 Haiku, JSON contract injected into prompt | Same, with Bedrock structured output / tool schema |
| Prompt management | Versioned, reviewable prompts with declared variables | `PromptTemplateManager` + JSON templates | Same, stored in S3/Parameter Store with CI review |
| Model invocation | One contract across models, retries, token/cost capture | `BedrockInvoker` (Converse API) + `MockInvoker` | Same + cross-region inference profiles, quotas, circuit breaker |
| Policy retrieval | Ground coverage in real wording, return citations | Heading-aware chunks, BM25 or Titan v2 embeddings | Bedrock Knowledge Bases + OpenSearch Serverless for large corpora |
| Validation | Treat model output as untrusted; enforce contract | `ContentValidator` | Same + Bedrock Guardrails for content safety |
| Decision | Deterministic routing policy | Score threshold + critical-field rules | Config-driven rules, delegated authority matrix |
| Persistence | Result JSON + audit trail | S3 `results/` + local mirror | S3 + DynamoDB index, Athena for analytics |
| Observability | Latency, cost, review rate, failures | Result payloads, `usage[]` | CloudWatch EMF metrics, X-Ray, alarms |
| Feedback | Capture corrections for evaluation | JSONL + `cli feedback` | EventBridge → SQS → labelling queue |

## 4. Request sequence

```mermaid
sequenceDiagram
    autonumber
    actor U as Claimant / adjuster
    participant S3 as Amazon S3
    participant WF as Workflow
    participant BR as Bedrock
    participant KB as Policy RAG
    participant V as Validators

    U->>S3: upload claim (.txt/.md/.pdf)
    S3->>WF: object-created event (claim key)
    WF->>BR: classify_document(document)
    BR-->>WF: doc_type + confidence
    WF->>BR: extract_claim_info(document, JSON contract)
    BR-->>WF: claim fields + token usage
    WF->>V: validate extraction against source
    V-->>WF: score + issues (missing/ungrounded)
    WF->>KB: retrieve(policy_type + incident description)
    KB-->>WF: top-k clauses with clause_id + source
    WF->>BR: assess_coverage(claim, clauses)
    BR-->>WF: coverage triage + cited clauses
    WF->>BR: summarize_claim(claim, coverage)
    BR-->>WF: narrative
    WF->>V: validate summary (numbers, PII, banned text)
    V-->>WF: report
    WF->>S3: results/<claim>.json (audit id, usage, scores)
    WF-->>U: decision + summary
```

## 5. Data contracts

**Extraction** (enforced by `app/schema.py`, injected into the prompt *and* used by
the validator so they cannot drift):

```json
{
  "claim_reference": "CLM-2026-0001",
  "claimant_name": "Maria Gonzalez",
  "policy_number": "POL-88421",
  "policy_type": "Personal Auto",
  "incident_date": "2026-02-14",
  "claim_amount": {"value": 4850.0, "currency": "USD"},
  "incident_description": "Rear-ended while stopped at a traffic light ...",
  "documents_provided": ["Police report ...", "Repair estimate ..."],
  "confidence": 0.94
}
```

**Result envelope** (abridged):

```json
{
  "audit_id": "clm-...",
  "created_at": "2026-...",
  "mode": "aws",
  "models_simulated": false,
  "document": {"key": "claims/...", "chars": 812, "truncated": false},
  "classification": {"doc_type": "auto_collision", "confidence": 0.95},
  "extraction": {"data": {}, "validation": {"ok": true, "score": 1.0, "issues": []}},
  "policy_context": {"retrieval": "bm25", "citations": [{"clause_id": "AUT-3.2"}]},
  "coverage": {"data": {}, "validation": {}},
  "summary": {"text": "...", "validation": {}},
  "decision": {"status": "auto_approve", "reasons": [], "review_triggers": []},
  "usage": [{"stage": "extraction", "model_id": "...", "input_tokens": 449, "cost_usd": 0.001}],
  "totals": {"latency_ms": 7421, "cost_usd": 0.0075}
}
```

## 6. Decision policy

| Condition | Effect |
|---|---|
| Extraction JSON unparseable or empty | `failed` → reprocess / fix document |
| Any **critical** field missing (claimant, policy number, incident date, amount) | `human_review` |
| Any validation **error** (bad date, ungrounded citation, PII in summary, banned phrase) | `human_review` |
| Any validator score < 0.85 | `human_review` |
| All checks pass | `auto_approve` (still an adjuster-owned queue item) |

Warnings (date not ISO-normalised, ungrounded name, optional field missing) do
not block but are stored, so they can be sampled and reviewed. The threshold is
a single constant in `ClaimProcessor._decide` and is mirrored in the claims SOP.

## 7. Failure handling

| Failure | Handling |
|---|---|
| Bedrock throttling / 5xx | Up to 3 retries with backoff inside `BedrockInvoker`; Step Functions adds stage-level retries |
| Model access not enabled / wrong region | `InvokerError` with an explicit remediation hint; `doctor --probe` catches it before a run |
| Model returns prose around JSON | Parser strips fences/prose, then requires a JSON object; failure is an error, not a guess |
| Hallucinated clause | `UNKNOWN_CLAUSE` error because the clause id is not in the retrieved context |
| Missing policy number | Critical-field rule → `human_review`; coverage triage returns `needs_review` |
| S3 unavailable | `StoreError` surfaces to the caller; the workflow retries and dead-letters |
| Document too large | Truncated to `CLAIM_MAX_DOC_CHARS` with an explicit warning in the result |
| PII in a summary | Validation error + redaction before storage/display |

## 8. Why these choices

| Decision | Rationale | Alternative rejected |
|---|---|---|
| S3 as system of record | Cheap, durable, event-driven, already the insurer's document lake; versioning + SSE | Storing documents in a database (costly, no lifecycle) |
| Bedrock, not self-hosted | No GPU operations, IAM-native, model choice per task, usage-based pricing | SageMaker endpoints (operational overhead for a POC) |
| Role-specific models | Sonnet only where reasoning matters; Haiku where the schema does the work | One model for everything (overpay or under-quality) |
| Converse API | Same request shape for Claude 3/3.5 and Nova, unified token usage | Legacy `invoke_model` text-completion bodies (Claude v2 only) |
| Deterministic validators, not an LLM judge | Cheap, explainable, testable, no second hallucination risk | "LLM-as-judge" for schema checks (adds cost and variance) |
| BM25 default, embeddings optional | Zero cost/latency offline, deterministic tests, strong keyword baseline on policy text | Vector-only RAG (extra embedding calls, cold-start indexing) |
| Product metadata filter | Auto claims cannot cite travel policy; drastically improves precision | Pure similarity search across all products |
| Critical-field gate | Mirrors how claims teams already triage; avoids silent auto-approval of incomplete submissions | Confidence-only threshold (model confidence is not calibrated) |
| Results as JSON in S3 | Auditable, replayable, easy to diff between prompt/model versions | Only a database row (loses the full evidence chain) |

## 9. Scale and cost

At ~2,300 input + ~500 output tokens per claim (POC documents), the selected
stack costs roughly **$0.0075 per claim** at list prices. 10,000 claims/month
is therefore on the order of **$75/month** in model spend, excluding S3,
Lambda and observability — small relative to adjuster time.

The pipeline is stateless per document, so scaling is horizontal: S3 events →
SQS → concurrency-limited Lambda/ECS workers. Bedrock on-demand quotas are the
main throttle; request quota increases or cross-region inference profiles
address spikes. Policy retrieval is cached per policy version because the clause
index changes only when wording changes.

## 10. Production hardening path

1. Replace the local process with Step Functions + Lambda (or ECS for large
   PDFs) and add SQS between S3 and the workflow.
2. Move prompts to S3/Parameter Store with signed versions and a CI gate.
3. Add Bedrock Guardrails (PII, denied topics) alongside the app-level
   validators; keep validators as the schema/grounding authority.
4. Put policies in Bedrock Knowledge Bases or OpenSearch if the corpus grows
   beyond a few hundred clauses.
5. Add CloudWatch dashboards and alarms on validation-failure rate, auto-approval
   rate, p95 latency and cost per claim.
6. Add Cognito/SSO to the review UI, per-adjuster audit, and Object Lock on the
   audit bucket.
7. Run the golden set on every prompt/model change; block promotion on any
   regression in critical-field accuracy or unsafe output.
