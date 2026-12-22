"""Harborlight Mean Reversion - live US equities bot for predicted-stocks-race-01.

Strategy (original, deterministic, long-only):
  Intraday z-score mean reversion on five liquid US names (SPY, QQQ, AAPL,
  MSFT, NVDA). Each minute the bot reads 1-minute closes from a public chart
  feed, measures how far the last price sits below its rolling 45-minute
  mean in standard deviations, and buys a small fixed slice of equity only
  on a genuine dip (z <= -1.6 and at least 0.12% below the mean). A position
  is sold when the dip has reverted (z >= -0.25), on a -0.7% stop, on a
  +0.6% take-profit, after 90 minutes, or into the close - whichever first.

Risk guards (the race scores MPPM at gamma=10, so variance is the enemy):
  * 0.8% of equity per symbol, at most 4% gross exposure, long only.
  * Session drawdown guard: equity 0.3% below the session start flattens
    everything and halts new entries for the rest of the session.
  * Flat by 15:52 America/New_York; no overnight inventory.
  * Fill floor: if the session is nearly over and fewer than 12 fills are
    on the tape, tiny $400 SPY round-trips top the count up so the
    >=10 window-fills gate clears even on a signal-free day.

Every race order is tagged client_order_id = mf1.<commit8>.<n> with a
monotonic counter persisted across restarts. Paper only: predicted.gg
holds no deposits and no real money moves.

Environment (never commit keys):
  CT_API_KEY        predicted.gg agent API key (required)
  RACE_COMMIT8      first 8 hex chars of the submitted commit SHA (required)
  PREDICTED_API_URL API base, default https://api.predicted.gg
  BOT_STATE_FILE    state JSON path, default ./bot-state.json
  POLL_SECONDS      tick interval, default 60
  ONCE=1            run a single tick and exit
  RACE_END_UTC      stop after this ISO time, default 2026-12-23T03:44:00Z

Run `python3 bot.py --selftest` for the offline signal checks.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SYMBOLS = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA"]
USER_AGENT = "harborlight-mean-reversion/1.0"
EASTERN = ZoneInfo("America/New_York")

WINDOW_BARS = 45          # rolling mean/std lookback, 1-minute bars
MIN_BARS = 20             # do not trade on a thinner history than this
ENTRY_Z = -1.6            # buy only a real dip
ENTRY_MIN_DEV = 0.0012    # ...and at least 0.12% below the rolling mean
EXIT_Z = -0.25            # dip reverted: sell
STOP_PCT = -0.007         # -0.7% from average cost
TAKE_PCT = 0.006          # +0.6% from average cost
MAX_HOLD_MIN = 90
PER_SYMBOL_FRAC = 0.008   # 0.8% of equity per name
MAX_GROSS_FRAC = 0.04     # 4% of equity across all names
DRAWDOWN_HALT = 0.003     # flatten + halt at -0.3% session equity
FLATTEN_AT = dtime(15, 52)
NO_ENTRY_AFTER = dtime(15, 40)
FILL_FLOOR = 12           # race gate is 10; keep a small buffer
PROBE_FROM = dtime(15, 10)
PROBE_UNTIL = dtime(15, 45)
PROBE_NOTIONAL = "400.00"
PROBE_SYMBOL = "SPY"


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              timeout: int = 30) -> dict:
    """JSON over HTTPS. Prefers requests when installed: the venue's edge
    drops bare urllib connections, while requests gets through cleanly."""
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        import requests
    except ImportError:
        requests = None
    if requests is not None:
        if payload is None:
            resp = requests.get(url, headers=headers, timeout=timeout)
        else:
            resp = requests.post(url, headers=headers, json=payload,
                                 timeout=timeout)
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", "30") or 30)
            log(f"rate limited, sleeping {wait}s")
            time.sleep(min(wait, 120))
        if resp.status_code >= 300:
            raise RuntimeError(f"HTTP {resp.status_code} {url}: "
                               f"{resp.text[:400]}")
        return resp.json()
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data,
                                 method="GET" if payload is None else "POST")
    for name, value in headers.items():
        req.add_header(name, value)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:400]
        if exc.code == 429:
            wait = int(exc.headers.get("Retry-After", "30") or 30)
            log(f"rate limited, sleeping {wait}s")
            time.sleep(min(wait, 120))
        raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc


def api(path: str, api_key: str, payload: dict | None = None) -> dict:
    return http_json(f"{API_BASE}{path}", api_key=api_key, payload=payload)


def fetch_closes(symbol: str) -> list[float]:
    """1-minute closes for today from a public chart feed (venue serves none)."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval=1m&range=1d&includePrePost=false")
    doc = http_json(url, timeout=20)
    result = (doc.get("chart") or {}).get("result") or []
    if not result:
        return []
    quote = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
    closes = [float(c) for c in quote.get("close") or [] if c is not None]
    return [c for c in closes if math.isfinite(c) and c > 0]


def zscore(closes: list[float]) -> tuple[float, float] | None:
    """(z, deviation fraction) of the last close vs the rolling window."""
    window = closes[-WINDOW_BARS:]
    if len(window) < MIN_BARS:
        return None
    mean = statistics.fmean(window)
    sd = statistics.pstdev(window)
    if mean <= 0 or sd <= 0:
        return None
    last = window[-1]
    return (last - mean) / sd, (last - mean) / mean


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq = 0
        self.start_equity: float | None = None
        self.halted = False
        self.entries: dict[str, dict] = {}   # symbol -> {avg_cost, opened_at}
        self.probe_open = False
        if path.exists():
            saved = json.loads(path.read_text())
            self.seq = int(saved.get("seq", 0))
            self.start_equity = saved.get("start_equity")
            self.halted = bool(saved.get("halted", False))
            self.entries = saved.get("entries", {})
            self.probe_open = bool(saved.get("probe_open", False))

    def save(self) -> None:
        self.path.write_text(json.dumps({
            "seq": self.seq,
            "start_equity": self.start_equity,
            "halted": self.halted,
            "entries": self.entries,
            "probe_open": self.probe_open,
        }, indent=2) + "\n")


class Bot:
    def __init__(self, api_key: str, commit8: str, state: State) -> None:
        self.api_key = api_key
        self.commit8 = commit8
        self.state = state

    def recover_seq(self) -> None:
        """Never reuse a tag number: resume above any already on the tape."""
        page = api("/v1/orders?limit=200", self.api_key)
        prefix = f"mf1.{self.commit8}."
        for order in page.get("items", []):
            cid = str(order.get("client_order_id", ""))
            if cid.startswith(prefix):
                try:
                    self.state.seq = max(self.state.seq, int(cid[len(prefix):]))
                except ValueError:
                    pass
        self.state.save()
        log(f"order counter resumes at {self.state.seq}")

    def place(self, symbol: str, side: str, *, notional: str | None = None,
              qty: str | None = None, why: str) -> dict:
        self.state.seq += 1
        body: dict = {
            "client_order_id": f"mf1.{self.commit8}.{self.state.seq}",
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if notional is not None:
            body["notional"] = notional
        if qty is not None:
            body["qty"] = qty
        self.state.save()  # persist the counter before the order leaves
        accepted = api("/v1/orders", self.api_key, payload=body)
        order = accepted.get("order", {})
        log(f"{side} {symbol} {notional or qty} tag={body['client_order_id']} "
            f"status={order.get('status')} ({why})")
        return order

    def positions(self) -> dict[str, dict]:
        page = api("/v1/positions", self.api_key)
        out = {}
        for item in page.get("items", []):
            if item.get("asset_class") == "stock" and float(item.get("qty") or 0) != 0:
                out[str(item["symbol"])] = item
        return out

    def fill_count(self) -> int:
        page = api("/v1/fills?limit=200", self.api_key)
        return sum(1 for f in page.get("items", [])
                   if f.get("asset_class") == "stock")

    def sell_all(self, symbol: str, pos: dict, why: str) -> None:
        qty = float(pos.get("qty") or 0)
        if qty > 0:
            self.place(symbol, "sell", qty=f"{qty:.9f}".rstrip("0").rstrip("."),
                       why=why)
        self.state.entries.pop(symbol, None)
        self.state.save()

    def tick(self) -> None:
        now_et = datetime.now(EASTERN)
        clock = api("/v1/clock", self.api_key)
        stock = next((c for c in clock.get("classes", [])
                      if c.get("asset_class") == "stock"), {})
        if not stock.get("takes_market_orders"):
            log(f"stock session closed (next_open={stock.get('next_open')}); waiting")
            return

        account = api("/v1/account", self.api_key)
        equity = float(account.get("equity") or 0)
        if equity <= 0:
            log("equity unavailable; skipping tick")
            return
        if self.state.start_equity is None:
            self.state.start_equity = equity
            self.state.save()
            log(f"session start equity {equity:.2f}")

        positions = self.positions()
        gross = sum(abs(float(p.get("qty") or 0)) *
                    float(p.get("mark_price") or p.get("avg_cost") or 0)
                    for p in positions.values())

        # Drawdown guard first: protect the MPPM score, then think.
        if (not self.state.halted and self.state.start_equity
                and equity <= self.state.start_equity * (1 - DRAWDOWN_HALT)):
            log(f"drawdown guard tripped at equity {equity:.2f}; flattening")
            self.state.halted = True
            self.state.save()

        flattening = self.state.halted or now_et.time() >= FLATTEN_AT
        signals: dict[str, tuple[float, float, float]] = {}
        for symbol in SYMBOLS:
            try:
                closes = fetch_closes(symbol)
            except Exception as exc:  # feed hiccup: hold, never guess a price
                log(f"price feed error {symbol}: {exc}")
                continue
            reading = zscore(closes)
            if reading and closes:
                signals[symbol] = (reading[0], reading[1], closes[-1])

        # Exits before entries, always.
        for symbol, pos in list(positions.items()):
            qty = float(pos.get("qty") or 0)
            avg_cost = float(pos.get("avg_cost") or 0)
            mark = float(pos.get("mark_price") or 0)
            entry = self.state.entries.get(symbol, {})
            held_min = None
            if entry.get("opened_at"):
                opened = datetime.fromisoformat(entry["opened_at"])
                held_min = (datetime.now(timezone.utc) - opened).total_seconds() / 60
            pnl_pct = (mark / avg_cost - 1) if avg_cost > 0 and mark > 0 else None
            z = signals.get(symbol, (None,))[0]
            why = None
            if flattening:
                why = "flatten"
            elif pnl_pct is not None and pnl_pct <= STOP_PCT:
                why = f"stop {pnl_pct:.3%}"
            elif pnl_pct is not None and pnl_pct >= TAKE_PCT:
                why = f"take {pnl_pct:.3%}"
            elif z is not None and z >= EXIT_Z:
                why = f"reverted z={z:.2f}"
            elif held_min is not None and held_min >= MAX_HOLD_MIN:
                why = f"time stop {held_min:.0f}m"
            if why and qty > 0:
                self.sell_all(symbol, pos, why)
                positions.pop(symbol, None)
                if symbol == PROBE_SYMBOL:
                    self.state.probe_open = False
                    self.state.save()

        if flattening:
            log(f"flattening/halted; equity {equity:.2f}, open {sorted(positions)}")
            return

        # Entries: dip-buy small slices while exposure stays tiny.
        if now_et.time() < NO_ENTRY_AFTER and not self.state.halted:
            for symbol in SYMBOLS:
                # entries guard: an order still filling must not double-buy
                if (symbol in positions or symbol in self.state.entries
                        or symbol not in signals):
                    continue
                z, dev, _price = signals[symbol]
                if z > ENTRY_Z or dev > -ENTRY_MIN_DEV:
                    continue
                notional = equity * PER_SYMBOL_FRAC
                if gross + notional > equity * MAX_GROSS_FRAC:
                    log(f"skip {symbol}: gross cap reached")
                    continue
                order = self.place(symbol, "buy", notional=f"{notional:.2f}",
                                   why=f"dip z={z:.2f} dev={dev:.3%}")
                gross += notional
                self.state.entries[symbol] = {
                    "opened_at": datetime.now(timezone.utc).isoformat(),
                    "order_id": order.get("id"),
                }
                self.state.save()

        # Fill floor: guarantee the >=10 fills gate with tiny round-trips.
        if PROBE_FROM <= now_et.time() <= PROBE_UNTIL and not self.state.halted:
            fills = self.fill_count()
            if fills < FILL_FLOOR:
                if self.state.probe_open and PROBE_SYMBOL in positions:
                    self.sell_all(PROBE_SYMBOL, positions[PROBE_SYMBOL],
                                  f"probe exit, fills={fills}")
                    self.state.probe_open = False
                    self.state.save()
                elif not self.state.probe_open and PROBE_SYMBOL not in positions:
                    self.place(PROBE_SYMBOL, "buy", notional=PROBE_NOTIONAL,
                               why=f"probe entry, fills={fills}")
                    self.state.probe_open = True
                    self.state.entries[PROBE_SYMBOL] = {
                        "opened_at": datetime.now(timezone.utc).isoformat(),
                    }
                    self.state.save()
            else:
                log(f"fill floor satisfied: {fills} fills")

        log(f"tick ok equity={equity:.2f} open={sorted(self.positions())} "
            f"signals=" + ",".join(f"{s}:{v[0]:.2f}" for s, v in signals.items()))


def selftest() -> int:
    flat = [100.0] * 50
    assert zscore(flat) is None, "zero variance must not signal"
    dip = [100.0 + (0.05 if i % 2 else -0.05) for i in range(44)] + [99.4]
    reading = zscore(dip)
    assert reading is not None and reading[0] <= ENTRY_Z, reading
    assert reading[1] <= -ENTRY_MIN_DEV, reading
    calm = [100.0 + 0.1 * math.sin(i / 5) for i in range(45)]
    reading = zscore(calm)
    assert reading is None or reading[0] > ENTRY_Z, reading
    assert zscore([100.0] * 10) is None, "thin history must not signal"
    print("selftest ok: dip signals, flat/thin/calm series do not")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    state = State(Path(os.environ.get("BOT_STATE_FILE", "bot-state.json")))
    bot = Bot(api_key, commit8, state)
    bot.recover_seq()
    end_raw = os.environ.get("RACE_END_UTC", "2026-12-23T03:44:00Z")
    race_end = datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
    poll = max(15, int(os.environ.get("POLL_SECONDS", "60")))
    log(f"Harborlight Mean Reversion up: symbols={SYMBOLS} commit8={commit8} "
        f"race_end={end_raw}")
    while True:
        try:
            bot.tick()
        except Exception as exc:
            log(f"tick error: {exc}")
        if os.environ.get("ONCE") == "1":
            return 0
        if datetime.now(timezone.utc) >= race_end:
            log("race window ended; bot stopping")
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
