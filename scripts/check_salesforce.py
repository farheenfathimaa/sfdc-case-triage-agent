"""Read-only Salesforce connectivity check.

Usage:
    python scripts/check_salesforce.py

Fetches an OAuth token and runs a LIMIT 1 SOQL query. It never writes to
Salesforce, so it is safe to run before creating sample data.
"""

from __future__ import annotations

import asyncio
import sys
from urllib.parse import urlparse

import httpx

from sfdc_triage.auth import SalesforceAuth
from sfdc_triage.config import Settings
from sfdc_triage.exceptions import TriageError
from sfdc_triage.logging_setup import configure_logging
from sfdc_triage.salesforce import SalesforceClient


async def main() -> int:
    settings = Settings()
    configure_logging(settings.log_level)
    print(f"Login URL: {settings.sf_login_url}")
    print(f"Auth flow: {settings.sf_auth_flow}")

    try:
        async with httpx.AsyncClient(timeout=settings.sf_timeout_seconds) as http:
            auth = SalesforceAuth(settings, http)
            token = await auth.get_token()
            print(f"OAuth: OK (instance {urlparse(token.instance_url).netloc})")

            client = SalesforceClient(settings, http_client=http, auth=auth)
            cases = await client.query_cases(limit=1)
            print(f"SOQL: OK ({len(cases)} case(s) returned)")
            if cases:
                print(f"First case: {cases[0].case_number or cases[0].id}")
        return 0
    except TriageError as exc:
        print(f"Salesforce check failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - diagnostic fallback
        print(f"Unexpected error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
