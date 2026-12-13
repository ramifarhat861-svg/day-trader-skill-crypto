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


def scan(symbols, interval, lookback, pause=0.15):
    hits, errors = [], {}
    for s in symbols:
        try:
            bars = bx.session_bars(s, bx.klines(s, interval, 200))
        except bx.DataError as e:
            errors[s] = str(e)
            continue
        for name, side, why in setups(bars, lookback):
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
        hits, errors = scan(syms, iv, a.lookback)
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
