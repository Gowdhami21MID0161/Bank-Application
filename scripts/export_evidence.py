"""Exports submission evidence from the running system into docs/evidence/ (run on the host after the demo).

  python scripts/export_evidence.py

Writes: audit-log-sample.json, vector-stats.json, ingestion-runs.json, usage-report.json, escalations.json,
blob-container.json, health.json and (if the docker CLI is available) ingestion-logs.txt / event-flow-logs.txt.
Everything comes from ADMIN APIs, which only ever return masked text.
"""
import json
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
from bankclient import Gateway  # noqa: E402
from smoke_test import load_dotenv  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "evidence"


def dump(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"wrote docs/evidence/{name}")


def logs(service, needles, name):
    try:
        cmd = ["docker", "compose", "logs", "--no-color"] + ([service] if service else [])
        raw = subprocess.run(cmd, cwd=ROOT, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return
    lines = [ln for ln in raw.splitlines() if any(n in ln for n in needles)]
    (OUT / name).write_text("\n".join(lines[-400:]) + "\n", encoding="utf-8")
    print(f"wrote docs/evidence/{name} ({len(lines)} lines)")


def main():
    load_dotenv()
    OUT.mkdir(parents=True, exist_ok=True)
    gw = Gateway()
    gw.wait_healthy()
    dump("health.json", gw._req("GET", "/health")[1])
    gw.login(os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"])
    dump("blob-container.json", gw.get("/api/documents"))
    dump("vector-stats.json", gw.get("/api/ai/admin/vector-stats"))
    dump("ingestion-runs.json", gw.get("/api/ai/admin/ingestion-runs?limit=20"))
    dump("usage-report.json", gw.get("/api/ai/admin/usage"))
    dump("escalations.json", gw.get("/api/ai/admin/escalations?limit=20"))
    audit = gw.get("/api/ai/admin/audit?limit=200")
    sample = []
    for row in audit:  # up to two rows per guardrail outcome, newest first
        if sum(1 for r in sample if r["guardrail_outcome"] == row["guardrail_outcome"]) < 2:
            sample.append(row)
    dump("audit-log-sample.json", sample)
    logs("ai-assistant-service", ["ingestion_", "blob_", "collection_created", "embedding_call"], "ingestion-logs.txt")
    logs("", ["transfer_completed", "event_published", "event_consumed", "notification_recorded"], "event-flow-logs.txt")


if __name__ == "__main__":
    main()
