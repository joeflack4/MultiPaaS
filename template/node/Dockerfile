# This app's own MultiPaaS node: the shared image at a fixed version, with our part added.
# It's our own copy of that version, because the registry deletes the original after a day: "Keep a copy" in MultiPaaS's docs/customizing.md
# To take a newer version, copy it, change the commit and digest here, run your evaluations, and merge.
FROM us-central1-docker.pkg.dev/PROJECT/cloud-run-source-deploy/APP-agents-base:multipaas-COMMIT@sha256:DIGEST
COPY agents.json /app/agents.json
# Delete a run's text, and later its facts, this many days after it ends. Without these nothing is ever deleted. Recommended:
# ENV AGENTS_KEEP_TEXT_DAYS=30 AGENTS_KEEP_FACTS_DAYS=365
# Our own rules. Delete these two lines and extension.py if you don't need any
COPY extension.py /app/extension.py
ENV AGENTS_EXTENSION=/app/extension.py
