"""Solana RPC access: creator balances and holder concentration.

Without configuration this uses the public Solana RPC, which handles small
lookups (a wallet's balance) but refuses heavy ones like the holder list.
With a free Helius key in HELIUS_API_KEY, both work. Any other RPC provider
can be used with SOLANA_RPC_URL or --rpc-url.

The RPC URL may contain an API key, so it is never printed or included in
error messages.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .http import USER_AGENT

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
DAS_METHODS = {"getTokenAccounts", "getAsset", "getAssetBatch", "getAssetsByOwner", "searchAssets"}  # 10 credits each
SYSTEM_PROGRAM = "11111111111111111111111111111111"
HELIUS_RPC = "https://mainnet.helius-rpc.com/?api-key={key}"


class RpcError(Exception):
    pass


_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def is_on_curve(address: str) -> bool:
    """True for addresses that are ed25519 public keys, i.e. wallets someone holds a key for.
    Program-derived addresses (bonding curves, pools, vaults) are deliberately off the curve."""
    from .stream import b58decode

    try:
        raw = b58decode(address)
    except ValueError:
        return False
    if len(raw) != 32:
        return False
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    y2 = y * y % _P
    x2 = (y2 - 1) * pow((_D * y2 + 1) % _P, _P - 2, _P) % _P
    if x2 == 0:
        return not raw[31] >> 7
    return pow(x2, (_P - 1) // 2, _P) == 1  # a point exists iff x² has a square root


def _urllib_transport(url: str, body: bytes, timeout: float) -> dict:
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                         "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


class Rpc:
    """A rate-limited JSON-RPC client shared by all background lookups."""

    def __init__(self, url: str = PUBLIC_RPC, label: str | None = None, min_interval: float = 0.15,
                 transport: Callable[[str, bytes, float], dict] = _urllib_transport) -> None:
        self._url = url
        self.label = label or ("public" if url == PUBLIC_RPC else "custom")
        self.min_interval = min_interval
        self._transport = transport
        self._lock = threading.Lock()
        self._last = 0.0
        self._backoff = 0.0
        self.paused_until = 0.0
        self.calls = 0
        self.credits = 0  # Helius bills most calls at 1 credit and DAS calls at 10
        self.errors = 0

    @classmethod
    def from_env(cls, url: str | None = None) -> "Rpc":
        if url:
            return cls(url, label="custom")
        key = os.environ.get("HELIUS_API_KEY", "").strip()
        if key:
            return cls(HELIUS_RPC.format(key=key), label="Helius")
        env_url = os.environ.get("SOLANA_RPC_URL", "").strip()
        if env_url:
            return cls(env_url, label="custom")
        return cls(PUBLIC_RPC, label="public", min_interval=1.0)

    @property
    def is_public(self) -> bool:
        return self._url == PUBLIC_RPC

    def __repr__(self) -> str:  # never show the URL: it may contain a key
        return f"Rpc({self.label})"

    def ws_url(self) -> str:
        """The matching websocket address (same host and key). For internal use only: never print it."""
        from .stream import ws_url_for
        return ws_url_for(self._url)

    def call(self, method: str, params: list | dict, timeout: float = 15):
        with self._lock:
            now = time.time()
            if now < self.paused_until:
                raise RpcError(f"{self.label} RPC is rate limiting us; paused")
            wait = self._last + self.min_interval - now
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.calls += 1
            self.credits += 10 if method in DAS_METHODS else 1
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        try:
            data = self._transport(self._url, body, timeout)
        except urllib.error.HTTPError as e:
            self._failed(rate_limited=e.code == 429)
            raise RpcError(f"HTTP {e.code} from {self.label} RPC") from None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            self._failed(rate_limited=False)
            raise RpcError(f"{type(e).__name__} from {self.label} RPC") from None
        if not isinstance(data, dict):
            self._failed(rate_limited=False)
            raise RpcError(f"unexpected reply from {self.label} RPC")
        if "error" in data:
            err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
            limited = err.get("code") == 429 or "too many" in str(err.get("message", "")).lower()
            self._failed(rate_limited=limited)
            raise RpcError(f"{self.label} RPC error {err.get('code')}")
        with self._lock:
            self._backoff = 0.0
        return data.get("result")

    def _failed(self, rate_limited: bool) -> None:
        with self._lock:
            self.errors += 1
            if rate_limited:
                self._backoff = min(max(self._backoff * 2, 5.0), 300.0)
                self.paused_until = time.time() + self._backoff


# --- lookups --------------------------------------------------------------------

def token_balance(rpc: Rpc, owner: str, mint: str) -> float:
    """How many tokens of `mint` the wallet `owner` holds (0 if none)."""
    result = rpc.call("getTokenAccountsByOwner", [owner, {"mint": mint}, {"encoding": "jsonParsed"}])
    try:
        return sum(float(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["uiAmountString"] or 0)
                   for a in (result or {}).get("value") or [])
    except (KeyError, TypeError, ValueError):
        raise RpcError("unexpected token account format") from None


@dataclass
class Holders:
    top10_pct: float  # share of total supply held by the 10 biggest wallets
    top1_pct: float  # share held by the single biggest wallet
    supply: float


def top_holders(rpc: Rpc, mint: str, exclude: set[str]) -> Holders:
    """Concentration among real wallets. Left out: anything in `exclude` (the bonding
    curve, the AMM pool) and any holder that is itself a program-controlled account
    (pump.fun's Mayhem vault, lockers, other pools), since those aren't people.
    Three RPC calls: the 20 largest token accounts, their owners plus the mint's
    supply, then what kind of account each owner is."""
    largest = rpc.call("getTokenLargestAccounts", [mint, {"commitment": "confirmed"}])
    accounts = (largest or {}).get("value") or []
    infos = rpc.call("getMultipleAccounts", [[mint] + [a["address"] for a in accounts],
                                             {"encoding": "jsonParsed", "commitment": "confirmed"}])
    values = (infos or {}).get("value") or []
    try:
        mint_info = values[0]["data"]["parsed"]["info"]
        supply = int(mint_info["supply"]) / 10 ** int(mint_info["decimals"])
    except (IndexError, KeyError, TypeError, ValueError):
        raise RpcError("unexpected mint account format") from None
    if supply <= 0:
        raise RpcError("token has no supply")

    holdings: list[tuple[str, float]] = []
    for acc, info in zip(accounts, values[1:]):
        try:
            owner = info["data"]["parsed"]["info"]["owner"]
        except (KeyError, TypeError):
            owner = None
        if owner in exclude or acc.get("address") in exclude:
            continue
        holdings.append((owner or acc.get("address"), float(acc.get("uiAmountString") or acc.get("uiAmount") or 0)))

    # A person's wallet is an on-curve key that's a plain system account (or has no account
    # at all). Off-curve owners are PDAs (pools, vaults), even when the System Program owns them.
    holdings = [(o, a) for o, a in holdings if is_on_curve(o)]
    owners = sorted({o for o, _ in holdings})
    kinds = rpc.call("getMultipleAccounts", [owners, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) if owners else {}
    programs = {o: (k or {}).get("owner") for o, k in zip(owners, (kinds or {}).get("value") or [])}
    by_owner: dict[str, float] = {}
    for owner, amount in holdings:
        if programs.get(owner) not in (None, SYSTEM_PROGRAM):
            continue
        by_owner[owner] = by_owner.get(owner, 0.0) + amount  # one wallet can have several accounts
    amounts = sorted(by_owner.values(), reverse=True)
    return Holders(
        top10_pct=sum(amounts[:10]) / supply * 100,
        top1_pct=(amounts[0] / supply * 100) if amounts else 0.0,
        supply=supply,
    )


@dataclass
class Forensics:
    bundle_pct: float  # % of supply bought in the launch block by wallets other than the creator
    bundle_wallets: int
    sniper_pct: float  # % bought in the next SNIPER_SLOTS blocks (about a second) by other wallets
    sniper_wallets: int
    launch_slot: int
    creator: str


SNIPER_SLOTS = 3


def launch_forensics(rpc: Rpc, mint: str, supply: float = 1e9, max_pages: int = 3, max_tx: int = 25) -> Forensics:
    """Reconstruct who bought at launch. The token's oldest transaction is its creation;
    buys by other wallets in that same block are bundles (usually the dev's own wallets
    or block-0 snipers), buys in the next few blocks are snipers."""
    from .stream import Trade, events_from_logs

    sigs: list[dict] = []
    before = None
    for _ in range(max_pages):
        opts: dict = {"limit": 1000, "commitment": "confirmed"}
        if before:
            opts["before"] = before
        page = rpc.call("getSignaturesForAddress", [mint, opts]) or []
        sigs.extend(page)
        if len(page) < 1000:
            break
        before = page[-1]["signature"]
    else:
        raise RpcError("too much history to find the launch")
    if not sigs:
        raise RpcError("no transactions yet")
    sigs.sort(key=lambda s: s.get("slot", 0))
    launch_slot = sigs[0]["slot"]
    early = [s for s in sigs if s.get("err") is None and s["slot"] <= launch_slot + SNIPER_SLOTS][:max_tx]

    bundle: dict[str, float] = {}
    snipe: dict[str, float] = {}
    creator = ""
    for s in early:
        tx = rpc.call("getTransaction", [s["signature"], {"encoding": "json", "commitment": "confirmed",
                                                         "maxSupportedTransactionVersion": 1}])
        for ev in events_from_logs(((tx or {}).get("meta") or {}).get("logMessages") or []):
            if not isinstance(ev, Trade) or ev.mint != mint:
                continue
            creator = creator or ev.creator
            if not ev.is_buy or ev.user == ev.creator:
                continue
            bucket = bundle if s["slot"] == launch_slot else snipe
            bucket[ev.user] = bucket.get(ev.user, 0.0) + ev.tokens
    return Forensics(bundle_pct=sum(bundle.values()) / supply * 100, bundle_wallets=len(bundle),
                     sniper_pct=sum(snipe.values()) / supply * 100, sniper_wallets=len(snipe),
                     launch_slot=launch_slot, creator=creator)


def holder_count(rpc: Rpc, mint: str, max_pages: int = 2) -> tuple[int, bool]:
    """Wallets holding the token (program accounts like the curve or pools not counted).
    Uses Helius's DAS getTokenAccounts: 10 credits per page of 1,000 accounts.
    Returns (count, capped): capped means there are more than max_pages pages."""
    owners: set[str] = set()
    for page in range(1, max_pages + 1):
        result = rpc.call("getTokenAccounts", {"mint": mint, "limit": 1000, "page": page,
                                               "options": {"showZeroBalance": False}})
        accounts = (result or {}).get("token_accounts") or []
        for a in accounts:
            owner = a.get("owner")
            try:
                held = int(a.get("amount") or 0) > 0
            except (TypeError, ValueError):
                held = False
            if held and owner and owner not in owners and is_on_curve(owner):
                owners.add(owner)
        if len(accounts) < 1000:
            return len(owners), False
    return len(owners), True
