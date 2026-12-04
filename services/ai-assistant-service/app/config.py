"""All AI behaviour is configured through environment variables (see .env.example).

Defaults below are the *recommended configuration* recorded in docs/05-experiments.md
and eval/final-config.json. Every value can be overridden without a code change.
"""
import os
from dataclasses import asdict, dataclass, field


def _env(names, default):
    """First non-empty variable among `names` (our name first, then the Appendix B template alias)."""
    for name in ([names] if isinstance(names, str) else names):
        value = os.getenv(name)
        if value not in (None, ""):
            return value
    return default


def _f(name, default: float) -> float:
    return float(_env(name, default))


def _i(name, default: int) -> int:
    return int(_env(name, default))


def _b(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class GenParams:
    temperature: float
    top_p: float
    max_tokens: int


def _resource_endpoint(raw: str) -> str:
    """Accept the endpoint as copied from the Azure portal / Foundry in any form
    (https://x.openai.azure.com/, .../openai/v1, .../openai/deployments/...) and keep only scheme://host,
    which is what the AzureOpenAI client expects."""
    from urllib.parse import urlparse
    raw = (raw or "").strip()
    if not raw:
        return ""
    u = urlparse(raw if "://" in raw else "https://" + raw)
    return f"{u.scheme}://{u.netloc}"


@dataclass
class Settings:
    # --- Azure OpenAI (the only model provider)
    azure_endpoint: str = field(default_factory=lambda: _resource_endpoint(os.getenv("AZURE_OPENAI_ENDPOINT", "")))
    azure_api_key: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_KEY", ""))
    azure_api_version: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"))
    chat_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt-4o-mini"))
    embedding_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-small"))
    embedding_dimensions: int = field(default_factory=lambda: _i("AZURE_OPENAI_EMBEDDING_DIMENSIONS", 1536))
    llm_timeout_seconds: float = field(default_factory=lambda: _f("LLM_TIMEOUT_SECONDS", 30))
    llm_max_retries: int = field(default_factory=lambda: _i("LLM_MAX_RETRIES", 3))
    llm_backoff_base_seconds: float = field(default_factory=lambda: _f("LLM_BACKOFF_BASE_SECONDS", 1.0))
    llm_backoff_max_seconds: float = field(default_factory=lambda: _f("LLM_BACKOFF_MAX_SECONDS", 20.0))

    # --- Generation parameters per task (LLM fundamentals)
    policy_params: GenParams = field(default_factory=lambda: GenParams(
        _f(("POLICY_TEMPERATURE", "TEMPERATURE"), 0.0), _f("POLICY_TOP_P", 1.0), _i(("POLICY_MAX_TOKENS", "MAX_OUTPUT_TOKENS"), 500)))
    txn_params: GenParams = field(default_factory=lambda: GenParams(
        _f("TXN_TEMPERATURE", 0.3), _f("TXN_TOP_P", 1.0), _i("TXN_MAX_TOKENS", 600)))

    # --- Input limits (LLM fundamentals)
    max_input_chars: int = field(default_factory=lambda: _i("MAX_INPUT_CHARS", 1500))
    max_input_tokens: int = field(default_factory=lambda: _i("MAX_INPUT_TOKENS", 300))
    max_context_tokens: int = field(default_factory=lambda: _i("MAX_CONTEXT_TOKENS", 3000))
    tokenizer: str = field(default_factory=lambda: os.getenv("TOKENIZER_ENCODING", "o200k_base"))

    # --- Prompt template versions (prompt engineering)
    prompts_dir: str = field(default_factory=lambda: os.getenv("PROMPTS_DIR", "/app/prompts"))
    policy_prompt_version: str = field(default_factory=lambda: os.getenv("PROMPT_POLICY_QA_VERSION", "v3"))
    txn_prompt_version: str = field(default_factory=lambda: os.getenv("PROMPT_TXN_EXPLAIN_VERSION", "v1"))
    model_only_prompt_version: str = field(default_factory=lambda: os.getenv("PROMPT_MODEL_ONLY_VERSION", "v1"))

    # --- RAG (retrieval + vector DB)
    qdrant_url: str = field(default_factory=lambda: os.getenv("QDRANT_URL", "http://qdrant:6333"))
    collection: str = field(default_factory=lambda: os.getenv("QDRANT_COLLECTION", "bank_policies"))
    chunk_size_tokens: int = field(default_factory=lambda: _i(("CHUNK_SIZE_TOKENS", "CHUNK_SIZE"), 300))
    chunk_overlap_tokens: int = field(default_factory=lambda: _i(("CHUNK_OVERLAP_TOKENS", "CHUNK_OVERLAP"), 50))
    top_k: int = field(default_factory=lambda: _i(("RETRIEVAL_TOP_K", "TOP_K"), 4))
    similarity_threshold: float = field(default_factory=lambda: _f("SIMILARITY_THRESHOLD", 0.35))
    embed_batch_size: int = field(default_factory=lambda: _i("EMBED_BATCH_SIZE", 16))
    auto_ingest_on_startup: bool = field(default_factory=lambda: _b("AUTO_INGEST_ON_STARTUP", True))

    # --- Governance
    ai_rate_limit_per_minute: int = field(default_factory=lambda: _i("AI_RATE_LIMIT_PER_MINUTE", 10))
    ai_rate_limit_per_day: int = field(default_factory=lambda: _i("AI_RATE_LIMIT_PER_DAY", 200))
    escalation_confidence: float = field(default_factory=lambda: _f("ESCALATION_CONFIDENCE_THRESHOLD", 0.5))

    # --- Cost estimation (USD per 1M tokens; set to your deployment's current Azure price)
    price_chat_input_per_1m: float = field(default_factory=lambda: _f("PRICE_CHAT_INPUT_PER_1M", 0.15))
    price_chat_output_per_1m: float = field(default_factory=lambda: _f("PRICE_CHAT_OUTPUT_PER_1M", 0.60))
    price_embedding_per_1m: float = field(default_factory=lambda: _f("PRICE_EMBEDDING_PER_1M", 0.02))

    # --- Peers
    document_service_url: str = field(default_factory=lambda: os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"))
    account_service_url: str = field(default_factory=lambda: os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"))
    transaction_service_url: str = field(default_factory=lambda: os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"))
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))

    def public(self) -> dict:
        """Effective configuration without secrets (shown in /ai/admin/config and the demo)."""
        d = asdict(self)
        d.pop("azure_api_key")
        d["azure_endpoint"] = self.azure_endpoint.split("//")[-1].split(".")[0] + ".openai.azure.com" if self.azure_endpoint else ""
        d.pop("database_url")
        return d


settings = Settings()

DISCLAIMER = ("AI-generated response for general information only - not financial advice. "
              "Please confirm important decisions with the bank.")
NOT_FOUND_MESSAGE = ("I could not find this in the bank's documents. Please rephrase your question, "
                     "or ask to speak to a human advisor.")
