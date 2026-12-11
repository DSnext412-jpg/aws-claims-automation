# Findings and recommendations

## 1. What was run

| Item | Value |
|---|---|
| Date | 2026-12-10 |
| Environment | Windows, Python 3.12.10, no AWS credentials or AWS CLI available |
| Backend | `local` (Amazon S3 replaced by a local store, Bedrock by the deterministic mock) |
| Claims | 3 sample submissions: auto collision, property water damage, travel medical |
| Models compared | Claude 3.5 Sonnet v2, Claude 3.5 Haiku, Claude 3 Haiku, Nova Pro, Nova Lite |
| Automated tests | 47 passed |
| Reports | `data/results/model_comparison.md`, `.json`, `.csv`, `evaluation_report.html` |

**Important:** because this environment had no AWS account, the comparison below
is produced by the mock engine and is labelled `simulated: true` in every artefact.
It validates the harness, the pipeline and the guardrails — it is **not** evidence
of live model quality. The exact command to replace it with real measurements is:

```powershell
python -m app.cli evaluate --backend aws --live
```

## 2. Results (simulated)

| Model | JSON valid | Field accuracy | Critical fields | Decision match | Avg validation | Extraction latency | Cost / claim |
|---|---|---|---|---|---|---|---|
| Claude 3.5 Sonnet v2 | 100% | 100% | 100% | 100% | 0.90 | 3060 ms* | $0.01100 |
| Claude 3.5 Haiku | 100% | 100% | 100% | 100% | 0.90 | 1201 ms* | $0.00700 |
| Claude 3 Haiku | 100% | 100% | 100% | 100% | 0.85 | 870 ms* | $0.00700 |
| Amazon Nova Pro | 100% | 100% | 100% | 100% | 0.90 | 1453 ms* | $0.00700 |
| Amazon Nova Lite | 100% | 76% | 100% | 100% | 0.85 | 537 ms* | $0.00600 |

\* simulated latency. Cost is the full pipeline cost when that row's model is used
for extraction; the other stages keep their role models. Prices are Bedrock list
prices and token counts are mock estimates (`chars/4`).

### Per-document outcome

| Claim | Expected | Decision | Notes |
|---|---|---|---|
| CLM-2026-0001 auto collision | auto_approve | auto_approve | 7/7 fields, AUT-3.2 (collision, USD 500 deductible) retrieved and cited |
| CLM-2026-0002 property water damage | human_review | human_review | Policy number absent → critical-field gate, extraction score 0.65–0.70 |
| CLM-2026-0003 travel medical | auto_approve | auto_approve | `12/03/2026` → `2026-03-12`, EUR 2,150.75 normalised, only TRV clauses cited |

## 3. Observations

### Pipeline and guardrails

- **The critical-field gate works.** The property claim has a complete narrative
  and a plausible amount, but no policy number. Every model configuration routed
  it to `human_review` with the reason `Missing critical fields: policy_number`,
  and coverage correctly fell back to `needs_review`. Without the gate, a
  confidence-only rule could have auto-approved a claim that cannot be matched to
  a policy.
- **Normalisation matters more than the model choice for dates and money.**
  The travel claim's `12/03/2026` was resolved to `2026-03-12` and EUR 2,150.75 to
  `{value: 2150.75, currency: EUR}`; the USD amount was grounded against
  `USD 4,850.00` even though the summary formats it as `4,850.00`.
- **Strict validation makes weaker extraction visible.** The Claude 3 Haiku
  profile emits `dd/mm/yyyy`, which is semantically correct but costs a
  `DATE_FORMAT` warning and pulls its average validation score down to 0.85
  (versus 0.90 for Sonnet and 3.5 Haiku). The Nova Lite profile drops
  `policy_type` and truncates descriptions, which is why field accuracy falls to
  76% even though its validation average is 0.85. Both are exactly the behaviours
  the guardrails are designed to surface instead of silently accepting.
- **Grounded citations are enforceable.** The coverage validator rejects any
  clause id that is not present in the retrieved context (`UNKNOWN_CLAUSE` is an
  error, not a warning). Restricting retrieval by product line means an auto claim
  can no longer cite the travel policy — a real bug found during development when
  a pure BM25 query returned `TRV-3.1` for a collision claim.
- **Direct identifiers never reach the model or the stored summary.** SSN, phone,
  card, IBAN and email patterns in the travel claim are detected and redacted from
  the document text before any prompt is built (`document_redactions`), and
  summaries are redacted again before storage; any PII that leaks into a summary
  is a validation error that forces review. Names and dates of birth are still
  visible to the model because the extraction contract needs the claimant name —
  redaction is deliberately limited to identifiers the claim schema never uses.

### Retrieval

- Heading-aware chunking produced **39 clause chunks from 4 policy files**, each
  with a stable `clause_id` (`AUT-3.2`, `PRP-2.4`, `TRV-2.1`) and a source anchor.
- BM25 with a product filter put the expected clause first for all three claims:
  collision (AUT-3.2), escape of water (PRP-2.4), emergency medical (TRV-2.1).
- The coverage prompt is the largest cost driver (~$0.0046 of $0.0075 per claim)
  because it carries four clauses. The second retrieved clause is sometimes a
  tangential liability/deductible clause — acceptable for triage, but a reranker
  or a stricter top-2 would improve precision.

### Cost

- Selected stack: **≈$0.0075 per claim** (≈$75 per 10,000 claims/month) at list
  prices.
- Coverage triage on Sonnet accounts for ~61% of that; classification ~19%.
- Two safe optimisations to A/B live: classify with Nova Lite/Haiku, and move
  coverage to Claude 3.5 Haiku once the golden set is larger.
- Even a "Sonnet everywhere" policy is under $300/month for 10,000 claims, so
  quality and review load dominate the business case at this scale.

## 4. What is real vs simulated

| Real in this run | Simulated |
|---|---|
| S3-style storage contract, keys, persistence of result JSON | Amazon S3 itself |
| Prompt rendering, variable validation, prompt hashing | Model reasoning |
| JSON parsing, field/date/amount normalisation, grounding, citation and PII checks | Model token counts (estimated `chars/4`) |
| Policy chunking, BM25, product filtering, citations | Latency |
| Decision policy, audit fields, cost arithmetic from list prices | Extraction quality (mock profiles) |
| Flask UI, upload, feedback persistence | Model-specific failure modes |

## 5. Hypotheses to test with live Bedrock

These are predictions, not findings:

1. Claude 3.5 Haiku will match Sonnet on extraction for well-structured forms and
   lose a few points on free-form/letter-style submissions.
2. The `us.` cross-region inference profile will add 50–200 ms but improve
   availability at peak.
3. Nova Lite will be adequate for classification but will drop optional fields
   more often than Haiku, increasing review rate.
4. Live token counts will be 1.5–2.5× the `chars/4` estimate for prompts with a
   large JSON schema and policy context, raising cost per claim toward $0.010–0.015.
5. Real outputs will occasionally fence JSON or add prose despite instructions;
   the parser already handles both, and the fencing rate should be measured per
   model.

## 6. Recommendations

### Model mix

- **Keep** Claude 3.5 Sonnet v2 for document understanding and coverage triage.
- **Keep** Claude 3.5 Haiku for extraction.
- **Keep** Claude 3 Haiku for summary; it is cheap and the summary is constrained
  by validated facts.
- **Trial** Nova Lite for classification (est. −$0.0014/claim) and Nova Pro as a
  fallback when Claude quota is tight.
- **Do not** use a single model for all stages; the cost/quality trade is
  measurable and stage-specific.

### Guardrails and process

- Keep the 0.85 auto-approval threshold until at least 50 live claims have been
  reviewed; then tune per product line rather than globally.
- Treat all routing warnings as a sampling queue, not just errors: ungrounded
  names and non-ISO dates are leading indicators of upstream form quality.
- Add a prompt-injection check for document text that contains instructions, and
  a red-team set of adversarial claims.
- Grow the golden set from adjuster corrections (the feedback form already stores
  the corrected summary) and re-baseline before every prompt/model change.
- Add Bedrock Guardrails in production, but keep the deterministic validators as
  the schema/grounding authority.

### Operations

- Move the POC pipeline to Step Functions + Lambda/SQS for retries, concurrency
  and dead-letter handling.
- Alarm on: validation-error rate, review rate, JSON-invalid rate, p95 latency,
  cost per claim, and Bedrock throttles.
- Use KMS CMKs, VPC endpoints, CloudTrail data events, and Object Lock on the
  audit bucket before handling real claimant data.

## 7. Conclusion

The POC demonstrates the intended architecture end to end: documents from object
storage, role-specific Bedrock models, policy-grounded RAG, deterministic
guardrails, an auditable decision, and a feedback/evaluation loop. The strongest
result is not any accuracy number — it is that **incomplete, ungrounded or
PII-bearing output cannot pass silently**. The next step is a live run on AWS with
a larger golden set, which will turn the simulated table above into a real
model-selection decision.
