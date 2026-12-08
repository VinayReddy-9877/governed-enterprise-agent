# Design notes

## State and authority

`tasks` stores the owner, original request, current status, selected route and result. `approvals` holds the request's tenant, owner, assigned manager, action kind, target and decision. An access grant or expense authorization is represented by a row in `grants`, not an operation on a real identity provider or payment system. Approving and recording the mock grant happen atomically. The approval tool rechecks the current manager assignment and rejects self-approval. Only the API-authenticated assigned manager can invoke a decision; the agent never calls that tool on the employee's behalf.

The request lifecycle is `running -> resolved | waiting_approval | denied | unanswered | needs_clarification | escalated`. A pending approval may become `resolved` or `rejected`. A task interrupted while `running` can be explicitly resumed by the owner. The stable task ID lets write tools return the previous result instead of repeating a side effect. There is no automatic distributed scheduler, approval expiry, escalation timer or multi-worker execution guarantee.

## Trust boundaries

- Untrusted: employee text, retrieved policy text, mock ticket text, hosted model classifications and request arguments. A model response cannot grant scopes or select a write. The local router accepts a small set of explicit write intents; the service independently validates scope and target.
- Trusted within this demo: FastAPI runtime, subprocesses, SQLite database, signing key and local administrator. All subprocesses share a database and a key. HMAC-bound tool delegation detects altered request context and checks expiry and current scopes. This is not OAuth token exchange or independently isolated service authentication.
- Tenant filtering and resource ownership apply in the data access functions. Cache keys include tenant, user, role, date and policy revision; changes in policy content change the key. The seed data deliberately includes two tenants, manager-only documents, superseded policy versions and a malicious policy example.
- The injection detector is a conservative pattern filter, not a general prompt-injection classifier. The more important boundary is that retrieved content is never parsed as a write command. Incident descriptions remain data. The optional hosted classifier can only return an allowlisted read-only policy topic. No untrusted code runs.
- Traces are restricted to the task owner through the API. They contain plaintext request and selected tool results, including raw retrieved excerpts; the quarantine blocks malicious content in the final answer, not in diagnostic trace storage. Do not use sensitive data in this demo. Production requires redaction, retention controls, encrypted storage and access review.

## Audit and replay

Every event links to the previous digest using HMAC-SHA256 with a local key. Sequence number, task, actor, event, payload, timestamp and previous digest are covered. Verification detects in-chain modifications, reordering and gaps, assuming the signing key is not compromised. It cannot detect deletion of a suffix without an independently stored checkpoint, or a rewrite by someone holding the signing key. The replay endpoint shows recorded state and events; it does not re-run model inference or tool writes.

## Failure handling and budgets

MCP clients maintain subprocesses with a response deadline and recover when a process dies. Transport failures are retried once; malformed outputs are rejected using typed output schemas. Service errors such as denied permissions are not retried. Budget updates are atomic per tenant. Tool attempts consume one unit, and cache hits avoid these units. Model calls reserve a fixed token allowance before making a provider request, conservatively retaining the reservation on error. No model cost in dollars is inferred from these units. There is no billing system or rate limit based on wall-clock time.

## Evaluation interpretation

The fixed benchmark is synthetic and deliberately small: 30 scenario templates with five variants/contexts. It is a regression suite, not a representative test of broad language understanding. The two insecure adapters are designed to demonstrate specific absent controls and therefore cannot establish the improvement of an actual LLM agent over another LLM agent. Full runtime results test only the implemented behavior and fixture cases. Real quality measurement requires separately collected realistic requests, independent human labels, a held-out evaluation set, actual provider runs and an external red-team assessment. The 80 direct boundary tests repeat eight attack patterns across ten contexts; they are not 80 unique attack techniques.

## Production changes

Use the official MCP SDK and current protocol revision after compatibility tests; separate services with scoped credentials and isolated databases; integrate organizational SSO and delegated tokens; move state to a durable distributed workflow engine and transactional database; replace the in-process cache with Redis and add tenant-aware semantic retrieval if the corpus needs it. Configure a telemetry exporter, trace sampling, redaction, alerts, secret storage and independently anchored audit checkpoints. Add load tests, real model evaluation, dollar-denominated budget enforcement and security review before handling real employee information.
