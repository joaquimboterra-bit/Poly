from __future__ import annotations

import io

from rich.console import Console

from poly.config import ScoringConfig, SignalConfig
from poly.models import SocialStats
from poly.nlp.lexicon import lexicon_read
from poly.paper import PaperLog
from poly.pipeline import ScanResult
from poly.polymarket.clob import OrderBook
from poly.report import render_detail, render_grade, render_scan, write_json, write_markdown
from poly.signals.informed import informed_flow
from poly.signals.score import build_candidate

from .conftest import FakeGamma, make_crowd, make_docs, make_history, make_market

QUIET = SocialStats(docs_recent=3, docs_baseline_per_day=2.0, volume_z=0.2)


def _candidate(**market_kwargs):
    market = make_market(**market_kwargs)
    crowd = make_crowd(crowd_prob=0.70)
    book = OrderBook("t", bids=[(0.29, 500.0)], asks=[(0.31, 400.0)])
    flow = informed_flow(
        market,
        history=make_history([0.42] * 20 + [0.30] * 5),
        book=book,
        social=QUIET,
        crowd=crowd,
    )
    return build_candidate(
        market,
        crowd,
        QUIET,
        flow,
        signal_config=SignalConfig(),
        scoring_config=ScoringConfig(),
        min_docs=8,
        book=book,
    )


# -- lexicon ----------------------------------------------------------------


def test_lexicon_read_on_an_empty_corpus_is_agnostic():
    read = lexicon_read([])
    assert read.crowd_prob == 0.5
    assert read.relevance == 0.0


def test_lexicon_read_separates_yes_and_no_leaning_corpora():
    docs = make_docs(6)
    for doc in docs:
        doc.text = "this is a done deal, guaranteed to happen"
    bullish = lexicon_read(docs)

    for doc in docs:
        doc.text = "no chance, this is pure hopium and not happening"
    bearish = lexicon_read(docs)

    assert bullish.crowd_prob > 0.5 > bearish.crowd_prob
    # The fallback must never claim confidence it has not earned.
    assert bullish.conviction <= 0.4 and bullish.relevance <= 0.5


def test_lexicon_handles_negated_markers():
    docs = make_docs(4)
    for doc in docs:
        doc.text = "this is not a lock and definitely not guaranteed"
    assert lexicon_read(docs).crowd_prob < 0.5


# -- paper log --------------------------------------------------------------


def test_paper_log_round_trips(tmp_path):
    log = PaperLog(tmp_path / "log.jsonl")
    assert log.entries() == []
    assert log.append([_candidate()]) == 1
    assert log.append([_candidate(slug="second")]) == 1

    entries = log.entries()
    assert len(entries) == 2
    assert entries[0].side == "NO"
    assert entries[0].slug == "acme-zenith-merger"


def test_paper_log_skips_malformed_lines(tmp_path):
    path = tmp_path / "log.jsonl"
    log = PaperLog(path)
    log.append([_candidate()])
    with path.open("a") as handle:
        handle.write("{not json}\n\n")
    assert len(log.entries()) == 1


def test_paper_grade_scores_a_move_in_our_favour(tmp_path):
    log = PaperLog(tmp_path / "log.jsonl")
    log.append([_candidate()])  # NO side, entry 1 - 0.29 = 0.71

    # Price fell to 0.10, so NO is now worth 0.90: the fade worked.
    grade = log.evaluate(FakeGamma([make_market(price=0.10, closed=True)]))

    assert grade.n_priced == 1
    assert grade.n_winners == 1
    assert grade.graded[0].pnl_per_share is not None
    assert grade.graded[0].pnl_per_share > 0
    assert grade.graded[0].resolved is True
    assert grade.hit_rate == 1.0
    assert "crowd_noise" in grade.by_archetype or "silent_repricing" in grade.by_archetype


def test_paper_grade_marks_a_loss_and_a_missing_market(tmp_path):
    log = PaperLog(tmp_path / "log.jsonl")
    log.append([_candidate()])
    log.append([_candidate(slug="vanished")])

    grade = log.evaluate(FakeGamma([make_market(price=0.95)]))

    assert grade.n_priced == 1
    assert grade.n_winners == 0
    missing = [g for g in grade.graded if g.note == "market not found"]
    assert len(missing) == 1


def test_paper_grade_on_an_empty_log(tmp_path):
    grade = PaperLog(tmp_path / "nothing.jsonl").evaluate(FakeGamma([]))
    assert grade.graded == []
    assert grade.hit_rate is None


# -- rendering --------------------------------------------------------------


def _console() -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    return Console(file=buffer, width=200, no_color=True), buffer


def test_render_scan_with_candidates():
    console, buffer = _console()
    result = ScanResult(candidates=[_candidate()], markets_considered=10, markets_analyzed=1)
    render_scan(result, console, top=5, verbose=True)
    output = buffer.getvalue()
    assert "Acme" in output
    assert "NO" in output


def test_render_scan_with_nothing_found():
    console, buffer = _console()
    render_scan(ScanResult(markets_considered=50), console)
    assert "nothing to trade" in buffer.getvalue()


def test_render_detail_includes_the_reasoning():
    console, buffer = _console()
    console.print(render_detail(_candidate(), index=1))
    output = buffer.getvalue()
    assert "crowd read" in output
    assert "informed-flow" in output


def test_render_grade_smoke(tmp_path):
    console, buffer = _console()
    log = PaperLog(tmp_path / "log.jsonl")
    log.append([_candidate()])
    render_grade(log.evaluate(FakeGamma([make_market(price=0.10)])), console)
    assert "hit rate" in buffer.getvalue()


def test_write_json_and_markdown(tmp_path):
    result = ScanResult(candidates=[_candidate()], markets_considered=3, markets_analyzed=1)
    json_path = write_json(result, tmp_path / "out" / "scan.json")
    md_path = write_markdown(result, tmp_path / "out" / "scan.md")

    assert json_path.exists() and md_path.exists()
    assert "acme-zenith-merger" in json_path.read_text()
    markdown = md_path.read_text()
    assert markdown.startswith("# Polymarket sentiment-divergence scan")
    assert "| NO |" in markdown
