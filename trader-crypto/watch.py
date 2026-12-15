#!/usr/bin/env python3
"""Entry watcher: finds NEW setups and pushes them to your phone. Runs anywhere
with Python and internet, e.g. GitHub Actions every hour (see
.github/workflows/watch.yml), so your computer can stay off.

  python3 watch.py                                   # print what it would send
  python3 watch.py --notify ntfy --topic my-secret   # push via ntfy.sh (or env NTFY_TOPIC)
  python3 watch.py --symbols BTCUSDT,XAUUSDT --account 2000 --interval 1h

For each market (your list + established altcoins):
  1. closed 1h candles from Bitunix's public API (no account, no key),
     gold/silver: open-market candles only
  2. the scanner's setups (breakout, breakdown, pullback; no counter-trend),
     only those that are NEW on the last candle, so hourly runs do not repeat
  3. a plan: swing stop, 2R target (plan.py), and the size for your account:
     1% risk, leverage by liquidation (size.py)
  4. the time and market rules of its asset class (blocked hours, gold's
     market hours and the 3 hours before the Friday close, 24h volume, stop
     distance). Only setups that pass are sent.
It never places an order. The phone message is a candidate: check it with
Claude (plan, replay, guard with your own trades) and place it yourself.

Phone: install the free "ntfy" app, subscribe to your topic (a long random
name, treat it like a password), and set the same topic as NTFY_TOPIC.
"""
import argparse
import datetime
import json
import os
import sys
import urllib.request

import bitunix as bx
import guard as gd
import plan as pl
import quality as ql
import scan as sc
import size as sz
import track as tr

DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "XAUUSDT", "RENDERUSDT"]
MAJORS = ["SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "BNBUSDT",
          "SUIUSDT", "LTCUSDT", "HYPEUSDT"]


def fresh_setups(bars, lookback=48):
    now = [s for s in sc.setups(bars, lookback) if s[0] != "stretched"]
    before = {(s[0], s[1]) for s in sc.setups(bars[:-1], lookback)}
    return [s for s in now if (s[0], s[1]) not in before]


def check_rules(sym, rules, now_local, quote_vol, ticket):
    blocks = []
    for w in rules.get("blocked_hours", []):
        if gd.in_window(now_local, w):
            blocks.append("gesperrte Zeit %s" % w)
    if sym in bx.METALS_SESSION:
        if not bx.market_open(sym, now_local):
            blocks.append("Goldmarkt geschlossen")
        else:
            left = (bx.next_close(sym, now_local) - now_local).total_seconds() / 3600
            if left < rules.get("no_entries_hours_before_close", 0):
                blocks.append("kurz vor Wochenend-Schluss")
    if quote_vol is not None and quote_vol < rules.get("min_quote_vol_24h", 0):
        blocks.append("zu wenig Umsatz")
    sp = ticket["stop_distance_pct"]
    if sp < rules.get("min_stop_pct", 0):
        blocks.append("Stop zu eng")
    if sp > rules.get("max_stop_pct", 100):
        blocks.append("Stop zu weit")
    return blocks


def watch(symbols, cfg, interval="1h", lookback=48, account=None, now=None, fresh_only=True):
    tz = bx.zone(cfg.get("timezone", "Europe/Zurich"))
    now_local = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(tz)
    try:
        vols = {s: v["quote_vol24"] for s, v in bx.tickers().items()}
    except bx.DataError as e:
        vols = {}
        print("Hinweis: Umsätze nicht geladen (%s)" % e, file=sys.stderr)
    hits, errors = [], {}
    try:
        btc = bx.klines("BTCUSDT", interval, 200)
    except bx.DataError:
        btc = None
    for sym in symbols:
        try:
            bars = bx.session_bars(sym, bx.klines(sym, interval, 200))
        except bx.DataError as e:
            errors[sym] = str(e)
            continue
        if len(bars) < max(lookback + 2, 60):
            continue
        found = fresh_setups(bars, lookback) if fresh_only else \
            [s for s in sc.setups(bars, lookback) if s[0] != "stretched"]
        for name, side, why in found:
            try:
                p = pl.make_plan(bars, side, cfg=cfg, symbol=sym, interval=interval)
                t = sz.size(p, cfg, account)
            except (pl.PlanError, sz.SizeError) as e:
                errors[sym] = str(e)
                continue
            rules = bx.rules_for(cfg, sym)
            blocks = check_rules(sym, rules, now_local, vols.get(sym), t)
            g = ql.grade(sym, side, bars, p["entry"], p["stop"], btc)
            hits.append({"symbol": sym, "setup": name, "side": side, "why": why,
                         "entry": p["entry"], "stop": p["stop"], "target": p["target"],
                         "qty": t["qty"], "leverage": t["leverage"], "liq_est": t["liq_price_est"],
                         "max_loss": t["max_loss_usdt"], "gain": t["gain_at_target_usdt"],
                         "bar": p["last_bar"], "bar_t": bars[-1]["t"], "interval": interval,
                         "color": g["color"], "dot": g["dot"], "against": ql.why_not(g["checks"]),
                         "allowed_now": not blocks, "blocks": blocks})
    return {"checked_at": now_local.strftime("%Y-%m-%d %H:%M %Z"), "hits": hits, "errors": errors}


ORDER = {"green": 0, "orange": 1, "red": 2}


def line(h):
    coin = h["symbol"].replace("USDT", "")
    txt = "%s %s %s (%s) Einstieg %s | Stop %s | Ziel %s | %s Stk, %dx, Risiko %.0f USDT" % (
        h.get("dot", ""), coin, h["side"].upper(), h["setup"], h["entry"], h["stop"], h["target"], h["qty"],
        h["leverage"], h["max_loss"])
    if h.get("against"):
        txt += " | dagegen: %s" % h["against"]
    return txt.strip()


def message(res, limit=3):
    ok = sorted((h for h in res["hits"] if h["allowed_now"]), key=lambda h: ORDER.get(h.get("color"), 3))
    if not ok:
        return None, None
    title = "Einstieg: " + ", ".join("%s %s %s" % (h.get("dot", ""), h["symbol"].replace("USDT", ""), h["side"].upper())
                                     for h in ok[:limit])
    body = "\n".join(line(h) for h in ok[:limit])
    if len(ok) > limit:
        body += "\n+%d weitere" % (len(ok) - limit)
    body += "\n\U0001F7E2 alles passt | \U0001F7E0 eins dagegen | \U0001F534 zwei+ dagegen. Nur Grün traden."
    body += "\nKeine Anlageberatung."
    return title, body


def send_ntfy(topic, title, body, server="https://ntfy.sh"):
    req = urllib.request.Request("%s/%s" % (server.rstrip("/"), topic), data=body.encode("utf-8"), method="POST",
                                 headers={"Title": "".join(ch for ch in title if ord(ch) < 256).replace("  ", " "),
                                          "Tags": "chart_with_upwards_trend", "Priority": "high"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def main(argv=None):
    ap = argparse.ArgumentParser(description="Watch for new entries and notify")
    ap.add_argument("--symbols", help="comma list (default: BTC, ETH, XAU, RENDER + established alts)")
    ap.add_argument("--no-majors", action="store_true", help="only --symbols, no altcoin list")
    ap.add_argument("--interval", default="1h")
    ap.add_argument("--account", type=float, help="USDT (default: config account_usdt or ACCOUNT_USDT)")
    ap.add_argument("--notify", choices=["none", "ntfy"], default="none")
    ap.add_argument("--topic", default=os.environ.get("NTFY_TOPIC"))
    ap.add_argument("--all", action="store_true", help="also setups that were already there an hour ago")
    ap.add_argument("--risk-pct", type=float, default=float(os.environ["RISK_PCT"]) if os.environ.get("RISK_PCT") else None,
                    help="risk per trade in %% of the account (default config, env RISK_PCT)")
    ap.add_argument("--track", action="store_true", help="record signals in journal/, settle them, review every 15")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    if os.environ.get("ACCOUNT_USDT"):
        cfg["account_usdt"] = float(os.environ["ACCOUNT_USDT"])
    if a.risk_pct:
        cfg["risk_per_trade_pct"] = a.risk_pct
    syms = [bx.norm_symbol(s) for s in a.symbols.split(",")] if a.symbols else list(DEFAULT_SYMBOLS)
    if not a.no_majors:
        syms += [s for s in MAJORS if s not in syms]
    res = watch(syms, cfg, a.interval, account=a.account, fresh_only=not a.all)
    if a.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("Geprüft %s: %d Märkte, %d neue Setups, %d erlaubt" % (
            res["checked_at"], len(syms), len(res["hits"]), len([h for h in res["hits"] if h["allowed_now"]])))
        for h in res["hits"]:
            print("  %s %s" % ("OK " if h["allowed_now"] else "-- ", line(h)) + ("" if h["allowed_now"] else "  [%s]" % ", ".join(h["blocks"])))
        for s, e in res["errors"].items():
            print("  (Fehler %s: %s)" % (s, e))
    if len(res["errors"]) == len(syms):
        print("Keine Daten von Bitunix erhalten.", file=sys.stderr)
        return 2
    pushes = []
    title, body = message(res)
    if title:
        pushes.append((title, body))
    else:
        print("Keine neuen erlaubten Einstiege.")
    if a.track:
        state = tr.load()
        settled = tr.settle(state)
        added = tr.record(state, res["hits"], datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes"))
        rv = tr.maybe_review(state)
        tr.save(state)
        print("Journal: %d neu, %d abgeschlossen, Auswertungen %d" % (added, settled, state["reviews"]))
        if rv:
            pushes.append(rv)
            print("Auswertung geschrieben: %s" % rv[0])
    if pushes and a.notify == "ntfy":
        if not a.topic:
            print("Kein NTFY_TOPIC gesetzt: nichts gesendet.", file=sys.stderr)
            return 2
        for t, b in pushes:
            send_ntfy(a.topic, t, b)
        print("%d Push gesendet." % len(pushes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
