# Amazon Bedrock model access

Model access is granted per AWS account **per region**. The POC needs three
generative models (plus one embedding model if you enable vector RAG).

## 1. Enable access (console)

1. Open the Amazon Bedrock console in the region you will use (for example
   `us-east-1`).
2. Left navigation → **Model access** → **Manage model access**.
3. Select:
   - Anthropic **Claude 3.5 Sonnet v2**
   - Anthropic **Claude 3.5 Haiku**
   - Anthropic **Claude 3 Haiku**
   - (optional alternatives) Amazon **Nova Pro**, Amazon **Nova Lite**
   - (optional RAG) Amazon **Titan Text Embeddings v2**
4. Submit. Access is usually immediate; the status column must show **Access
   granted** before the POC can invoke the model.

> Some Claude 3.5 models are only offered through a **cross-region inference
> profile** in certain regions. That is why the default ids in `app/config.py`
> start with `us.`. If your region offers direct on-demand access, drop the
> prefix or override the env var.

## 2. Verify from the CLI

```bash
# Which models does this account/region expose?
aws bedrock list-foundation-models \
  --region us-east-1 \
  --query "modelSummaries[?contains(modelId,'claude-3') || contains(modelId,'nova')].[modelId,modelLifecycle.status]" \
  --output table

# Cross-region inference profiles (needed for the us. ids)
aws bedrock list-inference-profiles --region us-east-1 --output table
```

Then run the POC probe, which makes a 16-token call per role model:

```powershell
python -m app.cli doctor --backend aws --probe
```

Expected output per role: `ok`. A failure includes the Bedrock error code and a
hint (usually "model access not enabled" or "wrong region").

## 3. Model ids used by the POC

| Role | Default id | Notes |
|---|---|---|
| Understanding | `us.anthropic.claude-3-5-sonnet-20241022-v2:0` | Cross-region inference profile |
| Extraction | `us.anthropic.claude-3-5-haiku-20241022-v1:0` | Cross-region inference profile |
| Summary | `anthropic.claude-3-haiku-20240307-v1:0` | Direct on-demand |
| Embeddings | `amazon.titan-embed-text-v2:0` | Only when `CLAIM_USE_EMBEDDINGS=true` |

Override without code changes:

```powershell
$env:CLAIM_MODEL_UNDERSTANDING = "amazon.nova-pro-v1:0"
$env:CLAIM_MODEL_EXTRACTION    = "us.anthropic.claude-3-5-haiku-20241022-v1:0"
$env:CLAIM_MODEL_SUMMARY       = "amazon.nova-lite-v1:0"
```

## 4. Quotas and costs

- On-demand Bedrock quotas are per model and per region. If you see
  `ThrottlingException`, request a quota increase or spread traffic across
  inference profiles.
- The POC records input/output tokens and estimated cost for every call in
  `usage[]` and `totals.cost_usd`. Compare with AWS Cost Explorer after a live
  run.
- Delete test resources when finished: `aws s3 rb s3://<bucket> --force`
  (this also deletes sample claims and results).

## 5. Troubleshooting

| Error | Cause | Fix |
|---|---|---|
| `AccessDeniedException` | Model access not granted, or IAM lacks `bedrock:InvokeModel` | Enable access; attach `infra/iam-policy.json`; check the role |
| `ResourceNotFoundException` | Model id not available in this region | Switch region, use the `us.` inference profile, or pick another model |
| `ValidationException` about inference profile | Using a profile id with an API/region that does not support it | Use the direct model id or the correct regional prefix |
| `ThrottlingException` | Quota exceeded | Retry/backoff is built in; request a quota increase for sustained load |
| `ModelNotReadyException` | Access just granted | Wait a few minutes and retry |
