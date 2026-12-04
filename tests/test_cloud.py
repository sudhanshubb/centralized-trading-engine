"""CLOUD mode (engine/cloud.py): fed on request, no background work, no internet in tests.

A pretend Binance answers /v3/trades and /v3/klines; the clock is a number we move by hand.
"""
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from engine import cloud
from engine.api import create_app

REPLAY = Path(__file__).resolve().parent.parent / "data" / "replay" / "btcusdt_mock.jsonl"
KEY = {"X-API-Key": "demo-plugin-key"}
T0 = 1_800_000_000          # a fixed "now", in seconds


class PretendBinance:
    """Answers like Binance's public REST API. Deals arrive one per second up to the clock."""

    def __init__(self, clock):
        self.clock, self.calls, self.down = clock, [], False

    def __call__(self, path, params):
        self.calls.append(path)
        if self.down:
            raise ConnectionError("no route to Binance")
        now_ms = int(self.clock[0] * 1000)
        if path == "/v3/trades":
            return [{"id": now_ms // 1000 - i, "price": "67000.00", "qty": "0.0010", "time": now_ms - i * 1000} for i in range(30)]
        if path == "/v3/klines":
            minutes = range(params["startTime"] // 60000, params["endTime"] // 60000 + 1)
            return [[m * 60000, "66990.0", "67010.0", "66980.0", "67000.0", "1.2"] for m in minutes]
        raise AssertionError(path)


def start(tmp_path, monkeypatch, clock, binance):
    real = cloud.CloudFeed

    def patched(pipe, symbols, replay_path):
        return real(pipe, symbols, replay_path, fetch=binance, now=lambda: clock[0])

    monkeypatch.setattr(cloud, "CloudFeed", patched)
    app = create_app(mode="cloud", db_path=tmp_path / "c.sqlite3", replay_file_path=REPLAY)
    return TestClient(app)


def test_live_feed_fills_history_then_follows(tmp_path, monkeypatch):
    clock = [T0]
    binance = PretendBinance(clock)
    with start(tmp_path, monkeypatch, clock, binance) as c:
        h = c.get("/health").json()
        assert h["mode"] == "LIVE" and h["trades_stored"] == 30          # the 30 newest deals went through Clean
        assert binance.calls == ["/v3/trades", "/v3/klines"]              # history came from candles, once
        candles = c.get("/candles?symbol=BTCUSDT&limit=120").json()
        assert len(candles) >= cloud.SEED_MINUTES                         # the chart is full right after waking up
        assert candles[0]["open"] == 66990.0 and candles[0]["high"] == 67010.0 and candles[0]["low"] == 66980.0
        assert c.get("/signals/BTCUSDT").json()["advice"] in ("BUY", "SELL", "HOLD")
        assert len(binance.calls) == 2                                    # six questions within 2 s = one fetch
        clock[0] += 5
        h = c.get("/health").json()
        assert h["trades_stored"] == 35                                   # 5 new deals ...
        assert h["rejected"]["LIVE"] == {}                                # ... and the 25 repeats never reach Clean
        assert binance.calls[-1] == "/v3/trades" and binance.calls.count("/v3/klines") == 1


def test_candle_rows_are_labelled(tmp_path, monkeypatch):
    clock = [T0]
    with start(tmp_path, monkeypatch, clock, PretendBinance(clock)) as c:
        c.get("/health")
        sources = {r[0] for r in c.app.state.pipe.db.execute("SELECT DISTINCT source FROM trades")}
        assert sources == {"LIVE", "LIVE-CANDLE"}
        assert all(t["source"] == "LIVE" for t in c.get("/trades?symbol=BTCUSDT&limit=12").json())


def test_falls_back_to_replay_when_binance_is_unreachable(tmp_path, monkeypatch):
    clock = [T0]
    binance = PretendBinance(clock)
    binance.down = True
    with start(tmp_path, monkeypatch, clock, binance) as c:
        h = c.get("/health").json()
        assert h["mode"] == "REPLAY" and h["trades_stored"] > 1000        # about 90 recorded minutes at once
        assert c.get("/prices/BTCUSDT").json()["source"] == "REPLAY"
        before = h["trades_stored"]
        clock[0] += 120
        after = c.get("/health").json()["trades_stored"]
        assert before < after < before + 200                              # two more minutes of the recording, no repeats
        assert len(binance.calls) == 1                                    # it does not keep knocking on a closed door


def test_orders_in_the_cloud_are_simulated_and_need_the_key(tmp_path, monkeypatch):
    clock = [T0]
    with start(tmp_path, monkeypatch, clock, PretendBinance(clock)) as c:
        order = {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "qty": 0.001}
        assert c.post("/orders", json=order).status_code == 401
        o = c.post("/orders", json=order, headers=KEY).json()
        assert o["status"] == "FILLED" and o["note"] == "SIMULATED"


def test_prefix_is_cut_off(tmp_path, monkeypatch):
    clock = [T0]
    binance = PretendBinance(clock)
    real = cloud.CloudFeed
    monkeypatch.setattr(cloud, "CloudFeed", lambda p, s, r: real(p, s, r, fetch=binance, now=lambda: clock[0]))
    app = cloud.StripPrefix(create_app(mode="cloud", db_path=tmp_path / "c.sqlite3", replay_file_path=REPLAY), "/cte/api")
    with TestClient(app) as c:
        assert c.get("/cte/api/health").json()["ok"] is True
        assert c.get("/health").json()["ok"] is True


def test_only_the_testnet_is_allowed(monkeypatch):
    from engine import config

    monkeypatch.setenv("CTE_REST_URL", "https://api.binance.com/api")
    with pytest.raises(SystemExit):
        importlib.reload(config)
    monkeypatch.delenv("CTE_REST_URL")
    importlib.reload(config)
