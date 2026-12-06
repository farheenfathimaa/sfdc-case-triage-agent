from __future__ import annotations

from sfdc_triage.models import ApprovalStatus, TriageOutcome, TriageResult
from sfdc_triage.store import ApprovalStore


def test_create_get_and_list_pending(store, sample_case) -> None:
    outcome = TriageOutcome(
        case=sample_case,
        result=TriageResult(
            category="billing", priority="Medium", reply_draft="A reply"
        ),
        steps=2,
    )
    change = store.create_pending(outcome)
    assert change.status == ApprovalStatus.pending
    assert change.case_id == sample_case.id
    assert change.case_number == sample_case.case_number
    assert change.result.reply_draft == "A reply"
    assert change.created_at.tzinfo is not None

    fetched = store.get(change.id)
    assert fetched is not None
    assert fetched.id == change.id
    assert store.get("missing") is None

    listed = store.list(status=ApprovalStatus.pending)
    assert [item.id for item in listed] == [change.id]
    assert store.list(status=ApprovalStatus.applied) == []


def test_claim_is_atomic_and_idempotent(store, sample_outcome) -> None:
    change = store.create_pending(sample_outcome)
    claimed = store.claim_for_apply(change.id)
    assert claimed is not None
    assert claimed.status == ApprovalStatus.applying

    assert store.claim_for_apply(change.id) is None

    applied = store.mark_applied(change.id, "00T000000000001AAA")
    assert applied is not None
    assert applied.status == ApprovalStatus.applied
    assert applied.salesforce_task_id == "00T000000000001AAA"
    assert applied.applied_at is not None
    assert store.claim_for_apply(change.id) is None


def test_mark_failed_redacts_secret(store, sample_outcome) -> None:
    change = store.create_pending(sample_outcome)
    store.claim_for_apply(change.id)
    failed = store.mark_failed(change.id, "client_secret=super-secret-value")
    assert failed is not None
    assert failed.status == ApprovalStatus.failed
    assert failed.error is not None
    assert "super-secret-value" not in failed.error
    assert "[REDACTED]" in failed.error


def test_claim_missing_returns_none(store) -> None:
    assert store.claim_for_apply("missing") is None


def test_seen_cases_only_once(store, sample_case) -> None:
    assert store.mark_seen(sample_case.id) is True
    assert store.mark_seen(sample_case.id) is False


def test_meta_values(store) -> None:
    assert store.get_meta("last_poll") is None
    store.set_meta("last_poll", "2026-01-01T00:00:00+00:00")
    assert store.get_meta("last_poll") == "2026-01-01T00:00:00+00:00"
    store.set_meta("last_poll", "2026-01-02T00:00:00+00:00")
    assert store.get_meta("last_poll") == "2026-01-02T00:00:00+00:00"
