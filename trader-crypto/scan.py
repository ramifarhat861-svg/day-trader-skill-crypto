#!/usr/bin/env python3
"""Crypto chart scanner over Bitunix USDT perpetuals.

  python3 scan.py                          # top 30 by 24h volume, 1h candles
  python3 scan.py --top 60 --interval 4h
  python3 scan.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --write   # -> trader/crypto/scan.json
  python3 scan.py --asset metals                             # gold and silver only

Setups (long and short, both directions are equal here):
  breakout      close above the highest high of the last --lookback candles, volume > 1.5x average
  breakdown     close below the lowest low of the last --lookback candles, volume > 1.5x average
  pullback      trend (EMA20 vs EMA50) and price back within 0.5 ATR of EMA20, RSI 40-60
  stretched     RSI(14) under 30 or over 70: counter-trend, flagged as risky
Entry filters (config "entry_filters"): only with the 4h trend, never against it;
optional MACD, RSI, fair value gap retest, 200-week line (see check_filters).
Markets under min_quote_vol_24h (config) are skipped: thin books slip.
Each hit prints the plan.py command for the next step.
"""
import argparse
import sys
import time

import bitunix as bx


def setups(bars, lookback=48):
    if len(bars) < max(lookback + 2, 60):
        return []
    closes = [b["c"] for b in bars]
    last, prev = bars[-1], bars[:-1]
    a = bx.atr(bars, 14) or 0
    e20, e50 = bx.ema(closes, 20)[-1], bx.ema(closes, 50)[-1]
    r = bx.rsi(closes, 14)
    vavg = sum(b["v"] for b in prev[-20:]) / 20 or 1
    vx = last["v"] / vavg
    hi, lo = max(b["h"] for b in prev[-lookback:]), min(b["l"] for b in prev[-lookback:])
    out = []
    if last["c"] > hi and vx >= 1.5:
        out.append(("breakout", "long", "Schluss %.6g über %d-Kerzen-Hoch %.6g, Volumen %.1fx" % (last["c"], lookback, hi, vx)))
    if last["c"] < lo and vx >= 1.5:
        out.append(("breakdown", "short", "Schluss %.6g unter %d-Kerzen-Tief %.6g, Volumen %.1fx" % (last["c"], lookback, lo, vx)))
    if a and r is not None and 40 <= r <= 60:
        if e20 > e50 and abs(last["c"] - e20) <= 0.5 * a and last["c"] >= e50:
            out.append(("pullback", "long", "Aufwärtstrend, Rücksetzer an EMA20 %.6g, RSI %.0f" % (e20, r)))
        if e20 < e50 and abs(last["c"] - e20) <= 0.5 * a and last["c"] <= e50:
            out.append(("pullback", "short", "Abwärtstrend, Anstieg an EMA20 %.6g, RSI %.0f" % (e20, r)))
    if r is not None and r < 30:
        out.append(("stretched", "long", "RSI %.0f überverkauft: Gegentrend, riskant" % r))
    if r is not None and r > 70:
        out.append(("stretched", "short", "RSI %.0f überkauft: Gegentrend, riskant" % r))
    return out


# ---------- entry filters (the user's TradingView indicators, rebuilt) ----------
# Every setup must agree with the higher-timeframe trend: long only in an uptrend,
# short only in a downtrend, never against it. Optional confirmations: MACD
# momentum turning with the trade, RSI not stretched against it, a retest of a
# fair value gap (FVG), and the side of the 200-week moving average.
# Defaults live in config "entry_filters"; backtest.py --compare measures each.

SETUP_BARS = 200        # the setups see the last 200 candles, as before
HISTORY_BARS = 1000     # enough 1h candles for a 4h/8h trend (EMA50 needs ~60 of them)
WEEK_MS = 7 * 86400000
FILTER_DEFAULTS = {"trend_tf": "4h", "macd": False, "rsi": False, "fvg": False, "w200": False}   # off unless config says


def filters_from(cfg):
    f = dict(FILTER_DEFAULTS)
    f.update({k: v for k, v in ((cfg or {}).get("entry_filters") or {}).items() if not k.startswith("_")})
    if str(f.get("trend_tf") or "").lower() in ("", "off", "none", "false"):
        f["trend_tf"] = None
    return f


def resample(bars, minutes, base_minutes=60):
    """Group closed base candles into higher-timeframe candles (UTC buckets); drops the bucket still forming."""
    ms, bms = minutes * 60000, base_minutes * 60000
    out = []
    for b in bars:
        k = b["t"] // ms * ms
        if out and out[-1]["t"] == k:
            o = out[-1]
            o["h"], o["l"], o["c"], o["v"], o["end"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"], o["v"] + b["v"], b["t"] + bms
        else:
            out.append({"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"], "end": b["t"] + bms})
    if out and out[-1]["end"] < out[-1]["t"] + ms:
        out.pop()
    return out


def trend(bars, tf, base_minutes=60, fast=20, slow=50):
    """'up' (EMA20 > EMA50 and close > EMA50 on tf candles), 'down', 'flat', or 'unknown' (too little data)."""
    hb = resample(bars, bx.INTERVALS[tf], base_minutes)
    if len(hb) < slow + 10:
        return "unknown"
    closes = [b["c"] for b in hb]
    f, s, c = bx.ema(closes, fast)[-1], bx.ema(closes, slow)[-1], closes[-1]
    if f > s and c > s:
        return "up"
    if f < s and c < s:
        return "down"
    return "flat"


def macd_hist(closes, fast=12, slow=26, signal=9):
    m = [a - b for a, b in zip(bx.ema(closes, fast), bx.ema(closes, slow))]
    return [a - b for a, b in zip(m, bx.ema(m, signal))]


def fvg_retest(bars, side, look=24):
    """True if the last candle dips into an unfilled fair value gap of the trade's direction and closes beyond it."""
    last = bars[-1]
    start = max(2, len(bars) - 1 - look)
    for j in range(len(bars) - 2, start - 1, -1):
        a, c = bars[j - 2], bars[j]
        if side == "long" and a["h"] < c["l"]:
            lo, hi = a["h"], c["l"]
            if any(b["l"] < lo for b in bars[j + 1:-1]):      # filled before: gone
                continue
            if last["l"] <= hi and last["c"] > lo:
                return True
        if side == "short" and a["l"] > c["h"]:
            lo, hi = c["h"], a["l"]
            if any(b["h"] > hi for b in bars[j + 1:-1]):
                continue
            if last["h"] >= lo and last["c"] < hi:
                return True
    return False


def week200(weekly, close_ms):
    """200-week simple average from weeks closed before close_ms, or None if there are not 200."""
    if not weekly:
        return None
    done = [b["c"] for b in weekly if b["t"] + WEEK_MS <= close_ms]
    return sum(done[-200:]) / 200 if len(done) >= 200 else None


def check_filters(side, setup_bars, history, f, interval="1h", weekly=None):
    """Reasons this setup fails the entry filters ([] = passes). setup_bars: last 200 candles; history: up to 1000."""
    bad = []
    if f.get("trend_tf"):
        t = trend(history, f["trend_tf"], bx.INTERVALS[interval])
        if (side, t) not in (("long", "up"), ("short", "down")):
            bad.append("gegen den %s-Trend (%s)" % (f["trend_tf"], t))
    closes = [b["c"] for b in setup_bars]
    if f.get("macd"):
        h = macd_hist(closes)
        if not ((side == "long" and h[-1] > h[-2]) or (side == "short" and h[-1] < h[-2])):
            bad.append("MACD dreht nicht mit")
    if f.get("rsi"):
        r = bx.rsi(closes, 14)
        if r is None or (side == "long" and r >= 70) or (side == "short" and r <= 30):
            bad.append("RSI ausgereizt")
    if f.get("fvg") and not fvg_retest(setup_bars, side):
        bad.append("kein FVG-Retest")
    if f.get("w200"):
        w = week200(weekly, setup_bars[-1]["t"] + bx.INTERVALS[interval] * 60000)
        if w is not None and ((side == "long" and closes[-1] < w) or (side == "short" and closes[-1] > w)):
            bad.append("falsche Seite der 200-Wochen-Linie")
    return bad


# ---------- daily open rejection (15m) ----------
# Price runs into the daily open (00:00 UTC, the TradingView daily open line)
# where the 15m EMA50 sits close by, wicks through both and closes back on the
# other side: a rejection. Short in a downtrend, long in an uptrend.
DAY_MS = 86400000
REJECT_INTERVAL = "15m"


def daily_open(bars):
    """Open of the first candle of the last candle's UTC day, or None."""
    day = bars[-1]["t"] // DAY_MS * DAY_MS
    for b in reversed(bars):
        if b["t"] < day:
            return None
        if b["t"] == day:
            return b["o"]
    return None


def reject_setup(bars, near_atr=0.6):
    """[('dailyopen', side, why)] if the last candle rejects the daily open + EMA50 zone."""
    if len(bars) < 60:
        return []
    last, prev = bars[-1], bars[-2]
    do = daily_open(bars)
    if do is None or last["t"] % DAY_MS == 0:
        return []
    closes = [b["c"] for b in bars]
    e50 = bx.ema(closes, 50)[-1]
    a = bx.atr(bars, 14) or 0
    if not a or abs(do - e50) > near_atr * a:
        return []
    top, bot = max(do, e50), min(do, e50)
    if last["h"] >= top and last["c"] < bot and prev["c"] < top:
        return [("dailyopen", "short", "Ablehnung an Daily Open %.6g + EMA50 %.6g, Docht %.6g, Schluss %.6g" % (do, e50, last["h"], last["c"]))]
    if last["l"] <= bot and last["c"] > top and prev["c"] > bot:
        return [("dailyopen", "long", "Ablehnung an Daily Open %.6g + EMA50 %.6g, Docht %.6g, Schluss %.6g" % (do, e50, last["l"], last["c"]))]
    return []


def load_bars(symbol, interval, f):
    """Candles for setups and filters, plus weekly candles if the 200-week filter is on."""
    n = HISTORY_BARS if f.get("trend_tf") else SETUP_BARS
    bars = bx.session_bars(symbol, bx.klines(symbol, interval, n))
    weekly = None
    if f.get("w200"):
        try:
            weekly = bx.klines(symbol, "1w", 210)
        except bx.DataError:
            weekly = None
    return bars, weekly


def scan(symbols, interval, lookback, pause=0.15, cfg=None):
    f = filters_from(cfg or bx.load_config())
    hits, errors = [], {}
    for s in symbols:
        try:
            history, weekly = load_bars(s, interval, f)
        except bx.DataError as e:
            errors[s] = str(e)
            continue
        bars = history[-SETUP_BARS:]
        for name, side, why in setups(bars, lookback):
            if check_filters(side, bars, history, f, interval, weekly):
                continue
            hits.append({"symbol": s, "setup": name, "side": side, "why": why, "close": bars[-1]["c"],
                         "bar": bx.iso_ms(bars[-1]["t"]) + " UTC"})
        if not bx.offline_dir():
            time.sleep(pause)
    order = {"breakout": 0, "breakdown": 0, "pullback": 1, "stretched": 2}
    hits.sort(key=lambda h: order[h["setup"]])
    return hits, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan Bitunix perpetuals for setups")
    ap.add_argument("--symbols")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--interval")
    ap.add_argument("--lookback", type=int, default=48)
    ap.add_argument("--asset", choices=["crypto", "metals", "all"], default="all",
                    help="crypto, metals (XAU, XAG, PAXG, XAUT) or all (default)")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    iv = a.interval or "1h"
    try:
        if a.symbols:
            syms = [bx.norm_symbol(s) for s in a.symbols.split(",") if s.strip()]
        else:
            tk = bx.tickers()
            syms = []
            if a.asset in ("crypto", "all"):
                liquid = [(s, v) for s, v in tk.items() if s.endswith("USDT") and s not in bx.METALS
                          and v["quote_vol24"] >= bx.rules_for(cfg, s).get("min_quote_vol_24h", 0)
                          and s not in cfg.get("blocked_symbols", [])]
                liquid.sort(key=lambda kv: -kv[1]["quote_vol24"])
                syms += [s for s, _ in liquid[:a.top]]
            if a.asset in ("metals", "all"):
                syms += [s for s in bx.METALS if s in tk and s not in cfg.get("blocked_symbols", [])]
        hits, errors = scan(syms, iv, a.lookback, cfg=cfg)
    except bx.DataError as e:
        print("Fehler: %s" % e, file=sys.stderr)
        return 2
    print("%d Märkte gescannt (%s), %d Treffer" % (len(syms), iv, len(hits)))
    for h in hits:
        tag = " [Gold/Silber]" if bx.asset_class(h["symbol"]) == "metals" else ""
        print("  %-12s %-9s %-5s %s%s" % (h["symbol"], h["setup"], h["side"], h["why"], tag))
        print("      -> python3 plan.py %s --side %s --interval %s" % (h["symbol"], h["side"], iv))
    for s, e in errors.items():
        print("  (übersprungen %s: %s)" % (s, e))
    if a.write:
        print("-> %s" % bx.save_json("scan.json", {"interval": iv, "symbols": syms, "hits": hits}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
