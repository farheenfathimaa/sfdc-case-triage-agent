# Closing the remaining validation gaps

This document is the checklist for turning the "not validated" rows in the
[README](../README.md#live-validation) into validated rows. Every command is run
from the repository root with the virtual environment active:

```bash
cd ~/codesss/sfdc-case-triage-agent
source .venv/bin/activate
```

Live runs need `MOCK_LLM=false`, a Groq key, and real Salesforce credentials in
`.env`. Groq `groq/openai/gpt-oss-20b` is the only LLM provider used by this
project.

> Keep `.env`, `secrets/`, and `dist/` out of git. They are already ignored.

## Status snapshot

| Gap | Close it with |
| --- | --- |
| Permission set not deployed; Run As is System Administrator | [Section 1](#1-deploy-the-least-privilege-permission-set) |
| JWT bearer flow not exercised live | [Section 2](#2-validate-the-jwt-bearer-flow) |
| SOQL polling not exercised live | [Section 3](#3-validate-soql-polling) |
| Compose + Jaeger/OTLP not exercised live | OTLP verified; [Section 4](#4-validate-compose--jaegerotlp) reproduces it and captures the UI screenshot |
| Four screenshots missing; one existing screenshot is wrong | [Section 5](#5-screenshots) |

## 1. Deploy the least-privilege permission set

### 1a. Build a deployable zip

The repository keeps the permission set in source-control format. Build a
Metadata API zip from it:

```bash
bash scripts/build_permissionset_zip.sh
ls -l dist/Case_Triage_Agent.zip
```

### 1b. Deploy it

**Option A — Workbench (no CLI install):**

1. Open <https://workbench.developerforce.com> and log in to the target org.
2. Select **Migration → Deploy**.
3. Choose `dist/Case_Triage_Agent.zip`.
4. Set **Test Level** to `NoTestRun` for a Developer/trial org.
5. Click **Deploy** and confirm the result shows `Case Triage Agent` with no
   component failures.

**Production orgs reject `NoTestRun`.** Salesforce requires a test level for
production deployments. Choose `RunLocalTests` (it runs every local Apex test
and can fail on an unrelated failing test), or skip the zip and create the
permission set manually — the exact permissions are listed in
[Section 1c](#1c-create-a-restricted-integration-user). Manual creation is the
fastest reliable path for a permission set on a production org.

**Option B — Salesforce CLI:**

```bash
# one-time install if needed
npm install --global @salesforce/cli

# log in to your My Domain
sf org login web --alias triage-org \
  --instance-url "https://YOUR-DOMAIN.my.salesforce.com"

# build the zip, then deploy the extracted metadata directory
bash scripts/build_permissionset_zip.sh
tmp="$(mktemp -d)"
unzip -q dist/Case_Triage_Agent.zip -d "$tmp"
sf project deploy start --metadata-dir "$tmp/unpackaged" --target-org triage-org
```

If `--metadata-dir` is unavailable in your CLI version, use Workbench (Option A).

### 1c. Create a restricted integration user

Do **not** reuse the System Administrator you used for the first live run.

1. Setup → **Users → Users → New User**.
2. Fill in:
   - **First Name / Last Name:** `Case Triage Agent`
   - **Email:** your admin email
   - **Username:** a unique email-format value, for example
     `case-triage-agent@your-org.example`. The domain does not have to receive
     mail, but the whole value must be unique in Salesforce.
   - **User License:** `Salesforce Integration` if available; otherwise
     `Salesforce`.
   - **Profile:** `Minimum Access - API Only Integrations` if available;
     otherwise `Minimum Access - Salesforce`; otherwise `Standard User`.
3. Save, then set **Active** and confirm the user can log in only via API.
   - If `Salesforce Integration` / `Cloud Integration User` has no matching
     profile available in the org, use **User License: Salesforce** with
     **Profile: Minimum Access - Salesforce** instead. The permission set grants
     API Enabled and the needed object/field access.
4. Setup → **Permission Sets → Case Triage Agent → Manage Assignments → Add
   Assignment** and assign the integration user.

#### Give the integration user a Case to triage

The seeded Cases are owned by the admin, and a restricted user may not be able
to see them. Either:

- Open one seeded Case in Salesforce → **Change Owner** to the integration
  user, or
- Add a sharing rule / manual share that gives the integration user read access
  to one Case.

Without this, `make check-salesforce` can return `0 case(s)` and the webhook can
fail with `Case ... was not found`. Transferring ownership of one Case is enough
for the validation run.

#### Create the permission set manually

If deployment tests are not worth the wait, create it in Setup:

1. Setup → **Permission Sets → New**.
2. Label `Case Triage Agent`; API Name `Case_Triage_Agent`; Save.
3. **System → System Permissions → Edit** → enable:
   - **API Enabled**
   - **Access Activities**
   - **Edit Tasks**

   Save. Salesforce has no Task object-level Read/Create/Edit/Delete
   checkboxes; Tasks and Events are activities. `Edit Tasks` is what lets the
   app create the follow-up Task, and it also allows deleting Tasks. Salesforce
   does not offer a create/edit-without-delete option for activities.
4. **Apps → Object Settings** → select each object, click **Edit**, then set:
   - **Account:** Read only.
   - **Case:** Read + Edit (no Create, no Delete).
   - **Task:** no object permissions section exists; use the system permissions
     from step 3 instead.
5. Still under Object Settings → **Case** → field permissions:
   - `Case.Priority`: Read + Edit.
   - `Case.Subject`, `Case.Description`, `Case.Status`, `Case.AccountId`: Read.
6. Under Object Settings → **Task** → field permissions:
   - `Task.Subject`, `Task.Description`, `Task.WhatId`, `Task.Status`,
     `Task.Priority`: Read + Edit.
   - `Task.OwnerId`: Read.
   - Some Task fields are already selected by default and cannot be changed;
     that is normal.

The equivalent XML is in
[`salesforce/Case_Triage_Agent.permissionset-meta.xml`](../salesforce/Case_Triage_Agent.permissionset-meta.xml).

### 1d. Point the External Client App at the integration user

1. Setup → **External Client App Manager** → your app → **Policies**.
2. Edit **Run As (Username)** and enter the integration user's **Username**
   exactly as shown in Setup → Users → Users. Not the email, not the display
   name.
3. Confirm **Enable Client Credentials Flow** is still checked.
4. Save and wait a few minutes for the policy to propagate.

### 1e. Re-run the live checks

```bash
make check-salesforce
```

Expected: `OAuth: OK` and `SOQL: OK`, exactly as before, but now as the
restricted user.

Then repeat the signed webhook + approval flow from the
[README demo runbook](../README.md#demo-runbook). If it still succeeds, the
least-privilege path is validated.

Optional negative check: temporarily remove **Edit** on `Case` from the
permission set, restart nothing, and call `POST /approve/{id}` on a pending
proposal. It should fail with a Salesforce permission error, and the approval
should move to `failed`. Restore the permission afterward.

## 2. Validate the JWT bearer flow

Keep the client-credentials configuration in a safe place so you can switch back.

### 2a. Generate a key pair

```bash
mkdir -p secrets
rm -f secrets/server.key secrets/server.crt
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 365 \
  -keyout secrets/server.key -out secrets/server.crt \
  -subj "/CN=sfdc-case-triage-agent"
openssl x509 -in secrets/server.crt -noout -subject
```

Salesforce's **Use digital signatures** upload expects an X.509 certificate.
`openssl rsa -pubout` produces a bare public key, which Salesforce rejects. The
command above creates a self-signed certificate and its private key.

`secrets/` is git-ignored. Never commit `server.key`.

### 2b. Configure the app for JWT

1. Setup → **External Client App Manager** → your app → **Settings**.
2. Under OAuth Settings, enable **Use digital signatures** and upload
   `secrets/server.crt`.
3. Enable **JWT Bearer Flow** in the app's OAuth flows.
4. Under **Policies**, set **Permitted Users** to
   **Admin approved users are pre-authorized**, then grant the integration user
   access to the app (profile or permission set / app assignment).
5. Edit `.env`:

```dotenv
SF_AUTH_FLOW=jwt
SF_CLIENT_ID=your-consumer-key
SF_JWT_SUBJECT=case-triage-agent@your-org.example
SF_JWT_AUDIENCE=https://YOUR-DOMAIN.my.salesforce.com
SF_JWT_PRIVATE_KEY_PATH=./secrets/server.key
# SF_CLIENT_SECRET is not used by the JWT bearer flow.
```

### 2c. Run the read-only check

```bash
make check-salesforce
```

Expected:

```text
Auth flow: jwt
OAuth: OK (instance YOUR-DOMAIN.my.salesforce.com)
SOQL: OK (...)
```

Then send one signed webhook and approve it to prove the write path also works
with JWT. Restore `SF_AUTH_FLOW=client_credentials` (and remove the JWT-only
values) when finished.

## 3. Validate SOQL polling

The poller is the documented fallback because CDC/Pub-Sub is not implemented.

1. Edit `.env`:

```dotenv
POLLING_ENABLED=true
POLL_INTERVAL_SECONDS=30
POLL_LOOKBACK_SECONDS=300
```

2. Restart the app:

```bash
make run
```

3. In another terminal, confirm the health flag:

```bash
curl -s http://localhost:8000/health
# {"status":"ok","mock_llm":false,"polling_enabled":true}
```

4. Create new Cases after the app has started:

```bash
.venv/bin/python scripts/seed_cases.py
```

5. Watch the app log for `poller.queued`, then list pending proposals:

```bash
curl -s 'http://localhost:8000/approvals?status=pending' | .venv/bin/python -m json.tool
```

6. Approve one of the polled proposals to prove the full path.
7. Set `POLLING_ENABLED=false` again when finished.

## 4. Validate compose + Jaeger/OTLP

> **Already verified on 2026-12-08.** Jaeger was started with compose and an
> OTLP-enabled app container exported a 10-span triage trace. The trace summary
> is in [`examples/jaeger-trace-summary.txt`](../examples/jaeger-trace-summary.txt).
> Use this section to reproduce it and capture the UI screenshot.

`http://localhost:16686` returns `ERR_CONNECTION_REFUSED` when the Jaeger
container is stopped. Start it first.

### 4a. Start Jaeger

```bash
docker compose up -d jaeger
docker compose ps
curl -s http://localhost:16686/api/services
```

The last command should return JSON such as `{"data":[...]}`. If not:
```bash
docker compose logs jaeger
docker ps -a --filter name=jaeger
```

`COLLECTOR_OTLP_ENABLED=true` is already set in `docker-compose.yml`, and the
app service already points at `http://jaeger:4318/v1/traces`.

### 4b. Free port 8000

A local `make run` server also uses port 8000. Stop it with `Ctrl+C`, then check:

```bash
ss -ltnp | grep ':8000' || echo "port 8000 is free"
```

### 4c. Start the full stack

```bash
docker compose up -d --build
docker compose ps
curl -s http://localhost:8000/health
```

`/health` must report `"mock_llm":false`.

### 4d. Generate a trace and inspect it

Run the signed webhook + approve block from the
[README demo runbook](../README.md#demo-runbook) against port 8000, then:

1. Open <http://localhost:16686>.
2. Set **Service** to `sfdc-case-triage-agent`.
3. Click **Find Traces**.
4. Open the most recent trace and confirm it contains the agent and approval
   spans.

That page is the source for `screenshots/jaeger-trace.png`.

### 4e. Tear down

```bash
docker compose down          # keep the SQLite volume
# docker compose down -v     # also delete the approval database
```

## 5. Screenshots

Put the final images in `screenshots/` with these exact names:

| File | What it must show | Status |
| --- | --- | --- |
| `check-salesforce.png` | Successful `make check-salesforce` | Present, **redact org domain** |
| `salesforce-oauth-policies.png` | Client Credentials Flow enabled + Run As | Present, **redact email/username** |
| `approvals-pending.png` | A pending proposal with category, priority, reply draft | **Retake** (current image is an empty Swagger response) |
| `webhook-approve.png` | Webhook response + approval response | Missing |
| `salesforce-case-priority.png` | Case after approval with the new Priority | Missing |
| `salesforce-task-draft.png` | Created Task with the reply draft as Description | Missing |
| `jaeger-trace.png` | Triage/approval trace in Jaeger | Missing |

### 5a. Redact the two existing images

- `check-salesforce.png` shows `YOUR-DOMAIN.my.salesforce.com`. Blur or replace
  the org domain before publishing.
- `salesforce-oauth-policies.png` shows your contact email and Run As username.
  Blur or replace both.

Free tools: `flameshot` (rectangle + blur), `gnome-screenshot`, or an image
editor. Re-save over the same filenames.

### 5b. `approvals-pending.png` (retake)

Use a real pending proposal. If `/approvals?status=pending` is empty, send a new
signed webhook for a seeded Case and do **not** approve it.

Terminal version (recommended, easier to redact):

```bash
curl -s 'http://localhost:8000/approvals?status=pending' | .venv/bin/python -m json.tool
```

Screenshot the JSON showing `"status": "pending"`, `category`, `priority`, and
`reply_draft`.

### 5c. `webhook-approve.png`

In one terminal, run this and screenshot both JSON responses:

```bash
CASE_ID=$(sed -nE 's/^Created Case ([A-Za-z0-9]+):.*/\1/p' /tmp/seed.out | head -n1)
SECRET=$(grep '^WEBHOOK_HMAC_SECRET=' .env | cut -d= -f2- | tr -d '\r\n')
BODY="{\"case_id\":\"$CASE_ID\"}"
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.* //')

RESP=$(curl -sS -X POST http://localhost:8000/webhook \
  -H 'Content-Type: application/json' \
  -H "X-Webhook-Signature: sha256=$SIG" \
  --data "$BODY")
echo "Webhook: $RESP"

APPROVAL_ID=$(printf '%s' "$RESP" | .venv/bin/python -c "import json,sys;print(json.load(sys.stdin)['approval_id'])")
echo "Approval:"
curl -s -X POST "http://localhost:8000/approve/$APPROVAL_ID" | .venv/bin/python -m json.tool
```

Redact the org domain if it scrolls into view.

### 5d. `salesforce-case-priority.png`

After the approval succeeds, open the Case in Lightning:

```text
https://YOUR-DOMAIN.lightning.force.com/lightning/r/Case/<CASE_ID>/view
```

Screenshot the highlights panel with the new **Priority**. Use the `case_id`
from the webhook JSON. Blur customer names if the org contains real data.

### 5e. `salesforce-task-draft.png`

Open the Task returned as `salesforce_task_id`:

```text
https://YOUR-DOMAIN.lightning.force.com/lightning/r/Task/<TASK_ID>/view
```

Screenshot the **Description** field containing the reply draft. Blur anything
customer-specific.

### 5f. `jaeger-trace.png`

Follow [Section 4](#4-validate-compose--jaegerotlp), then screenshot the trace
detail page at <http://localhost:16686> with the spans expanded.

## 6. After the images are corrected

Tell the maintainer the images are ready. The README will then embed the
screenshots and the validation table can be updated from "not exercised" to
"validated".
