"""Universe selection: which markets are worth spending a sentiment read on.

An LLM sentiment read costs money and a few seconds, so the filter here is
deliberately strict. Everything it rejects is recorded with a reason, so a scan
that finds nothing tells you *why* rather than just returning empty.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..config import UniverseFilters
from ..models import Market, utcnow


@dataclass
class UniverseResult:
    markets: list[Market]
    rejected: Counter = field(default_factory=Counter)
    considered: int = 0


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def reject_reason(market: Market, f: UniverseFilters, now: datetime) -> str | None:
    """Return the first failing filter's name, or None if the market passes."""
    if market.yes_token_id is None:
        return "no_token_id"
    if market.liquidity_usd < f.min_liquidity_usd:
        return "illiquid"
    if market.volume_usd < f.min_volume_usd:
        return "low_volume"
    if market.volume_24h_usd < f.min_volume_24h_usd:
        return "low_volume_24h"
    if not (f.min_price <= market.price <= f.max_price):
        return "price_out_of_range"

    days = market.days_to_resolution(now)
    if days < f.min_days_to_resolution:
        return "resolves_too_soon"
    if days > f.max_days_to_resolution:
        return "resolves_too_late"

    if market.spread > f.max_spread:
        return "spread_too_wide"

    excluded = {t.lower() for t in f.exclude_tag_slugs}
    if excluded.intersection(market.tags):
        return "excluded_tag"

    haystack = f"{market.question} {market.event_title}"
    if _matches_any(haystack, f.exclude_question_patterns):
        return "excluded_pattern"

    return None


def build_universe(
    gamma,
    filters: UniverseFilters,
    *,
    now: datetime | None = None,
    fetch_multiplier: int = 4,
) -> UniverseResult:
    """Pull candidate markets from Gamma and apply the local filters.

    `fetch_multiplier` over-fetches because the server-side filters are coarse:
    most of what comes back will be rejected locally.
    """
    now = now or utcnow()
    result = UniverseResult(markets=[])

    stream = gamma.iter_markets(
        limit=filters.max_markets * fetch_multiplier,
        min_liquidity=filters.min_liquidity_usd,
        min_volume=filters.min_volume_usd,
        end_date_min=now + timedelta(days=filters.min_days_to_resolution),
        end_date_max=now + timedelta(days=filters.max_days_to_resolution),
    )

    seen: set[str] = set()
    for market in stream:
        result.considered += 1
        dedupe_key = market.condition_id or market.id or market.slug
        if dedupe_key in seen:
            result.rejected["duplicate"] += 1
            continue
        seen.add(dedupe_key)

        reason = reject_reason(market, filters, now)
        if reason:
            result.rejected[reason] += 1
            continue

        result.markets.append(market)
        if len(result.markets) >= filters.max_markets:
            break

    return result
