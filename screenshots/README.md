# Screenshots

Drop the final images in this folder with the exact filenames below. Once they
are correct and redacted, the main README embeds them. Full capture commands are
in [`docs/VALIDATION.md`](../docs/VALIDATION.md#5-screenshots).

## Checklist

| Filename | What to capture | Current status |
| --- | --- | --- |
| `check-salesforce.png` | Successful `make check-salesforce` output | Present; redact the org domain |
| `salesforce-oauth-policies.png` | External Client App → Policies with Client Credentials Flow enabled and Run As set | Present; redact the email/username |
| `approvals-pending.png` | A pending proposal showing category, priority, and reply draft | Retake: the current image is an empty Swagger response |
| `webhook-approve.png` | Signed webhook response and the approval response | Missing |
| `salesforce-case-priority.png` | The Case after approval, showing the new Priority | Missing |
| `salesforce-task-draft.png` | The created Task with the reply draft as its Description | Missing |
| `jaeger-trace.png` | A triage/approval trace in Jaeger | Missing; start `docker compose up -d jaeger` first |

## Before publishing

- Redact the Salesforce **username**, **email**, **org domain**, **consumer
  key**, and **consumer secret**.
- Redact customer data if the Case descriptions contain any.
- Keep the screenshots focused on the app, not on unrelated browser tabs.
- Preferred format: PNG, reasonably cropped, under ~500 KB each.
