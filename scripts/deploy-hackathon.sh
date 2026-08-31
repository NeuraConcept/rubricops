#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: $0 PROJECT_ID [REGION] [--dry-run]" >&2
}

PROJECT_ID="${1:-}"
REGION="${2:-asia-south1}"
MODE="${3:-}"

if [[ -z "$PROJECT_ID" || ! "$PROJECT_ID" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]]; then
  usage
  echo "PROJECT_ID must be a valid Google Cloud project identifier." >&2
  exit 2
fi
if [[ -n "$MODE" && "$MODE" != "--dry-run" ]]; then
  usage
  exit 2
fi

DRY_RUN=0
if [[ "$MODE" == "--dry-run" ]]; then
  DRY_RUN=1
fi

PACKET_BUCKET="${PROJECT_ID}-rubricops-packets"
TOPIC="rubricops-case-intake"
SUBSCRIPTION="rubricops-worker-push"
SCHEDULER_JOB="rubricops-dispatch-outbox"
API_SERVICE="rubricops-api"
WORKER_SERVICE="rubricops-worker"
API_SA="rubricops-api@${PROJECT_ID}.iam.gserviceaccount.com"
WORKER_SA="rubricops-worker@${PROJECT_ID}.iam.gserviceaccount.com"
PUSH_SA="rubricops-pubsub-invoker@${PROJECT_ID}.iam.gserviceaccount.com"
SCHEDULER_SA="rubricops-scheduler-invoker@${PROJECT_ID}.iam.gserviceaccount.com"
TEACHER_AUDIENCE="${RUBRICOPS_TEACHER_AUDIENCE:-}"

if [[ -z "$TEACHER_AUDIENCE" ]]; then
  if [[ "$DRY_RUN" -eq 1 ]]; then
    TEACHER_AUDIENCE="TEACHER_OIDC_AUDIENCE"
  else
    echo "Set RUBRICOPS_TEACHER_AUDIENCE to the Google OIDC client ID accepted for teacher actions." >&2
    exit 2
  fi
fi

ENV_VARS="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},RUBRICOPS_PACKET_BUCKET=${PACKET_BUCKET},RUBRICOPS_TRIAGE_TOPIC=${TOPIC},RUBRICOPS_FIRESTORE_DATABASE=(default),GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_LOCATION=global,RUBRICOPS_MODEL_ID=gemini-3.7-flash,RUBRICOPS_TEACHER_AUDIENCE=${TEACHER_AUDIENCE}"

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf 'DRY RUN:'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

run gcloud run deploy "$API_SERVICE" \
  --source . \
  "--project=${PROJECT_ID}" \
  "--region=${REGION}" \
  "--service-account=${API_SA}" \
  --no-allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --memory=512Mi \
  --timeout=90s \
  "--set-env-vars=${ENV_VARS}" \
  --quiet

if [[ "$DRY_RUN" -eq 1 ]]; then
  API_URL="https://rubricops-api-DRY-RUN.a.run.app"
else
  API_URL="$(gcloud run services describe "$API_SERVICE" "--project=${PROJECT_ID}" "--region=${REGION}" --format='value(status.url)')"
fi
run gcloud run services update "$API_SERVICE" \
  "--project=${PROJECT_ID}" \
  "--region=${REGION}" \
  "--update-env-vars=RUBRICOPS_API_AUDIENCE=${API_URL}" \
  --quiet

run gcloud run deploy "$WORKER_SERVICE" \
  --source . \
  "--project=${PROJECT_ID}" \
  "--region=${REGION}" \
  "--service-account=${WORKER_SA}" \
  --no-allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --memory=512Mi \
  --timeout=90s \
  --command=uvicorn \
  --args=app.worker_main:app,--host,0.0.0.0,--port,8080 \
  "--set-env-vars=${ENV_VARS}" \
  --quiet

if [[ "$DRY_RUN" -eq 1 ]]; then
  WORKER_URL="https://rubricops-worker-DRY-RUN.a.run.app"
else
  WORKER_URL="$(gcloud run services describe "$WORKER_SERVICE" "--project=${PROJECT_ID}" "--region=${REGION}" --format='value(status.url)')"
fi

run gcloud run services add-iam-policy-binding "$WORKER_SERVICE" \
  "--project=${PROJECT_ID}" \
  "--region=${REGION}" \
  "--member=serviceAccount:${PUSH_SA}" \
  --role=roles/run.invoker \
  --quiet
run gcloud run services add-iam-policy-binding "$WORKER_SERVICE" \
  "--project=${PROJECT_ID}" \
  "--region=${REGION}" \
  "--member=serviceAccount:${SCHEDULER_SA}" \
  --role=roles/run.invoker \
  --quiet

configure_push_subscription() {
  local push_endpoint="${WORKER_URL}/tasks/triage"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    run gcloud pubsub subscriptions describe "$SUBSCRIPTION" "--project=${PROJECT_ID}"
    run gcloud pubsub subscriptions create "$SUBSCRIPTION" \
      "--topic=${TOPIC}" \
      "--push-endpoint=${push_endpoint}" \
      "--push-auth-service-account=${PUSH_SA}" \
      "--push-auth-token-audience=${WORKER_URL}" \
      --min-retry-delay=10s \
      --max-retry-delay=600s \
      "--project=${PROJECT_ID}"
    return
  fi

  if gcloud pubsub subscriptions describe "$SUBSCRIPTION" "--project=${PROJECT_ID}" >/dev/null 2>&1; then
    run gcloud pubsub subscriptions update "$SUBSCRIPTION" \
      "--push-endpoint=${push_endpoint}" \
      "--push-auth-service-account=${PUSH_SA}" \
      "--push-auth-token-audience=${WORKER_URL}" \
      --min-retry-delay=10s \
      --max-retry-delay=600s \
      "--project=${PROJECT_ID}"
  else
    run gcloud pubsub subscriptions create "$SUBSCRIPTION" \
      "--topic=${TOPIC}" \
      "--push-endpoint=${push_endpoint}" \
      "--push-auth-service-account=${PUSH_SA}" \
      "--push-auth-token-audience=${WORKER_URL}" \
      --min-retry-delay=10s \
      --max-retry-delay=600s \
      "--project=${PROJECT_ID}"
  fi
}

configure_push_subscription

configure_dispatch_scheduler() {
  local retry_endpoint="${WORKER_URL}/tasks/retry-dispatches"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    run gcloud scheduler jobs describe "$SCHEDULER_JOB" "--location=${REGION}" "--project=${PROJECT_ID}"
    run gcloud scheduler jobs create http "$SCHEDULER_JOB" \
      "--location=${REGION}" \
      '--schedule=*/2 * * * *' \
      --time-zone=Etc/UTC \
      "--uri=${retry_endpoint}" \
      --http-method=POST \
      "--oidc-service-account-email=${SCHEDULER_SA}" \
      "--oidc-token-audience=${WORKER_URL}" \
      "--project=${PROJECT_ID}"
    return
  fi

  if gcloud scheduler jobs describe "$SCHEDULER_JOB" "--location=${REGION}" "--project=${PROJECT_ID}" >/dev/null 2>&1; then
    run gcloud scheduler jobs update http "$SCHEDULER_JOB" \
      "--location=${REGION}" \
      '--schedule=*/2 * * * *' \
      --time-zone=Etc/UTC \
      "--uri=${retry_endpoint}" \
      --http-method=POST \
      "--oidc-service-account-email=${SCHEDULER_SA}" \
      "--oidc-token-audience=${WORKER_URL}" \
      "--project=${PROJECT_ID}"
  else
    run gcloud scheduler jobs create http "$SCHEDULER_JOB" \
      "--location=${REGION}" \
      '--schedule=*/2 * * * *' \
      --time-zone=Etc/UTC \
      "--uri=${retry_endpoint}" \
      --http-method=POST \
      "--oidc-service-account-email=${SCHEDULER_SA}" \
      "--oidc-token-audience=${WORKER_URL}" \
      "--project=${PROJECT_ID}"
  fi
}

configure_dispatch_scheduler

echo "Private API: ${API_URL}"
echo "Private worker: ${WORKER_URL}"
echo "Authenticated Pub/Sub subscription: ${SUBSCRIPTION}"
echo "Dispatch outbox scheduler: ${SCHEDULER_JOB}"
