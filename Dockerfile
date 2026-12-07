# One image for every service; SERVICE picks which one runs.
FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir "fastapi>=0.115" "httpx>=0.28" "pydantic>=2.9" \
    "asyncpg>=0.30" "aiokafka>=0.11" "redis>=5.2" "uvicorn[standard]>=0.32" \
    "opentelemetry-sdk>=1.30" "opentelemetry-exporter-otlp-proto-http>=1.30" \
    "opentelemetry-instrumentation-fastapi>=0.51b0" "opentelemetry-instrumentation-httpx>=0.51b0"
COPY libs ./libs
COPY services ./services
ENV PYTHONPATH=/app/libs/core:/app/libs/sdk:/app/services/ledger:/app/services/payments:/app/services/gateway:/app/services/ext_sim:/app/services/publisher:/app/services/notifications:/app/services/read_views:/app/services/fraud_analytics:/app/services/antifraud:/app/services/integration:/app/services/reconciliation:/app/services/region_bridge
ARG SERVICE
ENV SERVICE=${SERVICE}
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn ${SERVICE}.main:app --host 0.0.0.0 --port 8000"]
