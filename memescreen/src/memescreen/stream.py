"""Real-time pump.fun trades over a Helius websocket (about 1 second behind the chain).

Streaming everything pump.fun does would burn through a free Helius plan in about
a day (most of it is failed bot transactions), so this only follows:
  - the N hottest Final Stretch tokens (closest to migrating), and
  - any wallets you track (KOLs, smart money).
Each followed token or wallet is one `logsSubscribe` subscription on a single
connection. Helius bills streamed data, so the header shows the estimated cost.

pump.fun's program writes its events into the transaction logs as
"Program data: <base64>" lines. Layouts come from pump.fun's public IDL
(github.com/pump-fun/pump-public-docs, idl/pump.json).
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TRADE_EVENT = bytes([189, 219, 127, 211, 78, 230, 97, 238])
COMPLETE_EVENT = bytes([95, 114, 97, 156, 212, 46, 152, 8])
MIGRATION_EVENT = bytes([189, 233, 93, 185, 92, 148, 234, 148])  # CompletePumpAmmMigrationEvent
LAMPORTS = 1e9
TOKEN_UNITS = 1e6  # pump.fun tokens have 6 decimals

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = []
    while n:
        n, r = divmod(n, 58)
        out.append(_B58[r])
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + "".join(reversed(out))


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        n = n * 58 + _B58.index(ch)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(text) - len(text.lstrip("1"))) + raw


@dataclass
class Trade:
    mint: str
    sol: float  # SOL paid or received (0 if the curve is priced in another token)
    tokens: float
    is_buy: bool
    user: str
    timestamp: int
    v_sol: float  # virtual reserves after the trade
    v_tokens: float
    real_tokens: float  # tokens still for sale on the curve
    creator: str


@dataclass
class Complete:
    mint: str


@dataclass
class Migrated:
    mint: str
    pool: str


def decode_event(data: bytes):
    """One pump.fun event from its raw bytes, or None for events we don't use.
    Only fixed-size leading fields are read, so later additions to the layout don't break it."""
    head, body = data[:8], data[8:]
    try:
        if head == TRADE_EVENT and len(body) >= 201:
            sol, tokens = struct.unpack_from("<QQ", body, 32)
            ts, v_sol, v_tok, _r_sol, r_tok = struct.unpack_from("<qQQQQ", body, 81)
            return Trade(mint=b58encode(body[0:32]), sol=sol / LAMPORTS, tokens=tokens / TOKEN_UNITS,
                         is_buy=bool(body[48]), user=b58encode(body[49:81]), timestamp=ts,
                         v_sol=v_sol / LAMPORTS, v_tokens=v_tok / TOKEN_UNITS, real_tokens=r_tok / TOKEN_UNITS,
                         creator=b58encode(body[169:201]))
        if head == COMPLETE_EVENT and len(body) >= 64:
            return Complete(mint=b58encode(body[32:64]))
        if head == MIGRATION_EVENT and len(body) >= 160:
            return Migrated(mint=b58encode(body[32:64]), pool=b58encode(body[128:160]))
    except struct.error:
        return None
    return None


def events_from_logs(logs: list[str]) -> list:
    out = []
    for line in logs or []:
        if line.startswith("Program data: "):
            try:
                ev = decode_event(base64.b64decode(line[14:]))
            except (ValueError, TypeError):
                continue
            if ev is not None:
                out.append(ev)
    return out


def ws_url_for(rpc_url: str) -> str:
    """Solana RPC providers serve websockets on the same address with wss://."""
    if rpc_url.startswith("https://"):
        return "wss://" + rpc_url[len("https://"):]
    if rpc_url.startswith("http://"):
        return "ws://" + rpc_url[len("http://"):]
    return rpc_url


class HeliusStream(threading.Thread):
    """Keeps one websocket open and its subscriptions in line with what the state wants followed."""

    def __init__(self, state, ws_url: str, max_live: int = 3) -> None:
        super().__init__(daemon=True, name="helius-stream")
        self.state = state
        self._url = ws_url  # contains the API key: never print it
        self.max_live = max_live
        self._seen: deque[str] = deque(maxlen=4000)  # tx signatures, to drop duplicates
        self._seen_set: set[str] = set()

    def run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        from websockets.asyncio.client import connect

        backoff = 2.0
        while True:
            try:
                async with connect(self._url, open_timeout=20, ping_interval=20, ping_timeout=30,
                                   max_size=2**23) as ws:
                    self.state.stream_status = "live"
                    self.state.stream_connections += 1
                    backoff = 2.0
                    subs: dict[str, int] = {}  # address -> subscription id
                    pending: dict[int, str] = {}  # request id -> address
                    await asyncio.gather(self._manage(ws, subs, pending), self._read(ws, subs, pending))
            except Exception as e:  # never include the exception text: it can contain the URL
                self.state.stream_status = f"reconnecting ({type(e).__name__})"
            with self.state.lock:
                self.state.followed = set()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)

    async def _manage(self, ws, subs: dict, pending: dict) -> None:
        next_id = 100
        while True:
            want = set(self.state.wallet_names) | set(self.state.live_targets(self.max_live))
            for addr in want - set(subs) - set(pending.values()):
                next_id += 1
                pending[next_id] = addr
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": next_id, "method": "logsSubscribe",
                                          "params": [{"mentions": [addr]}, {"commitment": "processed"}]}))
            for addr in set(subs) - want:
                next_id += 1
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": next_id, "method": "logsUnsubscribe",
                                          "params": [subs.pop(addr)]}))
            with self.state.lock:
                self.state.followed = {a for a in subs if a not in self.state.wallet_names}
            await asyncio.sleep(2)

    async def _read(self, ws, subs: dict, pending: dict) -> None:
        async for raw in ws:
            self.state.stream_bytes += len(raw)
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if "id" in msg and msg["id"] in pending:
                addr = pending.pop(msg["id"])
                if isinstance(msg.get("result"), int):
                    subs[addr] = msg["result"]
                continue
            if msg.get("method") != "logsNotification":
                continue
            value = ((msg.get("params") or {}).get("result") or {}).get("value") or {}
            if value.get("err") is not None:
                continue  # failed transaction: most of the traffic, nothing happened
            sig = value.get("signature")
            if sig in self._seen_set:
                continue  # same transaction seen through another subscription
            if len(self._seen) == self._seen.maxlen:
                self._seen_set.discard(self._seen[0])
            self._seen.append(sig)
            self._seen_set.add(sig)
            now = time.time()
            for ev in events_from_logs(value.get("logs")):
                if isinstance(ev, Trade):
                    self.state.on_trade(ev, now)
                elif isinstance(ev, Complete):
                    self.state.on_complete(ev.mint, now)
                elif isinstance(ev, Migrated):
                    self.state.on_migrated(ev.mint, ev.pool, now)
