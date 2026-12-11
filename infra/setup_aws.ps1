[CmdletBinding()]
param(
    [string]$Bucket = "claim-documents-poc-dp",
    [string]$Region = "us-east-1",
    [switch]$CreateRole
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
    Write-Error "AWS CLI not found. Install AWS CLI v2: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
}

try {
    $identityJson = aws sts get-caller-identity --output json
    if ($LASTEXITCODE -ne 0) { throw "sts failed" }
    $identity = $identityJson | ConvertFrom-Json
} catch {
    Write-Error "No usable AWS credentials. Run 'aws configure' or set AWS_PROFILE first."
}
$Account = $identity.Account
Write-Host "Account : $Account"
Write-Host "Region  : $Region"
Write-Host "Bucket  : $Bucket"
Write-Host ""

aws s3api head-bucket --bucket $Bucket --region $Region 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Creating bucket ..."
    if ($Region -eq "us-east-1") {
        aws s3api create-bucket --bucket $Bucket --region $Region | Out-Null
    } else {
        aws s3api create-bucket --bucket $Bucket --region $Region `
            --create-bucket-configuration LocationConstraint=$Region | Out-Null
    }
} else {
    Write-Host "Bucket already exists."
}

Write-Host "Applying public-access block, encryption and versioning ..."
$publicBlock = '{"BlockPublicAcls":true,"IgnorePublicAcls":true,"BlockPublicPolicy":true,"RestrictPublicBuckets":true}'
$encryption = '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":true}]}'

aws s3api put-public-access-block --bucket $Bucket --public-access-block-configuration $publicBlock | Out-Null
aws s3api put-bucket-encryption --bucket $Bucket --server-side-encryption-configuration $encryption | Out-Null
aws s3api put-bucket-versioning --bucket $Bucket --versioning-configuration Status=Enabled | Out-Null

Write-Host "Uploading sample claims and policies ..."
aws s3 cp "samples/claims/" "s3://$Bucket/claims/" --recursive --region $Region | Out-Null
aws s3 cp "policies/" "s3://$Bucket/policies/" --recursive --region $Region | Out-Null

if ($CreateRole) {
    Write-Host "Creating least-privilege IAM policy and role ..."
    $policyPath = Join-Path $Root "data/iam-policy.generated.json"
    New-Item -ItemType Directory -Force -Path (Split-Path $policyPath) | Out-Null
    $policy = Get-Content "infra/iam-policy.json" -Raw
    $policy = $policy.Replace("BUCKET_NAME", $Bucket).Replace("REGION", $Region).Replace("ACCOUNT_ID", $Account)
    $policy | Set-Content -Path $policyPath -Encoding utf8

    $policyArn = "arn:aws:iam::$Account:policy/ClaimPocBedrockS3"
    aws iam get-policy --policy-arn $policyArn 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        aws iam create-policy --policy-name ClaimPocBedrockS3 `
            --policy-document "file://$policyPath" | Out-Null
    } else {
        Write-Host "IAM policy already exists; creating a new default version ..."
        aws iam create-policy-version --policy-arn $policyArn `
            --policy-document "file://$policyPath" --set-as-default | Out-Null
    }

    aws iam get-role --role-name ClaimPocProcessor 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        aws iam create-role --role-name ClaimPocProcessor `
            --assume-role-policy-document "file://infra/trust-policy.json" | Out-Null
    }
    aws iam attach-role-policy --role-name ClaimPocProcessor --policy-arn $policyArn
    Write-Host "Role ready: arn:aws:iam::$($Account):role/ClaimPocProcessor"
}

Write-Host ""
Write-Host "Bucket ready: s3://$Bucket"
Write-Host "Next:"
Write-Host "  1. Enable model access in the Bedrock console (see infra/bedrock-model-access.md)"
Write-Host "  2. python -m app.cli doctor --backend aws --probe"
Write-Host "  3. python -m app.cli process --all --backend aws"
Write-Host "  4. python -m app.cli evaluate --backend aws --live"
