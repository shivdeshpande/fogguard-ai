#!/usr/bin/env bash
# Build the React dashboard against the deployed API and publish it to AWS Amplify Hosting
# (manual deploy, no Git connection needed). Run from the repo root after `sam deploy`.
#   ./scripts/deploy_frontend.sh            # first run creates the Amplify app (saved in .amplify-app)
set -euo pipefail
cd "$(dirname "$0")/.."
REGION=${AWS_REGION:-us-east-1}

# 1. Find the API URL from the CloudFormation stack outputs.
API_URL=$(aws cloudformation describe-stacks --stack-name fogguard --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
echo "API: $API_URL"

# 2. Build the static site with that URL baked in, and zip the contents of dist/.
#    The Amazon Location map key is a browser key restricted to this app's origins.
MAP_KEY=$(aws location describe-key --key-name fogguard-maps --region "$REGION" --query Key --output text 2>/dev/null || true)
(cd frontend && VITE_API_URL="$API_URL/api" VITE_MAP_KEY="$MAP_KEY" VITE_MAP_REGION="$REGION" npm run build >/dev/null)
rm -f frontend/fogguard-site.zip
(cd frontend/dist && zip -qr ../fogguard-site.zip .)

# 3. Amplify app + branch (created once, id remembered in .amplify-app).
if [ -f .amplify-app ]; then source .amplify-app; else
  APP_ID=$(aws amplify create-app --name fogguard --platform WEB --region "$REGION" --query app.appId --output text)
  echo "APP_ID=$APP_ID" > .amplify-app
  aws amplify create-branch --app-id "$APP_ID" --branch-name main --stage PRODUCTION --region "$REGION" >/dev/null
fi

# 4. Ask Amplify for a one-time upload URL, upload the zip, then start the deployment.
read -r JOB_ID UPLOAD_URL < <(aws amplify create-deployment --app-id "$APP_ID" --branch-name main \
  --region "$REGION" --query '[jobId,zipUploadUrl]' --output text)
curl -sf -X PUT -H "Content-Type: application/zip" --upload-file frontend/fogguard-site.zip "$UPLOAD_URL"
aws amplify start-deployment --app-id "$APP_ID" --branch-name main --job-id "$JOB_ID" --region "$REGION" >/dev/null

# 5. Wait for the job to finish.
while :; do
  STATUS=$(aws amplify get-job --app-id "$APP_ID" --branch-name main --job-id "$JOB_ID" \
    --region "$REGION" --query job.summary.status --output text)
  echo "job $JOB_ID: $STATUS"
  case "$STATUS" in SUCCEED) break ;; FAILED|CANCELLED) exit 1 ;; esac
  sleep 5
done
echo "Live at: https://main.$APP_ID.amplifyapp.com"
