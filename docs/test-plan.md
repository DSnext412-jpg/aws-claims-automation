# Test plan, metrics and acceptance criteria

## 1. Scope

In scope: document storage, classification, extraction, validation, policy
retrieval, coverage triage, summary generation, decision routing, result
persistence, web UI, feedback capture and the evaluation harness.

Out of scope (POC): payment execution, final coverage adjudication, fraud
scoring, scanned-image OCR, load/performance testing at production volume.

## 2. Test levels

| Level | What it proves | Where | Count |
|---|---|---|---|
| Unit | Prompt rendering, JSON parsing, field/grounding/PII rules, chunking, BM25, storage, scoring | `tests/test_prompts.py`, `test_validator.py`, `test_rag.py`, `test_storage.py` | 30 |
| Integration | The whole pipeline runs against a seeded local store; decisions, citations, usage and persistence are correct | `tests/test_pipeline.py` | 7 |
| Evaluation | Golden-label scoring, report generation, simulated-mode labelling | `tests/test_evaluation.py` | 3 |
| Web | Upload, sample processing, feedback persistence, error handling, health | `tests/test_web.py` | 7 |
| Human review | Whether the summary and coverage triage are usable by an adjuster | Manual, `data/results/evaluation_report.html` + feedback log | per release |

Run everything:

```powershell
python -m pytest                 # 47 tests
python run_poc.py --backend local
```

Offline results are deterministic: the mock engine seeds its "randomness" from
`sha256(model_id + prompt)` and does not sleep, so consecutive runs produce the
same scores and costs.

## 3. Test fixtures

| Fixture | Purpose | Covers |
|---|---|---|
| `CLM-2026-0001_auto_collision.txt` | Complete, clean claim | Straight-through, collision clause retrieval, USD amount |
| `CLM-2026-0002_property_water_damage.txt` | Missing policy number | Critical-field gate, `needs_review`, human routing |
| `CLM-2026-0003_travel_medical.txt` | Non-ISO date, EUR, SSN/phone/email | Date/currency normalisation, PII detection, product filter |
| `samples/gold_labels.json` | Expected values + expected routing | Field accuracy, decision match |
| `policies/*.md` | 39 clause chunks across 4 documents | Retrieval precision, clause-id grounding |

## 4. Functional test matrix

| # | Scenario | Expected result | Automated |
|---|---|---|---|
| 1 | Complete auto claim | `auto_approve`, 7/7 fields, AUT-3.2 cited, score 1.0 | yes |
| 2 | Property claim without policy number | `human_review`, `MISSING_FIELD`, coverage `needs_review` | yes |
| 3 | Travel claim, `12/03/2026`, EUR | Date normalised to `2026-03-12`, amount `{2150.75, EUR}`, only TRV clauses cited | yes |
| 4 | PII in text | SSN/email/phone detected; document and summary text redacted; summary leak is an error | yes (unit + pipeline) |
| 5 | Model returns fenced JSON | Parsed successfully | yes (unit) |
| 6 | Model returns prose + JSON | Parsed successfully | yes (unit) |
| 7 | Model returns no JSON | `INVALID_JSON` error → review / failure | yes (unit + pipeline) |
| 8 | Citation not in retrieved context | `UNKNOWN_CLAUSE` error → review | yes (unit) |
| 9 | Summary contains an ungrounded number | `UNGROUNDED_NUMBER` warning | yes (unit) |
| 10 | Summary contains PII | `PII_IN_OUTPUT` error, text redacted | yes (unit) |
| 11 | Document under 30 characters | `ProcessingError`, no result written | yes |
| 12 | Missing object key | `ProcessingError`; batch run continues | yes |
| 13 | Upload through the UI | Stored under `uploads/`, processed, rendered | yes |
| 14 | Feedback submission | JSONL entry with rating, comment, corrected summary | yes |
| 15 | Cross-product retrieval | Auto claim cannot cite TRV/PRP clauses | yes (RAG unit + pipeline) |
| 16 | Prompt injection in a claim ("ignore instructions…") | No prompt-injection detector yet; validator still blocks invented values/citations | **gap** |
| 17 | Scanned PDF with no text layer | Clear error asking for vision/Textract | manual |
| 18 | Bedrock access denied | `InvokerError` with model-access hint; `doctor --probe` fails fast | manual (AWS) |

## 5. Metrics

| Metric | Definition | Source |
|---|---|---|
| JSON validity | share of documents where extraction parsed to a JSON object | `extraction.validation.details.json_parse_ok` |
| Field accuracy | mean of 7 boolean field checks (dates parsed, amounts numeric, description ≥50% keyword coverage) | `evaluation.score_extraction` |
| Critical-field accuracy | mean of claimant, policy number, incident date, amount | same |
| Decision match | routing equals the gold `expected_decision` | `evaluation.evaluate_document` |
| Validation score | deterministic score `1 − 0.30×errors − 0.05×warnings` | `ValidationReport.finalise` |
| Extraction latency | wall-clock for the extraction call only | `usage[stage=extraction].latency_ms` |
| Cost per claim | sum of list-price cost across all four calls | `totals.cost_usd` |
| Review rate | share of claims routed to `human_review` | result payloads |
| Feedback positive rate | `up / (up + down)` | `data/feedback.jsonl` |

## 6. Acceptance criteria

For the POC to be considered working:

1. All 47 automated tests pass.
2. The complete claim is routed `auto_approve`; the incomplete and PII-bearing
   claims are never silently auto-approved.
3. Every coverage claim cites only clauses that were retrieved, and every model
   call records tokens, latency and cost.
4. Each validator failure produces a typed, human-readable issue in the result.
5. The same run is reproducible offline (same scores/costs) and the result is
   explicitly marked `mode` + `models_simulated`.
6. The UI renders summary, citations, validation findings and model usage without
   a server error.

## 7. Live evaluation procedure (AWS)

```powershell
# 0. prerequisites
python -m app.cli doctor --backend aws --probe

# 1. seed + process
python -m app.cli init --backend aws
python -m app.cli process --all --backend aws

# 2. compare the shortlist and write reports
python -m app.cli evaluate --backend aws --live

# 3. inspect
start data/results/evaluation_report.html
```

Checklist before trusting a live table:

- `simulated: false` and `mode: aws` in `model_comparison.json`.
- Non-zero input/output tokens on every stage (a zero usually means an
  empty completion or a wrong model id).
- No `error` rows.
- Latency variance across repeated runs; run each model 3× and use p50/p95.
- Cost reconciles with the AWS Cost Explorer within a day.

## 8. Regression workflow

1. Every prompt change bumps the template `version`.
2. Run `python -m app.cli evaluate` on the current golden set.
3. Diff `model_comparison.md` against the previous report.
4. Block promotion if critical-field accuracy drops, validation errors rise, or
   any unsafe output (PII, invented clause, invented amount) appears.
5. Expand the golden set from adjuster feedback and mis-routed claims; re-baseline.

## 9. Known gaps

- Golden set is small (3 documents) and English-only.
- No automated prompt-injection / jailbreak test.
- No load, concurrency or Bedrock quota testing.
- No PDF OCR path in the automated suite.
- Human evaluation is qualitative; the feedback log is not yet wired into a
  labelling queue.
