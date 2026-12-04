"""CLOUD mode: the same engine, run on a cloud service that sleeps between visitors.

In plain words:
    On a laptop the engine keeps one phone line open to Binance all day
    (sources.py). A cloud service such as Google Cloud Run is different: it is
    awake only while it answers a request, and it is billed only for that
    time. A line that must stay open all day would keep it awake all day.

    So in CLOUD mode nothing runs in the background. Each time the dashboard
    asks a question, the engine first "pumps": it fetches the newest deals
    with one ordinary HTTPS call, sends them down the SAME Clean -> Store path
    as LIVE mode, and only then answers. When the page is closed, no request
    arrives, nothing runs, and the service goes back to sleep.

Two feeds, chosen once when the service wakes up:
    LIVE    Binance Spot Testnet over HTTPS (public price data, no key needed).
            The newest deals come from /v3/trades. The chart also needs the
            last hour and a half, which happened while the service slept, so
            those minutes are filled from Binance's own one-minute candles
            (/v3/klines). Rows made from a candle are labelled LIVE-CANDLE:
            they are the candle's open, high, low and close, not single deals.
    REPLAY  If Binance does not answer from the cloud, the recorded MOCK file
            is played against the wall clock instead, and the badge says REPLAY.

Orders in CLOUD mode go to the pretend exchange (FakeExchange) and are marked
SIMULATED. No exchange key is stored in the cloud.

This file is an addition to Ansh Vir Bhargav's engine, made for the copy that
runs by itself. It changes none of his pipeline: it only feeds it.
"""

import json
import os
import time

from . import config, store, trace

SEED_MINUTES = 90        # how much history to show right after waking up
PUMP_GAP_S = 2.0         # the dashboard asks 6 questions at once; fetch from Binance once, not 6 times
TRADES_LIMIT = 500


class CloudFeed:
    """Feeds the pipeline on demand. `fetch(path, params)` returns parsed JSON or raises."""

    def __init__(self, pipe, symbols, replay_path, fetch=None, now=time.time):
        self.pipe, self.symbols, self.now = pipe, symbols, now
        self.fetch = fetch or self._http_fetch
        self.replay_path = replay_path
        self.feed = None            # "LIVE" or "REPLAY", decided at the first pump
        self.last_pump = 0.0
        self.replay_until_ms = None
        self.newest_id = {}         # symbol -> the newest Binance deal number already handed to Clean
        self._replay = None
        self._http = None

    # ---------- the one public method ----------

    def pump(self):
        """Bring the ledger up to date. Cheap to call often: it works at most once every 2 seconds."""
        t = self.now()
        if t - self.last_pump < PUMP_GAP_S:
            return
        self.last_pump = t
        if self.feed is None:
            self._choose_feed()
        elif self.feed == "LIVE":
            try:
                for symbol in self.symbols:
                    self._pump_live(symbol)
            except Exception as exc:            # Binance hiccup: keep what we have, try again next time
                trace.log("note", f"  Binance did not answer this time ({type(exc).__name__}); showing what is stored")
        else:
            self._pump_replay()

    # ---------- LIVE: Binance Spot Testnet over HTTPS ----------

    def _http_fetch(self, path, params):
        import httpx  # imported here so tests and REPLAY work without the internet

        if self._http is None:
            self._http = httpx.Client(base_url=config.REST_URL, timeout=6)
        resp = self._http.get(path, params=params)
        resp.raise_for_status()
        return resp.json()

    def _choose_feed(self):
        try:
            for symbol in self.symbols:
                self._pump_live(symbol)
            self.feed = "LIVE"
            self.pipe.mode = "LIVE"
            trace.log("note", "  CLOUD: Binance Spot Testnet answered; feed is LIVE (fetched on each request)")
        except Exception as exc:
            self.feed = "REPLAY"
            self.pipe.mode = "REPLAY"
            trace.log("note", f"  CLOUD: Binance Spot Testnet did not answer ({type(exc).__name__}); feed is REPLAY (recorded MOCK data)")
            self._pump_replay()

    def _pump_live(self, symbol):
        trace.log("out", f"  -> Binance GET /v3/trades  symbol={symbol} limit={TRADES_LIMIT}  (public, no key)")
        deals = self.fetch("/v3/trades", {"symbol": symbol, "limit": TRADES_LIMIT})
        trace.log("out", f"  <- Binance 200  {len(deals)} deals")
        if not deals:
            return
        oldest_minute = min(int(d["time"]) for d in deals) // 60000
        newest = store.last_trade(self.pipe.db, symbol)
        have_minute = newest["ts"] // 60000 if newest else None
        if have_minute is None or oldest_minute > have_minute + 1:
            first = oldest_minute - SEED_MINUTES if have_minute is None else max(have_minute + 1, oldest_minute - SEED_MINUTES)
            self._fill_from_candles(symbol, first, oldest_minute - 1)
        seen = self.newest_id.get(symbol, -1)
        for d in sorted(deals, key=lambda d: int(d["id"])):
            if int(d["id"]) <= seen:
                continue        # each fetch overlaps the last one; hand over only the deals that are new
            # Rewrite the REST answer into the shape of a stream message, so Clean treats it like any LIVE deal.
            self.pipe.handle({"e": "trade", "s": symbol, "t": d["id"], "p": d["price"], "q": d["qty"], "T": d["time"]}, "LIVE")
            self.newest_id[symbol] = int(d["id"])

    def _fill_from_candles(self, symbol, first_minute, last_minute):
        """Fill minutes we slept through from Binance's one-minute candles (labelled LIVE-CANDLE)."""
        if last_minute < first_minute:
            return
        params = {"symbol": symbol, "interval": "1m", "startTime": first_minute * 60000,
                  "endTime": last_minute * 60000 + 59999, "limit": 1000}
        trace.log("out", f"  -> Binance GET /v3/klines  symbol={symbol} interval=1m  ({last_minute - first_minute + 1} minutes slept through)")
        candles = self.fetch("/v3/klines", params)
        trace.log("out", f"  <- Binance 200  {len(candles)} one-minute candles")
        for k in candles:
            start, open_, high, low, close, volume = int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])
            if volume <= 0:
                continue                       # nobody traded in that minute
            minute = start // 60000
            points = [(0, open_), (15000, high), (30000, low), (59999, close)]
            for n, (offset, price) in enumerate(points):
                store.save_trade(self.pipe.db, {"symbol": symbol, "trade_id": -(minute * 4 + n), "price": price,
                                                "qty": volume / 4, "ts": start + offset, "source": "LIVE-CANDLE"})

    # ---------- REPLAY: the recorded file, played against the wall clock ----------

    def _load_replay(self):
        messages = [json.loads(line) for line in open(self.replay_path, encoding="utf-8") if line.strip()]
        inner = [m.get("data", m) for m in messages]
        times = [i.get("T") or i.get("E") for i in inner]
        ids = [i["t"] for i in inner if i.get("t") is not None]
        self._replay = {"messages": messages, "times": times, "t0": min(times),
                        "lap_ms": (max(times) - min(times)) + 60_000,
                        "id_step": (max(ids) - min(ids) + 1) if ids else 0}

    def _pump_replay(self):
        """Hand over every recorded message whose (shifted) time has come.

        In plain words:
            The recording is about 90 minutes long. Lay copies of it end to
            end along the calendar, starting in 1970. "Now" always falls
            somewhere inside one copy. Feed every message between the last
            time we fed and now. Each copy gets later times and new deal
            numbers, so Clean never sees a repeat.
        """
        if self._replay is None:
            self._load_replay()
        r, now_ms = self._replay, int(self.now() * 1000)
        since_ms = self.replay_until_ms if self.replay_until_ms is not None else now_ms - SEED_MINUTES * 60000
        lap = since_ms // r["lap_ms"]
        while lap * r["lap_ms"] <= now_ms:
            base = lap * r["lap_ms"]
            for msg, t in zip(r["messages"], r["times"]):
                ts = base + (t - r["t0"])
                if not since_ms < ts <= now_ms:
                    continue
                inner = dict(msg.get("data", msg))
                for key in ("T", "E"):
                    if key in inner:
                        inner[key] = base + (inner[key] - r["t0"])
                if "t" in inner:
                    inner["t"] += lap * r["id_step"]
                self.pipe.handle({"stream": msg.get("stream", ""), "data": inner} if "data" in msg else inner, "REPLAY")
            lap += 1
        self.replay_until_ms = now_ms


class StripPrefix:
    """Let the engine live under a folder of a website, e.g. https://site/cte/api/health.

    In plain words:
        Firebase Hosting forwards /cte/api/health to the cloud engine with the
        whole path. The engine's routes are /health, /prices/... So this thin
        wrapper cuts the folder name off the front before the engine sees it.
    """

    def __init__(self, app, prefix):
        self.app, self.prefix = app, prefix.rstrip("/")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.prefix:
            path = scope.get("path", "")
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope = dict(scope)
                scope["path"] = path[len(self.prefix):] or "/"
                scope["raw_path"] = scope["path"].encode()
                scope["root_path"] = self.prefix      # so /docs finds its own openapi.json under the folder
        await self.app(scope, receive, send)


def build():
    """The app a cloud service starts:  uvicorn --factory engine.cloud:build"""
    from .api import create_app

    return StripPrefix(create_app(mode="cloud"), os.getenv("CTE_API_PREFIX", ""))
