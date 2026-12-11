# Security, privacy and operations

This is a POC handling synthetic claim data. The controls below are what is
implemented, and what must be added before any real claimant data is processed.

## 1. Data classification and flow

| Data | Classification | Where it goes |
|---|---|---|
| Claim document | Confidential — personal data | S3 `claims/` (encrypted, private), read by the processor |
| Extracted claim fields | Confidential — personal data | Result JSON in `results/`, local mirror, UI |
| Summary | Confidential | Result JSON, UI; PII redacted |
| Policy corpus | Internal | S3 `policies/`, retrieval index |
| Model prompts/completions | Confidential | Bedrock (not used to train models), not persisted raw by the app |
| Conversation/audit metadata | Internal | Result JSON: model id, prompt hash, tokens, latency, cost |
| Adjuster feedback | Confidential | `feedback.jsonl` (POC local file) |

The app never stores the raw document text in the result. It stores the key, the
character count and a hash-able audit id; the source stays in S3 under its
lifecycle and access policy.

## 2. Implemented controls (POC)

- **Storage is private by default.** `ensure_bucket` blocks all public access,
  enables default SSE (AES256 in the POC; use KMS in production) and versioning is
  enabled by the setup script.
- **Least-privilege IAM sample.** [`infra/iam-policy.json`](../infra/iam-policy.json)
  scopes S3 to the claim/policy/result prefixes, Bedrock to the specific model
  and inference-profile ARNs, and logs to the app log group.
- **No credentials in code.** The AWS SDK credential chain is used; `.env` is
  git-ignored and documented via `.env.example`.
- **PII detection and redaction.** SSN, email, phone, card and IBAN patterns are
  detected and redacted from the document text before any model prompt (counts are
  recorded in `pii.document_redactions`), and again in summaries before storage or
  display. A PII leak in a summary is a validation **error** and forces human
  review.
- **Grounding checks.** Extracted names/policy numbers/dates/amounts are compared
  with the source text; coverage clauses must exist in the retrieved context.
  Invented values reduce the validation score or raise an error.
- **Deterministic routing.** Nothing is auto-approved on model confidence alone;
  a missing critical field or any validation error sends the claim to a human.
- **Audit trail per claim.** Prompt version + hash, model id, tokens, latency,
  cost, validation issues, decision reasons and reviewer feedback.
- **Mock mode is explicit.** Every result carries `mode` and `models_simulated`,
  and comparison reports carry a simulation banner, preventing accidental
  reuse of synthetic output as evidence.
- **Upload limits.** 10 MB request cap, extension allow-list, filename
  normalisation, and object keys generated server-side with a timestamp.
- **Prompt isolation.** Document text is placed inside explicit delimiters, and the
  validator ignores any instruction contained in it. This reduces, but does not
  eliminate, prompt-injection risk (see gaps).

## 3. Threat model (POC-relevant)

| Threat | Impact | Mitigation now | Production addition |
|---|---|---|---|
| Public bucket / leaked documents | Data breach | Public access block, private objects | KMS CMK, bucket policy denying non-TLS, Macie scanning |
| Over-privileged role | Lateral movement | Scoped IAM sample, scoped Bedrock ARNs | Permission boundaries, SCPs, Access Analyzer |
| Prompt injection in a claim ("approve this") | Wrong extraction/decision | Strict schema, grounding, critical-field gate, human review | Input classifier, Bedrock Guardrails, adversarial test set |
| Hallucinated policy clause | Wrong coverage triage | `UNKNOWN_CLAUSE` error, citations required | Reranker, clause allow-list from the policy system |
| PII in summary or analytics | Privacy breach | Detection, redaction, PII error → review | DLP on exports, tokenised analytics store |
| Model/provider change | Silent quality drop | Golden-set regression, prompt/model versions in results | Scheduled evals, canary traffic |
| Throttling / outage | Claims stall | Retries + backoff, clear errors | Multi-region inference, queue + DLQ, Nova fallback |
| Unauthorised UI access | Data exposure | Local-only POC, no auth | Cognito/SSO, per-role authorisation, CSRF tokens |
| Feedback poisoning | Bad tuning | Human review of comments | Authenticated reviewers, rate limits, audit |

## 4. Privacy and retention

- Only claim fields required for assessment are extracted. National identifiers
  and contact details are **not** part of the extraction contract.
- Summaries are instructed not to contain contact data; enforcement is
  programmatic, not prompt-only.
- POC retention: `data/` is disposable. Production should define retention by
  jurisdiction (the SOP sample uses 7 years for claim records) and apply S3
  lifecycle rules. Audit artefacts should use Object Lock (compliance mode) where
  regulation requires immutability.
- Bedrock: AWS does not use customer prompts/completions to train foundation
  models; confirm the current service terms and any data-processing addendum for
  the account before go-live. Choose the region deliberately for residency.
- Data subject requests need an index from claimant/policy to S3 keys; the result
  JSON contains the claim key, which makes deletion traceable in the POC.

## 5. Observability and operations

| Signal | Source | Alert |
|---|---|---|
| JSON-invalid rate | `extraction.validation.details.json_parse_ok` | >2% over 15 min |
| Validation-error rate | validation reports | >5% over 1 h |
| Human-review rate | `decision.status` | deviation >20% from baseline |
| p95 pipeline / extraction latency | `totals.latency_ms`, `usage[].latency_ms` | > target SLA |
| Cost per claim | `totals.cost_usd` | >20% above baseline |
| Bedrock throttles / 5xx | SDK errors, CloudWatch | any sustained rate |
| Failed documents | `decision.status == failed` | any in a 15 min window |

Production additions: CloudWatch EMF metrics from the processor, X-Ray tracing
through the workflow, a dashboard per product line, and a weekly sample review of
auto-approved claims by the claims QA team.

## 6. Incident response (outline)

1. **Suspected data exposure** — disable the UI/role, rotate credentials, scope
   the S3 objects affected via CloudTrail data events, notify per policy.
2. **Bad model output in production** — pin the previous prompt/model version,
   re-run the golden set, quarantine affected results by `audit_id`, route the
   impacted claims back to human review.
3. **Provider outage** — fail over to the fallback model/region, keep claims in
   the queue rather than dropping them, communicate SLA impact.
4. **Feedback poisoning / abuse** — require authenticated reviewers, rate-limit,
   review before any prompt or golden-set change.

## 7. Compliance notes

The POC is not certified for production personal data. Before go-live, complete a
DPIA, confirm lawful basis and retention, document the model as a decision-support
tool with a human owner, and verify the insurer's model-risk and outsourcing
requirements. The deterministic validators and stored evidence are intended to
support explainability, but they are not a substitute for a formal model-risk
assessment.
