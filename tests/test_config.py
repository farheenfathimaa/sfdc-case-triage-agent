from __future__ import annotations

import pytest

from sfdc_triage.config import Settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example-org.my.salesforce.com", "https://example-org.my.salesforce.com"),
        ("https://example-org.my.salesforce.com/", "https://example-org.my.salesforce.com"),
        ("  https://login.salesforce.com  ", "https://login.salesforce.com"),
    ],
)
def test_login_url_is_normalized(raw: str, expected: str) -> None:
    settings = Settings(_env_file=None, sf_login_url=raw)
    assert settings.sf_login_url == expected
