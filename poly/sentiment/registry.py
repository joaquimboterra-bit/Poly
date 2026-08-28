"""Provider registry and corpus gathering."""

from __future__ import annotations

import logging
import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from ..config import SentimentConfig, Settings
from ..models import Doc, SocialStats, utcnow
from .base import Provider, dedupe_docs
from .gdelt import GdeltProvider
from .hackernews import HackerNewsProvider
from .reddit import RedditProvider
from .xtwitter import XProvider

log = logging.getLogger(__name__)

# Window used to decide "is the crowd talking about this *right now*".
RECENT_HOURS = 48.0


def build_providers(settings: Settings, http) -> list[Provider]:
    """Instantiate the enabled providers, skipping any that cannot run."""
    secrets = settings.secrets
    factories = {
        "reddit": lambda: RedditProvider(
            http, secrets.reddit_client_id, secrets.reddit_client_secret, secrets.reddit_user_agent
        ),
        "x": lambda: XProvider(http, secrets.x_bearer_token),
        "gdelt": lambda: GdeltProvider(http),
        "hackernews": lambda: HackerNewsProvider(http),
    }

    providers: list[Provider] = []
    for name in settings.sentiment.providers:
        factory = factories.get(name)
        if factory is None:
            log.warning("unknown sentiment provider %r - skipping", name)
            continue
        provider = factory()
        usable, reason = provider.available()
        if not usable:
            log.warning("provider %s unavailable: %s", name, reason)
            continue
        log.debug("provider %s enabled (%s)", name, reason)
        providers.append(provider)
    return providers


def gather(
    providers: list[Provider],
    queries: list[str],
    config: SentimentConfig,
    *,
    now: datetime | None = None,
    max_workers: int = 6,
) -> tuple[list[Doc], SocialStats]:
    """Run every (provider, query) pair and assemble a deduped corpus.

    Returns the documents to score plus chatter-volume statistics computed over
    the full baseline window - the scoring corpus is trimmed, the statistics are
    not, so trimming cannot distort the volume signal.
    """
    now = now or utcnow()
    baseline_since = now - timedelta(days=max(config.baseline_days, config.lookback_days))

    jobs = [(provider, query) for provider in providers for query in queries]
    collected: list[Doc] = []
    if jobs:
        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            futures = [
                pool.submit(
                    provider.safe_search,
                    query,
                    since=baseline_since,
                    limit=config.max_docs_per_provider,
                )
                for provider, query in jobs
            ]
            for future in futures:
                collected.extend(future.result())

    docs = dedupe_docs(collected)
    stats = compute_social_stats(docs, now=now, baseline_days=config.baseline_days)

    scoring_since = now - timedelta(days=config.lookback_days)
    corpus = [d for d in docs if d.created_at >= scoring_since]
    corpus = _select_corpus(corpus, config)
    return corpus, stats


def _select_corpus(docs: list[Doc], config: SentimentConfig) -> list[Doc]:
    """Trim to `max_docs_scored`, keeping a mix of loud and recent.

    Taking only the highest-engagement posts would systematically over-sample
    the viral tail, which is the loudest part of the crowd and the least
    representative of it. Half the budget goes to recency instead.
    """
    if len(docs) <= config.max_docs_scored:
        return docs

    budget = config.max_docs_scored
    by_engagement = sorted(docs, key=lambda d: d.engagement, reverse=True)
    by_recency = sorted(docs, key=lambda d: d.created_at, reverse=True)

    picked: dict[int, Doc] = {}
    for source in (by_engagement[: budget // 2], by_recency):
        for doc in source:
            if len(picked) >= budget:
                break
            picked.setdefault(id(doc), doc)
    return list(picked.values())


def compute_social_stats(
    docs: list[Doc], *, now: datetime, baseline_days: int
) -> SocialStats:
    """Chatter volume now versus its own recent baseline.

    `volume_z` is a Poisson-style standardized rate: how many standard
    deviations above its own baseline the current posting rate is. Roughly:
    < 1 quiet, 1-2 mildly elevated, > 3 the crowd has definitely noticed.
    """
    if not docs:
        return SocialStats()

    recent_cutoff = now - timedelta(hours=RECENT_HOURS)
    baseline_cutoff = now - timedelta(days=baseline_days)

    recent = [d for d in docs if d.created_at >= recent_cutoff]
    baseline = [d for d in docs if baseline_cutoff <= d.created_at < recent_cutoff]

    baseline_span_days = max(
        0.5, (recent_cutoff - max(baseline_cutoff, min(d.created_at for d in docs))).total_seconds() / 86_400.0
    )
    baseline_rate = len(baseline) / baseline_span_days
    recent_rate = len(recent) / (RECENT_HOURS / 24.0)

    # sqrt(rate) is the Poisson standard deviation; the floor keeps a jump from
    # 0 to 2 posts/day from reading as an infinite z.
    scale = math.sqrt(max(baseline_rate, 1.0))
    volume_z = (recent_rate - baseline_rate) / scale

    return SocialStats(
        docs_recent=len(recent),
        docs_baseline_per_day=round(baseline_rate, 3),
        engagement_recent=sum(d.engagement for d in recent),
        volume_z=round(volume_z, 3),
        sources=dict(Counter(d.source.split("/")[0] for d in docs)),
    )
