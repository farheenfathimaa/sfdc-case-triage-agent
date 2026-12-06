from __future__ import annotations

import pytest
from pydantic import ValidationError

from sfdc_triage.config import Settings
from sfdc_triage.models import (
    CaseCategory,
    CasePriority,
    CaseRecord,
    TriageResult,
)


def test_settings_default_max_steps_and_flow() -> None:
    settings = Settings(_env_file=None)
    assert settings.max_agent_steps == 5
    assert settings.sf_auth_flow == "client_credentials"


def test_triage_result_normalises_llm_values() -> None:
    result = TriageResult(
        category="Account-Access",
        priority="high",
        reply_draft="Hello",
    )
    assert result.category == CaseCategory.account_access
    assert result.priority == CasePriority.high


def test_triage_result_rejects_empty_reply() -> None:
    with pytest.raises(ValidationError):
        TriageResult(category="other", priority="Low", reply_draft="")


def test_case_record_maps_salesforce_fields(sample_case_dict: dict) -> None:
    case = CaseRecord.from_salesforce(sample_case_dict)
    assert case.id == sample_case_dict["Id"]
    assert case.case_number == "00001001"
    assert case.is_closed is False
    assert "attributes" not in case.prompt_dict()
