# The service without any client's agents. A client's own image adds its file:
#   FROM us-central1-docker.pkg.dev/PROJECT/cloud-run-source-deploy/agent-platform:COMMIT
#   COPY agents.json /app/agents.json
FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 PORT=8080 AGENTS_AGENTS_FILE=/app/agents.json
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --no-create-home agents
COPY agent_service ./agent_service
USER agents
EXPOSE 8080
CMD ["python", "-W", "ignore", "-m", "agent_service"]
