#!/usr/bin/env python3
"""Trade plan for a Bitunix perpetual: entry, stop, target, BEFORE the trade.

  python3 plan.py BTCUSDT --side long                       # stop under the last swing low, target 2R
  python3 plan.py BTCUSDT --side short --stop atr --atr-mult 1.5
  python3 plan.py RENDERUSDT --side long --entry 1.10 --stop 1.04 --target 3R
  python3 plan.py ETHUSDT --side long --stop 2.5% --write    # -> trader/crypto/plan.json
  python3 plan.py XAUUSDT --side short --stop atr            # gold: metals profile, session candles only

Stops:
  swing  (default) the lowest low (long) / highest high (short) of the last
         --swing-bars closed candles, pushed 0.2 ATR further out
  atr    entry -/+ --atr-mult x ATR(14)
  1.5%   a fixed percent from the entry
  <num>  an exact price
Target: "2R" = twice the stop distance (default: min_reward_risk from config), or a price.
"""
import argparse
import datetime
import json
import math
import sys

import bitunix as bx


class PlanError(Exception):
    pass


def price_decimals(px):
    """About 6 significant digits, at least 2 decimals: 47123.45, 1.09612, 0.0123456."""
    return max(2, 6 - int(math.ceil(math.log10(px)))) if px > 0 else 8


def make_plan(bars, side, entry=None, stop="swing", target=None, cfg=None, swing_bars=10,
              atr_mult=1.5, symbol="?", interval="15m", horizon_h=None):
    cfg = bx.rules_for(cfg or bx.load_config(), symbol)
    if side not in ("long", "short"):
        raise PlanError("side must be long or short")
    if not cfg.get("allow_%s" % side, True):
        raise PlanError("%s trades are switched off in your config" % side)
    if len(bars) < 20:
        raise PlanError("not enough candles (%d)" % len(bars))
    entry = float(entry) if entry is not None else bars[-1]["c"]
    a = bx.atr(bars, 14) or 0.0
    s = str(stop).strip().lower()
    if s == "swing":
        window = bars[-swing_bars:]
        if side == "long":
            stop_px = min(b["l"] for b in window) - 0.2 * a
        else:
            stop_px = max(b["h"] for b in window) + 0.2 * a
        how = "swing %d bars + 0.2 ATR" % swing_bars
    elif s == "atr":
        stop_px = entry - atr_mult * a if side == "long" else entry + atr_mult * a
        how = "%.1f x ATR(14)" % atr_mult
    elif s.endswith("%"):
        pct = float(s[:-1]) / 100
        stop_px = entry * (1 - pct) if side == "long" else entry * (1 + pct)
        how = "fixed %s" % s
    else:
        stop_px = float(s)
        how = "price"
    if side == "long" and stop_px >= entry:
        raise PlanError("a long's stop (%.6g) must be below the entry (%.6g)" % (stop_px, entry))
    if side == "short" and stop_px <= entry:
        raise PlanError("a short's stop (%.6g) must be above the entry (%.6g)" % (stop_px, entry))
    risk = abs(entry - stop_px)
    t = str(target if target is not None else "%sR" % cfg.get("min_reward_risk", 2)).strip().upper()
    if t.endswith("R"):
        r_mult = float(t[:-1])
        target_px = entry + r_mult * risk if side == "long" else entry - r_mult * risk
    else:
        target_px = float(t)
        r_mult = abs(target_px - entry) / risk
    if (side == "long" and target_px <= entry) or (side == "short" and target_px >= entry):
        raise PlanError("target is on the wrong side of the entry")
    dp = price_decimals(entry)
    stop_px, target_px = round(stop_px, dp), round(target_px, dp)
    risk = abs(entry - stop_px)
    stop_pct = risk / entry * 100
    warnings = []
    if stop_pct < cfg.get("min_stop_pct", 0):
        warnings.append("Stop nur %.2f%% entfernt: im normalen Rauschen schnell ausgestoppt (min %.2f%%)."
                        % (stop_pct, cfg["min_stop_pct"]))
    if stop_pct > cfg.get("max_stop_pct", 100):
        warnings.append("Stop %.2f%% entfernt: sehr weit, die Position wird winzig (max %.2f%%)."
                        % (stop_pct, cfg["max_stop_pct"]))
    if r_mult < cfg.get("min_reward_risk", 0):
        warnings.append("Chance-Risiko %.2f unter deinem Minimum %.2f." % (r_mult, cfg["min_reward_risk"]))
    horizon = horizon_h or cfg.get("default_horizon_hours", 24)
    if symbol in bx.METALS_SESSION and not cfg.get("allow_weekend_hold", False):
        now = datetime.datetime.now(datetime.timezone.utc)
        left = (bx.next_close(symbol, now) - now).total_seconds() / 3600
        if left < horizon:
            warnings.append("Goldmarkt schliesst in %.1fh (Fr 17:00 New York): Trade bis dahin schliessen, sonst Wochenend-Gap." % left)
    return {
        "symbol": symbol, "side": side, "entry": round(entry, 8), "stop": round(stop_px, 8),
        "target": round(target_px, 8), "risk_per_unit": round(risk, 8), "stop_pct": round(stop_pct, 3),
        "reward_risk": round(r_mult, 2), "atr14": round(a, 8), "stop_rule": how,
        "interval": interval, "horizon_hours": horizon, "asset_class": cfg["asset_class"],
        "last_bar": bx.iso_ms(bars[-1]["t"]) + " UTC",
        "made_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "warnings": warnings}


def show(p):
    arrow = "LONG" if p["side"] == "long" else "SHORT"
    print("%s %s" % (arrow, p["symbol"]))
    print("  Einstieg  %s" % p["entry"])
    print("  Stop      %s   (%.2f%% weg, %s)" % (p["stop"], p["stop_pct"], p["stop_rule"]))
    print("  Ziel      %s   (%.2fR)" % (p["target"], p["reward_risk"]))
    print("  Horizont  %dh, Kerzen %s, letzte Kerze %s" % (p["horizon_hours"], p["interval"], p["last_bar"]))
    for w in p["warnings"]:
        print("  ! %s" % w)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plan a Bitunix futures trade")
    ap.add_argument("symbol")
    ap.add_argument("--side", required=True, choices=["long", "short"])
    ap.add_argument("--entry", type=float)
    ap.add_argument("--stop", default="swing")
    ap.add_argument("--target")
    ap.add_argument("--interval")
    ap.add_argument("--swing-bars", type=int, default=10)
    ap.add_argument("--atr-mult", type=float, default=1.5)
    ap.add_argument("--horizon", type=int, help="hours the trade may run (default from config)")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sym = bx.norm_symbol(a.symbol)
    cfg = bx.load_config()
    iv = a.interval or bx.rules_for(cfg, sym).get("default_interval", "15m")
    try:
        bars = bx.session_bars(sym, bx.klines(sym, iv, 200))[-120:]
        p = make_plan(bars, a.side, a.entry, a.stop, a.target, cfg, a.swing_bars, a.atr_mult, sym, iv, a.horizon)
    except (bx.DataError, PlanError, ValueError) as e:
        print("Fehler: %s" % e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(p, indent=2, ensure_ascii=False))
    else:
        show(p)
    if a.write:
        print("-> %s" % bx.save_json("plan.json", p))
    return 0


if __name__ == "__main__":
    sys.exit(main())
