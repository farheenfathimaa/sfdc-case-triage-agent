# Salesforce Case Triage Agent

An LLM tool-calling agent that reads Salesforce Cases, proposes a category, priority, and reply draft, and **writes nothing until a human explicitly approves the change**. It uses FastAPI, OAuth 2.0, OpenTelemetry, and a deterministic mock LLM for CI, and it runs entirely on free tooling.

The design goal is simple: automate the reading, reasoning, and drafting, but keep every Salesforce mutation behind an approval endpoint with an auditable local record.

## What it does

1. A signed webhook (or the optional SOQL poller) supplies a Salesforce Case id.
2. The agent fetches the Case and runs a bounded tool loop of at most 5 steps.
3. The agent proposes a structured result: `category`, `priority`, and `reply_draft`.
4. The proposal is stored locally in SQLite with status `pending`. **No Salesforce write occurs.**
5. A human reviews `GET /approvals` and calls `POST /approve/{id}`.
6. Only then does the app update `Case.Priority` and create a follow-up `Task` containing the reply draft.

The reply draft becomes a Task description. The app never sends email and never claims that a reply was sent.

## Architecture

```mermaid
flowchart LR
    SF[(Salesforce<br/>Cases / Accounts)]
    SF -->|REST + SOQL reads| API
    WH[Signed webhook<br/>POST /webhook] -->|HMAC verified| API
    P[SOQL poller<br/>optional] -.->|new Cases| API
    API[FastAPI app] --> AG[Agent loop<br/>max 5 steps]
    AG --> T1[search_cases]
    AG --> T2[get_account_context]
    AG --> T3[draft_reply]
    AG --> T4[set_priority]
    T1 --> SF
    T2 --> SF
    T3 --> LLM[LiteLLM<br/>or MockLLM]
    T4 --> AG
    AG --> ST[(SQLite approval store)]
    ST -->|pending proposal| H[Human reviewer]
    H -->|POST /approve/id| AP[Approval endpoint]
    AP -->|PATCH Case.Priority| SF
    AP -->|POST Task| SF
    API --> OTEL[OpenTelemetry<br/>console or OTLP/Jaeger]
    AG --> OTEL
    AP --> OTEL

    classDef write stroke:#c00,stroke-width:2px;
    class AP write;
```

Salesforce writes happen only in the red approval path. The seed script is a separate, explicitly invoked operator tool. CDC/Pub-Sub is not implemented; the dashed poller path is the built-in new-case trigger and is disabled by default.

## Safety model

- **No write before approval.** Every tool exposed to the LLM is read-only or local-only. `set_priority` records a proposal; it does not call Salesforce.
- **Atomic approval claim.** SQLite moves a record `pending -> applying` with a conditional `UPDATE`, so two concurrent approval calls cannot apply the same change twice.
- **Idempotent re-approval.** Approving an already `applied` record returns it with `already_applied: true`.
- **Failed approvals stop.** A failed apply is marked `failed`; retrying returns HTTP 409 and requires manual review.
- **Signed webhooks.** `POST /webhook` verifies `X-Webhook-Signature` using HMAC-SHA256 over the raw body and fails closed when the secret is empty.
- **Secrets from the environment only.** Tokens and client secrets are held in memory, marked `repr=False`, redacted from log/error text, and never returned by an endpoint.
- **Bounded agent loop.** The agent stops after `MAX_AGENT_STEPS` (default 5) and asks the model for strict JSON with one repair attempt.
- **Structured output validation.** Pydantic validates category, priority, and reply draft; malformed model output is repaired once or rejected.

## Agent tools

The model can call exactly these four tools:

| Tool | Writes to Salesforce? | Purpose |
| --- | --- | --- |
| `search_cases` | No | Search Cases by subject, description, case number, or id. |
| `get_account_context` | No | Read the Case's Account details. |
| `draft_reply` | No | Ask the LLM for a first-response draft; returns text only. |
| `set_priority` | No | Record a local `Low` / `Medium` / `High` proposal for this run. |

`search_cases` accepts a `limit` of 1-10 (default 5). `set_priority` and `draft_reply` only operate on the current Case.

The required final object is:

```json
{
  "category": "billing | technical | account_access | how_to | feature_request | other",
  "priority": "Low | Medium | High",
  "reply_draft": "A concise, honest first-response draft."
}
```

If the model called `set_priority`, that proposed priority overrides the priority in the final JSON. This keeps the tool result and the stored proposal consistent.

## Quick start (mock LLM, no API key)

Prerequisites: Python 3.11+, `make`, and `openssl`. Docker is optional and covered below.

```bash
# From the repository root
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Set at least a webhook secret in `.env`:

```dotenv
WEBHOOK_HMAC_SECRET=replace-with-a-long-random-string
MOCK_LLM=true
```

Run the tests (they use fakes and make no external calls):

```bash
make test
# Equivalent:
# MOCK_LLM=true OTEL_ENABLED=false .venv/bin/python -m pytest -q
```

Start the API:

```bash
make run
# or
uvicorn sfdc_triage.app:app --host 0.0.0.0 --port 8000 --reload
```

Check the health endpoint:

```bash
curl -s http://localhost:8000/health
```

`MOCK_LLM=true` replaces only the LLM. Triage requests still need real Salesforce credentials because the app reads the Case from your org. The mock mode is primarily for tests, CI, and the deterministic demo path.

Before starting the app with live Salesforce credentials, check OAuth and read-only SOQL access:

```bash
make check-salesforce
# Equivalent:
# .venv/bin/python scripts/check_salesforce.py
```

The script only runs a `LIMIT 1` query and never writes to Salesforce.

### Common startup errors

- `env file .../.env not found`: run `cp .env.example .env` before `docker compose up`.
- `python: not found`: use `python3.11` (or activate the virtual environment). The Makefile defaults to `python3`; inside an activated venv that is the venv interpreter.
- `ModuleNotFoundError: No module named 'sfdc_triage'`: the virtual environment is not active, or the package was not installed. Run `source .venv/bin/activate` and `pip install -r requirements-dev.txt`, then start the app from that shell.
- `invalid_grant: request not supported on this domain`: the client credentials flow is using `https://login.salesforce.com` or `https://test.salesforce.com`. Set `SF_LOGIN_URL` to your org's My Domain URL, such as `https://yourdomain.my.salesforce.com`.
- `invalid_grant: no client credentials user enabled`: the External Client App does not have a Run As user, or client credentials is not enabled in both the app Settings and Policies. Set a Run As integration user in the Policies tab, enable client credentials in both places, and assign the `Case_Triage_Agent` permission set to that user.
- `model_not_found` from Groq or another provider: the model in `LLM_MODEL` is unavailable to your key. List models with the provider API and update `LLM_MODEL`.
- `make test` does not need Salesforce or LLM keys. It uses fakes and `MOCK_LLM`.

## Salesforce setup

You need a Salesforce Developer Edition org and an OAuth integration. The app supports two OAuth 2.0 flows.

### 1. Create the OAuth integration

**Client credentials** (`SF_AUTH_FLOW=client_credentials`)

- Create an External Client App (or the equivalent OAuth integration in your org).
- Enable the client credentials flow and configure its run-as user.
- Record the consumer key as `SF_CLIENT_ID` and the consumer secret as `SF_CLIENT_SECRET`.
- Set `SF_LOGIN_URL` to your org's **My Domain URL**, for example `https://yourdomain.my.salesforce.com`. Salesforce rejects client credentials on `https://login.salesforce.com` and `https://test.salesforce.com` with `invalid_grant: request not supported on this domain`.
- The integration user must be allowed to access Cases, Accounts, and Tasks through the permission set and sharing model.

**JWT bearer** (`SF_AUTH_FLOW=jwt`)

- Create a Connected App with digital certificates enabled.
- Set `SF_LOGIN_URL` to `https://login.salesforce.com` (or `https://test.salesforce.com` for a sandbox).
- Upload the public certificate and note the consumer key.
- Set `SF_CLIENT_ID` to the consumer key.
- Set `SF_JWT_SUBJECT` to the integration user's username.
- Set `SF_JWT_AUDIENCE` to the login URL (or leave it blank to use `SF_LOGIN_URL`).
- Put the private key at `SF_JWT_PRIVATE_KEY_PATH` (default `./secrets/server.key`) or supply PEM text in `SF_JWT_PRIVATE_KEY`.
- Authorize the Connected App for the integration user.

The exact Salesforce UI labels change over time. Use your org's current OAuth setup screens and confirm the configured run-as user can read the relevant records.

### 2. Deploy the least-privilege permission set

The metadata file is [`salesforce/Case_Triage_Agent.permissionset-meta.xml`](salesforce/Case_Triage_Agent.permissionset-meta.xml). Deploy it with your normal Salesforce Metadata API or SFDX workflow, then assign it to the integration user.

It grants:

- The **API Enabled** system permission, which the integration user needs to call the Salesforce REST API.
- Read-only access to Accounts.
- Read access to Cases, with field-level edit permission for `Case.Priority` only.
- Read access to the Case fields listed in the metadata; the SOQL query also selects standard fields such as `CaseNumber`, `Origin`, `IsClosed`, `CreatedDate`, and `LastModifiedDate`, so verify field-level access in your org.
- Create/edit access to Tasks, including `Task.WhatId`, `Task.Description`, `Task.Status`, and `Task.Priority`.

It does **not** grant `ViewAllRecords` or `ModifyAllRecords`. The integration user can only see and update records that Salesforce sharing allows. If the poller or webhook cannot find a Case, check sharing rules, org-wide defaults, and the integration user's role.

This metadata was written for the standard Case, Account, and Task objects. It has not been deployed to a live org in this environment, so validate it in your org before relying on it.

### 3. Configure and verify

```bash
cp .env.example .env
# Fill in SF_CLIENT_ID, SF_CLIENT_SECRET, and either flow's extra fields.
# Keep MOCK_LLM=true first to validate Salesforce reads without an LLM key.
```

A quick read-only check is to start the app and call the webhook with a real Case id. The seed script creates records, so only run it when you intend to write sample data.

## Configuration

Copy `.env.example` to `.env`. Everything is environment-driven; `.env` is git-ignored and secrets are never accepted as API input.

### Salesforce

| Variable | Default | Notes |
| --- | --- | --- |
| `SF_LOGIN_URL` | `https://login.salesforce.com` | For client credentials, use your org's My Domain URL. JWT can use the generic login URL. |
| `SF_API_VERSION` | `v62.0` | REST API version in request paths. |
| `SF_AUTH_FLOW` | `client_credentials` | `client_credentials` or `jwt`. |
| `SF_CLIENT_ID` | empty | OAuth consumer key. |
| `SF_CLIENT_SECRET` | empty | Required for client credentials; optional for refresh. |
| `SF_JWT_SUBJECT` | empty | Integration user's username for JWT. |
| `SF_JWT_AUDIENCE` | login URL | JWT audience; blank falls back to `SF_LOGIN_URL`. |
| `SF_JWT_PRIVATE_KEY_PATH` | `./secrets/server.key` | Path to the PEM private key. |
| `SF_JWT_PRIVATE_KEY` | empty | Raw PEM alternative to the path. |
| `SF_TOKEN_TTL_SECONDS` | `3600` | Fallback TTL when the token response omits one. |
| `SF_TIMEOUT_SECONDS` | `30` | Per-request HTTP timeout. |
| `SF_MAX_RETRIES` | `3` | Retries for transport errors and 429/5xx responses. |
| `SF_BACKOFF_BASE_SECONDS` | `0.5` | Exponential backoff base. |
| `SF_MAX_BACKOFF_SECONDS` | `8` | Backoff cap; also caps `Retry-After`. |

### LLM and agent

| Variable | Default | Notes |
| --- | --- | --- |
| `MOCK_LLM` | `true` in `.env.example` | `true` uses the deterministic mock; no key needed. |
| `LLM_MODEL` | `groq/openai/gpt-oss-20b` | Any LiteLLM model string. Groq model names change; list available models with the Groq models API. |
| `LLM_TEMPERATURE` | `0` | Sampling temperature. |
| `LLM_MAX_TOKENS` | `1024` | Maximum completion tokens. |
| `LLM_TIMEOUT_SECONDS` | `60` | LLM request timeout. |
| `MAX_AGENT_STEPS` | `5` | Hard cap on agent tool turns. |
| `GROQ_API_KEY` | empty | Read directly by LiteLLM for Groq. |
| `GEMINI_API_KEY` | empty | Read directly by LiteLLM for Gemini. |

For Gemini, set `MOCK_LLM=false`, `LLM_MODEL=gemini/<current-model-name>`, and `GEMINI_API_KEY=...`. Provider model names change, so check the provider's current model list before setting `LLM_MODEL`.

### Webhook, storage, polling, and observability

| Variable | Default | Notes |
| --- | --- | --- |
| `WEBHOOK_HMAC_SECRET` | empty | Required for webhooks; empty fails closed. |
| `APPROVAL_DB_PATH` | `./data/approvals.sqlite3` | Local SQLite file. |
| `POLLING_ENABLED` | `false` | Enables the SOQL polling fallback. |
| `POLL_INTERVAL_SECONDS` | `60` | Delay between poll cycles. |
| `POLL_LOOKBACK_SECONDS` | `300` | Initial lookback on the first poll. |
| `OTEL_ENABLED` | `true` | Enables tracing setup. |
| `OTEL_EXPORTER` | `console` | `console`, `otlp`, or `none`. |
| `OTEL_EXPORTER_ENDPOINT` | `http://localhost:4318/v1/traces` | OTLP HTTP endpoint. |
| `OTEL_SERVICE_NAME` | `sfdc-case-triage-agent` | Resource service name. |
| `LOG_LEVEL` | `INFO` | JSON log level. |

## API

Interactive docs are available at `/docs`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Service name and links. |
| `GET` | `/health` | `status`, `mock_llm`, and `polling_enabled`. |
| `POST` | `/webhook` | Verify HMAC, triage a Case, store a pending proposal. Returns 202. |
| `GET` | `/approvals` | List proposals; optional `status` and `limit` (1-200). |
| `GET` | `/approvals/{id}` | Get one proposal. |
| `POST` | `/approve/{id}` | Apply the proposal to Salesforce. |

### Webhook contract

Header:

```text
X-Webhook-Signature: sha256=<hex digest>
```

Body:

```json
{ "case_id": "500000000000001AAA" }
```

The body must be valid JSON with a 15- or 18-character alphanumeric Salesforce id. The signature is computed over the exact raw request body. A leading `sha256=` is optional for simple senders, but the documented form includes it.

Example:

```bash
BODY='{"case_id":"500000000000001AAA"}'
SIG=$(printf '%s' "$BODY" \
  | openssl dgst -sha256 -hmac "$WEBHOOK_HMAC_SECRET" \
  | sed 's/^.* //')
curl -sS -X POST http://localhost:8000/webhook \
  -H 'Content-Type: application/json' \
  -H "X-Webhook-Signature: sha256=$SIG" \
  --data "$BODY"
```

Response:

```json
{
  "run_id": "…",
  "approval_id": "…",
  "status": "pending"
}
```

Then review and approve:

```bash
curl -sS 'http://localhost:8000/approvals?status=pending'
curl -sS -X POST 'http://localhost:8000/approve/<approval_id>'
```

On approval, the app:

1. Updates `Case.Priority` to the proposed priority.
2. Creates a Task with `WhatId` set to the Case id and the reply draft as its description.
3. Marks the proposal `applied` and stores the Task id.

The approval endpoints have no built-in authentication. Put the service behind a trusted network, reverse proxy, SSO, or another authentication layer before exposing it.

## New-case trigger: SOQL polling, not CDC/Pub-Sub

The requested trigger was CDC/Pub-Sub "if feasible". It is **not implemented**. Salesforce Change Data Capture and Platform Events require Pub/Sub API access (gRPC + Avro) plus event configuration, which is outside the scope of this free, minimal deployment.

Instead, set `POLLING_ENABLED=true` to use SOQL polling:

- The first cycle queries Cases created after `now - POLL_LOOKBACK_SECONDS`.
- Later cycles re-query with a 60-second overlap.
- `seen_cases` in SQLite deduplicates by Case id across process restarts.
- A failed triage is logged and skipped; the Case is already marked seen and is not retried automatically.

Polling only sees Cases the integration user is allowed to read. For near-real-time behavior, build a signed relay that calls `POST /webhook` from your Salesforce automation, or add Pub/Sub support later.

## Observability

- **JSON logs** include `run_id`, `case_id`, `approval_id`, `event`, and other structured fields where available.
- **Token redaction** covers common secret keys in log messages, exception text, and stored approval errors.
- **OpenTelemetry spans** include `webhook.triage`, `triage.agent_run`, `agent.step`, `agent.tool.<name>`, `agent.finalize`, `approval.apply`, and `poller.triage_case`.
- The default exporter is the console. Set `OTEL_EXPORTER=otlp` for an OTLP/HTTP collector.

The included compose stack starts Jaeger and sends traces to it. Jaeger UI: `http://localhost:16686`.

## Docker

```bash
cp .env.example .env
# Fill in the Salesforce and webhook settings you need.
docker compose up --build
```

Services:

- App: `http://localhost:8000`
- Jaeger UI: `http://localhost:16686`
- SQLite data: named volume `triage_data` mounted at `/app/data`

The app container runs as a non-root user and has a health check against `/health`. The image is built from `python:3.11-slim` and installs the package from `pyproject.toml`.

To stop and remove the data volume:

```bash
docker compose down -v
```

## Demo runbook

With live Salesforce credentials configured:

1. Start the stack with `docker compose up --build` (or run `make run`).
2. Run `python scripts/seed_cases.py` and copy one of the printed Case ids.
3. Send a signed webhook as shown in [Webhook contract](#webhook-contract).
4. Open `http://localhost:8000/approvals?status=pending` and review the proposed category, priority, and reply draft.
5. Call `POST /approve/{approval_id}`.
6. Verify in Salesforce that the Case priority changed and a Task was created with the draft as its description.
7. If using compose, open Jaeger at `http://localhost:16686` and inspect the triage and approval spans.

Set `MOCK_LLM=false` and a provider key for a live LLM; otherwise the deterministic mock produces the draft. The approval step is intentionally manual. Re-running the webhook creates a new pending proposal, not a new automatic write.

## Seed data

After configuring live Salesforce credentials:

```bash
python scripts/seed_cases.py
```

The script creates 10 sample Cases, reuses the first Account it can read if one exists, and creates Cases without an Account otherwise. It does not de-duplicate: running it again creates another 10 Cases. It is deliberately excluded from the automated test suite.

The samples span login/access, billing, how-to, feature request, API errors, locked accounts, billing address, webhooks, SSO, and dashboard timeouts.

## Tests and CI

Run the suite:

```bash
make test
```

Verified result in this environment:

```text
$ make test
MOCK_LLM=true OTEL_ENABLED=false .venv/bin/python -m pytest -q
........................................................................ [ 93%]
.....                                                                    [100%]
80 passed in 1.67s
```

The tests use a fake Salesforce client, scripted LLM responses, and mocked HTTP transports. They do not call Salesforce, Groq, Gemini, or Jaeger. Covered areas include:

- OAuth client credentials, JWT assertion creation, refresh, invalidation, and 401 retry.
- Salesforce queries, SOQL escaping, retries, backoff, `Retry-After`, and API-error parsing.
- HMAC verification and fail-closed behavior.
- All four tools, tool arguments, priority aliases, and current-case enforcement.
- Agent tool loop, step cap, structured-output repair, and priority override.
- Webhook signature enforcement and the approval gate.
- SQLite pending/claim/applied/failed transitions and polling dedupe.
- JSON logging redaction and OpenTelemetry span creation.

CI (`.github/workflows/ci.yml`) runs on Python 3.11 with `MOCK_LLM=true`, checks `compileall`, and runs `pytest -q`.

## Project layout

```text
.
├── .github/workflows/ci.yml
├── .env.example
├── .dockerignore
├── .gitignore
├── Dockerfile
├── LICENSE
├── Makefile
├── README.md
├── docker-compose.yml
├── pyproject.toml
├── requirements.txt
├── requirements-dev.txt
├── salesforce/
│   └── Case_Triage_Agent.permissionset-meta.xml
├── scripts/
│   ├── check_salesforce.py
│   └── seed_cases.py
├── src/sfdc_triage/
│   ├── agent.py          # bounded tool loop and structured result
│   ├── app.py            # FastAPI webhook, approvals, health
│   ├── auth.py           # OAuth client credentials / JWT / refresh
│   ├── config.py         # environment settings
│   ├── exceptions.py
│   ├── hmac_auth.py
│   ├── llm.py            # LiteLLM + deterministic MockLLM
│   ├── logging_setup.py
│   ├── models.py
│   ├── polling.py        # SOQL polling fallback
│   ├── salesforce.py     # REST client, retries, error parsing
│   ├── store.py          # SQLite approval store
│   ├── tools.py          # four agent tools
│   └── tracing.py
└── tests/
    ├── conftest.py
    ├── test_agent.py
    ├── test_api.py
    ├── test_auth.py
    ├── test_hmac.py
    ├── test_logging.py
    ├── test_models.py
    ├── test_polling.py
    ├── test_salesforce.py
    ├── test_store.py
    ├── test_tools.py
    └── test_tracing.py
```

## Mocked vs. live

| Capability | Mock / test mode | Live mode |
| --- | --- | --- |
| LLM | Deterministic keyword `MockLLM`; not a trained classifier | LiteLLM with Groq or Gemini free-tier key |
| Salesforce reads | Fake client in tests | Real REST/SOQL with OAuth |
| Salesforce writes | Fake client records calls | `PATCH Case.Priority` and `POST Task` after approval |
| Webhook | Real HMAC code exercised in tests | Real signed HTTP request |
| Tracing | In-memory/disabled in tests | Console or OTLP/Jaeger |
| External network calls in tests | None | Depends on configured providers |

The mock LLM uses keyword heuristics to choose a category and priority, then produces a generic honest acknowledgement draft. It exists to exercise the full pipeline without API keys. Do not read its output as model quality or accuracy.

## Limitations and not-tested items

This repository was built and tested without live Salesforce credentials or live LLM keys. Therefore:

- **No live validation** of Salesforce OAuth, REST/SOQL calls, the seed script, or the permission set metadata.
- **No live validation** of Groq or Gemini calls, including provider-specific tool-calling behavior.
- **No end-to-end Jaeger test.** Tracing is covered by tests that inspect span data, and compose wiring is checked by configuration, not by a live trace export.
- **CDC/Pub-Sub is not implemented.** Polling is the only built-in new-case trigger.
- **The mock LLM is not a classifier.** It is a deterministic test double.
- **SQLite is local and single-instance.** Do not run multiple app replicas against the same SQLite file expecting coordinated approval claiming without rethinking storage.
- **Approval writes are not transactional across Salesforce.** If the priority update succeeds and Task creation fails, the Case has the new priority but no Task. The approval is marked `failed`, retries return 409, and manual cleanup is required. There is no compensating rollback.
- **No authentication on `/approvals` or `/approve`.** Protect these endpoints before exposing the service.
- **No email or case-comment delivery.** The reply draft is stored as a Task description only.
- **No PII redaction before live LLM calls.** Case subjects and descriptions are sent to the configured provider. Review data-handling requirements before using production customer data.
- **No retention or cleanup job** for the SQLite approval database.
- **No rate limiting, queue, or worker pool.** The app processes requests in-process.
- **No Salesforce attachment or rich-text handling.**
- **The optional poller can skip a Case** after a triage failure because the Case is marked seen before triage succeeds.
- **No compatibility claim** for every Salesforce edition or API version. The default is `v62.0`.

## License

MIT. See [`LICENSE`](LICENSE).
