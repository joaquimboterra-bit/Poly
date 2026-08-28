"""Provider interface for public-commentary sources."""

from __future__ import annotations

import hashlib
import logging
import re
from abc import ABC, abstractmethod
from datetime import datetime

from ..models import Doc

log = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"\s+")
_URL = re.compile(r"https?://\S+")


class Provider(ABC):
    """A source of public commentary.

    Implementations must never raise for expected conditions (missing
    credentials, rate limits, empty results) - a dead source degrades the read,
    it does not fail the scan.
    """

    name: str = "provider"

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """(usable, reason). Reason explains what is missing when unusable."""

    @abstractmethod
    def search(self, query: str, *, since: datetime, limit: int) -> list[Doc]:
        ...

    def safe_search(self, query: str, *, since: datetime, limit: int) -> list[Doc]:
        try:
            return self.search(query, since=since, limit=limit)
        except Exception as exc:
            log.warning("%s search failed for %r: %s", self.name, query, exc)
            return []


def clean_text(text: str, *, strip_urls: bool = True) -> str:
    if strip_urls:
        text = _URL.sub(" ", text)
    return _WHITESPACE.sub(" ", text).strip()


def truncate(text: str, limit: int = 600) -> str:
    text = clean_text(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fingerprint(doc: Doc) -> str:
    """Identity for dedupe: same URL, or near-identical opening text.

    Cross-posts and quote-retweets otherwise let one opinion vote many times,
    which is exactly the bias this whole tool is trying to measure around.
    """
    if doc.url:
        return f"url:{doc.url.split('?')[0].rstrip('/')}"
    normalized = re.sub(r"[^a-z0-9 ]", "", clean_text(doc.text).lower())[:180]
    return "txt:" + hashlib.sha1(normalized.encode()).hexdigest()


def dedupe_docs(docs: list[Doc]) -> list[Doc]:
    """Drop duplicates, keeping the highest-engagement copy of each."""
    best: dict[str, Doc] = {}
    for doc in docs:
        key = _fingerprint(doc)
        incumbent = best.get(key)
        if incumbent is None or doc.engagement > incumbent.engagement:
            best[key] = doc
    return sorted(best.values(), key=lambda d: d.created_at, reverse=True)
