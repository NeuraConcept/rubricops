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
API_SA="rubricops-api@${PROJECT_ID}.iam.gserviceaccount.com"
WORKER_SA="rubricops-worker@${PROJECT_ID}.iam.gserviceaccount.com"
PUSH_SA="rubricops-pubsub-invoker@${PROJECT_ID}.iam.gserviceaccount.com"
SCHEDULER_SA="rubricops-scheduler-invoker@${PROJECT_ID}.iam.gserviceaccount.com"

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf 'DRY RUN:'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

ensure_service_account() {
  local account_id="$1"
  local email="$2"
  local display_name="$3"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    run gcloud iam service-accounts describe "$email" "--project=${PROJECT_ID}"
    run gcloud iam service-accounts create "$account_id" "--display-name=${display_name}" "--project=${PROJECT_ID}"
  elif ! gcloud iam service-accounts describe "$email" "--project=${PROJECT_ID}" >/dev/null 2>&1; then
    run gcloud iam service-accounts create "$account_id" "--display-name=${display_name}" "--project=${PROJECT_ID}"
  fi
}

grant_project_role() {
  local principal="$1"
  local role="$2"
  run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    "--member=serviceAccount:${principal}" \
    "--role=${role}" \
    --quiet
}

grant_bucket_role() {
  local principal="$1"
  local role="$2"
  run gcloud storage buckets add-iam-policy-binding "gs://${PACKET_BUCKET}" \
    "--member=serviceAccount:${principal}" \
    "--role=${role}" \
    "--project=${PROJECT_ID}"
}

grant_topic_role() {
  local principal="$1"
  local role="$2"
  run gcloud pubsub topics add-iam-policy-binding "$TOPIC" \
    "--member=serviceAccount:${principal}" \
    "--role=${role}" \
    "--project=${PROJECT_ID}" \
    --quiet
}

run gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  pubsub.googleapis.com \
  firestore.googleapis.com \
  aiplatform.googleapis.com \
  cloudscheduler.googleapis.com \
  "--project=${PROJECT_ID}" \
  --quiet

if [[ "$DRY_RUN" -eq 1 ]]; then
  run gcloud firestore databases describe "--database=(default)" "--project=${PROJECT_ID}"
  run gcloud firestore databases create "--database=(default)" "--location=${REGION}" \
    --type=firestore-native "--project=${PROJECT_ID}" --quiet
elif ! gcloud firestore databases describe "--database=(default)" "--project=${PROJECT_ID}" >/dev/null 2>&1; then
  run gcloud firestore databases create "--database=(default)" "--location=${REGION}" \
    --type=firestore-native "--project=${PROJECT_ID}" --quiet
fi

outbox_index_exists() {
  gcloud firestore indexes composite list "--database=(default)" "--project=${PROJECT_ID}" --format=json | jq -e '
    any(
      .[];
      .collectionGroup == "cases"
      and .queryScope == "COLLECTION"
      and ([.fields[] | select(.fieldPath != "__name__") | {fieldPath, order}] == [
        {fieldPath: "status", order: "ASCENDING"},
        {fieldPath: "created_at", order: "ASCENDING"}
      ])
    )
  ' >/dev/null
}

if [[ "$DRY_RUN" -eq 1 ]]; then
  run gcloud firestore indexes composite create \
    "--database=(default)" \
    --collection-group=cases \
    --field-config=field-path=status,order=ascending \
    --field-config=field-path=created_at,order=ascending \
    "--project=${PROJECT_ID}" \
    --quiet
elif ! outbox_index_exists; then
  run gcloud firestore indexes composite create \
    "--database=(default)" \
    --collection-group=cases \
    --field-config=field-path=status,order=ascending \
    --field-config=field-path=created_at,order=ascending \
    "--project=${PROJECT_ID}" \
    --quiet
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  run gcloud storage buckets describe "gs://${PACKET_BUCKET}" "--project=${PROJECT_ID}"
  run gcloud storage buckets create "gs://${PACKET_BUCKET}" "--location=${REGION}" "--project=${PROJECT_ID}"
elif ! gcloud storage buckets describe "gs://${PACKET_BUCKET}" "--project=${PROJECT_ID}" >/dev/null 2>&1; then
  run gcloud storage buckets create "gs://${PACKET_BUCKET}" "--location=${REGION}" "--project=${PROJECT_ID}"
fi
run gcloud storage buckets update "gs://${PACKET_BUCKET}" \
  --uniform-bucket-level-access \
  --public-access-prevention \
  "--project=${PROJECT_ID}"

if [[ "$DRY_RUN" -eq 1 ]]; then
  run gcloud pubsub topics describe "$TOPIC" "--project=${PROJECT_ID}"
  run gcloud pubsub topics create "$TOPIC" "--project=${PROJECT_ID}"
elif ! gcloud pubsub topics describe "$TOPIC" "--project=${PROJECT_ID}" >/dev/null 2>&1; then
  run gcloud pubsub topics create "$TOPIC" "--project=${PROJECT_ID}"
fi

ensure_service_account "rubricops-api" "$API_SA" "RubricOps intake API"
ensure_service_account "rubricops-worker" "$WORKER_SA" "RubricOps triage worker"
ensure_service_account "rubricops-pubsub-invoker" "$PUSH_SA" "RubricOps Pub/Sub push invoker"
ensure_service_account "rubricops-scheduler-invoker" "$SCHEDULER_SA" "RubricOps dispatch outbox scheduler"

grant_bucket_role "$API_SA" "roles/storage.objectCreator"
grant_topic_role "$API_SA" "roles/pubsub.publisher"
grant_project_role "$API_SA" "roles/datastore.user"
grant_bucket_role "$WORKER_SA" "roles/storage.objectViewer"
grant_project_role "$WORKER_SA" "roles/datastore.user"
grant_project_role "$WORKER_SA" "roles/aiplatform.user"

if [[ "$DRY_RUN" -eq 1 ]]; then
  PROJECT_NUMBER="PROJECT_NUMBER"
else
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
fi
PUBSUB_SERVICE_AGENT="service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com"
run gcloud iam service-accounts add-iam-policy-binding "$PUSH_SA" \
  "--member=serviceAccount:${PUBSUB_SERVICE_AGENT}" \
  --role=roles/iam.serviceAccountTokenCreator \
  "--project=${PROJECT_ID}" \
  --quiet
SCHEDULER_SERVICE_AGENT="service-${PROJECT_NUMBER}@gcp-sa-cloudscheduler.iam.gserviceaccount.com"
run gcloud iam service-accounts add-iam-policy-binding "$SCHEDULER_SA" \
  "--member=serviceAccount:${SCHEDULER_SERVICE_AGENT}" \
  --role=roles/iam.serviceAccountTokenCreator \
  "--project=${PROJECT_ID}" \
  --quiet

echo "Provisioning complete for ${PROJECT_ID}. Deploy with scripts/deploy-hackathon.sh ${PROJECT_ID} ${REGION}."
