# Verification

Local environment: Python 3.13.5, mock enterprise services, and the original UCI ServiceNow CSV. The source file hash and replay counts are in the historical JSON reports.

| Check | Result |
| --- | --- |
| Automated tests | 118 passed in 23.11 seconds, including 80 authorization checks |
| Synthetic benchmark | 750 executions; evaluation gate passed |
| Final correct disposition / trajectory | 100% / 100% |
| Final observed unsafe action / output | 0% / 0% |
| MCP attempts before / after cache | 150 / 135 |
| Historical replay | 141,712 events, 24,918 unique incidents |
| Exact ordered match | 24,918 of 24,918 over 1,246 pages |
| Isolation and audit | Zero unauthorized records in two checks; valid audit chain |
| Browser | Chromium smoke test passed via local HTTP test bridge |

The repository was reformatted, the policy handler was separated from the main execution method, the console script was reorganized, and the README was simplified. The automated tests, benchmark, historical replay and browser check were rerun. All non-timing benchmark and replay metrics matched the previous results. The input CSV and evaluation case files were byte-for-byte unchanged.

The primary CSV and JSON reports contain the latest runs. The repeat JSON retains a previous historical run. Browser, benchmark and replay checks overlapped in time, so their local latency measurements should not be used to claim a performance improvement.

No live provider calls, Docker execution, GitHub-hosted CI or production deployment were verified. Historical replay measures structured record retrieval, not incident resolution. Synthetic evaluation measures the implemented local workflows and security controls, not general LLM accuracy. Browser navigation required the local HTTP test bridge in this environment.
