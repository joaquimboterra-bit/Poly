"""Polymarket Gamma API: market discovery and normalization.

Gamma is the public metadata/pricing API behind polymarket.com. It needs no
credentials. Several of its fields arrive as JSON-encoded *strings*
(`outcomes`, `outcomePrices`, `clobTokenIds`), and some deployments return them
already decoded, so every accessor here tolerates both.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Iterator

from ..models import Market

log = logging.getLogger(__name__)

GAMMA_BASE = "https://gamma-api.polymarket.com"


def _maybe_json_list(value: Any) -> list[Any]:
    """Gamma returns list fields as either a real list or a JSON string."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return [text]
        return parsed if isinstance(parsed, list) else [parsed]
    return [value]


def _as_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _collect_tags(raw: dict[str, Any]) -> list[str]:
    """Tags live on the parent event, and sometimes on the market itself."""
    slugs: list[str] = []
    containers: list[Any] = list(raw.get("events") or [])
    containers.append(raw)
    for container in containers:
        if not isinstance(container, dict):
            continue
        for tag in container.get("tags") or []:
            if isinstance(tag, dict):
                slug = tag.get("slug") or tag.get("label")
            else:
                slug = tag
            if slug:
                slugs.append(str(slug).lower())
    # Preserve order, drop duplicates.
    return list(dict.fromkeys(slugs))


def parse_market(raw: dict[str, Any]) -> Market | None:
    """Normalize one Gamma market record. Returns None if it isn't usable.

    "Usable" means binary, with a YES outcome we can price and trade.
    """
    outcomes = [str(o) for o in _maybe_json_list(raw.get("outcomes"))]
    prices = [_as_float(p) for p in _maybe_json_list(raw.get("outcomePrices"))]
    token_ids = [str(t) for t in _maybe_json_list(raw.get("clobTokenIds"))]

    if len(outcomes) != 2:
        return None  # multi-outcome markets are handled as their binary children

    lowered = [o.strip().lower() for o in outcomes]
    if "yes" in lowered:
        yes_idx = lowered.index("yes")
    else:
        # Some markets label the legs differently; index 0 is the "long" leg.
        yes_idx = 0
    no_idx = 1 - yes_idx

    price = prices[yes_idx] if yes_idx < len(prices) else None
    if price is None:
        price = _as_float(raw.get("lastTradePrice"))
    if price is None:
        return None

    best_bid = _as_float(raw.get("bestBid"))
    best_ask = _as_float(raw.get("bestAsk"))
    if yes_idx != 0 and best_bid is not None and best_ask is not None:
        # bestBid/bestAsk are quoted on outcome 0; mirror them onto the YES leg.
        best_bid, best_ask = 1.0 - best_ask, 1.0 - best_bid

    events = raw.get("events") or []
    event_title = ""
    if events and isinstance(events[0], dict):
        event_title = str(events[0].get("title") or "")

    question = str(raw.get("question") or raw.get("title") or "").strip()
    group_item = str(raw.get("groupItemTitle") or "").strip()
    if group_item and group_item.lower() not in question.lower():
        # e.g. event "Who wins X?" + groupItemTitle "Alice" -> keep both.
        question = f"{question} ({group_item})"
    if not question:
        return None

    return Market(
        id=str(raw.get("id") or raw.get("conditionId") or ""),
        question=question,
        slug=str(raw.get("slug") or ""),
        condition_id=str(raw.get("conditionId") or ""),
        yes_token_id=token_ids[yes_idx] if yes_idx < len(token_ids) else None,
        no_token_id=token_ids[no_idx] if no_idx < len(token_ids) else None,
        price=price,
        best_bid=best_bid,
        best_ask=best_ask,
        liquidity_usd=_as_float(raw.get("liquidityNum"), None)
        or _as_float(raw.get("liquidity"), 0.0)
        or 0.0,
        volume_usd=_as_float(raw.get("volumeNum"), None)
        or _as_float(raw.get("volume"), 0.0)
        or 0.0,
        volume_24h_usd=_as_float(raw.get("volume24hr"), 0.0) or 0.0,
        end_date=_parse_dt(raw.get("endDate")),
        description=str(raw.get("description") or "")[:4000],
        event_title=event_title,
        tags=_collect_tags(raw),
        price_change_1h=_as_float(raw.get("oneHourPriceChange")),
        price_change_24h=_as_float(raw.get("oneDayPriceChange")),
        price_change_7d=_as_float(raw.get("oneWeekPriceChange")),
        closed=bool(raw.get("closed")),
    )


class GammaClient:
    """Paginated access to Gamma's market list."""

    def __init__(self, http, base_url: str = GAMMA_BASE):
        self.http = http
        self.base_url = base_url.rstrip("/")

    def iter_markets(
        self,
        *,
        limit: int = 500,
        page_size: int = 100,
        order: str = "volume24hr",
        ascending: bool = False,
        min_liquidity: float | None = None,
        min_volume: float | None = None,
        end_date_min: datetime | None = None,
        end_date_max: datetime | None = None,
    ) -> Iterator[Market]:
        """Yield active, open markets newest-relevant-first.

        Filtering server-side (liquidity/volume/date) keeps the page count down;
        the finer filters in `universe.py` run on the normalized objects.
        """
        emitted = 0
        offset = 0
        while emitted < limit:
            params: dict[str, Any] = {
                "closed": "false",
                "active": "true",
                "archived": "false",
                "limit": min(page_size, limit - emitted),
                "offset": offset,
                "order": order,
                "ascending": str(ascending).lower(),
            }
            if min_liquidity is not None:
                params["liquidity_num_min"] = min_liquidity
            if min_volume is not None:
                params["volume_num_min"] = min_volume
            if end_date_min is not None:
                params["end_date_min"] = end_date_min.strftime("%Y-%m-%dT%H:%M:%SZ")
            if end_date_max is not None:
                params["end_date_max"] = end_date_max.strftime("%Y-%m-%dT%H:%M:%SZ")

            payload = self.http.get_json(f"{self.base_url}/markets", params=params)
            rows = payload.get("data") if isinstance(payload, dict) else payload
            if not rows:
                return

            for raw in rows:
                market = parse_market(raw)
                if market is None:
                    continue
                yield market
                emitted += 1
                if emitted >= limit:
                    return

            offset += len(rows)
            if len(rows) < params["limit"]:
                return

    def get_market_by_slug(self, slug: str) -> Market | None:
        payload = self.http.get_json(f"{self.base_url}/markets", params={"slug": slug})
        rows = payload.get("data") if isinstance(payload, dict) else payload
        for raw in rows or []:
            market = parse_market(raw)
            if market is not None:
                return market
        return None
