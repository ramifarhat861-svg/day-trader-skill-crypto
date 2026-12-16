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
     only those that are NEW on the last candle, so hourly runs do not repeat,
     and only those that pass the entry filters: with the 4h trend, never
     against it, plus the confirmations switched on in config "entry_filters"
  3. a plan: swing stop, 2R target (plan.py), and the size for your account:
     1% risk, leverage by liquidation (size.py)
  3b. every 15 minutes (with --every-15m and config "dailyopen" on): the
     daily open + EMA50 rejection on 15m candles, with the 4h trend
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


def dailyopen_hits(symbols, cfg, now_local, vols, account=None):
    """The 15m daily open + EMA50 rejection on the last closed 15m candle (config "dailyopen")."""
    d = cfg.get("dailyopen") or {}
    iv = sc.REJECT_INTERVAL
    f = dict(sc.FILTER_DEFAULTS, trend_tf=d.get("trend_tf", "4h"), macd=bool(d.get("macd")), rsi=bool(d.get("rsi")))
    hits, errors = [], {}
    for sym in symbols:
        try:
            history = bx.session_bars(sym, bx.klines(sym, iv, sc.HISTORY_BARS))
        except bx.DataError as e:
            errors[sym] = str(e)
            continue
        bars = history[-sc.SETUP_BARS:]
        for name, side, why in sc.reject_setup(bars, d.get("near_atr", 0.6)):
            if sc.check_filters(side, bars, history, f, iv):
                continue
            try:
                p = pl.make_plan(bars, side, cfg=cfg, symbol=sym, interval=iv)
                t = sz.size(p, cfg, account)
            except (pl.PlanError, sz.SizeError) as e:
                errors[sym] = str(e)
                continue
            blocks = check_rules(sym, bx.rules_for(cfg, sym), now_local, vols.get(sym), t)
            hits.append({"symbol": sym, "setup": name, "side": side, "why": why,
                         "entry": p["entry"], "stop": p["stop"], "target": p["target"],
                         "qty": t["qty"], "leverage": t["leverage"], "liq_est": t["liq_price_est"],
                         "max_loss": t["max_loss_usdt"], "gain": t["gain_at_target_usdt"],
                         "bar": p["last_bar"], "bar_t": bars[-1]["t"], "interval": iv,
                         "allowed_now": not blocks, "blocks": blocks})
    return hits, errors


def watch(symbols, cfg, interval="1h", lookback=48, account=None, now=None, fresh_only=True,
          hourly=True, dailyopen=None):
    tz = bx.zone(cfg.get("timezone", "Europe/Zurich"))
    now_local = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(tz)
    try:
        vols = {s: v["quote_vol24"] for s, v in bx.tickers().items()}
    except bx.DataError as e:
        vols = {}
        print("Hinweis: Umsätze nicht geladen (%s)" % e, file=sys.stderr)
    f = sc.filters_from(cfg)
    hits, errors = [], {}
    if dailyopen is None:
        dailyopen = bool((cfg.get("dailyopen") or {}).get("on"))
    if dailyopen:
        hits, errors = dailyopen_hits(symbols, cfg, now_local, vols, account)
    for sym in (symbols if hourly else []):
        try:
            history, weekly = sc.load_bars(sym, interval, f)
        except bx.DataError as e:
            errors[sym] = str(e)
            continue
        bars = history[-sc.SETUP_BARS:]
        if len(bars) < max(lookback + 2, 60):
            continue
        found = fresh_setups(bars, lookback) if fresh_only else \
            [s for s in sc.setups(bars, lookback) if s[0] != "stretched"]
        for name, side, why in found:
            if sc.check_filters(side, bars, history, f, interval, weekly):
                continue        # against the trend or not confirmed: never sent
            try:
                p = pl.make_plan(bars, side, cfg=cfg, symbol=sym, interval=interval)
                t = sz.size(p, cfg, account)
            except (pl.PlanError, sz.SizeError) as e:
                errors[sym] = str(e)
                continue
            rules = bx.rules_for(cfg, sym)
            blocks = check_rules(sym, rules, now_local, vols.get(sym), t)
            hits.append({"symbol": sym, "setup": name, "side": side, "why": why,
                         "entry": p["entry"], "stop": p["stop"], "target": p["target"],
                         "qty": t["qty"], "leverage": t["leverage"], "liq_est": t["liq_price_est"],
                         "max_loss": t["max_loss_usdt"], "gain": t["gain_at_target_usdt"],
                         "bar": p["last_bar"], "bar_t": bars[-1]["t"], "interval": interval,
                         "allowed_now": not blocks, "blocks": blocks})
    return {"checked_at": now_local.strftime("%Y-%m-%d %H:%M %Z"), "hits": hits, "errors": errors}


def line(h):
    coin = h["symbol"].replace("USDT", "")
    return "%s %s (%s) Einstieg %s | Stop %s | Ziel %s | %s Stk, %dx, Risiko %.0f USDT" % (
        coin, h["side"].upper(), h["setup"], h["entry"], h["stop"], h["target"], h["qty"], h["leverage"], h["max_loss"])


def message(res, limit=3):
    ok = [h for h in res["hits"] if h["allowed_now"]]
    if not ok:
        return None, None
    title = "Einstieg: " + ", ".join("%s %s" % (h["symbol"].replace("USDT", ""), h["side"].upper()) for h in ok[:limit])
    body = "\n".join(line(h) for h in ok[:limit])
    if len(ok) > limit:
        body += "\n+%d weitere" % (len(ok) - limit)
    body += "\nVor dem Trade: Claude den vollen Check machen lassen. Keine Anlageberatung."
    return title, body


def send_ntfy(topic, title, body, server="https://ntfy.sh"):
    req = urllib.request.Request("%s/%s" % (server.rstrip("/"), topic), data=body.encode("utf-8"), method="POST",
                                 headers={"Title": title.encode("utf-8").decode("latin-1", "replace"),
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
    ap.add_argument("--every-15m", action="store_true",
                    help="called every 15 minutes: the 1h scan only runs in the first 15 minutes of the hour")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    if os.environ.get("ACCOUNT_USDT"):
        cfg["account_usdt"] = float(os.environ["ACCOUNT_USDT"])
    if a.risk_pct:
        cfg["risk_per_trade_pct"] = a.risk_pct
    syms = [bx.norm_symbol(s) for s in a.symbols.split(",")] if a.symbols else list(DEFAULT_SYMBOLS)
    if not a.no_majors:
        syms += [s for s in MAJORS if s not in syms]
    hourly = True
    if a.every_15m:
        hourly = datetime.datetime.now(datetime.timezone.utc).minute < 15
    res = watch(syms, cfg, a.interval, account=a.account, fresh_only=not a.all, hourly=hourly)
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
