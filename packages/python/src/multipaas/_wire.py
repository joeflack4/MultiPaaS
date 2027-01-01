"""One request to the service, and how its answer is read."""
import re
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from multipaas.errors import AppKeyError, ConflictError, InvalidError, NotFoundError, ServiceError, TooManyError

ID = re.compile(r"[A-Za-z0-9_.:@-]{1,120}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
ERRORS: dict[int, type[ServiceError]] = {401: AppKeyError, 404: NotFoundError, 409: ConflictError, 422: InvalidError, 429: TooManyError}


@dataclass
class Call:
    method: str
    path: str
    org: str = ""
    wait: float = 0
    params: Optional[dict[str, Any]] = None
    body: Optional[dict[str, Any]] = None
    company: bool = True  # False: the request is for no company. Said outright, so that a missing `org` is still an error
    user: Optional[str] = None  # For the help assistant: who asks
    timeout: Optional[float] = None  # Instead of the client's


def answer(response: httpx.Response) -> Any:
    try:
        data = response.json()
    except (ValueError, RecursionError):
        data = None
    status = response.status_code
    if status == 200 and data is not None:
        return data
    said = data.get("error") if isinstance(data, dict) else None
    listed = data.get("fields") if isinstance(data, dict) else None
    message = f"{status}: {said[:500] if isinstance(said, str) else 'an answer that cannot be used'}"
    raise ERRORS.get(status, ServiceError)(message, status, [str(one) for one in listed] if isinstance(listed, list) else [])
