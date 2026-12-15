#!/usr/bin/env python3
"""Traffic light for a signal: green, orange or red.

Three checks, each one a common reason a setup runs into its stop:
  trend  the trade goes WITH the bigger trend of its own chart:
         long  if close > EMA100 and EMA50 > EMA100 (on the same 200 candles)
         short if close < EMA100 and EMA50 < EMA100
  btc    the market agrees: BTC's own trend points the same way
         (for BTC itself: its trend over 4x more candles, i.e. EMA100 slope)
         Gold and silver skip this check and count it as passed only if
         their own EMA100 is sloping the trade's way.
  room   the stop is at least 1 ATR away, so ordinary noise does not hit it

  3 of 3  green   all three agree
  2 of 3  orange  one thing against it
  0-1     red     two or more against it

A colour is not a promise. backtest.py reports results per colour, on both
halves of the period, so you can see whether green really did better.
"""
import bitunix as bx

COLORS = {3: "green", 2: "orange", 1: "red", 0: "red"}
DOTS = {"green": "\U0001F7E2", "orange": "\U0001F7E0", "red": "\U0001F534"}


def trend_dir(bars):
    """+1 up, -1 down, 0 mixed (close vs EMA100, EMA50 vs EMA100)."""
    if len(bars) < 100:
        return 0
    closes = [b["c"] for b in bars]
    e50, e100 = bx.ema(closes, 50)[-1], bx.ema(closes, 100)[-1]
    c = closes[-1]
    if c > e100 and e50 > e100:
        return 1
    if c < e100 and e50 < e100:
        return -1
    return 0


def slope_dir(bars, n=24):
    if len(bars) < 100 + n:
        return 0
    e = bx.ema([b["c"] for b in bars], 100)
    return 1 if e[-1] > e[-1 - n] else -1 if e[-1] < e[-1 - n] else 0


def grade(symbol, side, bars, entry, stop, btc_bars=None):
    want = 1 if side == "long" else -1
    checks = {}
    checks["trend"] = trend_dir(bars) == want
    if bx.asset_class(symbol) == "metals" or not btc_bars:
        checks["btc"] = slope_dir(bars) == want
    elif bx.norm_symbol(symbol) == "BTCUSDT":
        checks["btc"] = slope_dir(bars) == want
    else:
        checks["btc"] = trend_dir(btc_bars) == want
    a = bx.atr(bars, 14) or 0
    checks["room"] = bool(a) and abs(entry - stop) >= a
    score = sum(1 for v in checks.values() if v)
    color = COLORS[score]
    return {"color": color, "dot": DOTS[color], "score": score, "checks": checks}


REASONS_DE = {"trend": "gegen den Trend", "btc": "BTC/Markt dagegen", "room": "Stop sehr eng"}


def why_not(checks):
    return ", ".join(REASONS_DE[k] for k, ok in checks.items() if not ok)
