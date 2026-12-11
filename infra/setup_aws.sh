#!/usr/bin/env bash
set -euo pipefail

BUCKET="${1:-claim-documents-poc-dp}"
REGION="${2:-us-east-1}"
CREATE_ROLE="${3:-}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

command -v aws >/dev/null 2>&1 || {
  echo "AWS CLI not found. Install AWS CLI v2 first." >&2
  exit 1
}

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
echo "Account : $ACCOUNT"
echo "Region  : $REGION"
echo "Bucket  : $BUCKET"
echo

if ! aws s3api head-bucket --bucket "$BUCKET" --region "$REGION" 2>/dev/null; then
  echo "Creating bucket ..."
  if [ "$REGION" = "us-east-1" ]; then
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" >/dev/null
  else
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
      --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null
  fi
else
  echo "Bucket already exists."
fi

echo "Applying public-access block, encryption and versioning ..."
aws s3api put-public-access-block --bucket "$BUCKET" \
  --public-access-block-configuration \
  '{"BlockPublicAcls":true,"IgnorePublicAcls":true,"BlockPublicPolicy":true,"RestrictPublicBuckets":true}' >/dev/null
aws s3api put-bucket-encryption --bucket "$BUCKET" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":true}]}' >/dev/null
aws s3api put-bucket-versioning --bucket "$BUCKET" \
  --versioning-configuration Status=Enabled >/dev/null

echo "Uploading sample claims and policies ..."
aws s3 cp samples/claims/ "s3://$BUCKET/claims/" --recursive --region "$REGION" >/dev/null
aws s3 cp policies/ "s3://$BUCKET/policies/" --recursive --region "$REGION" >/dev/null

if [ "$CREATE_ROLE" = "--create-role" ]; then
  echo "Creating least-privilege IAM policy and role ..."
  mkdir -p data
  sed -e "s/BUCKET_NAME/$BUCKET/g" \
      -e "s/REGION/$REGION/g" \
      -e "s/ACCOUNT_ID/$ACCOUNT/g" \
      infra/iam-policy.json > data/iam-policy.generated.json

  POLICY_ARN="arn:aws:iam::$ACCOUNT:policy/ClaimPocBedrockS3"
  if ! aws iam get-policy --policy-arn "$POLICY_ARN" >/dev/null 2>&1; then
    aws iam create-policy --policy-name ClaimPocBedrockS3 \
      --policy-document file://data/iam-policy.generated.json >/dev/null
  else
    aws iam create-policy-version --policy-arn "$POLICY_ARN" \
      --policy-document file://data/iam-policy.generated.json --set-as-default >/dev/null
  fi

  if ! aws iam get-role --role-name ClaimPocProcessor >/dev/null 2>&1; then
    aws iam create-role --role-name ClaimPocProcessor \
      --assume-role-policy-document file://infra/trust-policy.json >/dev/null
  fi
  aws iam attach-role-policy --role-name ClaimPocProcessor --policy-arn "$POLICY_ARN"
  echo "Role ready: arn:aws:iam::$ACCOUNT:role/ClaimPocProcessor"
fi

echo
echo "Bucket ready: s3://$BUCKET"
echo "Next:"
echo "  1. Enable model access in the Bedrock console (see infra/bedrock-model-access.md)"
echo "  2. python -m app.cli doctor --backend aws --probe"
echo "  3. python -m app.cli process --all --backend aws"
echo "  4. python -m app.cli evaluate --backend aws --live"
