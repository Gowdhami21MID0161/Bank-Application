# syntax=docker/dockerfile:1
# Build context is the repository root (see docker-compose.yml) so the shared chassis library can be installed.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY services/notification-service/requirements.txt ./requirements.txt
COPY shared /opt/bankcommon
RUN pip install -r requirements.txt /opt/bankcommon

COPY services/notification-service/app ./app
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
