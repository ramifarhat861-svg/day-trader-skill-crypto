#!/usr/bin/env python3
"""Time Machine for crypto: replays the plan before you risk a cent.

  python3 replay.py                       # trader/crypto/plan.json, 10,000 runs, seed 7
  python3 replay.py --runs 20000 --seed 1 --bars 1000
  python3 replay.py --write               # -> trader/crypto/replay.json

Two views, both from the coin's own recent candles (default: 1,000 candles of the
plan's interval):
  1. Monte Carlo: each future candle is drawn at random from the recent candles
     (its high, low and close relative to the previous close). Run until the
     stop, the target or the plan's horizon.
  2. History: the same stop and target distances (in %) started at EVERY past
     candle's close, in the plan's direction: how often target first, stop first,
     neither.
A candle that touches both stop and target counts as the STOP (the honest side).
Gold and silver (XAUUSDT, XAGUSDT): only candles from open market hours are used;
the flat weekend prints would make the market look calmer than it is.
Fees and funding are not in these odds. Crypto trades 24/7 and can gap on news:
this is a reality check, not a forecast.
"""
import argparse
import json
import random
import sys

import bitunix as bx

INTERVAL_MIN = bx.INTERVALS


def moves(bars):
    out = []
    for i in range(1, len(bars)):
        pc = bars[i - 1]["c"]
        if pc <= 0:
            continue
        out.append((bars[i]["h"] / pc, bars[i]["l"] / pc, bars[i]["c"] / pc))
    return out


def outcome(path_iter, side, stop_f, target_f):
    """path_iter yields (h, l, c) as multiples of the entry. Returns 'target', 'stop' or 'open', and exit multiple."""
    last = 1.0
    for h, l, c in path_iter:
        if side == "long":
            if l <= stop_f:
                return "stop", stop_f
            if h >= target_f:
                return "target", target_f
        else:
            if h >= stop_f:
                return "stop", stop_f
            if l <= target_f:
                return "target", target_f
        last = c
    return "open", last


def monte_carlo(mv, side, stop_f, target_f, horizon, runs, seed):
    rng = random.Random(seed)
    cnt = {"target": 0, "stop": 0, "open": 0}
    open_r = []
    risk = abs(1 - stop_f)
    for _ in range(runs):
        def path():
            px = 1.0
            for _ in range(horizon):
                h, l, c = mv[rng.randrange(len(mv))]
                yield px * h, px * l, px * c
                px *= c
        k, x = outcome(path(), side, stop_f, target_f)
        cnt[k] += 1
        if k == "open":
            open_r.append(((x - 1) if side == "long" else (1 - x)) / risk)
    return cnt, (sum(open_r) / len(open_r) if open_r else 0.0)


def history(bars, side, stop_pct, target_pct, horizon):
    cnt = {"target": 0, "stop": 0, "open": 0}
    for i in range(len(bars) - 1):
        e = bars[i]["c"]
        if side == "long":
            sf, tf = 1 - stop_pct, 1 + target_pct
        else:
            sf, tf = 1 + stop_pct, 1 - target_pct
        seg = bars[i + 1:i + 1 + horizon]
        if len(seg) < horizon:
            break
        k, _ = outcome(((b["h"] / e, b["l"] / e, b["c"] / e) for b in seg), side, sf, tf)
        cnt[k] += 1
    return cnt


def run(plan, bars, runs=10000, seed=7):
    side, entry = plan["side"], float(plan["entry"])
    stop_pct = abs(entry - float(plan["stop"])) / entry
    target_pct = abs(float(plan["target"]) - entry) / entry
    stop_f = 1 - stop_pct if side == "long" else 1 + stop_pct
    target_f = 1 + target_pct if side == "long" else 1 - target_pct
    horizon = max(1, int(plan.get("horizon_hours", 24) * 60 // INTERVAL_MIN[plan.get("interval", "15m")]))
    mv = moves(bars)
    if len(mv) < 50:
        raise ValueError("not enough candles for a replay (%d)" % len(mv))
    mc, open_avg_r = monte_carlo(mv, side, stop_f, target_f, horizon, runs, seed)
    hist = history(bars, side, stop_pct, target_pct, horizon)
    rr = target_pct / stop_pct
    p_t, p_s = mc["target"] / runs, mc["stop"] / runs
    ev_r = p_t * rr - p_s + (mc["open"] / runs) * open_avg_r
    hn = sum(hist.values())
    be = 1 / (1 + rr)
    return {"symbol": plan["symbol"], "side": side, "runs": runs, "seed": seed, "horizon_bars": horizon,
            "interval": plan.get("interval"), "candles_used": len(bars), "reward_risk": round(rr, 2),
            "monte_carlo_pct": {k: round(100.0 * v / runs, 1) for k, v in mc.items()},
            "expected_R": round(ev_r, 3),
            "history": hist, "history_pct": {k: round(100.0 * v / hn, 1) for k, v in hist.items()} if hn else {},
            "breakeven_win_rate_pct": round(100 * be, 1),
            "verdict": verdict(ev_r, p_t, p_s, be)}


def verdict(ev, pt, ps, be):
    decided = pt + ps
    share = pt / decided if decided else 0
    if ev > 0.15 and share > be + 0.05:
        return "Vorteil sichtbar (Simulation, kein Versprechen)"
    if ev < -0.15 or share < be - 0.05:
        return "Nachteil: die Kerzen sprechen gegen diesen Plan"
    return "Ungefähr Münzwurf: kein klarer Vorteil"


def show(r):
    m, h = r["monte_carlo_pct"], r["history_pct"]
    print("%s %s, %d Läufe (Seed %d), Horizont %d Kerzen à %s, %.2fR" %
          (r["side"].upper(), r["symbol"], r["runs"], r["seed"], r["horizon_bars"], r["interval"], r["reward_risk"]))
    print("  Simulation: Ziel zuerst %.1f%% | Stop zuerst %.1f%% | offen %.1f%%" % (m["target"], m["stop"], m["open"]))
    if h:
        print("  Geschichte (%d Starts): Ziel %.1f%% | Stop %.1f%% | offen %.1f%%" %
              (sum(r["history"].values()), h["target"], h["stop"], h["open"]))
    print("  Erwartung %+.2fR pro Trade (ohne Gebühren), Break-even-Trefferquote %.1f%%" % (r["expected_R"], r["breakeven_win_rate_pct"]))
    print("  Urteil: %s" % r["verdict"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay a crypto trade plan")
    ap.add_argument("--plan")
    ap.add_argument("--runs", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--bars", type=int, default=1000)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.plan:
        with open(a.plan, encoding="utf-8") as fh:
            plan = json.load(fh)
    else:
        plan = bx.load_json("plan.json")
    if not plan:
        print("Fehler: kein Plan (plan.py --write).", file=sys.stderr)
        return 2
    try:
        bars = bx.session_bars(plan["symbol"], bx.klines(plan["symbol"], plan.get("interval", "15m"), a.bars))
        r = run(plan, bars, a.runs, a.seed)
    except (bx.DataError, ValueError) as e:
        print("Fehler: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False)) if a.json else show(r)
    if a.write:
        print("-> %s" % bx.save_json("replay.json", r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
