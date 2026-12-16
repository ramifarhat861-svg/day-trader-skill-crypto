#!/usr/bin/env python3
"""Bitunix futures market data, shared by every trader-crypto tool.

Public endpoints only, no API key, no account access:
  https://fapi.bitunix.com/api/v1/futures/market/kline    (max 200 bars a call, 10 req/s)
  https://fapi.bitunix.com/api/v1/futures/market/tickers

Offline mode (tests, replays): set TRADER_CRYPTO_OFFLINE=<dir>. Then
  kline   reads <dir>/kline-<SYMBOL>-<interval>.json(.gz)
  tickers reads <dir>/tickers.json(.gz)
in exactly the shape Bitunix returns.

CLI:
  python3 bitunix.py ticker BTCUSDT ETHUSDT
  python3 bitunix.py klines BTCUSDT --interval 15m --bars 400
"""
import argparse
import datetime
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "https://fapi.bitunix.com"
UA = "trader-crypto/1.0 (+https://github.com/Jakeschincariol/day-trader-skill)"
INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240,
             "6h": 360, "8h": 480, "12h": 720, "1d": 1440, "1w": 10080}
MAX_PER_CALL = 200
PAUSE = 0.15            # stays well under 10 requests a second


class DataError(Exception):
    pass


def offline_dir():
    return os.environ.get("TRADER_CRYPTO_OFFLINE") or None


def _read_any(path):
    for p in (path, path + ".gz"):
        if os.path.exists(p):
            opener = gzip.open if p.endswith(".gz") else open
            with opener(p, "rt", encoding="utf-8") as fh:
                return json.load(fh)
    raise DataError("offline file missing: %s(.gz)" % path)


def _get(path, params):
    q = "&".join("%s=%s" % (k, v) for k, v in params.items() if v is not None)
    url = "%s%s?%s" % (BASE, path, q)
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("code") not in (0, "0"):
                raise DataError("Bitunix: %s (code %s)" % (data.get("msg"), data.get("code")))
            return data
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code == 429 or e.code >= 500:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise DataError("Bitunix answered %s for %s" % (last, url))
        except urllib.error.URLError as e:
            last = str(e.reason)
            time.sleep(1.0)
    raise DataError("Bitunix not reachable (%s). Try again in a minute." % last)


def norm_symbol(sym):
    s = sym.upper().replace("/", "").replace("-", "").replace(":USDT", "")
    if not s.endswith("USDT"):
        s += "USDT"
    return s


def parse_bars(data):
    """Bitunix kline JSON -> list of dicts sorted by time (ms, UTC open time)."""
    rows = data.get("data") or []
    bars = []
    for r in rows:
        try:
            bars.append({"t": int(r["time"]), "o": float(r["open"]), "h": float(r["high"]),
                         "l": float(r["low"]), "c": float(r["close"]),
                         "v": float(r.get("quoteVol") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    bars.sort(key=lambda b: b["t"])
    out, seen = [], set()
    for b in bars:
        if b["t"] not in seen:
            seen.add(b["t"])
            out.append(b)
    return out


def klines(symbol, interval="15m", bars=200):
    """Closed candles, oldest first. Pages backwards 200 at a time."""
    symbol = norm_symbol(symbol)
    if interval not in INTERVALS:
        raise DataError("interval must be one of %s" % ", ".join(INTERVALS))
    off = offline_dir()
    if off:
        got = parse_bars(_read_any(os.path.join(off, "kline-%s-%s.json" % (symbol, interval))))
        return got[-bars:]
    out, end = [], None
    while len(out) < bars:
        n = min(MAX_PER_CALL, bars - len(out))
        page = parse_bars(_get("/api/v1/futures/market/kline",
                               {"symbol": symbol, "interval": interval, "limit": n, "endTime": end}))
        if not page:
            break
        out = page + [b for b in out if b["t"] > page[-1]["t"]]
        end = page[0]["t"]
        if len(page) < n:
            break
        time.sleep(PAUSE)
    return out[-bars:]


def tickers(symbols=None):
    """{symbol: {last, mark, open24, high24, low24, quote_vol24, change_pct}}"""
    off = offline_dir()
    if off:
        data = _read_any(os.path.join(off, "tickers.json"))
    else:
        params = {"symbols": ",".join(norm_symbol(s) for s in symbols)} if symbols else {}
        data = _get("/api/v1/futures/market/tickers", params)
    out = {}
    for r in data.get("data") or []:
        try:
            last = float(r.get("lastPrice") or r.get("last"))
            op = float(r.get("open") or 0)
            out[r["symbol"]] = {
                "last": last, "mark": float(r.get("markPrice") or last), "open24": op,
                "high24": float(r.get("high") or 0), "low24": float(r.get("low") or 0),
                "quote_vol24": float(r.get("quoteVol") or 0),
                "change_pct": round((last / op - 1) * 100, 2) if op else None}
        except (KeyError, TypeError, ValueError):
            continue
    if symbols:
        want = {norm_symbol(s) for s in symbols}
        out = {k: v for k, v in out.items() if k in want}
    return out


# ---------- shared helpers for the other tools ----------

def iso_ms(ms, tz=None):
    d = datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc)
    if tz:
        d = d.astimezone(tz)
    return d.strftime("%Y-%m-%d %H:%M")


def zone(name):
    try:
        import importlib
        return importlib.import_module("zoneinfo").ZoneInfo(name)   # Python 3.9+
    except Exception:
        # Python < 3.9 or no tzdata: fixed CET offset, good enough for hour blocks
        return datetime.timezone(datetime.timedelta(hours=1), "CET")


def atr(bars, n=14):
    if len(bars) < n + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-n:]) / n


def ema(values, n):
    if not values:
        return []
    k = 2.0 / (n + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def workdir():
    d = os.path.join(os.getcwd(), "trader", "crypto")
    return d


def load_json(name, default=None):
    p = os.path.join(workdir(), name)
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def save_json(name, obj):
    d = workdir()
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, p)
    return p


DEFAULT_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.example.json")


def load_config(path=None):
    with open(DEFAULT_CONFIG, encoding="utf-8") as fh:
        cfg = json.load(fh)
    p = path or os.path.join(workdir(), "config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            user = json.load(fh)
        prof = cfg.get("profiles", {})
        for name, over in (user.pop("profiles", None) or {}).items():
            prof.setdefault(name, {}).update(over)
        cfg.update(user)
        cfg["profiles"] = prof
    cfg.pop("_comment", None)
    return cfg


# ---------- asset classes: crypto and metals (gold, silver) ----------

# XAU/XAG perps follow the real metals market (closed at the weekend, a daily
# break). PAXG/XAUT are gold-backed tokens: gold's volatility, but they trade 24/7.
METALS_SESSION = ("XAUUSDT", "XAGUSDT")
METALS_TOKENS = ("PAXGUSDT", "XAUTUSDT")
METALS = METALS_SESSION + METALS_TOKENS


def asset_class(symbol):
    return "metals" if norm_symbol(symbol) in METALS else "crypto"


def rules_for(cfg, symbol):
    """The config with the asset class profile laid over it."""
    out = {k: v for k, v in cfg.items() if k != "profiles"}
    out.update((cfg.get("profiles") or {}).get(asset_class(symbol), {}))
    out["asset_class"] = asset_class(symbol)
    return out


NY = None


def _ny():
    global NY
    if NY is None:
        try:
            import importlib
            NY = importlib.import_module("zoneinfo").ZoneInfo("America/New_York")
        except Exception:
            NY = datetime.timezone(datetime.timedelta(hours=-5), "EST")
    return NY


def market_open(symbol, when):
    """Is the underlying market open at `when` (aware datetime)? Crypto and the gold
    tokens: always. XAU/XAG: the CME metals week, Sunday 18:00 to Friday 17:00
    New York time, with a daily break 17:00 to 18:00."""
    if norm_symbol(symbol) not in METALS_SESSION:
        return True
    t = when.astimezone(_ny())
    wd, h = t.weekday(), t.hour          # Monday 0 ... Sunday 6
    if wd == 5:
        return False
    if wd == 6:
        return h >= 18
    if wd == 4 and h >= 17:
        return False
    return h != 17


def next_close(symbol, when):
    """For XAU/XAG: the next weekend close (Friday 17:00 New York) after `when`."""
    t = when.astimezone(_ny())
    days = (4 - t.weekday()) % 7
    close = (t + datetime.timedelta(days=days)).replace(hour=17, minute=0, second=0, microsecond=0)
    if close <= t:
        close += datetime.timedelta(days=7)
    return close


def session_bars(symbol, bars):
    """Drop the candles that fall in a closed market (flat weekend prints)."""
    if norm_symbol(symbol) not in METALS_SESSION:
        return bars
    return [b for b in bars if market_open(symbol, datetime.datetime.fromtimestamp(b["t"] / 1000, datetime.timezone.utc))]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bitunix futures market data")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("ticker")
    t.add_argument("symbols", nargs="*")
    k = sub.add_parser("klines")
    k.add_argument("symbol")
    k.add_argument("--interval", default="15m")
    k.add_argument("--bars", type=int, default=100)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "ticker":
            res = tickers(a.symbols or None)
            for s, v in sorted(res.items(), key=lambda kv: -kv[1]["quote_vol24"])[:50]:
                print("%-14s last %-12s 24h %+6.2f%%  vol %.0f USDT" % (s, v["last"], v["change_pct"] or 0, v["quote_vol24"]))
        else:
            for b in klines(a.symbol, a.interval, a.bars):
                print("%s  O %s  H %s  L %s  C %s" % (iso_ms(b["t"]), b["o"], b["h"], b["l"], b["c"]))
    except DataError as e:
        print("Fehler: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
