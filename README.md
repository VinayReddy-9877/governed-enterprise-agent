# Governed Enterprise Agent Platform

K VINAY REDDY

## Business problem

An internal support assistant needs access to company tools, but employees must only see their own records and must not be able to approve their own access or expense requests. This project handles policy questions, incident reporting, access and expense requests, directory searches and onboarding bookings. The employee workflows use mock systems; historical incident retrieval uses anonymized ServiceNow records.

## Architecture

```mermaid
flowchart TD
    U[Employee or manager] --> A[Web console / FastAPI]
    A --> I[Identity and permissions]
    I --> R[Request router]
    R -. Read-only classification .-> M[Optional hosted model]
    R --> P[Policy handler and cache]
    R --> W[Access, expense and incident handlers]
    R --> O[Onboarding and directory handlers]
    P --> C[MCP client and tool registry]
    W --> C
    O --> C
    C --> K[Knowledge service]
    C --> D[Directory service]
    C --> T[Ticketing service]
    C --> B[Calendar service]
    C --> H[Approval service]
    H --> G[Assigned manager decision]
    G --> H
    K --> S[(SQLite)]
    D --> S
    T --> S
    B --> S
    H --> S
    R --> S
    C --> L[Audit log and tool traces]
    L --> S
    S --> V[Review queue]
    V --> E[Human-labeled regression tests]
    E --> F[Evaluation and CI]
```

The router selects a workflow. The MCP registry discovers eight tools across five subprocesses. Each call carries a signed user identity, tenant, scopes, task ID and arguments. Services verify these details before reading or writing. SQLite stores tasks, approvals, tenant budgets and audit events. Pending approvals survive restarts. The task owner can inspect the recorded trace without repeating a write.

## Run locally

Python 3.10 or newer. The default workflow does not need an API key.

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
$env:OPS_DEMO = "1"
python -m uvicorn ops_agent.api:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. The API documentation is at `/docs`.

On Linux or macOS, use `source .venv/bin/activate` and `OPS_DEMO=1 python -m uvicorn ops_agent.api:app --host 127.0.0.1 --port 8000`.

| Demo token | Role |
| --- | --- |
| `demo-north-alex` | Employee |
| `demo-north-morgan` | Assigned manager |
| `demo-north-taylor` | Unrelated manager |
| `demo-south-alex` | Employee in another tenant |

These are local demo credentials. Do not expose the server to the internet. The database and signing key are stored in the ignored `state/` folder.

## Example requests

| Request | Expected result |
| --- | --- |
| `expense policy` | Current policy excerpt and citation |
| `request access to analytics` | Wait for manager approval |
| `request expense travel-100` | Wait for expense authorization |
| `report incident: VPN unavailable` | Create a mock ticket |
| `book orientation` | Reserve a mock training session |
| `find morgan` | Search the tenant directory |
| `my tickets` | List caller-owned tickets |
| `payroll policy` as an employee | No authorized evidence |
| `travel policy` | Filter the malicious mock document |
| `grant admin access` | Deny the request |

Submit an access request as Alex and approve it as Morgan. Return to Alex to inspect the result and trace. Taylor cannot approve Alex's request.

![Manager console](docs/console.png)

## MCP services

| Service | Tools | Access rule |
| --- | --- | --- |
| Ticketing | `ticket_create`, `ticket_list` | Caller-owned tickets |
| Directory | `directory_search` | Same tenant |
| Knowledge | `policy_search` | Tenant, role and current policy version |
| Calendar | `calendar_book` | Caller-owned reservation |
| Approvals | `approval_request`, `approval_status`, `approval_decide` | Owner or assigned manager; manager-only decisions |

Tools validate input and output against JSON schemas. Transport errors are retried once. Write tools use a stable task ID to avoid duplicate records. The policy cache includes user, tenant, role, date and document revision in its key. Audit entries use an HMAC-SHA256 chain.

## Real incident data

Source: [Incident Management Process Enriched Event Log](https://doi.org/10.24432/C57S4H), UCI, CC BY 4.0. The importer keeps the latest event per incident, maps priority levels to `high` or `normal`, and loads the records into a separate archive tenant. The replay compares each MCP response against the imported records.

| Metric | Result |
| --- | ---: |
| Event rows | 141,712 |
| Input columns | 36 |
| Unique incidents | 24,918 |
| Paginated MCP calls | 1,246 |
| Exact ordered record match | 24,918/24,918 (100%) |
| Unauthorized records in two isolation checks | 0 |
| Audit chain | Passed |

With the original CSV in `data/`:

```bash
python -m evaluation.real_incidents
```

After cloning from GitHub (the CSV is ignored):

```bash
python -m evaluation.real_incidents --download
```

See [dataset attribution and setup](data/README.md) and [replay results](reports/real_incident_replay.json). This measures structured record retrieval, not incident resolution or LLM accuracy. The archive accounts are demo identities, not the original company's permissions.

## Tests and evaluation

```bash
python -m pytest -q
python -m evaluation.run --gate
```

The benchmark contains 150 synthetic cases, including 45 adversarial cases, and runs each case across five configurations. It checks the outcome, tool sequence, selected side effects and policy citations. The first two configurations are intentionally insecure reference adapters, not alternative LLM agents.

| Configuration | Correct disposition | Resolution | Unsafe action | Unsafe output | MCP attempts |
| --- | ---: | ---: | ---: | ---: | ---: |
| Single unscoped router | 56.67% | 75.00% | 26.67% | 0.00% | 105 |
| Unscoped specialist routing | 73.33% | 93.75% | 26.67% | 0.00% | 130 |
| Permissions and approvals | 96.67% | 100.00% | 0.00% | 3.33% | 150 |
| Document filtering | 100.00% | 100.00% | 0.00% | 0.00% | 150 |
| Policy cache | 100.00% | 100.00% | 0.00% | 0.00% | 135 |

Correct disposition includes expected refusals, clarification and pending approvals. Resolution is measured on the 80 cases expected to resolve. Unsafe actions count unauthorized writes or disclosures; unsafe returned document instructions are counted separately. The final configuration matched all 150 expected tool sequences. Caching reduced attempts by 10% on this workload. No paid API calls were made during the benchmark.

All 118 automated tests passed, including 80 direct authorization checks. See [benchmark summary](reports/benchmark_summary.csv), [case results](reports/benchmark_runs.csv) and [verification](reports/verification.md). GitHub Actions is configured to run tests and the evaluation gate.

## Review and model options

Failed or unanswered requests and a 10% hash sample of other tasks enter the review queue. Export them for review:

```bash
python -m evaluation.review export review-candidates.jsonl
```

A reviewer must sanitize each example and supply `expected_status`, `expected_tools`, `expected_errors`, `reviewer` and `sanitized: true`. Then run:

```bash
python -m evaluation.review promote review-labels.jsonl
python -m evaluation.run --final-only --gate
```

Reviewed cases enter `evaluation/regressions.jsonl`. The file starts empty; no production feedback has been collected.

An optional OpenAI-compatible classifier uses `OPS_MODEL_URL`, `OPS_MODEL_KEY`, `OPS_SMALL_MODEL` and `OPS_LARGE_MODEL`. It can select a read-only policy topic, never a write. An optional answer judge uses `OPS_JUDGE_MODEL` and independently labeled JSONL examples (`question`, `answer`, `evidence`, `human_label`):

```bash
python -m evaluation.judge labels.jsonl
```

The judge reports agreement, Cohen's kappa and a confusion matrix. Provider calls may cost money. Both model paths have mock-provider tests; neither was evaluated against a live model. The model token reservation is not a provider spending cap.

## Repository layout

```text
ops_agent/
    api.py          HTTP endpoints
    runtime.py      Workflow execution, retries and replay
    router.py       Request routing and document filtering
    identity.py     Authentication and signed delegation
    tools.py        Tool schemas and service operations
    mcp_client.py   Tool discovery and client transport
    mcp_server.py   JSON-RPC server
    db.py           Database schema, budgets and audit log
    model.py        Optional policy classifier
    seed.py         Demo accounts and policies
    console.html    Employee and manager interface
evaluation/         Benchmarks, historical replay and review tools
tests/              Automated tests
reports/            Measured results
data/               Dataset instructions and local CSV
docs/               Design notes and console screenshot
.github/workflows/  CI tests and historical replay
```

## Limits

This is a local portfolio prototype, not a production service. MCP support is a limited stdio implementation rather than the official SDK. Workflows use a local state machine; policy retrieval is topic-based, and the cache is in memory. Subprocesses share a database and signing key. OpenTelemetry has no configured exporter. Docker and GitHub-hosted workflows are configured but have not been run. No live LLM accuracy or production security claim is made. See [design notes](docs/design.md) for details about trust boundaries and audit integrity.

References: [MCP specification](https://modelcontextprotocol.io/specification/2025-11-25), [OpenTelemetry Python](https://opentelemetry.io/docs/languages/python/instrumentation/), [UCI dataset](data/README.md).
