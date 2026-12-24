# This app's own MultiPaaS node: the shared image at a fixed version, with our part added.
# To take a newer version, change the commit and digest, run your evaluations, and merge.
FROM us-central1-docker.pkg.dev/PROJECT/cloud-run-source-deploy/multipaas:COMMIT@sha256:DIGEST
COPY agents.json /app/agents.json
# Our own rules. Delete these two lines and extension.py if you don't need any
COPY extension.py /app/extension.py
ENV AGENTS_EXTENSION=/app/extension.py
