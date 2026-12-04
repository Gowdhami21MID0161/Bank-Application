import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Unit tests never touch Azure, Qdrant or Postgres: a throwaway SQLite file stands in for the audit DB.
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/ai-unit-tests.db")
_candidates = [ROOT / "prompts"] + [p / "prompts" for p in ROOT.parents]  # container: /app/prompts, repo: ../../prompts
os.environ.setdefault("PROMPTS_DIR", str(next((c for c in _candidates if c.is_dir()), ROOT / "prompts")))
os.environ.setdefault("LLM_BACKOFF_BASE_SECONDS", "0.01")
os.environ.setdefault("QDRANT_URL", "http://localhost:1")
