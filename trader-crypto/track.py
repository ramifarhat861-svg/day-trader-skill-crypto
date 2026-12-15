#!/usr/bin/env python3
"""Signal journal: records every notified entry, settles it later, and every
15 settled signals writes a review with optimisation suggestions.

  python3 track.py status                      # open / settled / next review
  python3 track.py review                      # write a review now (no push)
  (watch.py --track calls record() and settle() every run)

A signal settles the way the plan says: target first (+R), stop first (-1R),
a candle touching both counts as the stop, or closed at the market after
--horizon candles (default 24 x 1h). Fees: 0.06% taker on entry and exit,
taken off in R. These are the signals' results, not your fills: you place
the trades yourself and may skip some.

Reviews never change your rules. They show what the numbers say and suggest
changes; you decide, and each change should be checked on fresh data.
Files: journal/signals.json, journal/review-<n>.md (repo root, or --dir).
"""
import argparse
import datetime
import json
import os
import sys

import bitunix as bx

FEE = 0.0006
REVIEW_EVERY = 15
MIN_GROUP = 5          # a setup / coin needs this many settled signals before a suggestion


def jdir(base=None):
    return base or os.environ.get("TRADER_JOURNAL_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "journal")


def load(base=None):
    p = os.path.join(jdir(base), "signals.json")
    if not os.path.exists(p):
        return {"signals": [], "reviews": 0}
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def save(state, base=None):
    d = jdir(base)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "signals.json")
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def outcome(side, entry, stop, target, bars, horizon):
    """bars: candles AFTER the signal candle, oldest first. Returns (result, exit, R net of fees, n bars) or None if still open."""
    risk = abs(entry - stop)
    fee_r = FEE * 2 * entry / risk if risk else 0
    for i, b in enumerate(bars[:horizon]):
        if side == "long":
            if b["l"] <= stop:
                return "stop", stop, round(-1 - fee_r, 3), i + 1
            if b["h"] >= target:
                return "target", target, round((target - entry) / risk - fee_r, 3), i + 1
        else:
            if b["h"] >= stop:
                return "stop", stop, round(-1 - fee_r, 3), i + 1
            if b["l"] <= target:
                return "target", target, round((entry - target) / risk - fee_r, 3), i + 1
    if len(bars) >= horizon:
        c = bars[horizon - 1]["c"]
        r = ((c - entry) if side == "long" else (entry - c)) / risk
        return "time", c, round(r - fee_r, 3), horizon
    return None


def sig_id(h):
    return "%s|%s|%s|%s" % (h["symbol"], h["setup"], h["side"], h["bar_t"])


def record(state, hits, now_iso):
    have = {s["id"] for s in state["signals"]}
    added = 0
    for h in hits:
        if not h.get("allowed_now"):
            continue
        s = {"id": sig_id(h), "symbol": h["symbol"], "setup": h["setup"], "side": h["side"],
             "entry": h["entry"], "stop": h["stop"], "target": h["target"], "bar_t": h["bar_t"],
             "interval": h.get("interval", "1h"), "sent_at": now_iso, "status": "open",
             "color": h.get("color")}
        if s["id"] not in have:
            state["signals"].append(s)
            have.add(s["id"])
            added += 1
    return added


def settle(state, horizon=24, fetch=None):
    fetch = fetch or (lambda sym, iv: bx.klines(sym, iv, 200))
    cache, done = {}, 0
    for s in state["signals"]:
        if s["status"] != "open":
            continue
        key = (s["symbol"], s["interval"])
        if key not in cache:
            try:
                cache[key] = bx.session_bars(s["symbol"], fetch(*key))
            except bx.DataError:
                cache[key] = None
        bars = cache[key]
        if not bars:
            continue
        after = [b for b in bars if b["t"] > s["bar_t"]]
        res = outcome(s["side"], s["entry"], s["stop"], s["target"], after, horizon)
        if res:
            s["status"], s["exit"], s["r"], s["bars_held"] = res[0], res[1], res[2], res[3]
            done += 1
    return done


def stats(sig):
    if not sig:
        return {"n": 0}
    rs = [s["r"] for s in sig]
    wins = [r for r in rs if r > 0]
    loss = -sum(r for r in rs if r <= 0)
    return {"n": len(rs), "win_rate": round(100.0 * len(wins) / len(rs), 1), "avg_r": round(sum(rs) / len(rs), 3),
            "total_r": round(sum(rs), 2), "profit_factor": round(sum(wins) / loss, 2) if loss else None,
            "targets": sum(1 for s in sig if s["status"] == "target"),
            "stops": sum(1 for s in sig if s["status"] == "stop"),
            "timeouts": sum(1 for s in sig if s["status"] == "time")}


def groups(sig, key):
    g = {}
    for s in sig:
        g.setdefault(key(s), []).append(s)
    return sorted(((k, stats(v)) for k, v in g.items()), key=lambda kv: kv[1]["avg_r"])


def suggestions(sig):
    out = []
    for title, key in (("Setup", lambda s: "%s %s" % (s["setup"], s["side"])),
                       ("Coin", lambda s: s["symbol"])):
        for k, st in groups(sig, key):
            if st["n"] >= MIN_GROUP and st["avg_r"] < -0.2:
                out.append("%s %s: %d Signale, Ø %+.2fR. Abschalten prüfen." % (title, k, st["n"], st["avg_r"]))
            elif st["n"] >= MIN_GROUP and st["avg_r"] > 0.4:
                out.append("%s %s: %d Signale, Ø %+.2fR. Stärkster Teil, beibehalten." % (title, k, st["n"], st["avg_r"]))
    allst = stats(sig)
    if allst["n"] >= 10:
        timeouts = allst["timeouts"] / allst["n"]
        if timeouts > 0.4:
            out.append("%.0f%% laufen 24h ohne Ziel/Stop: Ziel näher (1.5R) oder Horizont länger testen." % (100 * timeouts))
        if allst["stops"] > 0 and allst["targets"] / max(allst["stops"], 1) < 0.35:
            out.append("Viel mehr Stops als Ziele: Stop weiter (ATR) oder 4h-Kerzen testen.")
    if not out:
        out.append("Noch kein klares Muster. Weiter sammeln, nichts ändern.")
    return out


def review_text(state, last_n=REVIEW_EVERY):
    settled = [s for s in state["signals"] if s["status"] != "open"]
    batch = settled[-last_n:]
    st_b, st_all = stats(batch), stats(settled)
    lines = ["# Auswertung %d (%d Signale gesamt)" % (state["reviews"] + 1, len(settled)), ""]

    def fmt(st):
        if not st["n"]:
            return "keine"
        return "%d Signale | Treffer %.1f%% | Ø %+.2fR | Summe %+.2fR | PF %s | Ziel %d, Stop %d, Zeit %d" % (
            st["n"], st["win_rate"], st["avg_r"], st["total_r"], st["profit_factor"], st["targets"], st["stops"], st["timeouts"])
    lines += ["Letzte %d: %s" % (len(batch), fmt(st_b)), "Gesamt: %s" % fmt(st_all), ""]
    lines.append("Bei 0.5%% Risiko pro Trade entspricht %+.2fR ungefähr %+.1f%% Konto." % (st_all.get("total_r", 0), 0.5 * st_all.get("total_r", 0)))
    lines += ["", "## Nach Ampel"]
    lines += ["- %s: %s" % (k, fmt(v)) for k, v in groups([x for x in settled if x.get("color")], lambda s: s["color"])]
    lines += ["", "## Nach Setup"]
    lines += ["- %s: %s" % (k, fmt(v)) for k, v in groups(settled, lambda s: "%s %s" % (s["setup"], s["side"]))]
    lines += ["", "## Nach Coin"]
    lines += ["- %s: %s" % (k, fmt(v)) for k, v in groups(settled, lambda s: s["symbol"])]
    lines += ["", "## Vorschläge (nichts wird automatisch geändert)"]
    lines += ["- " + x for x in suggestions(settled)]
    lines += ["", "Signal-Ergebnisse, nicht deine echten Fills. Keine Anlageberatung."]
    return "\n".join(lines), st_b, st_all


def maybe_review(state, base=None, every=REVIEW_EVERY):
    """Returns (title, body) for a push when another `every` signals have settled, else None."""
    settled = len([s for s in state["signals"] if s["status"] != "open"])
    if settled < (state["reviews"] + 1) * every:
        return None
    text, st_b, st_all = review_text(state, every)
    state["reviews"] += 1
    d = jdir(base)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "review-%d.md" % state["reviews"]), "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    title = "Auswertung %d: %+.1fR aus %d Signalen" % (state["reviews"], st_b["total_r"], st_b["n"])
    tips = [l for l in text.splitlines() if l.startswith("- ") and ("prüfen" in l or "testen" in l or "beibehalten" in l or "sammeln" in l)]
    body = "Letzte %d: Treffer %.0f%%, Ø %+.2fR. Gesamt %d: Ø %+.2fR, PF %s.\n%s\nDetails: journal/review-%d.md" % (
        st_b["n"], st_b["win_rate"], st_b["avg_r"], st_all["n"], st_all["avg_r"], st_all["profit_factor"],
        "\n".join(t[2:] for t in tips[:3]), state["reviews"])
    return title, body


def main(argv=None):
    ap = argparse.ArgumentParser(description="Signal journal")
    ap.add_argument("cmd", choices=["status", "review"])
    ap.add_argument("--dir")
    a = ap.parse_args(argv)
    st = load(a.dir)
    if a.cmd == "status":
        settled = [s for s in st["signals"] if s["status"] != "open"]
        print("%d Signale: %d offen, %d abgeschlossen, Auswertungen: %d, nächste bei %d" % (
            len(st["signals"]), len(st["signals"]) - len(settled), len(settled), st["reviews"], (st["reviews"] + 1) * REVIEW_EVERY))
        return 0
    text, _, _ = review_text(st)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
