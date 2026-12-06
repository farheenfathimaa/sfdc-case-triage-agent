"""Create 10 sample Cases in the configured Salesforce Developer Edition org.

Run after configuring .env:
    python scripts/seed_cases.py

The script is not run against a live org by the automated test suite. Re-running
it creates another 10 Cases; it does not de-duplicate.
"""

from __future__ import annotations

import asyncio
import sys

from sfdc_triage.config import Settings
from sfdc_triage.exceptions import ConfigurationError, SalesforceError
from sfdc_triage.logging_setup import configure_logging
from sfdc_triage.salesforce import SalesforceClient

SAMPLE_CASES: list[tuple[str, str, str]] = [
    (
        "Cannot log in after password reset",
        "I reset my password but the new password is rejected. I am locked out "
        "and need access before tomorrow.",
        "High",
    ),
    (
        "Duplicate charge on invoice",
        "Our latest invoice shows the same subscription charge twice. Please "
        "review the billing details on the account.",
        "Medium",
    ),
    (
        "How do I export reports to CSV?",
        "I need to export a report for a weekly review. Where is the CSV export "
        "option in the reports page?",
        "Low",
    ),
    (
        "Feature request: dark mode",
        "It would help our team if the dashboard had a dark mode option.",
        "Low",
    ),
    (
        "API returns 500 on bulk update",
        "The bulk update endpoint is returning HTTP 500 for some records. The "
        "same payload works when submitted one record at a time.",
        "High",
    ),
    (
        "Account locked - urgent access issue",
        "Several users are locked out and cannot sign in. This is blocking the "
        "morning support shift.",
        "High",
    ),
    (
        "Update billing address",
        "Please update the billing address on our account to the new office "
        "location.",
        "Medium",
    ),
    (
        "Webhook not firing for new records",
        "Our webhook stopped receiving events after the last configuration "
        "change. No errors are visible on our side.",
        "Medium",
    ),
    (
        "Question about SSO configuration",
        "We are evaluating single sign-on and want to confirm which metadata "
        "fields are required for our identity provider.",
        "Low",
    ),
    (
        "Intermittent timeout on dashboard",
        "The main dashboard occasionally times out during the afternoon. A "
        "refresh usually loads it again.",
        "Medium",
    ),
]


async def main() -> int:
    settings = Settings()
    configure_logging(settings.log_level)
    client = SalesforceClient(settings)
    try:
        account = await client.find_first_account()
        if account is None:
            print("No Account found; creating Cases without AccountId.")
        else:
            print(f"Using Account {account.id} ({account.name or 'unnamed'}).")

        created = 0
        for subject, description, priority in SAMPLE_CASES:
            case_id = await client.create_case(
                subject=subject,
                description=description,
                priority=priority,
                account_id=account.id if account else None,
            )
            created += 1
            print(f"Created Case {case_id}: {subject}")
        print(f"Created {created} sample Cases.")
        return 0
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except SalesforceError as exc:
        print(f"Salesforce error: {exc}", file=sys.stderr)
        return 1
    finally:
        await client.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
