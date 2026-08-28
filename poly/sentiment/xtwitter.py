"""X (Twitter) provider - API v2 recent search.

Needs a paid X API tier; set X_BEARER_TOKEN. Recent search only covers the last
7 days on every tier, so `since` is clamped accordingly. Without a token the
provider reports itself unavailable and the scan proceeds without X.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from ..models import Doc
from .base import Provider, truncate

log = logging.getLogger(__name__)

SEARCH_URL = "https://api.x.com/2/tweets/search/recent"
MAX_LOOKBACK_DAYS = 7


class XProvider(Provider):
    name = "x"

    def __init__(self, http, bearer_token: str | None):
        self.http = http
        self.bearer_token = bearer_token

    def available(self) -> tuple[bool, str]:
        if not self.bearer_token:
            return False, "X_BEARER_TOKEN not set (paid X API tier required)"
        return True, "bearer token"

    def search(self, query: str, *, since: datetime, limit: int) -> list[Doc]:
        if not self.bearer_token:
            return []

        floor = datetime.now(timezone.utc) - timedelta(days=MAX_LOOKBACK_DAYS)
        # The API rejects start_time at or before the 7-day boundary; keep a
        # margin so a slow request cannot cross it mid-flight.
        start = max(since, floor + timedelta(minutes=10))

        payload = self.http.get_json(
            SEARCH_URL,
            params={
                # Retweets add no opinion, only amplification we already weight.
                "query": f"({query}) -is:retweet lang:en",
                "max_results": max(10, min(100, limit)),
                "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tweet.fields": "created_at,public_metrics,lang",
            },
            headers={"Authorization": f"Bearer {self.bearer_token}"},
        )

        docs: list[Doc] = []
        for row in (payload or {}).get("data") or []:
            try:
                created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            metrics = row.get("public_metrics") or {}
            engagement = float(
                metrics.get("like_count", 0)
                + metrics.get("retweet_count", 0)
                + metrics.get("reply_count", 0)
                + metrics.get("quote_count", 0)
            )
            text = truncate(str(row.get("text") or ""), 500)
            if not text:
                continue
            tweet_id = row.get("id")
            docs.append(
                Doc(
                    source="x",
                    text=text,
                    url=f"https://x.com/i/status/{tweet_id}" if tweet_id else "",
                    created_at=created,
                    engagement=engagement,
                    query=query,
                )
            )
            if len(docs) >= limit:
                break
        return docs
