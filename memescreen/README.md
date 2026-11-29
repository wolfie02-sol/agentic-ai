# memescreen

A free memecoin screener for the terminal. It watches pump.fun launches live,
tracks tokens up the bonding curve to migration, ranks promoted tokens on
other chains by activity, and flags common scams. No API keys and no paid data.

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
# Live pump.fun dashboard: New Pairs | Final Stretch | Migrated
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

## The pump.fun dashboard (`pulse`)

Every pump.fun token starts on a **bonding curve**: a built-in market that
sells 793.1M tokens at a rising price. When they're all sold (around 411 SOL
of market cap) the token **migrates** to a normal trading pool.

| Column | What's in it |
| --- | --- |
| **New Pairs** | launches seen live, newest first |
| **Final Stretch** | tokens past `--stretch` % of the curve (default 50) that traded in the last hour |
| **Migrated** | tokens that finished the curve, newest first |

Each card shows market cap (MC), volume (V, last hour; 24h once migrated),
liquidity (L, after migration), trades in the last hour (TX), a buys-vs-sells
bar, curve progress, how much of the supply the creator holds (dev), and
links found in the token's metadata (X, TG = Telegram, W = website).

Options:

| Option | Meaning |
| --- | --- |
| `--stretch 50` | curve % at which a token moves to Final Stretch |
| `--max-dev 10` | hide tokens whose creator bought or holds more than 10% of supply |
| `--min-mcap 5000` | hide un-migrated tokens below this market cap (USD) |
| `--hide-no-socials` | hide tokens with no X, Telegram or website |
| `--keep-hours 3` | forget tokens that have been quiet this long |
| `--rpc-url URL` | Solana RPC to use (default: Helius if `HELIUS_API_KEY` is set, else public) |
| `--no-seed` / `--no-dev-check` / `--no-holders` / `--no-socials` | turn off a data source (see below) |

**Where the data comes from (all free):**
- **Launches and migrations:** the [PumpPortal](https://pumpportal.fun) websocket, the moment they happen.
  Following each token's individual trades needs a paid PumpPortal key, so instead…
- **Market cap, trades, volume, price:** [DexScreener](https://docs.dexscreener.com/api/reference),
  refreshed every 10–60 seconds depending on how active a token is. Brand-new tokens show
  "waiting for trades…" for the first ~15 seconds until DexScreener lists them.
- **Curve progress:** calculated from the token's price in SOL (pump.fun's curve formula is public).
  Tokens priced against something other than SOL show `curve ?`.
- **Dev holdings:** the creator's wallet balance, from the Solana network (Helius if configured).
  "dev sold" means the creator's wallet now holds less than half of what they bought.
  They may have moved tokens to another wallet rather than selling.
- **Socials:** the token's metadata file (usually on IPFS).
- **Startup list:** [GeckoTerminal](https://www.geckoterminal.com) fills Final Stretch and Migrated
  when you start, so they aren't empty. Its free API is rate-limited; if it refuses, those columns
  fill up as tokens progress and migrate (several migrations happen per hour).
- **Safety after migration:** [RugCheck](https://rugcheck.xyz).

**Top-10 holders (needs a free Helius key):** the share of the supply held by
the 10 biggest wallets. The bonding curve, trading pools and other
program-controlled accounts (like pump.fun's Mayhem vault) are left out, since
they aren't people. Traders commonly treat 30%+ as a warning; the dashboard flags
30%+ ▲ and 50%+ ✖. To turn it on:

1. Create a free account at [helius.dev](https://www.helius.dev) and copy your API key from the dashboard.
2. Set it before starting the dashboard (never put it in a file you commit):

```bash
export HELIUS_API_KEY=your-key-here
```

On Windows PowerShell: `$env:HELIUS_API_KEY="your-key-here"`. Any other Solana
RPC provider works too, with `--rpc-url` or `SOLANA_RPC_URL`. Each holder check
costs 3 RPC calls, and only tokens with some traction are checked; the header
shows how many calls the dashboard has made so far.

**Flags:** ✖ danger if the creator bought or holds 25%+ of the supply, ▲ warning
from 10%, or if the creator sold. After migration, RugCheck's findings count
too. pump.fun's own contract rules out the classic contract scams (minting more
tokens, freezing wallets, sell taxes) while a token is on the curve. The usual
risk is the creator or early buyers dumping on everyone else.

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
