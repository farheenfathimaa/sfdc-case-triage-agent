# Screenshots

Drop the images listed below into this folder. Once they are here, the main
README can embed them.

## Requested images

| Filename | What to capture | Suggested source |
| --- | --- | --- |
| `check-salesforce.png` | Successful `make check-salesforce` output | Terminal |
| `salesforce-oauth-policies.png` | External Client App → Policies, with Client Credentials Flow enabled and Run As set | Salesforce Setup |
| `approvals-pending.png` | A pending proposal with category, priority, and reply draft | `GET /approvals?status=pending` in a browser or terminal |
| `webhook-approve.png` | Signed webhook response and the approval response | Terminal |
| `salesforce-case-priority.png` | The Case in Salesforce after approval, showing the new Priority | Salesforce |
| `salesforce-task-draft.png` | The created Task with the reply draft as its description | Salesforce |
| `jaeger-trace.png` | A triage/approval trace in Jaeger (only if you run the compose stack) | `http://localhost:16686` |

## Before publishing

- Redact your Salesforce **username**, **org domain**, **consumer key**, and
  **consumer secret**.
- Redact customer data if the Case descriptions contain any.
- Keep the screenshots focused on the app, not on unrelated browser tabs.

Preferred format: PNG, reasonably cropped, under ~500 KB each.
