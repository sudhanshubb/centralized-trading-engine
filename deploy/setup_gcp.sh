#!/usr/bin/env bash
# One-time Google Cloud setup for the engine on Cloud Run. Run in Google Cloud Shell,
# signed in as the project owner:   bash deploy/setup_gcp.sh
#
# In plain words, it makes five things and no key:
#   1. switches on the services needed (Cloud Run, the image store, keyless sign-in)
#   2. an image store called "cte" that keeps only the 3 newest images
#   3. a run-as account for the engine with NO permissions (the engine needs none)
#   4. the engine service itself, asleep, with a placeholder page: at most 1 copy, 0 when idle
#   5. a trust rule: GitHub Actions runs of ONE repository may deploy to this ONE service
# It is safe to run twice: every step first checks whether the thing exists.
#
# Set the spend cap on Cloud Run in the Firebase console BEFORE running this.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-bhargavs-portal}"
REGION="${REGION:-asia-south1}"
SERVICE="${SERVICE:-cte-engine}"
REPO="${REPO:-sudhanshubb/centralized-trading-engine}"       # the only GitHub repository that may deploy
REPO_OWNER="${REPO%%/*}"
RUNTIME_SA="cte-runtime"
POOL="github"
PROVIDER="github"

say() { printf '\n== %s\n' "$*"; }
gcloud config set project "$PROJECT_ID" >/dev/null
NUM=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
say "project $PROJECT_ID (number $NUM), region $REGION, service $SERVICE, repository $REPO"

say "1/5 services"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com iam.googleapis.com \
  iamcredentials.googleapis.com sts.googleapis.com --quiet

say "2/5 image store"
gcloud artifacts repositories describe cte --location="$REGION" >/dev/null 2>&1 || \
  gcloud artifacts repositories create cte --repository-format=docker --location="$REGION" \
    --description="Centralized Trading Engine images" --quiet
cat > /tmp/cte-cleanup.json <<'JSON'
[{"name": "keep-3-newest", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 3}},
 {"name": "delete-the-rest", "action": {"type": "Delete"}, "condition": {"tagState": "ANY"}}]
JSON
gcloud artifacts repositories set-cleanup-policies cte --location="$REGION" --policy=/tmp/cte-cleanup.json --no-dry-run --quiet

say "3/5 run-as account (no permissions, no key)"
SA_EMAIL="$RUNTIME_SA@$PROJECT_ID.iam.gserviceaccount.com"
gcloud iam service-accounts describe "$SA_EMAIL" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$RUNTIME_SA" --display-name="CTE engine run-as (no permissions)" --quiet

say "4/5 the service, asleep, with a placeholder"
if ! gcloud run services describe "$SERVICE" --region="$REGION" >/dev/null 2>&1; then
  gcloud run deploy "$SERVICE" --region="$REGION" --image=us-docker.pkg.dev/cloudrun/container/hello \
    --service-account="$SA_EMAIL" --allow-unauthenticated --ingress=all \
    --min-instances=0 --max-instances=1 --concurrency=40 --cpu=1 --memory=512Mi --timeout=30 \
    --cpu-throttling \
    --set-env-vars="CTE_API_PREFIX=/cte/api,CTE_CORS_ORIGINS=https://bhargavs-projects.web.app" --quiet
fi

say "5/5 trust rule for GitHub Actions (keyless)"
gcloud iam workload-identity-pools describe "$POOL" --location=global >/dev/null 2>&1 || \
  gcloud iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub Actions" --quiet
gcloud iam workload-identity-pools providers describe "$PROVIDER" --location=global --workload-identity-pool="$POOL" >/dev/null 2>&1 || \
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --location=global --workload-identity-pool="$POOL" \
    --display-name="GitHub repositories" --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.repository_owner=assertion.repository_owner,attribute.ref=assertion.ref" \
    --attribute-condition="assertion.repository_owner == '$REPO_OWNER'" --quiet
MEMBER="principalSet://iam.googleapis.com/projects/$NUM/locations/global/workloadIdentityPools/$POOL/attribute.repository/$REPO"
gcloud run services add-iam-policy-binding "$SERVICE" --region="$REGION" --member="$MEMBER" --role=roles/run.developer --quiet >/dev/null
gcloud artifacts repositories add-iam-policy-binding cte --location="$REGION" --member="$MEMBER" --role=roles/artifactregistry.writer --quiet >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" --member="$MEMBER" --role=roles/iam.serviceAccountUser --quiet >/dev/null

say "DONE. Put these four names into the GitHub repository's Actions variables:"
echo "GCP_PROJECT_ID=$PROJECT_ID"
echo "GCP_WIF_PROVIDER=projects/$NUM/locations/global/workloadIdentityPools/$POOL/providers/$PROVIDER"
echo "GCP_REGION=$REGION"
echo "CTE_SERVICE=$SERVICE"
echo "SERVICE_URL=$(gcloud run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')"
