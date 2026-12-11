# Model selection

## 1. Criteria

The three model roles have different economics, so the POC deliberately does
**not** use one model for everything:

| Criterion | Weight | What it means here |
|---|---|---|
| Structured-output fidelity | High | Emits valid JSON matching the injected contract, copies values verbatim, uses `null` instead of guessing |
| Grounding discipline | High | Does not invent clause ids, amounts or dates; distinguishes "not stated" from "zero" |
| Cost per claim | High | Extraction runs on every page; a 4× price difference compounds at volume |
| Latency (p95) | Medium | First response target is 4 business hours, but a snappy UI matters for adjusters |
| Long-document reasoning | Medium | Multi-page forms, letters and policy wording |
| Multimodal (scans) | Medium | Vision for photographed or scanned submissions |
| Regional availability | Medium | Must be callable on-demand or via an inference profile in the chosen region |
| Vendor/governance fit | Medium | AWS-native IAM, CloudTrail, Guardrails, data-handling terms |

## 2. Selected models

| Role | Model | Model id | Why this one |
|---|---|---|---|
| **Document understanding** | Claude 3.5 Sonnet v2 | `us.anthropic.claude-3-5-sonnet-20241022-v2:0` | Best reasoning on ambiguous forms and long narratives; strong vision for scans; used for classification and the coverage triage where a wrong reading is expensive |
| **Information extraction** | Claude 3.5 Haiku | `us.anthropic.claude-3-5-haiku-20241022-v1:0` | The JSON schema does most of the work, so near-Sonnet fidelity at roughly a quarter of the price and lower latency is the right trade |
| **Summary generation** | Claude 3 Haiku | `anthropic.claude-3-haiku-20240307-v1:0` | Summaries are short and constrained by validated facts; cheapest Claude tier is sufficient and fast |
| **Embeddings (optional)** | Titan Text Embeddings v2 | `amazon.titan-embed-text-v2:0` | Cheap, multilingual, 512/1024 dims; only used when `CLAIM_USE_EMBEDDINGS=true` |

The role → model map lives in `app/config.py` and every entry can be overridden
without code changes:

```powershell
$env:CLAIM_MODEL_UNDERSTANDING="amazon.nova-pro-v1:0"
$env:CLAIM_MODEL_EXTRACTION="us.anthropic.claude-3-5-haiku-20241022-v1:0"
$env:CLAIM_MODEL_SUMMARY="amazon.nova-lite-v1:0"
```

## 3. Shortlist comparison

Approximate on-demand list prices, USD per 1M tokens (verify on the Bedrock
pricing page before budgeting):

| Model | Input | Output | Context | JSON discipline | Multimodal | Best role |
|---|---|---|---|---|---|---|
| Claude 3.5 Sonnet v2 | $3.00 | $15.00 | 200K | Excellent | Yes | Understanding, coverage, hard documents |
| Claude 3.5 Haiku | $0.80 | $4.00 | 200K | Excellent | Yes | High-volume extraction |
| Claude 3 Haiku | $0.25 | $1.25 | 200K | Good | Yes | Short summaries, simple extraction |
| Amazon Nova Pro | $0.80 | $3.20 | 300K | Good | Yes | AWS-native alternative to 3.5 Sonnet |
| Amazon Nova Lite | $0.06 | $0.24 | 300K | Fair | Yes | Classification, drafting, cost-first tiers |
| Titan Embeddings v2 | $0.02 | — | 8K | n/a | No | Policy retrieval vectors |

### Why not one model everywhere?

- Sonnet for all four calls costs ~2.7× the chosen mix for no quality gain on the
  two heavily constrained calls.
- Nova Lite for extraction is ~7× cheaper than 3.5 Haiku but in the POC harness it
  drops an optional field and truncates descriptions more often; the validator
  catches this, but the extra review load outweighs the saving for a first pass.
- Nova Lite **is** attractive for classification (a 200-token call) and as a
  fallback when Claude quotas are exhausted. That is the first tuning experiment
  to run live.

## 4. Cost model for one claim

From the offline run of `CLM-2026-0001` (token counts are estimated by the mock
as `chars/4`, so treat the absolute numbers as indicative):

| Stage | Model | Input tokens | Output tokens | Cost |
|---|---|---|---|---|
| Classification | Claude 3.5 Sonnet v2 | 323 | 30 | $0.001419 |
| Extraction | Claude 3.5 Haiku | 449 | 183 | $0.001091 |
| Coverage triage | Claude 3.5 Sonnet v2 | 709 | 164 | $0.004587 |
| Summary | Claude 3 Haiku | 819 | 129 | $0.000366 |
| **Total** | | **2,300** | **506** | **$0.007463** |

Coverage triage dominates because it carries the retrieved policy clauses. Two
cheap optimisations, both ready to A/B:

1. Classify with Nova Lite or Claude 3 Haiku → saves ~$0.0014/claim.
2. Run coverage with Claude 3.5 Haiku after validating on the golden set → saves
   ~$0.0032/claim.

At 10,000 claims/month the selected stack is roughly **$75/month** in model
spend; even the most expensive shortlist option (Sonnet everywhere) is under
$300/month, so review quality — not token cost — should drive the decision at
POC scale.

## 5. Regional availability and access

- Claude 3.5 Sonnet v2 and 3.5 Haiku are commonly reached through a
  **cross-region inference profile**, hence the `us.` prefix. If your region
  supports a direct on-demand model id, drop the prefix or set the env var.
- Claude 3 Haiku and the Nova models are usually available as direct on-demand
  ids in `us-east-1`.
- Model access must be requested per account/region in the Bedrock console
  (Model access → Manage model access). The POC fails with a clear message and a
  remediation hint if access is missing; `python -m app.cli doctor --probe`
  checks all three role models with a tiny call.
- Step-by-step: [`../infra/bedrock-model-access.md`](../infra/bedrock-model-access.md).

## 6. Prompt strategy per role

| Role | Temperature | Max tokens | Key prompt techniques |
|---|---|---|---|
| Classification | 0.0 | 200 | Closed label set, "use `other` if ambiguous", rationale field |
| Extraction | 0.0 | 1200 | JSON contract injected from `schema.py`; "copy verbatim", "null if absent", "currency ISO-4217", no markdown fences |
| Coverage | 0.1 | 800 | Retrieved clauses delimited with clause ids; "cite only supplied clause ids"; `needs_review` when evidence is insufficient; "not a final decision" |
| Summary | 0.3 | 500 | Facts supplied as JSON; word range; paragraph structure; "do not add names/amounts"; no PII; no markdown |

All prompts are versioned JSON files under `app/prompt_templates/` with declared
variables, owner and output format. The rendered prompt is hashed and the hash
is stored in the result, so a result can always be traced to the exact wording
that produced it.

## 7. Evaluation and promotion

The harness scores models on the bundled golden set:

- JSON validity rate
- Exact field accuracy (dates parsed, amounts compared numerically, descriptions
  by keyword coverage)
- Critical-field accuracy (claimant, policy number, incident date, amount)
- Decision match against the expected routing
- Average validator score
- Extraction latency and pipeline cost

Promotion rule (mirrors `SOP-5.1`): no regression in critical-field accuracy, no
increase in validation errors, and no unsafe output (PII leak, invented clause)
on the golden set. Because three documents are only a smoke test, the live
evaluation should grow to 50–100 labelled claims spanning products, languages
and layouts before a model change is approved.

Run it live:

```powershell
python -m app.cli evaluate --backend aws --live
# then open data/results/evaluation_report.html
```

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Model deprecation / id change | Model ids are configuration, not code; `doctor` and the evaluation suite catch breakage immediately |
| Regional capacity / throttling | Retries + backoff, inference profiles, Nova fallback; quotas monitored per stage |
| Price changes | Cost per claim is recorded on every result; dashboards alert on drift |
| Model drift after provider updates | Golden-set regression on a schedule, not only on deploys |
| Over-trust in the summary | Summary is generated only from validated fields and coverage triage, and the UI labels it as a draft |
| Data residency | Choose region + inference profile deliberately; Bedrock does not train on customer data, but confirm the current AWS terms for the account |
| Legacy course sample (`anthropic.claude-v2`) | The invoker keeps a legacy path for compatibility, but new work uses the Converse API and Claude 3/3.5 or Nova |
