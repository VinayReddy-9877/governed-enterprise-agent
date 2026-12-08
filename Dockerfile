FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY ops_agent ./ops_agent
RUN pip install --no-cache-dir . && useradd --create-home app && mkdir /app/state && chown app:app /app/state
USER app
ENV OPS_STATE=/app/state PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "ops_agent.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
