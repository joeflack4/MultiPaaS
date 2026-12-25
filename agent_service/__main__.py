"""python -m agent_service: serve on PORT (8080), on this computer only unless HOST says otherwise."""
import logging
import os

import uvicorn

from agent_service.app import create_app

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
for noisy in ("httpx", "httpx2", "openai"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
# No access log: it writes each address as it was sent, and that can hold anything. Cloud Run keeps its own log of requests
uvicorn.run(create_app(), access_log=False, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8080")), server_header=False,
            timeout_graceful_shutdown=2)  # Cloud Run gives 10 seconds. The rest is for runs that are about to end
