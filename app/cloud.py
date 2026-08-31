"""Google Cloud adapters for synthetic RubricOps packets and case dispatch."""

from dataclasses import asdict
import json
from typing import Any, Protocol

from app.assessment import AssessmentPacket


class PacketStore(Protocol):
    def write_packet(self, case_id: str, packet: AssessmentPacket) -> str: ...

    def read_packet(self, packet_uri: str) -> AssessmentPacket: ...


class CasePublisher(Protocol):
    def publish(self, case_id: str) -> str: ...


class GoogleCloudStoragePacketStore:
    """Stores synthetic packets as immutable JSON objects in one configured bucket."""

    def __init__(self, bucket_name: str, client: Any | None = None) -> None:
        if client is None:
            from google.cloud import storage

            client = storage.Client()
        self._bucket_name = bucket_name
        self._bucket = client.bucket(bucket_name)

    def write_packet(self, case_id: str, packet: AssessmentPacket) -> str:
        object_name = f"cases/{case_id}/input.json"
        payload = json.dumps(asdict(packet), separators=(",", ":"), sort_keys=True)
        self._bucket.blob(object_name).upload_from_string(payload, content_type="application/json")
        return f"gs://{self._bucket_name}/{object_name}"

    def read_packet(self, packet_uri: str) -> AssessmentPacket:
        prefix = f"gs://{self._bucket_name}/cases/"
        if not packet_uri.startswith(prefix) or not packet_uri.endswith("/input.json"):
            raise ValueError("packet URI must name a case input in the configured bucket")
        object_name = packet_uri.removeprefix(f"gs://{self._bucket_name}/")
        payload = self._bucket.blob(object_name).download_as_text()
        return AssessmentPacket(**json.loads(payload))


class GooglePubSubCasePublisher:
    """Publishes only a case identifier, never the assessment packet itself."""

    def __init__(self, project_id: str, topic_id: str, client: Any | None = None) -> None:
        if client is None:
            from google.cloud import pubsub_v1

            client = pubsub_v1.PublisherClient()
        self._client = client
        self._topic_path = client.topic_path(project_id, topic_id)

    def publish(self, case_id: str) -> str:
        data = json.dumps({"case_id": case_id}, separators=(",", ":")).encode("utf-8")
        return self._client.publish(self._topic_path, data=data).result(timeout=10)
