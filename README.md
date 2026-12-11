# Claim Document Automation POC — Amazon Bedrock + Amazon S3 + RAG

An end-to-end proof of concept for an insurance claims team: claim documents are
ingested from Amazon S3, understood and extracted by Amazon Bedrock foundation
models, grounded in the company's policy wording with a simple RAG layer,
validated by deterministic guardrails, summarised for an adjuster, and routed to
auto-approval or human review — with cost, latency and audit evidence recorded
for every claim.

The project runs in two modes with **identical application code**:

| Mode | Storage | Models | Purpose |
|---|---|---|---|
| `aws` | Amazon S3 | Amazon Bedrock (Claude / Nova) | Real POC |
| `local` | Local folder (`data/store`) | Deterministic mock engine | Offline dev, CI, demos, this evaluation run |

Every result records `mode` and `models_simulated`, so simulated output can
never be confused with live model output.

## Deliverables map

| Task | What is delivered | Where |
|---|---|---|
| 1. Architecture + model choice | End-to-end diagram (SVG + Mermaid), stage-by-stage design, model rationale and pricing | [`docs/architecture.svg`](docs/architecture.svg), [`docs/architecture.md`](docs/architecture.md), [`docs/model-selection.md`](docs/model-selection.md) |
| 2. AWS + Python app | Bucket setup scripts, S3/local store, upload path, Bedrock invoker, policy RAG, claim summary | [`infra/`](infra/), `app/storage.py`, `app/invoker.py`, `app/rag.py`, `app/processor.py` |
| 3. Reusable components | Versioned prompt manager, one model-invocation contract, deterministic content validator | `app/prompts.py`, `app/invoker.py`, `app/validator.py`, `app/prompt_templates/` |
| 4. Testing + findings | 3 sample claims, golden labels, 47 tests, 5-model comparison, written findings | `samples/`, `tests/`, [`docs/test-plan.md`](docs/test-plan.md), [`docs/findings.md`](docs/findings.md), `data/results/` |
| Bonus | Flask UI, policy knowledge base, PII redaction, adjuster feedback loop | `app/web.py`, `app/templates/`, `app/rag.py`, `app/validator.py`, `data/feedback.jsonl` |

---

## Architecture

![Architecture](docs/architecture.png)

Source (vector): [`docs/architecture.svg`](docs/architecture.svg) · design
rationale: [`docs/architecture.md`](docs/architecture.md)

```
Claimant ──upload──▶ S3 (claims/)
                        │
                        ▼
             Step Functions + Lambda workflow
        classify → extract → retrieve policy → coverage
                        │                    ▲
                        ▼                    │ top-k clauses
                 Amazon Bedrock        Policy RAG (BM25 / Titan v2)
                        │
                        ▼
          Validation & guardrails (JSON, grounding, PII)
                        │
            ┌───────────┴────────────┐
            ▼                        ▼
       auto_approve            human_review
            └──────────▶ result JSON + summary + audit trail
                                  │
                                  ▼
                       Adjuster feedback (JSONL) → golden set
```

### Model selection

| Stage | Model | Why |
|---|---|---|
| Document understanding | `us.anthropic.claude-3-5-sonnet-20241022-v2:0` (Claude 3.5 Sonnet v2) | Best reasoning over long, messy claim forms; strongest at resolving ambiguous fields; supports vision for scanned pages |
| Information extraction | `us.anthropic.claude-3-5-haiku-20241022-v1:0` (Claude 3.5 Haiku) | Near-Sonnet JSON fidelity at ~¼ the price and lower latency; ideal for the high-volume, schema-constrained call |
| Summary generation | `anthropic.claude-3-haiku-20240307-v1:0` (Claude 3 Haiku) | Short, readability-first output; cheapest Claude tier; low latency |
| Embeddings (optional RAG) | `amazon.titan-embed-text-v2:0` | Cheap multilingual vectors; BM25 is the default offline retriever |

Full comparison, pricing and alternatives: [`docs/model-selection.md`](docs/model-selection.md).

---

## Quick start (offline, no AWS account)

Requires Python 3.11+ (tested on 3.12, Windows).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 1. Run the whole POC: seed, process 3 claims, compare 5 models
python run_poc.py --backend local

# 2. Run the test suite (47 tests)
python -m pytest

# 3. Web UI
python -m app.cli serve --backend local
#    http://127.0.0.1:5000
```

```bash
# macOS / Linux equivalents
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run_poc.py --backend local
python -m pytest
python -m app.cli serve --backend local
```

`run_poc.py` writes:

| Artefact | Path |
|---|---|
| Per-claim result JSON (extraction, coverage, summary, usage, audit) | `data/results/<claim>.json` |
| Model comparison table | `data/results/model_comparison.md` |
| Machine-readable comparison | `data/results/model_comparison.json` / `.csv` |
| HTML evaluation report | `data/results/evaluation_report.html` |

---

## Quick start (live on AWS)

```powershell
# 1. Create the bucket, enable encryption/versioning, upload samples
./infra/setup_aws.ps1 -Bucket claim-documents-poc-dp -Region us-east-1

# 2. Enable model access in the Bedrock console for the shortlisted models
#    (see infra/bedrock-model-access.md), then verify:
python -m app.cli doctor --backend aws --probe

# 3. Process every sample claim with live models
python -m app.cli process --all --backend aws

# 4. Live model comparison (real latency/tokens/cost)
python -m app.cli evaluate --backend aws --live

# 5. Web UI against the real bucket/models
python -m app.cli serve --backend aws
```

Manual equivalent of step 1:

```bash
aws s3 mb s3://claim-documents-poc-dp --region us-east-1
aws s3api put-public-access-block --bucket claim-documents-poc-dp \
  --public-access-block-configuration "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
aws s3api put-bucket-encryption --bucket claim-documents-poc-dp \
  --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
aws s3 cp samples/claims/ s3://claim-documents-poc-dp/claims/ --recursive
aws s3 cp policies/ s3://claim-documents-poc-dp/policies/ --recursive
```

Backend resolution: `CLAIM_BACKEND=auto` (default) uses AWS when credentials are
found and falls back to local otherwise; `aws` fails loudly; `local` never calls
AWS. Copy `.env.example` to `.env` to override models, region, bucket.

---

## What the pipeline does

| # | Stage | Implementation | Output |
|---|---|---|---|
| 1 | **Document understanding** | `classify_document` prompt → Claude 3.5 Sonnet | `auto_collision` / `property_damage` / `travel_medical` / `other` + confidence |
| 2 | **Information extraction** | `extract_claim_info` prompt with injected JSON contract → Claude 3.5 Haiku | 9 normalised claim fields |
| 3 | **Validation** | `ContentValidator`: JSON parse, required/critical fields, date/amount normalisation, source grounding | score + typed issues |
| 4 | **Policy retrieval (RAG)** | Heading-aware clause chunks, BM25 (or Titan embeddings), product metadata filter | top-4 clauses with clause id + source |
| 5 | **Coverage triage** | `assess_coverage` prompt → Sonnet, grounded in retrieved clauses | status, applicable clauses, deductible, missing info |
| 6 | **Summary** | `summarize_claim` prompt → Claude 3 Haiku | 45–160 word narrative, no PII |
| 7 | **Decision** | Deterministic policy: all critical fields, no errors, every score ≥ 0.85, no PII leakage | `auto_approve` / `human_review` / `failed` |
| 8 | **Persist** | Result JSON to `results/` in S3 and mirrored locally | audit id, model usage, tokens, cost, latency |

All model output is treated as untrusted: a failed JSON parse or a groundedness
failure can only make the decision *more* conservative, never less.

---

## Project layout

```
app/
  config.py              environment-driven settings and role→model map
  models.py              Bedrock model catalogue, pricing, role suitability
  schema.py              single claim data contract (prompt + validator)
  storage.py             S3 / local document store behind one interface
  prompts.py             PromptTemplateManager (versioned JSON, strict vars)
  prompt_templates/      classify · extract · assess_coverage · summarize
  invoker.py             Bedrock Converse client, retries, token/cost capture
  mock_engine.py         deterministic offline models + embeddings
  validator.py           JSON parsing, field/grounding/citation/PII checks
  rag.py                 policy chunking, BM25/embedding retrieval, citations
  processor.py           end-to-end pipeline and decision policy
  evaluation.py          golden-label scoring + HTML/CSV/MD reports
  web.py, templates/     Flask UI (upload, result, feedback)
  cli.py                 init · process · evaluate · serve · doctor · feedback
policies/                auto, property, travel, claims SOP (RAG corpus)
samples/claims/          3 sample claim documents + gold labels
docs/                    architecture, model selection, test plan, findings
infra/                   AWS setup scripts, IAM policy, Bedrock access guide
tests/                   47 unit/integration tests (pytest)
data/                    local store, results, feedback (generated)
```

---

## Results summary

The comparison below was produced **offline with the deterministic mock engine**
so it demonstrates the harness, not real model quality. It is labelled
`simulated: true` in every artefact. See
[`docs/findings.md`](docs/findings.md) for the full analysis and the exact
`--live` command that replaces it with real measurements.

| Model | JSON valid | Field accuracy | Critical fields | Decision match | Validation | Latency | Cost / claim |
|---|---|---|---|---|---|---|---|
| Claude 3.5 Sonnet v2 | 100% | 100% | 100% | 100% | 0.90 | 3060 ms* | $0.0110 |
| Claude 3.5 Haiku | 100% | 100% | 100% | 100% | 0.90 | 1201 ms* | $0.0070 |
| Claude 3 Haiku | 100% | 100% | 100% | 100% | 0.85 | 870 ms* | $0.0070 |
| Amazon Nova Pro | 100% | 100% | 100% | 100% | 0.90 | 1453 ms* | $0.0070 |
| Amazon Nova Lite | 100% | 76% | 100% | 100% | 0.85 | 537 ms* | $0.0060 |

\* latency simulated by the offline mock; only a live run produces real model
latency. Costs are estimates from list prices and mock token counts.

The three test claims exercise: a complete auto-collision claim (straight
through), a property water-damage claim with a **missing policy number** (forced
human review), and a travel-medical claim with a non-ISO date, EUR amount and
PII (normalisation + redaction).

---

## Bonus extensions implemented

- **Flask web interface** — upload or pick a sample, choose the extraction model,
  view extraction/coverage/summary with citations and validation findings.
- **Policy knowledge base** — heading-aware clause chunking with BM25 or Titan
  embeddings and product metadata filtering.
- **Content filtering for sensitive information** — SSN, email, phone, card and
  IBAN detection with redaction before prompting and before storage/display; PII
  leaks in summaries are validation errors.
- **Feedback mechanism** — helpful / not helpful, comment and corrected summary
  appended to `data/feedback.jsonl`; `python -m app.cli feedback` summarises it.

---

## Limitations and next steps

- The offline run is a **pipeline and harness demonstration**, not a model
  benchmark. Run `--live` for real numbers.
- PDF support is text-extraction only (`pypdf`); scanned claims need Bedrock
  vision or Amazon Textract before extraction.
- Coverage triage is assistive. It cites only retrieved clauses and never makes
  a final coverage decision; a human owns that.
- Production hardening still needed: private VPC endpoints, KMS CMK, Bedrock
  Guardrails, Step Functions/Lambda packaging, OpenSearch or Bedrock Knowledge
  Bases for larger policy corpora, SSO for the review UI, and a proper golden-set
  labelling workflow.

---

## Documentation

- [Architecture and design decisions](docs/architecture.md)
- [Model selection and cost model](docs/model-selection.md)
- [Test plan, metrics and acceptance criteria](docs/test-plan.md)
- [Findings and recommendations](docs/findings.md)
- [Security, privacy and operations](docs/security-and-operations.md)
- [AWS setup scripts](infra/) · [IAM policy](infra/iam-policy.json) ·
  [Bedrock model access](infra/bedrock-model-access.md)
