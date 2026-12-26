"""Text as vectors: the hosted model BAAI/bge-small-en-v1.5, or a mock made from words that costs nothing."""
import asyncio
import hashlib
import logging
import math
import re
from typing import List, Optional

import httpx

logger = logging.getLogger(__name__)
SIZE = 384
MODEL = "BAAI/bge-small-en-v1.5"
URL = f"https://router.huggingface.co/hf-inference/models/{MODEL}/pipeline/feature-extraction"
QUERY = "Represent this sentence for searching relevant passages: "  # bge wants it on what is asked, not on the passages
BATCH, AT_ONCE = 32, 4
QUERY_TRIES, QUERY_SECONDS = 2, 4.0  # Someone waits. After that, words alone are used
SYNC_TRIES, SYNC_SECONDS = 3, 60.0  # The model may have to wake up
_COMMON = frozenset("a an and any are as at be been but by can did do does for from had has have how i if in into is it its me my no not of on or "
                    "our so than that the their them then there these they this to was we what when where which who why will with would you your".split())


class Unreachable(Exception):
    """The embedding model gave nothing usable."""


class Mock:
    """A hashed bag of words: texts with the same words are near each other."""

    name = "mock"

    async def embed(self, texts: List[str], query: bool = False) -> List[List[float]]:
        return [self._one(text) for text in texts]

    @staticmethod
    def _one(text: str) -> List[float]:
        vector = [0.0] * SIZE
        for word in re.findall(r"\w+", text.lower()):
            if word not in _COMMON:
                word = word[:-1] if len(word) > 3 and word.endswith("s") else word
                vector[int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big") % SIZE] += 1.0
        length = math.sqrt(sum(x * x for x in vector))
        return [x / length for x in vector] if length else vector

    async def close(self) -> None: ...


class Hosted:
    name = MODEL

    def __init__(self, url: str, key: Optional[str], transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self._url = url
        self._http = httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"} if key else {}, follow_redirects=False, trust_env=False,
                                       transport=transport)

    async def close(self) -> None:
        await self._http.aclose()

    async def embed(self, texts: List[str], query: bool = False) -> List[List[float]]:
        if query:
            texts = [QUERY + text for text in texts]
        tries, seconds = (QUERY_TRIES, QUERY_SECONDS) if query else (SYNC_TRIES, SYNC_SECONDS)
        gate = asyncio.Semaphore(AT_ONCE)

        async def batch(part: List[str]) -> List[List[float]]:
            async with gate:
                return await self._batch(part, tries, seconds)

        parts = await asyncio.gather(*(batch(texts[i:i + BATCH]) for i in range(0, len(texts), BATCH)))
        return [vector for part in parts for vector in part]

    async def _batch(self, texts: List[str], tries: int, seconds: float) -> List[List[float]]:
        for attempt in range(1, tries + 1):
            try:
                async with asyncio.timeout(seconds):
                    answer = await self._http.post(self._url, json={"inputs": texts}, timeout=seconds)
                answer.raise_for_status()
                found = answer.json()
                if not (isinstance(found, list) and len(found) == len(texts) and all(
                        isinstance(one, list) and len(one) == SIZE and all(isinstance(x, (int, float)) and math.isfinite(x) for x in one)
                        for one in found)):
                    raise ValueError
                return found
            except (httpx.HTTPError, TimeoutError, ValueError) as error:  # Only the kind: the request holds text
                logger.warning("The embedding model failed: %s", type(error).__name__)
                if attempt < tries:
                    await asyncio.sleep(0.2 * attempt)
        raise Unreachable
