#!/usr/bin/env python3
"""Trading journal: reads your closed Bitunix positions and finds your mistakes.

  python3 journal.py                         # trader/crypto/positions.json
  python3 journal.py --file export.json      # another file
  python3 journal.py --since 2026-10-01 --json

Input: a JSON list (or {"data": [...]}) of closed positions, either
  - Bitunix's own position-history rows (symbol, side 1=short / 2=long, leverage,
    ctime, mtime, profitReal, positionFee, fundingAmount, liqAmount, durationSeconds), or
  - plain rows: {"symbol", "side": "long"|"short", "leverage", "opened", "closed", "pnl"}

How to get the file: the official Bitunix API needs a signed key. The simple way is
the Bitunix website while logged in: the position-history tab loads
/futures-toc/api/private/v1/position/history/scroll; Claude in Chrome can page it
(limit=100, lastMainId=<last row's mainId>) and save the rows. Read only, nothing else.

What it reports: P/L, win rate, profit factor, average win vs loss, liquidations,
long vs short, leverage, holding time, hour of day (your timezone), symbols,
revenge entries (opened soon after a losing close), the current losing streak,
and a ranked list of your costliest habits with what they cost.
"""
import argparse
import datetime
import json
import os
import sys

import bitunix as bx


def _ts(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return datetime.datetime.fromtimestamp(v / (1000 if v > 1e11 else 1), datetime.timezone.utc)
    s = str(v).replace("Z", "+00:00")
    if s.isdigit():
        return _ts(int(s))
    d = datetime.datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def _f(v, default=0.0):
    try:
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def normalize(rows):
    if isinstance(rows, dict):
        rows = rows.get("data") or rows.get("positions") or []
    out = []
    for r in rows:
        if "profitReal" in r:
            side = {"2": "long", "1": "short", 2: "long", 1: "short"}.get(r.get("side"), str(r.get("side")).lower())
            opened, closed = _ts(r.get("ctime")), _ts(r.get("mtime"))
            liq = _f(r.get("liqAmount"))
            out.append({"symbol": r.get("symbol"), "side": side, "leverage": _f(r.get("leverage"), 1),
                        "opened": opened, "closed": closed, "pnl": _f(r.get("profitReal")),
                        "fee": _f(r.get("positionFee")), "funding": _f(r.get("fundingAmount")),
                        "liquidated": liq < 0,
                        "duration_s": _f(r.get("durationSeconds")) or ((closed - opened).total_seconds() if opened and closed else 0)})
        else:
            opened, closed = _ts(r.get("opened")), _ts(r.get("closed"))
            out.append({"symbol": r.get("symbol"), "side": str(r.get("side", "")).lower(),
                        "leverage": _f(r.get("leverage"), 1), "opened": opened, "closed": closed,
                        "pnl": _f(r.get("pnl")), "fee": _f(r.get("fee")), "funding": _f(r.get("funding")),
                        "liquidated": bool(r.get("liquidated")),
                        "duration_s": (closed - opened).total_seconds() if opened and closed else 0})
    out = [p for p in out if p["closed"] is not None]
    out.sort(key=lambda p: p["closed"])
    return out


def load_positions(path=None):
    p = path or os.path.join(bx.workdir(), "positions.json")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as fh:
        return normalize(json.load(fh))


def agg(ps):
    w = [p for p in ps if p["pnl"] > 0]
    l = [p for p in ps if p["pnl"] <= 0]
    gw, gl = sum(p["pnl"] for p in w), -sum(p["pnl"] for p in l)
    return {"n": len(ps), "pnl": round(sum(p["pnl"] for p in ps), 2),
            "win_rate": round(100.0 * len(w) / len(ps), 1) if ps else 0,
            "avg_win": round(gw / len(w), 2) if w else 0, "avg_loss": round(-gl / len(l), 2) if l else 0,
            "profit_factor": round(gw / gl, 2) if gl else None}


def bucket(ps, key):
    g = {}
    for p in ps:
        g.setdefault(key(p), []).append(p)
    return sorted(([k, agg(v)] for k, v in g.items()), key=lambda kv: kv[1]["pnl"])


def lev_b(p):
    l = p["leverage"]
    return "1-5x" if l <= 5 else "6-10x" if l <= 10 else "11-20x" if l <= 20 else "21-50x" if l <= 50 else ">50x"


def dur_b(p):
    d = p["duration_s"]
    return "<5min" if d < 300 else "5-60min" if d < 3600 else "1-24h" if d < 86400 else "1-7d" if d < 604800 else ">7d"


def revenge_flags(ps, minutes=30):
    """Positions opened within `minutes` after a losing close (any symbol)."""
    losses = sorted(p["closed"] for p in ps if p["pnl"] < 0)
    flagged = []
    for p in ps:
        if p["opened"] is None:
            continue
        for c in losses:
            if c <= p["opened"] and (p["opened"] - c).total_seconds() <= minutes * 60:
                flagged.append(p)
                break
    return flagged


def streak(ps):
    """Current streak from the latest close backwards: ('loss'|'win', n)."""
    if not ps:
        return (None, 0)
    kind = "win" if ps[-1]["pnl"] > 0 else "loss"
    n = 0
    for p in reversed(ps):
        if (p["pnl"] > 0) == (kind == "win"):
            n += 1
        else:
            break
    return (kind, n)


def correlated_entries(ps, minutes=10):
    """Groups of 2+ positions on the same side opened within `minutes` of each other."""
    s = sorted((p for p in ps if p["opened"]), key=lambda p: p["opened"])
    groups, cur = [], []
    for p in s:
        if cur and p["side"] == cur[-1]["side"] and (p["opened"] - cur[-1]["opened"]).total_seconds() <= minutes * 60:
            cur.append(p)
        else:
            if len(cur) > 1:
                groups.append(cur)
            cur = [p]
    if len(cur) > 1:
        groups.append(cur)
    return groups


def review(ps, tz_name="Europe/Zurich"):
    tz = bx.zone(tz_name)

    def hour_b(p):
        h = p["opened"].astimezone(tz).hour if p["opened"] else 0
        return "%02d-%02d" % (h // 6 * 6, h // 6 * 6 + 6)

    total = agg(ps)
    gross_loss = sum(p["pnl"] for p in ps if p["pnl"] < 0)
    liqs = [p for p in ps if p["liquidated"]]
    rev = revenge_flags(ps)
    groups = correlated_entries(ps)
    st = streak(ps)
    by_dur = dict((k, v) for k, v in bucket(ps, dur_b))
    short_trades = [p for p in ps if p["duration_s"] < 3600]
    habits = []
    if liqs:
        habits.append(("Liquidationen (kein Stop, Position laufen lassen)", sum(p["pnl"] for p in liqs), len(liqs),
                       "Vor jedem Einstieg einen Stop-Loss setzen. Liquidation muss weit hinter dem Stop liegen."))
    if rev:
        habits.append(("Revenge-Trades (<30 Min nach einem Verlust eröffnet)", sum(p["pnl"] for p in rev), len(rev),
                       "Nach jedem Verlust Pause (cooldown_after_loss_min)."))
    if groups:
        gp = [p for g in groups for p in g]
        habits.append(("Mehrere Positionen gleiche Richtung gleichzeitig", sum(p["pnl"] for p in gp), len(gp),
                       "Höchstens 1 Position pro Richtung (max_same_side_positions)."))
    if short_trades:
        habits.append(("Scalping (< 1 Stunde gehalten)", sum(p["pnl"] for p in short_trades), len(short_trades),
                       "Weniger Scalps, Trades über Stunden planen (Ziel 2R)."))
    hours = bucket(ps, hour_b)
    if hours and hours[0][1]["pnl"] < 0:
        habits.append(("Schlechtestes Zeitfenster %s Uhr" % hours[0][0], hours[0][1]["pnl"], hours[0][1]["n"],
                       "Dieses Zeitfenster sperren (blocked_hours)."))
    syms = bucket(ps, lambda p: p["symbol"])
    if syms and syms[0][1]["pnl"] < 0:
        habits.append(("Schlechtester Coin %s" % syms[0][0], syms[0][1]["pnl"], syms[0][1]["n"],
                       "Coin pausieren (blocked_symbols) bis du einen Plan dafür hast."))
    sides = dict((k, v) for k, v in bucket(ps, lambda p: p["side"]))
    habits.sort(key=lambda h: h[1])
    return {
        "range": [ps[0]["opened"].strftime("%Y-%m-%d") if ps and ps[0]["opened"] else None,
                  ps[-1]["closed"].strftime("%Y-%m-%d") if ps else None],
        "total": total, "fees": round(sum(p["fee"] for p in ps), 2),
        "funding": round(sum(p["funding"] for p in ps), 2),
        "liquidations": {"n": len(liqs), "pnl": round(sum(p["pnl"] for p in liqs), 2),
                         "share_of_gross_loss_pct": round(100 * sum(p["pnl"] for p in liqs) / gross_loss, 1)
                         if gross_loss < 0 and liqs else 0},
        "by_side": sides, "by_asset": dict((k, v) for k, v in bucket(ps, lambda p: bx.asset_class(p["symbol"] or ""))), "by_leverage": bucket(ps, lev_b), "by_duration": by_dur,
        "by_hour": hours, "by_symbol_worst": syms[:6], "by_symbol_best": syms[-4:][::-1],
        "revenge": agg(rev), "streak": {"kind": st[0], "n": st[1]},
        "habits": [{"habit": h, "pnl": round(p, 2), "trades": n, "fix": fix} for h, p, n, fix in habits]}


def show(r):
    t = r["total"]
    print("Zeitraum %s bis %s" % tuple(r["range"]))
    print("Gesamt: %+.2f USDT aus %d Positionen | Trefferquote %.1f%% | Profit-Faktor %s" %
          (t["pnl"], t["n"], t["win_rate"], t["profit_factor"]))
    print("Ø Gewinn %+.2f | Ø Verlust %+.2f | Gebühren %.2f | Funding %+.2f" %
          (t["avg_win"], t["avg_loss"], r["fees"], r["funding"]))
    lq = r["liquidations"]
    if lq["n"]:
        print("Liquidationen: %d, zusammen %+.2f USDT (%.0f%% aller Verluste)" % (lq["n"], lq["pnl"], lq["share_of_gross_loss_pct"]))
    if r["streak"]["n"]:
        print("Aktuelle Serie: %d %s" % (r["streak"]["n"], "Verluste" if r["streak"]["kind"] == "loss" else "Gewinne"))
    print("\nTeuerste Gewohnheiten:")
    for i, h in enumerate(r["habits"], 1):
        print(" %d. %s: %+.2f USDT (%d Trades)\n    -> %s" % (i, h["habit"], h["pnl"], h["trades"], h["fix"]))
    for title, key in (("Krypto/Gold", "by_asset"), ("Long/Short", "by_side"), ("Haltedauer", "by_duration")):
        print("\n%s:" % title)
        items = r[key].items() if isinstance(r[key], dict) else r[key]
        for k, v in items:
            print("  %-8s %4d Trades %+10.2f USDT  %5.1f%% Treffer" % (k, v["n"], v["pnl"], v["win_rate"]))
    for title, key in (("Hebel", "by_leverage"), ("Uhrzeit (Einstieg)", "by_hour"), ("Schlechteste Coins", "by_symbol_worst")):
        print("\n%s:" % title)
        for k, v in r[key]:
            print("  %-12s %4d Trades %+10.2f USDT  %5.1f%% Treffer" % (k, v["n"], v["pnl"], v["win_rate"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Review closed Bitunix positions")
    ap.add_argument("--file")
    ap.add_argument("--since")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    ps = load_positions(a.file)
    if a.since:
        s = _ts(a.since + "T00:00:00")
        ps = [p for p in ps if p["closed"] >= s]
    if not ps:
        print("Keine geschlossenen Positionen gefunden (trader/crypto/positions.json).", file=sys.stderr)
        return 2
    r = review(ps, cfg.get("timezone", "Europe/Zurich"))
    if a.json:
        print(json.dumps(r, indent=2, ensure_ascii=False, default=str))
    else:
        show(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
