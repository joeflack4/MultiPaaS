# The service without any client's agents. A client's own image adds its file:
#   FROM us-central1-docker.pkg.dev/PROJECT/cloud-run-source-deploy/APP-agents-base:multipaas-COMMIT
#   COPY agents.json /app/agents.json
# More, such as its own rules: docs/customizing.md, and template/node to start from
# The package with the engine, as one file to install
FROM python:3.11-slim AS package
COPY packages/python /source
RUN pip wheel -q --no-cache-dir --no-deps --wheel-dir /wheels /source

# The dashboard's stylesheet, made by Tailwind's standalone program. Only the finished file goes on to the image
FROM python:3.11-slim AS styles
COPY scripts/build_css.py /source/scripts/
COPY styles /source/styles
COPY agent_service/dashboard/static /source/agent_service/dashboard/static
RUN python /source/scripts/build_css.py

FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 PORT=8080 AGENTS_AGENTS_FILE=/app/agents.json
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --no-create-home agents
# Without its dependencies: the exact versions are already there, and pip check says if they don't fit
COPY --from=package /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-deps /tmp/wheels/*.whl && pip check && rm -r /tmp/wheels
COPY agent_service ./agent_service
COPY --from=styles /source/agent_service/dashboard/static/style.css ./agent_service/dashboard/static/style.css
# Which version this is. Kept with each run, so that numbers can be split at each change
ARG RELEASE=""
ENV AGENTS_RELEASE=$RELEASE
USER agents
EXPOSE 8080
CMD ["python", "-W", "ignore", "-m", "agent_service"]
