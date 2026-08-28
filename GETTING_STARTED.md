# Getting started (no coding experience needed)

This walks you from nothing to a working scan. You will be typing commands into
a terminal, but you don't need to understand the code — every command here is
copy-paste.

Work through it in order. It takes about 20 minutes, most of which is waiting
for downloads.

---

## Step 1 — Open a terminal

**Mac**: press `Cmd + Space`, type `Terminal`, press Enter.

**Windows**: press the Start button, type `PowerShell`, press Enter.

A window opens with a blinking cursor. This is where every command below goes.
Type (or paste) one line, press Enter, wait for it to finish, then do the next.

> Throughout this guide, **Mac** and **Windows** lines differ. Use the ones for
> your machine.

---

## Step 2 — Install Python

Python is the language the scanner is written in. Check whether you already
have it:

```
python3 --version
```

*(Windows: type `python --version` instead.)*

If you see something like `Python 3.11.5` — anything 3.10 or higher — skip to
Step 3.

If you get an error or a version below 3.10, install it:

- **Mac**: go to <https://www.python.org/downloads/>, download the macOS
  installer, open it, click through with the defaults.
- **Windows**: same page, download the Windows installer. **On the first screen,
  tick the box that says "Add python.exe to PATH"** before clicking Install.
  This box is easy to miss and everything fails later without it.

Close the terminal, open a new one, and run the version check again.

---

## Step 3 — Download the code

```
cd Desktop
git clone https://github.com/joaquimboterra-bit/Poly.git
cd Poly
git checkout claude/polymarket-sentiment-arbitrage-b6wlev
```

If `git clone` says "command not found", you don't have git. Easiest fix — skip
git entirely:

1. Go to <https://github.com/joaquimboterra-bit/Poly>
2. Switch the branch dropdown to `claude/polymarket-sentiment-arbitrage-b6wlev`
3. Green **Code** button → **Download ZIP**
4. Unzip it to your Desktop
5. In the terminal: `cd Desktop` then `cd Poly-claude-polymarket-sentiment-arbitrage-b6wlev`

You are now "inside" the project folder. Everything from here assumes that.
If you close the terminal, you have to `cd` back here before running anything.

---

## Step 4 — One-time setup

This creates a private space for the scanner's dependencies so it can't
interfere with anything else on your computer, then installs them.

**Mac:**
```
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

**Windows:**
```
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

The last command prints a lot of text. That's normal. It's done when you get
your cursor back.

> **Every time you come back to this later**, you only need to re-run the
> `activate` line (the middle one) — not the whole setup. You'll know it worked
> because your terminal prompt gets a `(.venv)` prefix.

If Windows refuses to run the activate script with a message about "execution
policies", run this once, then try again:
```
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

---

## Step 5 — Check it installed

```
poly-fade --help
```

You should see a list of commands: `scan`, `explain`, `grade`, `providers`,
`config`. If you get "command not found", the `activate` step in Step 4 didn't
take — re-run it.

---

## Step 6 — Get your keys

The scanner needs an Anthropic key to read sentiment. Reddit keys are free and
strongly recommended, because Reddit blocks anonymous requests most of the time.

**Anthropic (required):**
1. Go to <https://console.anthropic.com>, sign up, add a small amount of credit
2. Find **API Keys**, create one, copy it (it starts with `sk-ant-`)

**Reddit (free, 2 minutes):**
1. Go to <https://www.reddit.com/prefs/apps> while logged in
2. Click **create another app...** at the bottom
3. Give it any name, choose the **script** option, put
   `http://localhost:8080` in the redirect URI box, click **create app**
4. The string under the app name is your **client ID**; the one labelled
   `secret` is your **client secret**

**X / Twitter (optional):** needs a paid X API tier. Leave it blank — the
scanner skips X automatically and uses Reddit, news and Hacker News instead.

Now put them in a file. In the project folder:

**Mac:** `cp .env.example .env` then `open -e .env`
**Windows:** `copy .env.example .env` then `notepad .env`

A text editor opens. Paste each value after its `=` sign, with no spaces and no
quotes:

```
ANTHROPIC_API_KEY=sk-ant-your-actual-key-here
REDDIT_CLIENT_ID=your-client-id
REDDIT_CLIENT_SECRET=your-client-secret
REDDIT_USER_AGENT=poly-fade/0.1 by u/your_reddit_username
X_BEARER_TOKEN=
```

Save and close. This file stays on your computer and is never uploaded
anywhere.

Check it worked:

```
poly-fade providers
```

Green ticks mean a source is usable. A red ✗ next to `x` is expected and fine.

---

## Step 7 — Your first scan (free)

Start with the free one. This talks to Polymarket and the social sites but
**does not call the paid Anthropic model at all**, so it costs nothing. It's
there to prove the plumbing works.

```
poly-fade scan --offline --limit 5
```

You'll see markets scroll past, then either a table or a "nothing to trade"
box. Both are a success — you're only checking that it ran without errors.

> The `--offline` mode uses a crude keyword scorer. It is a plumbing check.
> **Do not read anything into its numbers.**

---

## Step 8 — A real scan

Now the real thing:

```
poly-fade scan --limit 20 --detail --paper
```

- `--limit 20` — look at 20 markets, to keep the cost down while you learn
- `--detail` — show the model's full reasoning under each candidate
- `--paper` — write each signal to a log file so you can grade it later

**What this costs.** Roughly 10–20 cents per market that actually gets read.
Many markets are skipped before any model call (not enough public commentary
about them), so a 20-market scan usually lands somewhere between $1 and $3.
Raise `--limit` once you're comfortable with what you're spending.

**Expect it to find nothing most of the time.** That is the tool working
correctly, not a bug. A real, liquid, tradeable disagreement between the crowd
and the price is genuinely rare. If you want to see the near-misses while
you're learning:

```
poly-fade scan --limit 20 --detail --min-score 0.1
```

---

## Step 9 — Reading the output

```
#  Market                          Type              Side  Px    Crowd  Div     Fair  Edge    Inf   Size  Score
1  Will Acme announce a merger…    silent_repricing  NO    0.30  0.70   +0.40   0.20  +0.090  0.82  5.0%  0.61
```

| Column | What it means |
|---|---|
| **Type** | Which pattern it found. `silent_repricing` is the strongest; `crowd_noise` is weaker |
| **Side** | Which side the tool would buy — `NO` here means betting it does *not* happen |
| **Px** | What the market currently prices it at: 0.30 = 30% chance |
| **Crowd** | What the public seems to believe: 0.70 = the crowd thinks 70% |
| **Div** | The gap. `+0.40` = the crowd is 40 points more optimistic than the price |
| **Fair** | The tool's own estimate, leaning slightly past the price, away from the crowd |
| **Edge** | Expected profit per $1 share, after paying the spread. `+0.090` = 9 cents |
| **Inf** | How much this looks like informed money moved the price. 0–1, higher is better |
| **Size** | Suggested position as a share of your total bankroll — already conservative |
| **Score** | Overall ranking. Everything above, blended |

So the line above reads: *the crowd is far more optimistic than the market, the
price moved away from them quietly, so buy NO at 30 cents and expect about 9
cents of edge — with 5% of your bankroll, not more.*

Under each one, `--detail` shows **why**: what the model read, what the crowd is
claiming, and every caveat that applied. **Read the caveats.** They are the most
useful part of the output.

---

## Step 10 — What to actually do next (please read this one)

Do not put real money on the first thing it prints. Here is the sequence that
respects what this tool does and doesn't know:

**Weeks 1–3: paper only.** Run a scan a few times a week with `--paper`. Don't
trade. You're collecting a record.

```
poly-fade scan --limit 20 --paper
```

**Then grade it.**

```
poly-fade grade
```

This re-prices every signal it ever suggested and tells you the hit rate,
broken out by pattern type. This is the important number. The whole idea behind
this tool — *the crowd is wrong and the price knows something* — is a
hypothesis, and `grade` is what tests it on your actual markets.

**Read the result honestly:**

- If `silent_repricing` wins clearly and `crowd_noise` is a coin flip → the
  strong pattern works, the weak one doesn't. Trade one, ignore the other.
- If both are coin flips → the premise isn't working. Better to find that out
  with a log file than with money.
- Fewer than ~20 logged signals per pattern → you don't know anything yet.
  Keep collecting. Five wins in a row is luck, not evidence.

**Only then, small.** If the log supports it, start at a fraction of the
suggested `Size`. The sizing is already conservative; going below it while you
build confidence costs you very little.

---

## When something goes wrong

| What you see | What it means |
|---|---|
| `command not found: poly-fade` | Run the `activate` line from Step 4 again |
| `command not found: python3` | Python isn't installed, or the Windows PATH box wasn't ticked — redo Step 2 |
| `network error ... HTTP 403` | Your network is blocking Polymarket. Try a different connection; some countries and corporate networks block it |
| `no sentiment providers available` | Your `.env` is empty or misnamed. It must be exactly `.env`, not `.env.txt` |
| `nothing to trade` | Normal. Add `--min-score 0.1` to see near-misses |
| Scan feels slow | It is. Each market means several web searches plus a model call. `--limit 10` while learning |
| Costs more than expected | Lower `--limit`. Markets with little public commentary are skipped before any spend |

## Changing how it behaves

Copy `config/poly-fade.example.yaml` to `poly-fade.yaml` in the project folder
and edit it. Every setting has a comment explaining what it does. The scanner
picks it up automatically. If you mistype a setting name it will say so rather
than silently ignoring you.

Two worth knowing about:

- `signal.min_score` — how picky it is. Lower = more candidates, worse ones
- `scoring.model` — which Claude model reads the sentiment. Cheaper models
  exist if cost becomes the constraint

---

## The honest summary

This tool finds *candidates*, not answers. It reads what people are saying,
compares it to what the market charges, checks whether the difference looks
like someone informed moved the price quietly, and shows you its work.

Everything it flags is a hypothesis with a number attached. `grade` is how you
find out which of those hypotheses were any good. Use it before you trust it.
