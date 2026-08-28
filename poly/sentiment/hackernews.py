"""Hacker News provider via the Algolia search API - free and keyless.

Narrow audience, but a genuinely opinionated one on tech, policy and markets,
and it fills the gap when Reddit is blocking anonymous requests.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..models import Doc
from .base import Provider, truncate

log = logging.getLogger(__name__)

SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"


class HackerNewsProvider(Provider):
    name = "hackernews"

    def __init__(self, http):
        self.http = http

    def available(self) -> tuple[bool, str]:
        return True, "keyless"

    def search(self, query: str, *, since: datetime, limit: int) -> list[Doc]:
        payload = self.http.get_json(
            SEARCH_URL,
            params={
                "query": query,
                "tags": "(story,comment)",
                "numericFilters": f"created_at_i>{int(since.timestamp())}",
                "hitsPerPage": max(10, min(100, limit)),
            },
        )

        docs: list[Doc] = []
        for hit in (payload or {}).get("hits") or []:
            try:
                created = datetime.fromtimestamp(int(hit["created_at_i"]), tz=timezone.utc)
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                continue
            text = truncate(str(hit.get("title") or hit.get("comment_text") or hit.get("story_text") or ""), 600)
            if not text:
                continue
            object_id = hit.get("objectID")
            docs.append(
                Doc(
                    source="hackernews",
                    text=text,
                    url=f"https://news.ycombinator.com/item?id={object_id}" if object_id else "",
                    created_at=created,
                    engagement=float(hit.get("points") or 0) + float(hit.get("num_comments") or 0),
                    author=hit.get("author"),
                    query=query,
                )
            )
            if len(docs) >= limit:
                break
        return docs
