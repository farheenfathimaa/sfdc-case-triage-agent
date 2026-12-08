# Sample outputs

These files are abridged, sanitized samples from a real run on 2026-12-08
against a Salesforce Developer/trial org with client-credentials OAuth and
Groq `openai/gpt-oss-20b`.

Sanitization:

- The org's My Domain is shown as `your-org.my.salesforce.com`.
- Salesforce Case, Task, and account identifiers are replaced with
  `5000000000000NNN`, `00T0000000000NNN`, and similar placeholders.
- Approval `run_id` and `approval_id` values are the real UUIDs from the run;
  they are random and not sensitive.

No Salesforce write happens before `POST /approve/{id}`. These samples show the
read/triage side (`webhook-response.json`, `pending-approval.json`) and the
approved write (`approve-response.json`).

| File | What it is |
| --- | --- |
| `check-salesforce.txt` | Output of `make check-salesforce` |
| `webhook-response.json` | `POST /webhook` 202 response |
| `pending-approval.json` | One item from `GET /approvals?status=pending` |
| `approve-response.json` | `POST /approve/{id}` response |
| `jaeger-trace-summary.txt` | Span summary of a real OTLP trace exported to Jaeger |
