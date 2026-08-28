"""Reddit provider.

Primary path is OAuth2 client-credentials against `oauth.reddit.com`, which is
free: create a "script" app at https://www.reddit.com/prefs/apps and set
REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET. Without credentials it falls back to
the public `.json` endpoints, which Reddit rate-limits hard and often answers
with 403 - treat that path as best-effort only.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from ..models import Doc
from .base import Provider, truncate

log = logging.getLogger(__name__)

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
OAUTH_BASE = "https://oauth.reddit.com"
PUBLIC_BASE = "https://www.reddit.com"


class RedditProvider(Provider):
    name = "reddit"

    def __init__(self, http, client_id: str | None, client_secret: str | None, user_agent: str | None = None):
        self.http = http
        self.client_id = client_id
        self.client_secret = client_secret
        self.user_agent = user_agent or "poly-fade/0.1 by u/anonymous"
        self._token: str | None = None
        self._token_expiry: float = 0.0

    def available(self) -> tuple[bool, str]:
        if self.client_id and self.client_secret:
            return True, "oauth"
        return True, "anonymous (rate-limited, often blocked; set REDDIT_CLIENT_ID/SECRET)"

    # -- auth ----------------------------------------------------------------

    def _access_token(self) -> str | None:
        if not (self.client_id and self.client_secret):
            return None
        if self._token and time.time() < self._token_expiry - 60:
            return self._token
        payload = self.http.post_json(
            TOKEN_URL,
            data={"grant_type": "client_credentials"},
            headers={"User-Agent": self.user_agent},
            auth=(self.client_id, self.client_secret),
        )
        self._token = payload.get("access_token")
        self._token_expiry = time.time() + float(payload.get("expires_in", 3600))
        return self._token

    # -- search --------------------------------------------------------------

    def search(self, query: str, *, since: datetime, limit: int) -> list[Doc]:
        window = _reddit_window(since)
        params = {
            "q": query,
            "sort": "relevance",
            "t": window,
            "limit": min(100, limit),
            "type": "link",
            "raw_json": 1,
        }
        token = self._access_token()
        if token:
            payload = self.http.get_json(
                f"{OAUTH_BASE}/search",
                params=params,
                headers={"Authorization": f"Bearer {token}", "User-Agent": self.user_agent},
            )
        else:
            payload = self.http.get_json(
                f"{PUBLIC_BASE}/search.json",
                params=params,
                headers={"User-Agent": self.user_agent},
            )
        return _parse_listing(payload, query=query, since=since, limit=limit)


def _reddit_window(since: datetime) -> str:
    """Map a cutoff to Reddit's coarse `t` buckets, rounding outward."""
    age_days = (datetime.now(timezone.utc) - since).total_seconds() / 86_400.0
    if age_days <= 1:
        return "day"
    if age_days <= 7:
        return "week"
    if age_days <= 31:
        return "month"
    if age_days <= 366:
        return "year"
    return "all"


def _parse_listing(payload: dict, *, query: str, since: datetime, limit: int) -> list[Doc]:
    children = ((payload or {}).get("data") or {}).get("children") or []
    docs: list[Doc] = []
    for child in children:
        data = child.get("data") or {}
        try:
            created = datetime.fromtimestamp(float(data["created_utc"]), tz=timezone.utc)
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
        if created < since:
            continue

        title = str(data.get("title") or "")
        body = str(data.get("selftext") or "")
        text = truncate(f"{title}. {body}" if body else title, 700)
        if not text:
            continue

        permalink = data.get("permalink") or ""
        docs.append(
            Doc(
                source=f"reddit/r/{data.get('subreddit', '?')}",
                text=text,
                url=f"https://www.reddit.com{permalink}" if permalink else str(data.get("url") or ""),
                created_at=created,
                engagement=float(data.get("score") or 0) + float(data.get("num_comments") or 0),
                author=str(data.get("author") or "") or None,
                query=query,
            )
        )
        if len(docs) >= limit:
            break
    return docs
