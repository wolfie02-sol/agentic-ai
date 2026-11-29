# memescreen

A free memecoin screener for the terminal. It watches pump.fun launches live,
tracks tokens up the bonding curve to migration, ranks promoted tokens on
other chains by activity, and flags common scams. It works with no keys at all;
a free Helius key adds holder concentration, bundle and sniper detection, live
trades and wallet tracking.

> **Not financial advice.** Most memecoins lose most of their value, and
> scanners miss many scams. Activity and momentum say nothing about where the
> price goes next: a pump right before a dump looks exactly like momentum.

## Install

```bash
cd memescreen
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

## Use

```bash
# Live pump.fun dashboard in your browser: logos, charts, holders, linked tweets
memescreen web

# The same dashboard in the terminal
memescreen pulse
memescreen pulse --stretch 70 --max-dev 10 --hide-no-socials

# pump.fun launches and migrations as plain text, one line each
memescreen feed --max-dev 5

# Live dashboard of promoted tokens on every chain (DexScreener)
memescreen trending --chains solana base --min-liq 20000

# One scan as a table, plus a sortable web page
memescreen scan --html report.html

# Keep scanning and print only tokens that newly pass your filters
memescreen watch --chains solana base --max-age 24

# Everything about one token, including every safety flag
memescreen check solana DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263
```

## The browser dashboard (`web`)

`memescreen web` starts the live engine and opens `http://127.0.0.1:8787` in your
browser. It only listens on your own computer. Use `--port` to pick another port
and `--no-open` to skip opening the browser; it takes the same data options as
`pulse` below (`--live`, `--wallets`, `--stretch`…).

Each card shows the token's logo, market cap, volume (last 5 minutes when known,
otherwise the last hour), holder count, trades, a small market cap chart, the
buy/sell split, curve progress, the 5-minute change, and risk gauges (top 10,
dev, bundle, snipers, tracked wallets). The coloured strip on a card's left edge
is its risk grade: green no flags found, amber warnings, red red flags, grey not
checked yet. If the token links a tweet, the card shows who posted it and what
they said.

Click a card for the details: a bigger chart, every risk check explained, the
linked tweet in full (with the account's followers and age, likes, reposts and
images) or the linked X account, the latest live trades, and links to pump.fun,
DexScreener, Solscan and the creator's wallet. Tweets come from the free
[FxTwitter](https://github.com/FxEmbed/FxEmbed) API, no X account or key needed.

Filters (dev share, market cap, holders, red flags, socials, linked tweet) are
remembered in your browser. Space pauses the screen, `/` jumps to search, and
Sound plays a beep for tracked-wallet trades, dev sells and curve completions.

Holder counts use Helius's token-account lookup, which costs 10 credits per
1,000 holders, so they're refreshed every 5–10 minutes for tokens with traction,
and straight away when you open a token.

## The pump.fun dashboard (`pulse`)

Every pump.fun token starts on a **bonding curve**: a built-in market that
sells 793.1M tokens at a rising price. When they're all sold (around 411 SOL
of market cap) the token **migrates** to a normal trading pool.

| Column | What's in it |
| --- | --- |
| **New Pairs** | launches seen live, newest first |
| **Final Stretch** | tokens past `--stretch` % of the curve (default 50) that traded in the last hour |
| **Migrated** | tokens that finished the curve, newest first |
| **Alerts** (bottom) | tracked-wallet trades, dev sells, whale buys, Final Stretch entries, curve completes, migrations |

Each card shows:
- **Row 1:** safety mark, symbol, name, age (or time since migration), socials (X, TG = Telegram, W = website).
  `◉` means the token is being followed live, trade by trade.
- **Row 2:** market cap (MC), volume (V), trades (TX), and a buys-vs-sells bar.
  Live tokens show the last 5 minutes, including distinct wallets trading (W). Others show the last hour.
- **Row 3:** curve progress, 5-minute market cap change (▲▼), top-10 holders' share, and the creator's share (dev).
- **Row 4:** launch forensics, tracked wallets in the token (★ name and net SOL), and the creator's record this session:
  - **bundle:** supply bought in the launch block by other wallets;
  - **snipers:** supply bought in the next few blocks by other wallets;
  - **dev#3:** their third launch while you watched;
  - **dev mig 1:** one of their earlier tokens migrated.

### Hotkeys

| Key | Action |
| --- | --- |
| `a`–`z` | copy that card's contract address (the letter is shown on the card) |
| `A`–`Z` (Shift) | open that card's chart: pump.fun on the curve, DexScreener after migration |
| `space` | pause the screen so the letters stay put while you choose; again to resume |
| `q` | quit |

### Options

| Option | Meaning |
| --- | --- |
| `--stretch 50` | curve % at which a token moves to Final Stretch |
| `--max-dev 10` | hide tokens whose creator bought or holds more than 10% of supply |
| `--min-mcap 5000` | hide un-migrated tokens below this market cap (USD) |
| `--hide-no-socials` | hide tokens with no X, Telegram or website |
| `--live 3` | how many Final Stretch tokens to follow trade by trade (0 = off; needs Helius) |
| `--wallets FILE` | wallets to track (default: `wallets.txt` if present; needs Helius) |
| `--whale 5` | alert on single buys of at least this many SOL on live tokens |
| `--bell` | beep on important alerts (tracked wallets, dev sells, curve completes) |
| `--keep-hours 3` | forget tokens that have been quiet this long |
| `--rpc-url URL` | Solana RPC to use (default: Helius if `HELIUS_API_KEY` is set, else public) |
| `--no-seed` / `--no-dev-check` / `--no-holders` / `--no-forensics` / `--no-socials` | turn off a data source |

### Free without any key

- **Launches and migrations:** the [PumpPortal](https://pumpportal.fun) websocket, the moment they happen.
- **Market data:** [DexScreener](https://docs.dexscreener.com/api/reference), refreshed every
  10–60 seconds depending on how active a token is. Brand-new tokens show
  "no market data yet" for their first minute or so, until DexScreener lists them.
- **Curve progress:** calculated from the token's price (pump.fun's curve formula is public).
  Tokens priced against something other than SOL, and Mayhem-mode tokens (pump.fun's AI-agent mode,
  2B supply, different curve settings), show `curve ?` and stay out of Final Stretch.
- **Dev holdings:** the creator's wallet balance. "dev sold" means it now holds less than half of
  what they bought at launch. They may have moved tokens to another wallet rather than selling.
- **Socials:** the token's metadata file (usually on IPFS).
- **Startup list:** [GeckoTerminal](https://www.geckoterminal.com) fills Final Stretch and Migrated
  when you start. Its free API is rate-limited; if it refuses, those columns fill up as tokens progress.
- **Safety after migration:** [RugCheck](https://rugcheck.xyz).

### With a free Helius key

[Helius](https://www.helius.dev) is a Solana data provider with a free plan.
Create an account, copy your API key from their dashboard, and set it before
starting the dashboard (never put it in a file you commit):

```bash
export HELIUS_API_KEY=your-key-here
```

On Windows PowerShell: `$env:HELIUS_API_KEY="your-key-here"`. That unlocks:

- **Top-10 holders:** the share of supply held by the 10 biggest wallets. The bonding curve, pools
  and other program-controlled accounts (like pump.fun's Mayhem vault) are left out, since they
  aren't people. Flags at 30%+ ▲ and 50%+ ✖. Costs 3 calls per check, only for tokens with traction.
- **Launch forensics:** rebuilds each token's launch from its transaction history to find
  **bundles** (other wallets buying in the same block as the launch, usually the creator's own wallets)
  and **snipers** (other wallets buying in the next ~second). Flags bundles at 10%+ ▲ / 20%+ ✖ and
  snipers at 20%+ ▲ / 35%+ ✖. Costs about 5–25 calls, once per token with traction.
- **Live trades (`--live`):** the tokens closest to migrating are followed trade by trade, about
  one second behind the chain, instead of waiting for DexScreener. Market cap, curve progress,
  5-minute volume and buyers update instantly, and the moment a creator sells you get an alert.
- **Tracked wallets (`--wallets`):** list wallets you want to follow (KOLs, smart money, your own)
  in `wallets.txt`, one per line as `address name`. Whenever one of them buys or sells a pump.fun
  token you get an alert, and the token gets a ★ with their net SOL in it.

**What it costs:** Helius bills plain calls at 1 credit and streamed data at about 20 credits per
MB. The header shows both the calls made and the stream's estimated credits per hour. Following
3 busy tokens has been measured at about 1,800 credits/hour; tracked wallets cost very little.
Streaming everything pump.fun does would be about 46,000 credits/hour (mostly failed bot
transactions), which is why only a few tokens are followed live. Check your plan's monthly
allowance in the Helius dashboard.

**Flags:** ✖ danger if the creator bought or holds 25%+ of the supply, ▲ warning from 10%, if the
creator sold, or if they launched 3+ tokens while you watched. After migration, RugCheck's findings
count too. pump.fun's own contract rules out the classic contract scams (minting more tokens,
freezing wallets, sell taxes) while a token is on the curve; the usual risk is the creator or early
buyers dumping on everyone else, which is what these flags look for.

## The trending dashboard and scans (`trending`, `scan`, `watch`)

These look at tokens that just created a DexScreener profile or bought
promotion ("boosts") on any chain, plus any `--search` terms. Paid promotion
is a marketing signal, not a quality one. Safety checks come from RugCheck
(Solana) and [GoPlus](https://gopluslabs.io) (Ethereum, Base, BSC, Arbitrum,
Polygon, Avalanche, Optimism).

| Option | Meaning |
| --- | --- |
| `--chains solana base` | only these chains |
| `--min-liq 10000` | minimum liquidity in USD (default 10K) |
| `--min-vol 25000` | minimum 24h volume in USD (default 25K) |
| `--max-mcap 1000000` | maximum market cap |
| `--min-age 1 --max-age 24` | pair age window, in hours |
| `--search pepe dog` | also pull in DexScreener search results |
| `--show-danger` | keep tokens with red flags (hidden by default) |
| `--no-safety` | skip the scam checks (faster) |

**Safety:** ● OK (no flags found), ▲ warning, ✖ danger (hidden unless
`--show-danger`), ? not checked. "Not checked" happens on chains without a
free scanner, and for brand-new Solana tokens RugCheck can't report on yet.
Treat `?` as unknown, not safe.

**Momentum (0–100)** mixes four things, shown when you `check` a token:
- **turnover:** 24h volume compared with liquidity
- **buy pressure:** share of last-hour transactions that are buys
- **activity:** number of transactions in the last hour
- **trend:** 1h and 6h price change, capped so one huge candle doesn't dominate

The free APIs are rate-limited, so keep refresh intervals at 30 seconds or more.

## Tests

```bash
pytest
```
