#!/usr/bin/env python3
"""Backtest the watcher's exact rules on past Bitunix candles.

  python3 backtest.py                              # 2000 x 1h candles (~83 days), default markets
  python3 backtest.py --bars 3000 --symbols BTCUSDT,XAUUSDT --risk-pct 0.5
  python3 backtest.py --split 0.5                  # report the first and second half separately
  python3 backtest.py --md report.md               # also write markdown (GitHub job summary)

Walk-forward, no peeking: at each closed candle it sees only the 200 candles
up to it (what watch.py sees live), finds NEW setups, plans them (swing
stop, 2R), applies the same time/market rules (blocked hours, gold's hours,
24h volume from the candles, stop distance) and settles each signal on the
following candles exactly like track.py (target / stop / 24 candles, both
touched = stop, 0.06% taker fee each way).

Two views: every signal (what the phone would have shown), and one position
at a time (what the risk guard allows: no new trade while one is open).
A backtest is a filter, not a promise: if it loses, the live rules will
likely lose too; if it wins, test forward before trusting it.
"""
import argparse
import datetime
import sys

import bitunix as bx
import plan as pl
import quality as ql
import scan as sc
import size as sz
import track as tr
import watch as wt


def run(symbols, cfg, bars_n=2000, interval="1h", lookback=48, horizon=24, fetch=None, htf=None, fetch_htf=None):
    """htf: a higher timeframe (e.g. "1h" for 15m entries). Then a signal counts only if the
    higher timeframe's trend (quality.trend_dir on its last 200 CLOSED candles) points its way."""
    fetch = fetch or (lambda s: bx.klines(s, interval, bars_n))
    htf_ms = bx.INTERVALS[htf] * 60000 if htf else 0
    fetch_htf = fetch_htf or (lambda s: bx.klines(s, htf, max(300, int(bars_n * bx.INTERVALS[interval] / bx.INTERVALS[htf]) + 220)))
    tz = bx.zone(cfg.get("timezone", "Europe/Zurich"))
    step = datetime.timedelta(minutes=bx.INTERVALS[interval])
    signals, errors = [], {}
    btc, btc_idx = [], {}
    try:
        btc = fetch("BTCUSDT")
        btc_idx = {b["t"]: i for i, b in enumerate(btc)}
    except bx.DataError as e:
        errors["BTCUSDT (Ampel)"] = str(e)
    for sym in symbols:
        try:
            bars = bx.session_bars(sym, fetch(sym))
        except bx.DataError as e:
            errors[sym] = str(e)
            continue
        hbars = []
        if htf:
            try:
                hbars = bx.session_bars(sym, fetch_htf(sym))
            except bx.DataError as e:
                errors[sym + " (" + htf + ")"] = str(e)
                continue
        rules = bx.rules_for(cfg, sym)
        per_day = max(1, int(1440 / bx.INTERVALS[interval]))
        for i in range(200, len(bars) - 1):
            win = bars[i - 199:i + 1]
            for name, side, why in wt.fresh_setups(win, lookback):
                try:
                    p = pl.make_plan(win, side, cfg=cfg, symbol=sym, interval=interval)
                    t = sz.size(p, cfg)
                except (pl.PlanError, sz.SizeError):
                    continue
                close_time = datetime.datetime.fromtimestamp(win[-1]["t"] / 1000, datetime.timezone.utc) + step
                if htf:
                    cutoff = win[-1]["t"] + int(step.total_seconds() * 1000)
                    closed = [b for b in hbars if b["t"] + htf_ms <= cutoff][-200:]
                    if len(closed) < 100 or ql.trend_dir(closed) != (1 if side == "long" else -1):
                        continue
                vol24 = sum(b["v"] for b in bars[max(0, i - per_day + 1):i + 1])
                if wt.check_rules(sym, rules, close_time.astimezone(tz), vol24, t):
                    continue
                res = tr.outcome(side, p["entry"], p["stop"], p["target"], bars[i + 1:], horizon)
                if not res:
                    continue
                j = btc_idx.get(win[-1]["t"])
                bw = btc[max(0, j - 199):j + 1] if j is not None else None
                g = ql.grade(sym, side, win, p["entry"], p["stop"], bw)
                signals.append({"symbol": sym, "setup": name, "side": side, "t": win[-1]["t"],
                                "status": res[0], "r": res[2], "bars_held": res[3], "color": g["color"]})
    signals.sort(key=lambda s: s["t"])
    return signals, errors


def one_at_a_time(signals, ms_per_bar):
    taken, free_at = [], 0
    for s in signals:
        if s["t"] >= free_at:
            taken.append(s)
            free_at = s["t"] + s["bars_held"] * ms_per_bar
    return taken


def max_drawdown(rs):
    peak = dd = eq = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return round(dd, 2)


HTF_NOTE = [""]


def report(signals, interval, risk_pct, split=None):
    ms = bx.INTERVALS[interval] * 60000
    lines = []

    def block(title, sig):
        st = tr.stats(sig)
        lines.append("## %s" % title)
        if not st["n"]:
            lines.append("keine Signale")
            return
        lines.append("%d Signale | Treffer %.1f%% | Ø %+.3fR | Summe %+.1fR (%+.1f%% Konto bei %.1f%% Risiko) | PF %s | max. Drawdown %.1fR"
                     % (st["n"], st["win_rate"], st["avg_r"], st["total_r"], st["total_r"] * risk_pct, risk_pct,
                        st["profit_factor"], max_drawdown([s["r"] for s in sig])))
        lines.append("Ziel %d, Stop %d, nach Horizont geschlossen %d" % (st["targets"], st["stops"], st["timeouts"]))
    if signals:
        a = datetime.datetime.fromtimestamp(signals[0]["t"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        b = datetime.datetime.fromtimestamp(signals[-1]["t"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        lines += ["# Backtest %s bis %s, %s-Kerzen%s" % (a, b, interval, HTF_NOTE[0]), ""]
    block("Alle Signale (was aufs Handy gekommen wäre)", signals)
    block("Eine Position gleichzeitig (wie der Risiko-Wächter)", one_at_a_time(signals, ms))
    if split and len(signals) >= 10:
        k = int(len(signals) * split)
        block("Erste Hälfte", signals[:k])
        block("Zweite Hälfte", signals[k:])
    k = int(len(signals) * (split or 0.5))
    lines += ["", "## Nach Ampel (erste Hälfte | zweite Hälfte)"]
    for col in ("green", "orange", "red"):
        a1 = tr.stats([s for s in signals[:k] if s.get("color") == col])
        a2 = tr.stats([s for s in signals[k:] if s.get("color") == col])
        one = tr.stats(one_at_a_time([s for s in signals if s.get("color") == col], ms))

        def f(st):
            return "%d, Ø %+.2fR, Treffer %.0f%%" % (st["n"], st["avg_r"], st["win_rate"]) if st["n"] else "0"
        lines.append("- %s %s: %s | %s | eine Position gleichzeitig: %s, Summe %+.1fR" % (
            ql.DOTS[col], col, f(a1), f(a2), f(one), one.get("total_r", 0)))
    for title, key in (("Nach Setup", lambda s: "%s %s" % (s["setup"], s["side"])), ("Nach Coin", lambda s: s["symbol"])):
        lines += ["", "## " + title]
        for k, st in tr.groups(signals, key):
            lines.append("- %s: %d | Treffer %.0f%% | Ø %+.2fR | Summe %+.1fR" % (k, st["n"], st["win_rate"], st["avg_r"], st["total_r"]))
    lines += ["", "## Vorschläge"] + ["- " + x for x in tr.suggestions(signals)]
    lines += ["", "Simulation auf vergangenen Kerzen, keine Garantie. Keine Anlageberatung."]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest the watcher's rules")
    ap.add_argument("--symbols")
    ap.add_argument("--bars", type=int, default=2000)
    ap.add_argument("--interval", default="1h")
    ap.add_argument("--risk-pct", type=float, default=0.5)
    ap.add_argument("--split", type=float, default=0.5)
    ap.add_argument("--md")
    ap.add_argument("--only", choices=["green", "orange", "red"], help="report only signals of this colour")
    ap.add_argument("--htf", help="higher-timeframe trend filter, e.g. 1h for 15m entries")
    ap.add_argument("--horizon", type=int, default=24, help="candles until a signal is closed at market")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    cfg["risk_per_trade_pct"] = a.risk_pct
    syms = [bx.norm_symbol(s) for s in a.symbols.split(",")] if a.symbols else wt.DEFAULT_SYMBOLS + wt.MAJORS
    signals, errors = run(syms, cfg, a.bars, a.interval, horizon=a.horizon, htf=a.htf)
    if a.htf:
        HTF_NOTE[0] = ", nur in Richtung des %s-Trends, Horizont %d Kerzen" % (a.htf, a.horizon)
    if a.only:
        signals = [x for x in signals if x.get("color") == a.only]
    text = report(signals, a.interval, a.risk_pct, a.split)
    if errors:
        text += "\n\nFehler: " + "; ".join("%s: %s" % kv for kv in errors.items())
    print(text)
    if a.md:
        with open(a.md, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
