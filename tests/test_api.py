from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from sfdc_triage.app import create_app
from sfdc_triage.hmac_auth import compute_signature
from sfdc_triage.llm import MockLLM
from sfdc_triage.models import ApprovalStatus
from sfdc_triage.store import ApprovalStore

SECRET = "test-webhook-secret"


def build_app(settings, fake_salesforce):
    store = ApprovalStore(settings.approval_db_path)
    app = create_app(
        settings, salesforce=fake_salesforce, llm=MockLLM(), store=store
    )
    return app, store


def signed_post(
    client: TestClient,
    body: Any,
    *,
    secret: str = SECRET,
    include_header: bool = True,
):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if include_header:
        headers["X-Webhook-Signature"] = compute_signature(secret, raw)
    return client.post("/webhook", content=raw, headers=headers)


def queue_one(client: TestClient, case_id: str) -> dict[str, Any]:
    response = signed_post(client, {"case_id": case_id})
    assert response.status_code == 202, response.text
    return response.json()


def test_webhook_queues_pending_without_writing(
    settings, sample_case, fake_salesforce
) -> None:
    app, store = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        data = queue_one(client, sample_case.id)

        assert data["status"] == "pending"
        pending = store.get(data["approval_id"])
        assert pending is not None
        assert pending.status == ApprovalStatus.pending
        assert pending.case_id == sample_case.id
        assert pending.result.reply_draft
        assert fake_salesforce.get_case_calls == [sample_case.id]
        assert fake_salesforce.updates == []
        assert fake_salesforce.tasks == []
        assert len(store.list()) == 1


def test_webhook_rejects_invalid_signature(
    settings, sample_case, fake_salesforce
) -> None:
    app, store = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        response = signed_post(
            client, {"case_id": sample_case.id}, secret="wrong-secret"
        )
    assert response.status_code == 401
    assert fake_salesforce.get_case_calls == []
    assert store.list() == []


def test_webhook_rejects_missing_signature(
    settings, sample_case, fake_salesforce
) -> None:
    app, _ = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        response = signed_post(
            client, {"case_id": sample_case.id}, include_header=False
        )
    assert response.status_code == 401
    assert fake_salesforce.get_case_calls == []


def test_webhook_rejects_tampered_body(
    settings, sample_case, fake_salesforce
) -> None:
    app, _ = build_app(settings, fake_salesforce)
    original = json.dumps({"case_id": sample_case.id}).encode()
    tampered = json.dumps({"case_id": "500000000000009AAA"}).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Signature": compute_signature(SECRET, original),
    }
    with TestClient(app) as client:
        response = client.post("/webhook", content=tampered, headers=headers)
    assert response.status_code == 401
    assert fake_salesforce.get_case_calls == []


def test_webhook_rejects_malformed_json(settings, fake_salesforce) -> None:
    app, _ = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        response = signed_post(client, b"this is not json")
    assert response.status_code == 400
    assert fake_salesforce.get_case_calls == []


def test_webhook_rejects_invalid_case_id(settings, fake_salesforce) -> None:
    app, _ = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        response = signed_post(client, {"case_id": "not-a-salesforce-id"})
    assert response.status_code == 400
    assert fake_salesforce.get_case_calls == []


def test_webhook_returns_404_for_unknown_case(settings) -> None:
    from tests.conftest import FakeSalesforce

    fake = FakeSalesforce()
    app, _ = build_app(settings, fake)
    with TestClient(app) as client:
        response = signed_post(client, {"case_id": "500000000000009AAA"})
    assert response.status_code == 404


def test_approve_applies_priority_and_task_once(
    settings, sample_case, fake_salesforce
) -> None:
    app, store = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        queued = queue_one(client, sample_case.id)
        pending = store.get(queued["approval_id"])
        assert pending is not None

        response = client.post(f"/approve/{queued['approval_id']}")
        assert response.status_code == 200, response.text
        applied = response.json()
        assert applied["already_applied"] is False
        assert applied["approval"]["status"] == "applied"
        assert applied["approval"]["salesforce_task_id"] == "00T000000000001AAA"

        assert fake_salesforce.updates == [
            (sample_case.id, {"Priority": "High"})
        ]
        assert len(fake_salesforce.tasks) == 1
        task = fake_salesforce.tasks[0]
        assert task["what_id"] == sample_case.id
        assert task["description"] == pending.result.reply_draft

        second = client.post(f"/approve/{queued['approval_id']}")
        assert second.status_code == 200
        assert second.json()["already_applied"] is True
        assert len(fake_salesforce.updates) == 1
        assert len(fake_salesforce.tasks) == 1

        stored = store.get(queued["approval_id"])
        assert stored is not None
        assert stored.status == ApprovalStatus.applied


def test_approve_unknown_returns_404(
    settings, sample_case, fake_salesforce
) -> None:
    app, _ = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        response = client.post("/approve/does-not-exist")
    assert response.status_code == 404


def test_failed_update_marks_approval_failed_and_blocks_retry(
    settings, sample_case, fake_salesforce
) -> None:
    fake_salesforce.fail_update = RuntimeError("salesforce update boom")
    app, store = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        queued = queue_one(client, sample_case.id)
        response = client.post(f"/approve/{queued['approval_id']}")
        assert response.status_code == 502
        stored = store.get(queued["approval_id"])
        assert stored is not None
        assert stored.status == ApprovalStatus.failed
        assert "boom" in (stored.error or "")
        assert fake_salesforce.tasks == []

        retry = client.post(f"/approve/{queued['approval_id']}")
        assert retry.status_code == 409
        assert len(fake_salesforce.updates) == 1


def test_task_failure_marks_failed_after_priority_update(
    settings, sample_case, fake_salesforce
) -> None:
    fake_salesforce.fail_task = RuntimeError("task boom")
    app, store = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        queued = queue_one(client, sample_case.id)
        response = client.post(f"/approve/{queued['approval_id']}")
        assert response.status_code == 502
        stored = store.get(queued["approval_id"])
        assert stored is not None
        assert stored.status == ApprovalStatus.failed
        assert len(fake_salesforce.updates) == 1
        assert len(fake_salesforce.tasks) == 1

        retry = client.post(f"/approve/{queued['approval_id']}")
        assert retry.status_code == 409
        assert len(fake_salesforce.tasks) == 1


def test_list_and_get_approvals(
    settings, sample_case, fake_salesforce
) -> None:
    app, _ = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        queued = queue_one(client, sample_case.id)

        listing = client.get("/approvals")
        assert listing.status_code == 200
        assert [item["id"] for item in listing.json()] == [
            queued["approval_id"]
        ]

        pending_only = client.get("/approvals", params={"status": "pending"})
        assert pending_only.status_code == 200
        assert len(pending_only.json()) == 1

        applied_only = client.get("/approvals", params={"status": "applied"})
        assert applied_only.status_code == 200
        assert applied_only.json() == []

        detail = client.get(f"/approvals/{queued['approval_id']}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "pending"

        missing = client.get("/approvals/does-not-exist")
        assert missing.status_code == 404


def test_health_and_shutdown(settings, fake_salesforce) -> None:
    app, _ = build_app(settings, fake_salesforce)
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "mock_llm": True,
            "polling_enabled": False,
        }
        root = client.get("/")
        assert root.status_code == 200
        assert root.json()["docs"] == "/docs"
    assert fake_salesforce.closed is True
