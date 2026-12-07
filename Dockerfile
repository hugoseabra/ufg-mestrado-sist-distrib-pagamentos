# One image for every service; SERVICE picks which one runs.
FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir "fastapi>=0.115" "httpx>=0.28" "pydantic>=2.9" "asyncpg>=0.30" "uvicorn[standard]>=0.32"
COPY libs ./libs
COPY services ./services
ENV PYTHONPATH=/app/libs/core:/app/libs/sdk:/app/services/ledger:/app/services/payments:/app/services/gateway:/app/services/ext_sim
ARG SERVICE
ENV SERVICE=${SERVICE}
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn ${SERVICE}.main:app --host 0.0.0.0 --port 8000"]
