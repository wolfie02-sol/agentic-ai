# memescreen

A free memecoin screener for the terminal. It finds tokens that are getting
attention right now, ranks them by how active they are, and flags common
scams. No API keys and no paid data.

- **Market data:** [DexScreener](https://docs.dexscreener.com/api/reference) (price, liquidity, volume, buys/sells, age)
- **Scam checks:** [RugCheck](https://rugcheck.xyz) for Solana, [GoPlus](https://gopluslabs.io) for Ethereum, Base, BSC, Arbitrum, Polygon, Avalanche and Optimism

> **Not financial advice.** Most memecoins lose most of their value, and
> scanners miss many scams. "Momentum" measures activity, not where the price
> goes next: a pump right before a dump looks exactly like high momentum.

## Install

```bash
cd memescreen
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

## Use

```bash
# Live dashboard: New Pairs | Heating Up | Established, refreshes every 60s
memescreen pulse
memescreen pulse --chains solana --min-liq 20000 --interval 45

# One scan as a table, plus a sortable web page
memescreen scan --html report.html

# Keep scanning and print only tokens that newly pass your filters
memescreen watch --chains solana base --max-age 24

# Everything about one token, including every safety flag
memescreen check solana DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263
```

Common filters (for `pulse`, `scan` and `watch`):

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

## How to read it

**Safety:** ● OK (no flags found), ▲ warning, ✖ danger (hidden unless
`--show-danger`), ? not checked. "Not checked" happens on chains without a
free scanner, and for brand-new Solana tokens RugCheck can't report on yet.
Treat `?` as unknown, not safe.

Flags include honeypots (you can't sell), buy/sell tax, mintable supply, owner
powers, a few wallets holding most of the supply, and unlocked liquidity.

**Momentum (0–100)** mixes four things, shown when you `check` a token:
- **turnover:** 24h volume compared with liquidity
- **buy pressure:** share of last-hour transactions that are buys
- **activity:** number of transactions in the last hour
- **trend:** 1h and 6h price change, capped so one huge candle doesn't dominate

**Buy/sell bar:** green is the share of buys in the last hour, red sells.

## Where the tokens come from

DexScreener's lists of tokens that just created a profile or bought promotion
("boosts"), plus any `--search` terms. Paid promotion is a marketing signal,
not a quality one. The free APIs are rate-limited, so keep refresh intervals
at 30 seconds or more.

## Tests

```bash
pytest
```
