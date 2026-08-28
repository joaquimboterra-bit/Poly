"""Scan orchestration.

    markets -> queries -> corpus -> crowd read -> informed flow -> candidate

The expensive step is the crowd read, so everything cheap runs first and gates
it: a market with no public conversation about it cannot have a measurable
sentiment divergence, and is dropped before any model is called.
"""

from __future__ import annotations

import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable

from .config import Settings
from .http import client_from_settings
from .models import Candidate, CrowdRead, Market, utcnow
from .nlp.lexicon import lexicon_read
from .nlp.llm import LlmScorer
from .nlp.queries import build_queries
from .polymarket.clob import ClobClient
from .polymarket.gamma import GammaClient
from .polymarket.universe import build_universe
from .sentiment.registry import build_providers, gather
from .signals.score import build_candidate

log = logging.getLogger(__name__)

ProgressFn = Callable[[str, int, int], None]


@dataclass
class ScanResult:
    candidates: list[Candidate] = field(default_factory=list)
    all_analyzed: list[Candidate] = field(default_factory=list)
    universe_rejected: Counter = field(default_factory=Counter)
    analysis_rejected: Counter = field(default_factory=Counter)
    markets_considered: int = 0
    markets_analyzed: int = 0
    errors: list[str] = field(default_factory=list)
    started_at: datetime = field(default_factory=utcnow)
    finished_at: datetime | None = None
    settings_snapshot: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "markets_considered": self.markets_considered,
            "markets_analyzed": self.markets_analyzed,
            "universe_rejected": dict(self.universe_rejected),
            "analysis_rejected": dict(self.analysis_rejected),
            "errors": self.errors,
            "settings": self.settings_snapshot,
            "candidates": [c.to_dict() for c in self.candidates],
        }


class Scanner:
    """Runs a full scan. Every collaborator is injectable so tests need no network."""

    def __init__(
        self,
        settings: Settings,
        *,
        http=None,
        gamma=None,
        clob=None,
        providers=None,
        scorer: LlmScorer | None = None,
    ):
        self.settings = settings
        self.http = http or client_from_settings(settings)
        self.gamma = gamma or GammaClient(self.http)
        self.clob = clob or ClobClient(self.http)
        self.providers = providers if providers is not None else build_providers(settings, self.http)
        if scorer is not None:
            self.scorer = scorer
        elif settings.scoring.offline:
            self.scorer = None
        else:
            self.scorer = LlmScorer.from_settings(settings)

    # -- one market ----------------------------------------------------------

    def analyze_market(self, market: Market) -> tuple[Candidate | None, str | None]:
        """Analyze a single market. Returns (candidate, rejection_reason)."""
        sentiment_cfg = self.settings.sentiment

        queries = build_queries(
            market.question,
            event_title=market.event_title,
            limit=sentiment_cfg.queries_per_market,
        )
        if not queries:
            return None, "no_queries"

        docs, social = gather(
            self.providers,
            queries,
            sentiment_cfg,
            max_workers=self.settings.runtime.max_workers,
        )
        if len(docs) < sentiment_cfg.min_docs_required:
            return None, "insufficient_corpus"

        crowd = self._read_crowd(market, docs)
        if crowd.relevance < self.settings.scoring.min_relevance:
            return None, "corpus_off_topic"

        history = (
            self.clob.get_price_history(market.yes_token_id, days=14)
            if market.yes_token_id
            else []
        )
        book = self.clob.get_book(market.yes_token_id) if market.yes_token_id else None

        from .signals.informed import informed_flow  # local import: keeps the module graph acyclic

        informed = informed_flow(market, history=history, book=book, social=social, crowd=crowd)

        candidate = build_candidate(
            market,
            crowd,
            social,
            informed,
            signal_config=self.settings.signal,
            scoring_config=self.settings.scoring,
            min_docs=sentiment_cfg.min_docs_required,
            book=book,
        )
        return candidate, None

    def _read_crowd(self, market: Market, docs) -> CrowdRead:
        if self.scorer is None:
            return lexicon_read(
                docs,
                engagement_exponent=self.settings.sentiment.engagement_exponent,
                max_weight=self.settings.sentiment.max_engagement_weight,
            )
        try:
            return self.scorer.read_crowd(
                question=market.question,
                resolution_text=market.description,
                docs=docs,
            )
        except Exception as exc:
            log.warning("LLM read failed for %s (%s); falling back to lexicon", market.slug, exc)
            read = lexicon_read(
                docs,
                engagement_exponent=self.settings.sentiment.engagement_exponent,
                max_weight=self.settings.sentiment.max_engagement_weight,
            )
            read.rationale = f"[llm unavailable: {exc}] {read.rationale}"
            return read

    # -- full scan -----------------------------------------------------------

    def scan(self, *, limit: int | None = None, progress: ProgressFn | None = None) -> ScanResult:
        result = ScanResult(settings_snapshot=self.settings.redacted_dict())

        universe = build_universe(self.gamma, self.settings.universe)
        result.markets_considered = universe.considered
        result.universe_rejected = universe.rejected

        markets = universe.markets[:limit] if limit else universe.markets
        log.info(
            "universe: %d considered, %d selected, rejected %s",
            universe.considered,
            len(markets),
            dict(universe.rejected),
        )

        self._analyze_all(markets, result, progress)

        result.candidates.sort(key=lambda c: c.score, reverse=True)
        result.all_analyzed.sort(key=lambda c: c.score, reverse=True)
        result.finished_at = utcnow()
        return result

    def _analyze_all(
        self, markets: Iterable[Market], result: ScanResult, progress: ProgressFn | None
    ) -> None:
        markets = list(markets)
        total = len(markets)
        done = 0
        min_score = self.settings.signal.min_score
        min_edge = self.settings.signal.min_net_edge

        with ThreadPoolExecutor(max_workers=max(1, self.settings.runtime.max_workers)) as pool:
            futures = {pool.submit(self.analyze_market, m): m for m in markets}
            for future in as_completed(futures):
                market = futures[future]
                done += 1
                if progress:
                    progress(market.question, done, total)
                try:
                    candidate, reason = future.result()
                except Exception as exc:
                    log.exception("analysis failed for %s", market.slug)
                    result.errors.append(f"{market.slug}: {exc}")
                    result.analysis_rejected["error"] += 1
                    continue

                if candidate is None:
                    result.analysis_rejected[reason or "unknown"] += 1
                    continue

                result.markets_analyzed += 1
                result.all_analyzed.append(candidate)

                if candidate.archetype in {"no_signal", "priced_in"}:
                    result.analysis_rejected[candidate.archetype] += 1
                    continue
                if candidate.net_edge < min_edge:
                    result.analysis_rejected["edge_too_small"] += 1
                    continue
                if candidate.score < min_score:
                    result.analysis_rejected["score_too_low"] += 1
                    continue

                result.candidates.append(candidate)
