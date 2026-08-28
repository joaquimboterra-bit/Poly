# poly-fade

Scans Polymarket for markets where **public sentiment and market price disagree**,
works out whether the disagreement looks like informed money quietly repricing
something, and ranks the resulting fade-the-crowd trades by expected edge.

You do not tell it which markets to look at. It pulls the live universe from
Polymarket, filters to markets where a sentiment read is meaningful, gathers
what people are saying on Reddit / X / news / Hacker News, and scores each one.

```
markets → queries → public corpus → crowd read → informed-flow → ranked candidates
```

---

## One thing to be clear about before you trade this

The premise — "price and crowd disagree, therefore insiders are in the price" —
is a hypothesis, not a fact. A price can also disagree with the crowd because
the book is thin, because one large trader is simply wrong, or because the crowd
you sampled (Reddit) is not the crowd that trades. And if informed money has
*already* moved the price, the information is priced and there is nothing left
to collect.

So this tool does not trade the divergence on its own. It looks for the
*footprint* informed flow leaves — a step move, on turnover, with public chatter
flat and no news to explain it — and only leans past the market in proportion to
how much of that footprint is present. It also writes every signal it emits to a
paper log so you can find out whether the premise actually holds on your
markets, before you size up. Run `poly-fade grade` after a few weeks and look at
the per-archetype hit rate. If it is a coin flip, the premise is not working and
the code will tell you so.

---

## Install

**New to the terminal?** Read [GETTING_STARTED.md](GETTING_STARTED.md) instead —
it starts from installing Python and assumes no coding experience.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

## Credentials

Copy `.env.example` to `.env` and fill in what you have; the scanner reads it
automatically. Real environment variables always win over the file.

| Variable | Needed for | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | the sentiment read | Or an `ant auth login` profile. Without it, `--offline` uses the lexicon fallback. |
| `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` | Reddit | Free. Create a "script" app at <https://www.reddit.com/prefs/apps>. Without it Reddit is best-effort and usually 403s. |
| `X_BEARER_TOKEN` | X / Twitter | Paid X API tier. Skipped automatically if unset. |

GDELT (news) and Hacker News need no credentials. Polymarket's read APIs need
none either.

```bash
poly-fade providers   # shows exactly what is usable right now
```

## Quickstart

```bash
poly-fade scan                                  # full scan, ranked table
poly-fade scan --limit 25 --detail              # fewer markets, full reasoning
poly-fade scan --paper --json runs/scan.json    # log signals + machine-readable output
poly-fade explain will-x-happen-by-june         # one market, everything shown
poly-fade grade                                 # re-price the paper log
poly-fade scan --offline --limit 5              # no API spend; plumbing check only
```

Expect most scans to return **nothing**. That is the correct behaviour: a
genuine, liquid, tradeable sentiment divergence is rare. Lower
`signal.min_score` if you want to see the near-misses.

---

## How a candidate is built

**1. Universe.** Active binary markets with real liquidity, a live quote, a
tradeable price (0.03–0.97), and 2–120 days to resolution. Sports and
price-ladder markets are excluded — their flow is mechanical, so "sentiment"
about them measures nothing.

**2. Corpus.** The question is stripped of its interrogative framing and
deadline clause down to the underlying claim, and turned into up to three search
queries. Those run across every enabled provider over a 21-day window.
Duplicates and cross-posts collapse to one document, keeping the
highest-engagement copy — otherwise one opinion votes many times, which is the
exact bias being measured.

**3. Crowd read.** Claude reads the corpus and reports `crowd_prob`: what
someone who had read *only* this commentary would think the probability is.
Two deliberate choices here:

- **The model is never shown the market price.** Show it 0.18 and it anchors on
  0.18, the divergence collapses, and the scanner silently stops finding
  anything.
- **The corpus is untrusted input.** It is fenced and labelled as data, and the
  model flags rather than follows anything that tries to instruct it.

The read also reports `relevance` (was the corpus even about this?) and
`conviction` (was the stance uniform?). A low-relevance read is dropped, not
traded.

**4. Informed flow.** Scores the footprint, weighted:

| Component | What it asks |
|---|---|
| move magnitude | did the price move in 24h? |
| move concentration | in one step, or a slow drift? |
| turnover | did volume come with it? |
| crowd quiet | did chatter stay flat through it? |
| no catalyst | is there no public news that explains it? |
| book alignment | does resting depth lean the same way? |

Plus a 1.25× multiplier when the price moved *away* from the crowd's view with
no public catalyst — multiplicative on purpose, so it amplifies a real
footprint instead of manufacturing one.

**5. Archetype.** Only two of the four are tradeable:

| Archetype | Pattern | Verdict |
|---|---|---|
| `silent_repricing` | price moved away from the crowd, quietly, no catalyst | strongest signal |
| `crowd_noise` | crowd is loud, price has not moved | fade it |
| `priced_in` | crowd and price moved together on public news | skip |
| `no_signal` | gap too small or nothing distinguishing | skip |

**6. Fair value and size.** The whole thesis is one line:

```
fair = price + kappa * (price - crowd_prob) * informed_score
```

We never move *toward* the crowd. We lean a little **past** the market, away
from the crowd, scaled by how informed the price looks — `kappa` 0.25 by
default, clamped to ±0.10. Then: pay the ask (not the mid), subtract fees,
size at quarter-Kelly, cap at 5% of bankroll, and cap again at 25% of the depth
actually resting inside your limit price. That arithmetic kills most apparent
edges, which is the point.

**7. Score.** A weighted blend of net edge, divergence, informed-flow, corpus
confidence and liquidity, multiplied by a time factor (peaked near three weeks
to resolution — sooner and the crowd never gets proven wrong, later and it is
dead money) and by an archetype trust multiplier.

---

## Reading the output

```
#  Market                          Type              Side  Px    Crowd  Div     Fair  Edge    Inf   Size  Score
1  Will Acme announce a merger…    silent_repricing  NO    0.30  0.70   +0.40   0.20  +0.090  0.82  5.0%  0.61
```

`Div` is crowd probability minus market price. **Positive Div with a NO side**
means the crowd is more bullish than the price and you are fading them. `Inf` is
the informed-flow score. `Size` is a fraction of bankroll, already
Kelly-scaled and capped.

`--detail` adds the model's rationale, the claims the crowd is repeating, the
price/volume/chatter numbers behind the archetype, and every caveat that
applied.

## Validating the premise

```bash
poly-fade scan --paper          # append emitted signals with their entry prices
poly-fade grade                 # later: re-price them all
```

`grade` reports hit rate and mean PnL per share, **broken out by archetype**.
Marks on open markets are not realized PnL, and a hit rate over five signals is
noise — judge it on tens of entries, per archetype. If `silent_repricing` works
and `crowd_noise` does not, drop `crowd_noise` and keep the tool.

## Configuration

Everything is in `config/poly-fade.example.yaml`. Copy it to `poly-fade.yaml`
and it is picked up automatically. Unknown keys are an error, not a silent
no-op. Secrets are never read from the file.

```bash
poly-fade config    # the effective configuration, secrets redacted
```

## Development

```bash
pip install -e ".[dev]"
pytest
```

98 tests, no network required — every collaborator (Gamma, CLOB, providers, the
scorer) is injectable, and the provider tests run against recorded response
shapes.

## Limitations worth knowing

- **Reddit is not the electorate.** The corpus skews young, online and English.
  For a market about, say, an election in another country, `relevance` will
  usually save you, but not always.
- **X is paywalled.** Without a token the crowd read leans on Reddit, news
  headlines and HN, which is a real loss of signal.
- **News is a catalyst proxy, not sentiment.** GDELT tells you whether something
  is public, not what people think about it.
- **The NO book is approximated.** Depth for a NO trade is read off the YES bid
  side: right on price, approximate on size.
- **Nothing here places orders.** It is a scanner and a research log. Execution,
  and the decision to execute, stay with you.
