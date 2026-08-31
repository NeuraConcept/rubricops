import base64
import json

import pytest
from fastapi import HTTPException

from app.services import CaseInProgressError
from app.worker_main import PubSubEnvelope, retry_dispatches_task, triage_task


class RecordingWorker:
    def __init__(self) -> None:
        self.case_ids: list[str] = []

    def process(self, case_id: str) -> None:
        self.case_ids.append(case_id)


def pubsub_envelope(case_id: str) -> dict[str, dict[str, str]]:
    data = json.dumps({"case_id": case_id}).encode("utf-8")
    return {"message": {"data": base64.b64encode(data).decode("ascii")}}


def test_pubsub_endpoint_decodes_case_id_and_acknowledges():
    worker = RecordingWorker()
    envelope = PubSubEnvelope.model_validate(pubsub_envelope("case-1"))

    response = triage_task(envelope, worker)

    assert response.status_code == 204
    assert worker.case_ids == ["case-1"]


def test_pubsub_endpoint_rejects_an_invalid_message():
    envelope = PubSubEnvelope.model_validate({"message": {"data": "not-base64"}})

    with pytest.raises(HTTPException) as error:
        triage_task(envelope, RecordingWorker())

    assert error.value.status_code == 400


def test_pubsub_endpoint_keeps_an_active_case_eligible_for_redelivery():
    class ActiveLeaseWorker:
        def process(self, case_id: str) -> None:
            raise CaseInProgressError(f"case {case_id} is actively leased for processing")

    envelope = PubSubEnvelope.model_validate(pubsub_envelope("case-2"))

    with pytest.raises(HTTPException) as error:
        triage_task(envelope, ActiveLeaseWorker())

    assert error.value.status_code == 500
    assert error.value.detail == "case is still processing"


def test_dispatch_sweep_endpoint_reports_only_confirmed_case_ids():
    class DispatchRetryService:
        def retry_pending_dispatches(self) -> list[str]:
            return ["case-pending-1", "case-pending-2"]

    response = retry_dispatches_task(DispatchRetryService())

    assert response == {"confirmed_case_ids": ["case-pending-1", "case-pending-2"]}
