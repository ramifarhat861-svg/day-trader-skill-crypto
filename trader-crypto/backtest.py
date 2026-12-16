#!/usr/bin/env python3
"""Backtest the watcher's exact rules on past Bitunix candles.

  python3 backtest.py                              # 2000 x 1h candles (~83 days), default markets
  python3 backtest.py --bars 3000 --symbols BTCUSDT,XAUUSDT --risk-pct 0.5
  python3 backtest.py --split 0.5                  # report the first and second half separately
  python3 backtest.py --md report.md               # also write markdown (GitHub job summary)
  python3 backtest.py --compare --bars 3000        # every entry filter combination side by side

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
import scan as sc
import size as sz
import track as tr
import watch as wt


def run(symbols, cfg, bars_n=2000, interval="1h", lookback=48, horizon=24, fetch=None, filters=None,
        fetch_weekly=None, start=None):
    fetch = fetch or (lambda s: bx.klines(s, interval, bars_n))
    f = filters if filters is not None else sc.filters_from(cfg)
    tz = bx.zone(cfg.get("timezone", "Europe/Zurich"))
    step = datetime.timedelta(minutes=bx.INTERVALS[interval])
    signals, errors = [], {}
    for sym in symbols:
        try:
            bars = bx.session_bars(sym, fetch(sym))
        except bx.DataError as e:
            errors[sym] = str(e)
            continue
        weekly = None
        if f.get("w200") and fetch_weekly:
            try:
                weekly = fetch_weekly(sym)
            except bx.DataError:
                weekly = None
        rules = bx.rules_for(cfg, sym)
        per_day = max(1, int(1440 / bx.INTERVALS[interval]))
        for i in range(max(200, start or 200), len(bars) - 1):
            win = bars[i - 199:i + 1]
            for name, side, why in wt.fresh_setups(win, lookback):
                history = bars[max(0, i - sc.HISTORY_BARS + 1):i + 1]
                if sc.check_filters(side, win, history, f, interval, weekly):
                    continue
                try:
                    p = pl.make_plan(win, side, cfg=cfg, symbol=sym, interval=interval)
                    t = sz.size(p, cfg)
                except (pl.PlanError, sz.SizeError):
                    continue
                close_time = datetime.datetime.fromtimestamp(win[-1]["t"] / 1000, datetime.timezone.utc) + step
                vol24 = sum(b["v"] for b in bars[max(0, i - per_day + 1):i + 1])
                if wt.check_rules(sym, rules, close_time.astimezone(tz), vol24, t):
                    continue
                res = tr.outcome(side, p["entry"], p["stop"], p["target"], bars[i + 1:], horizon)
                if not res:
                    continue
                signals.append({"symbol": sym, "setup": name, "side": side, "t": win[-1]["t"],
                                "status": res[0], "r": res[2], "bars_held": res[3]})
    signals.sort(key=lambda s: s["t"])
    return signals, errors


# filter combinations for --compare: what each of the user's indicators adds
VARIANTS = [
    ("ohne Filter", {"trend_tf": None}),
    ("Trend 2h", {"trend_tf": "2h"}),
    ("Trend 4h", {"trend_tf": "4h"}),
    ("Trend 8h", {"trend_tf": "8h"}),
    ("Trend 4h + MACD", {"trend_tf": "4h", "macd": True}),
    ("Trend 4h + RSI", {"trend_tf": "4h", "rsi": True}),
    ("Trend 4h + MACD + RSI", {"trend_tf": "4h", "macd": True, "rsi": True}),
    ("Trend 4h + FVG", {"trend_tf": "4h", "fvg": True}),
    ("Trend 4h + 200W", {"trend_tf": "4h", "w200": True}),
    ("Trend 4h + MACD + RSI + 200W", {"trend_tf": "4h", "macd": True, "rsi": True, "w200": True}),
    ("alle (Trend 4h, MACD, RSI, FVG, 200W)", {"trend_tf": "4h", "macd": True, "rsi": True, "fvg": True, "w200": True}),
]


def run_reject(symbols, cfg, bars_n=12000, horizon=24, filters=None, near_atr=0.6, fetch=None, start=1000):
    """Walk-forward test of the 15m daily-open rejection, same plan / size / rules / settlement as the watcher."""
    interval = sc.REJECT_INTERVAL
    fetch = fetch or (lambda s: bx.klines(s, interval, bars_n))
    f = filters if filters is not None else {"trend_tf": "4h"}
    tz = bx.zone(cfg.get("timezone", "Europe/Zurich"))
    step = datetime.timedelta(minutes=bx.INTERVALS[interval])
    per_day = int(1440 / bx.INTERVALS[interval])
    signals, errors = [], {}
    for sym in symbols:
        try:
            bars = bx.session_bars(sym, fetch(sym))
        except bx.DataError as e:
            errors[sym] = str(e)
            continue
        rules = bx.rules_for(cfg, sym)
        for i in range(max(200, start), len(bars) - 1):
            win = bars[i - 199:i + 1]
            for name, side, why in sc.reject_setup(win, near_atr):
                history = bars[max(0, i - sc.HISTORY_BARS + 1):i + 1]
                if sc.check_filters(side, win, history, f, interval):
                    continue
                try:
                    p = pl.make_plan(win, side, cfg=cfg, symbol=sym, interval=interval)
                    t = sz.size(p, cfg)
                except (pl.PlanError, sz.SizeError):
                    continue
                close_time = datetime.datetime.fromtimestamp(win[-1]["t"] / 1000, datetime.timezone.utc) + step
                vol24 = sum(b["v"] for b in bars[max(0, i - per_day + 1):i + 1])
                if wt.check_rules(sym, rules, close_time.astimezone(tz), vol24, t):
                    continue
                res = tr.outcome(side, p["entry"], p["stop"], p["target"], bars[i + 1:], horizon)
                if not res:
                    continue
                signals.append({"symbol": sym, "setup": name, "side": side, "t": win[-1]["t"],
                                "status": res[0], "r": res[2], "bars_held": res[3]})
    signals.sort(key=lambda s: s["t"])
    return signals, errors


REJECT_VARIANTS = [
    ("ohne Trendfilter", {"trend_tf": None}, 0.6),
    ("Trend 4h", {"trend_tf": "4h"}, 0.6),
    ("Trend 1h", {"trend_tf": "1h"}, 0.6),
    ("Trend 4h, Linien enger (0.3 ATR)", {"trend_tf": "4h"}, 0.3),
    ("Trend 4h, Linien weiter (1.0 ATR)", {"trend_tf": "4h"}, 1.0),
    ("Trend 4h + MACD + RSI", {"trend_tf": "4h", "macd": True, "rsi": True}, 0.6),
]


def compare_reject(symbols, cfg, bars_n, risk_pct):
    cache = {}

    def fetch(s):
        if s not in cache:
            cache[s] = bx.klines(s, sc.REJECT_INTERVAL, bars_n)
        return cache[s]
    ms = bx.INTERVALS[sc.REJECT_INTERVAL] * 60000
    lines = ["# Daily-Open-Ablehnung (15m), %d Kerzen pro Markt" % bars_n, "",
             "| Variante | Signale | Treffer | Ø R | Summe R | PF | max DD | 1. Hälfte Ø R | 2. Hälfte Ø R | 1 Pos.: Signale, Treffer, Summe R |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    errors = {}
    for title, over, near in REJECT_VARIANTS:
        f = dict(sc.FILTER_DEFAULTS)
        f.update(over)
        sig, err = run_reject(symbols, cfg, bars_n, filters=f, near_atr=near, fetch=fetch)
        errors.update(err)
        lines += table_rows(title, sig, ms)
    lines += ["", "Risiko %.1f%% pro Trade. Simulation auf vergangenen Kerzen, keine Garantie. Keine Anlageberatung." % risk_pct]
    if errors:
        lines.append("Fehler: " + "; ".join("%s: %s" % kv for kv in errors.items()))
    return "\n".join(lines)


def table_rows(title, sig, ms):
    st = tr.stats(sig)
    if not st["n"]:
        return ["| %s | 0 | | | | | | | | |" % title]
    k = len(sig) // 2
    h1, h2 = tr.stats(sig[:k]), tr.stats(sig[k:])
    one = tr.stats(one_at_a_time(sig, ms))
    out = ["| %s | %d | %.0f%% | %+.3f | %+.1f | %s | %.1f | %s | %s | %d, %.0f%%, %+.1f |" % (
        title, st["n"], st["win_rate"], st["avg_r"], st["total_r"], st["profit_factor"],
        max_drawdown([s["r"] for s in sig]),
        "%+.3f" % h1["avg_r"] if h1["n"] else "-", "%+.3f" % h2["avg_r"] if h2["n"] else "-",
        one["n"], one["win_rate"], one["total_r"])]
    by = {}
    for s in sig:
        by.setdefault(s["side"], []).append(s)
    out.append("|  ↳ %s | | | | | | | | | |" % ", ".join(
        "%s %d / %.0f%% / %+.1fR" % (k2, tr.stats(v)["n"], tr.stats(v)["win_rate"], tr.stats(v)["total_r"])
        for k2, v in sorted(by.items())))
    return out


def compare(symbols, cfg, bars_n, interval, risk_pct, start=1000):
    cache, wcache = {}, {}

    def fetch(s):
        if s not in cache:
            cache[s] = bx.klines(s, interval, bars_n)
        return cache[s]

    def fetch_weekly(s):
        if s not in wcache:
            wcache[s] = bx.klines(s, "1w", 210)
        return wcache[s]
    ms = bx.INTERVALS[interval] * 60000
    lines = ["# Filter-Vergleich, %s-Kerzen, gleicher Zeitraum für alle (ab Kerze %d)" % (interval, start), "",
             "| Variante | Signale | Treffer | Ø R | Summe R | PF | max DD | 1. Hälfte Ø R | 2. Hälfte Ø R | 1 Pos.: Signale, Treffer, Summe R |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    errors = {}
    for title, over in VARIANTS:
        f = dict(sc.FILTER_DEFAULTS)
        f.update(over)
        sig, err = run(symbols, cfg, bars_n, interval, fetch=fetch, filters=f, fetch_weekly=fetch_weekly, start=start)
        errors.update(err)
        st = tr.stats(sig)
        if not st["n"]:
            lines.append("| %s | 0 | | | | | | | | |" % title)
            continue
        k = len(sig) // 2
        h1, h2 = tr.stats(sig[:k]), tr.stats(sig[k:])
        one = tr.stats(one_at_a_time(sig, ms))
        lines.append("| %s | %d | %.0f%% | %+.3f | %+.1f | %s | %.1f | %s | %s | %d, %.0f%%, %+.1f |" % (
            title, st["n"], st["win_rate"], st["avg_r"], st["total_r"], st["profit_factor"],
            max_drawdown([s["r"] for s in sig]),
            "%+.3f" % h1["avg_r"] if h1["n"] else "-", "%+.3f" % h2["avg_r"] if h2["n"] else "-",
            one["n"], one["win_rate"], one["total_r"]))
        by = {}
        for s in sig:
            by.setdefault(s["side"], []).append(s)
        lines.append("|  ↳ %s | | | | | | | | | |" % ", ".join(
            "%s %d / %.0f%% / %+.1fR" % (k2, tr.stats(v)["n"], tr.stats(v)["win_rate"], tr.stats(v)["total_r"])
            for k2, v in sorted(by.items())))
    lines += ["", "Gewinnschwelle bei 2R-Ziel und Gebühren: etwa 35-40% Treffer. Ø R zählt, nicht die Trefferquote allein.",
              "Risiko %.1f%% pro Trade. Simulation auf vergangenen Kerzen, keine Garantie. Keine Anlageberatung." % risk_pct]
    if errors:
        lines.append("Fehler: " + "; ".join("%s: %s" % kv for kv in errors.items()))
    return "\n".join(lines)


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
        lines.append("Ziel %d, Stop %d, nach 24 Kerzen geschlossen %d" % (st["targets"], st["stops"], st["timeouts"]))
    if signals:
        a = datetime.datetime.fromtimestamp(signals[0]["t"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        b = datetime.datetime.fromtimestamp(signals[-1]["t"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        lines += ["# Backtest %s bis %s, %s-Kerzen" % (a, b, interval), ""]
    block("Alle Signale (was aufs Handy gekommen wäre)", signals)
    block("Eine Position gleichzeitig (wie der Risiko-Wächter)", one_at_a_time(signals, ms))
    if split and len(signals) >= 10:
        k = int(len(signals) * split)
        block("Erste Hälfte", signals[:k])
        block("Zweite Hälfte", signals[k:])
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
    ap.add_argument("--compare", action="store_true", help="compare the entry filter combinations on the same candles")
    ap.add_argument("--reject", action="store_true", help="test the 15m daily open + EMA50 rejection (--bars counts 15m candles)")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    cfg["risk_per_trade_pct"] = a.risk_pct
    syms = [bx.norm_symbol(s) for s in a.symbols.split(",")] if a.symbols else wt.DEFAULT_SYMBOLS + wt.MAJORS
    if a.reject:
        text = compare_reject(syms, cfg, a.bars, a.risk_pct)
    elif a.compare:
        text = compare(syms, cfg, a.bars, a.interval, a.risk_pct)
    else:
        signals, errors = run(syms, cfg, a.bars, a.interval,
                              fetch_weekly=lambda s: bx.klines(s, "1w", 210))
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
