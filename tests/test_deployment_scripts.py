from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def run_dry_script(name: str) -> str:
    completed = subprocess.run(
        ["bash", str(ROOT / "scripts" / name), "neuraconcept-rubricops-2026", "asia-south1", "--dry-run"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def test_provision_dry_run_lists_durable_resources_and_least_privilege_grants():
    """Catches a provisioning script that omits a resource or broadens a workload identity."""

    output = run_dry_script("provision-hackathon.sh")

    for service in (
        "firestore.googleapis.com",
        "pubsub.googleapis.com",
        "storage.googleapis.com",
        "aiplatform.googleapis.com",
        "cloudscheduler.googleapis.com",
    ):
        assert service in output
    for role in (
        "roles/aiplatform.user",
        "roles/datastore.user",
        "roles/storage.objectCreator",
        "roles/storage.objectViewer",
        "roles/pubsub.publisher",
    ):
        assert role in output
    assert "roles/editor" not in output
    assert "roles/owner" not in output
    assert "storage buckets add-iam-policy-binding" in output
    assert "pubsub topics add-iam-policy-binding" in output
    assert "--public-access-prevention" in output
    assert "firestore indexes composite create" in output
    assert "field-path=status" in output
    assert "field-path=created_at" in output
    assert not any(
        "projects add-iam-policy-binding" in line
        and ("roles/storage.object" in line or "roles/pubsub.publisher" in line)
        for line in output.splitlines()
    )


def test_deploy_dry_run_creates_two_private_services_and_an_authenticated_push_subscription():
    """Catches a deploy script that exposes a service or skips the Pub/Sub push identity."""

    output = run_dry_script("deploy-hackathon.sh")

    assert "rubricops-api" in output
    assert "rubricops-worker" in output
    assert "--no-allow-unauthenticated" in output
    assert "rubricops-worker-push" in output
    assert "rubricops-dispatch-outbox" in output
    assert "cloud scheduler jobs create http" in output
    assert "/tasks/retry-dispatches" in output
    assert "--push-auth-service-account" in output
    assert "--push-auth-token-audience" in output
    assert "RUBRICOPS_API_AUDIENCE" in output
    assert "RUBRICOPS_TEACHER_AUDIENCE" in output
