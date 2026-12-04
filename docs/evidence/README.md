# Evidence folder (D6, D8)

| File | Produced by | When |
|---|---|---|
| `guardrail-tests.md` | `pytest -v` in ai-assistant-service | committed |
| `smoke-test-results.md` | `docker compose --profile tools run --rm smoke-tests` | after `docker compose up` with your Azure `.env` |
| `rag-test-qa.md` | `python eval/run_experiments.py --rag-evidence` | after ingestion |
| `audit-log-sample.json`, `vector-stats.json`, `ingestion-runs.json`, `usage-report.json`, `escalations.json`, `blob-container.json`, `health.json`, `ingestion-logs.txt`, `event-flow-logs.txt` | `python scripts/export_evidence.py` | after the demo run |
| `blob-container.png`, `qdrant-collection.png` | screenshots (Azure portal container view; Qdrant dashboard / UI Admin tab) | manual |
