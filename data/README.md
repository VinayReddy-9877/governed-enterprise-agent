# Historical incident data

Source: Incident Management Process Enriched Event Log, Amaral, C., Fantinato, M., & Peres, S. (2018). UCI Machine Learning Repository. CC BY 4.0. DOI: https://doi.org/10.24432/C57S4H

The data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The original CSV is unmodified in the final downloadable project. It is excluded from Git tracking. Download the original archive from the [dataset page](https://archive.ics.uci.edu/dataset/498/incident%2Bmanagement%2Bprocess%2Benriched%2Bevent%2Blog) if the file is missing.

Full replays verified 141,712 rows, 36 input columns and 24,918 unique incidents. The CSV SHA-256 is `fd184bbfd62329cfe093e99da2ea7071905f2ead91900b448eb2635870821bef`. Each recorded run retrieved all 24,918 incident snapshots over 1,246 MCP pages with an exact ordered match, zero records returned in two unauthorized identity checks, and a valid audit chain. See the JSON reports in `reports/`.

From the repository root, with the virtual environment active:

```powershell
python -m evaluation.real_incidents data/incident_event_log.csv
```

If the CSV is absent, use the automatic download and replay:

```powershell
python -m evaluation.real_incidents --download
```

The downloader extracts only the expected CSV and checks the published counts before replacing the local file. The command rejects a partial dataset. If network access fails, manually extract the official archive into `data/` and use the first command. The live downloader was previously blocked by network restrictions; the full replay was executed on the supplied original CSV instead.

The importer selects the latest event per incident by update timestamp and modification count (ties follow source row order). Priority levels 1–2 map to `high`, levels 3–4 to `normal`. This is a historical snapshot, not a prediction of priority or a reconstruction of original permissions. It retains incident IDs and selected coded fields; the source has no ticket text. The replay checks all imported ticket IDs, titles and mapped priorities against paginated MCP outputs, checks that two other demo identities see no archive records, verifies the audit chain, and records local p95 page latency. The report records the input file SHA-256 and actual counts. It does not measure incident resolution quality or live LLM accuracy.

To also import the records into the local console's database, stop the API first:

```powershell
python -m evaluation.real_incidents data/incident_event_log.csv --import-state state
```

Restart the API with the usual local demo settings. Use bearer token `demo-historical-demo-alex` and submit `my tickets`. The console shows the first page. The archive is assigned to a separate synthetic demo tenant and operator; do not infer the original company's authorization policies from this mapping. Only use the demo credentials locally. Re-importing replaces previously imported `INC` records in that archive tenant.

The existing 150-case synthetic evaluation remains separate. Its approval and security labels are intentional test cases, not historical ServiceNow outcomes.

After uploading the project to GitHub, the optional **Historical incident replay** workflow under Actions runs the same download and replay and uploads the JSON report. It requires network access to UCI and has not been run on GitHub during local verification.
