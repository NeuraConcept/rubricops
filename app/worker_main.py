"""Private Cloud Run worker endpoint for authenticated Pub/Sub case dispatch."""

import base64
import binascii
from functools import lru_cache
import json

from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel

from app.adk_runtime import run_vertex_triage_sync
from app.cloud import GoogleCloudStoragePacketStore, GooglePubSubCasePublisher
from app.config import Settings
from app.repository import CaseStateError, FirestoreCaseRepository
from app.services import CaseInProgressError, CaseIntakeService, CaseWorkerService


class PubSubMessage(BaseModel):
    data: str


class PubSubEnvelope(BaseModel):
    message: PubSubMessage


@lru_cache
def get_worker_service() -> CaseWorkerService:
    settings = Settings.from_env()
    repository = FirestoreCaseRepository(settings.project_id, settings.firestore_database)
    packet_store = GoogleCloudStoragePacketStore(settings.packet_bucket)
    return CaseWorkerService(
        repository,
        packet_store,
        triage_runner=lambda packet: run_vertex_triage_sync(packet, settings),
    )


@lru_cache
def get_dispatch_retry_service() -> CaseIntakeService:
    settings = Settings.from_env()
    repository = FirestoreCaseRepository(settings.project_id, settings.firestore_database)
    return CaseIntakeService(
        repository,
        GoogleCloudStoragePacketStore(settings.packet_bucket),
        GooglePubSubCasePublisher(settings.project_id, settings.triage_topic),
    )


def decode_case_id(envelope: PubSubEnvelope) -> str:
    try:
        payload = base64.b64decode(envelope.message.data.encode("ascii"), validate=True)
        decoded = json.loads(payload.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Pub/Sub message data must be base64 JSON") from error
    case_id = decoded.get("case_id") if isinstance(decoded, dict) else None
    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError("Pub/Sub message must contain a case_id")
    return case_id


app = FastAPI(title="RubricOps worker", version="0.2.0")


@app.post("/tasks/retry-dispatches")
def retry_dispatches_task(
    dispatcher: CaseIntakeService = Depends(get_dispatch_retry_service),
) -> dict[str, list[str]]:
    """Retries a bounded page of durable dispatch outbox entries."""
    return {"confirmed_case_ids": dispatcher.retry_pending_dispatches()}


@app.post("/tasks/triage", status_code=204)
def triage_task(
    envelope: PubSubEnvelope,
    worker: CaseWorkerService = Depends(get_worker_service),
) -> Response:
    try:
        case_id = decode_case_id(envelope)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    try:
        worker.process(case_id)
    except CaseInProgressError as error:
        raise HTTPException(status_code=500, detail="case is still processing") from error
    except CaseStateError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(status_code=500, detail="worker processing failed") from error
    return Response(status_code=204)
