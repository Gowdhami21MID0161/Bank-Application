# syntax=docker/dockerfile:1
# Build context is the repository root (see docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken PROMPTS_DIR=/app/prompts
WORKDIR /app

COPY services/ai-assistant-service/requirements.txt ./requirements.txt
COPY shared /opt/bankcommon
RUN pip install -r requirements.txt /opt/bankcommon
# pre-download the tokenizer so token counting works offline at runtime
RUN python -c "import tiktoken; tiktoken.get_encoding('o200k_base'); tiktoken.get_encoding('cl100k_base')"

COPY services/ai-assistant-service/app ./app
COPY services/ai-assistant-service/tests ./tests
COPY prompts ./prompts
RUN useradd --create-home --uid 10001 appuser && chmod -R a+rX /opt/tiktoken
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
