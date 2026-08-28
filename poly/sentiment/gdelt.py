"""GDELT DOC 2.0 provider - worldwide news coverage, free and keyless.

News is not "the crowd", but it is the best available proxy for whether a
*public* catalyst exists. A divergence with no news behind it is the setup this
scanner is looking for; a divergence with wall-to-wall coverage is just the
market pricing yesterday's headline.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..models import Doc
from .base import Provider, truncate

log = logging.getLogger(__name__)

DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"


class GdeltProvider(Provider):
    name = "gdelt"

    def __init__(self, http):
        self.http = http

    def available(self) -> tuple[bool, str]:
        return True, "keyless"

    def search(self, query: str, *, since: datetime, limit: int) -> list[Doc]:
        payload = self.http.get_json(
            DOC_URL,
            params={
                "query": f"{query} sourcelang:english",
                "mode": "artlist",
                "format": "json",
                "maxrecords": max(10, min(250, limit)),
                "sort": "datedesc",
                "startdatetime": since.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S"),
                "enddatetime": datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"),
            },
        )

        docs: list[Doc] = []
        for row in (payload or {}).get("articles") or []:
            created = _parse_gdelt_ts(row.get("seendate"))
            if created is None or created < since:
                continue
            title = truncate(str(row.get("title") or ""), 300)
            if not title:
                continue
            docs.append(
                Doc(
                    source=f"news/{row.get('domain', 'gdelt')}",
                    text=title,
                    url=str(row.get("url") or ""),
                    created_at=created,
                    # Articles carry no engagement metric; weight them evenly so
                    # a wire-service reprint does not outvote a real opinion.
                    engagement=0.0,
                    query=query,
                )
            )
            if len(docs) >= limit:
                break
        return docs


def _parse_gdelt_ts(value) -> datetime | None:
    """GDELT stamps are `YYYYMMDDTHHMMSSZ`."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
