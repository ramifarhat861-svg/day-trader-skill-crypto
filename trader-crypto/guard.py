#!/usr/bin/env python3
"""Risk guard for Bitunix futures: PASS or BLOCK, with every reason.

  python3 guard.py                          # trader/crypto/ticket.json
  python3 guard.py --now "2026-12-13 10:15" # pin the clock (your timezone from config)
  python3 guard.py --json

Reads
  trader/crypto/ticket.json     the sized proposal (size.py --write)
  trader/crypto/config.json     your rules (config.example.json has the defaults)
  trader/crypto/positions.json  closed positions (journal.py explains how to get them)
  trader/crypto/open.json       positions open right now: [{"symbol":"BTCUSDT","side":"long"}]
  trader/crypto/log.json        tickets you confirmed today (ticket.py confirm)

A BLOCK is final for that ticket. The rules exist because of real losses:
no stop / liquidation too close, too much leverage, risk per trade, reward:risk,
stop too tight (scalping noise), blocked hours, trades per day, daily and weekly
loss limit, losing streak, cooldown after a loss (revenge), open positions and
same-side stacking, blocked symbols, thin markets.
"""
import argparse
import datetime
import json
import sys

import bitunix as bx
import journal as jr


def parse_now(text, tz):
    if not text:
        return datetime.datetime.now(tz)
    d = datetime.datetime.strptime(text, "%Y-%m-%d %H:%M")
    return d.replace(tzinfo=tz)


def in_window(now, window):
    a, b = window.split("-")
    ha, ma = map(int, a.split(":"))
    hb, mb = map(int, b.split(":"))
    m = now.hour * 60 + now.minute
    s, e = ha * 60 + ma, hb * 60 + mb
    return s <= m < e if s <= e else (m >= s or m < e)


def check(t, cfg, positions, open_pos, log, now, quote_vol=None):
    blocks, warns = [], []
    cfg = bx.rules_for(cfg, t["symbol"])
    acct = float(cfg["account_usdt"])
    tz = now.tzinfo
    side, sym = t["side"], t["symbol"]

    # the trade itself
    if cfg.get("require_stop", True) and not t.get("stop"):
        blocks.append("Kein Stop-Loss. Ohne Stop kein Trade.")
    if not cfg.get("allow_%s" % side, True):
        blocks.append("%s ist in deiner Config ausgeschaltet." % side)
    if sym in cfg.get("blocked_symbols", []):
        blocks.append("%s steht auf deiner Sperrliste." % sym)
    if t["leverage"] > cfg["max_leverage"]:
        blocks.append("Hebel %dx über deinem Maximum %dx." % (t["leverage"], cfg["max_leverage"]))
    liq, stop = t.get("liq_price_est"), t.get("stop")
    if liq is None or stop is None:
        if stop is not None:
            blocks.append("Kein Liquidationspreis im Ticket: neu mit size.py berechnen.")
    elif (side == "long" and liq >= stop) or (side == "short" and liq <= stop):
        blocks.append("Liquidation (%s) käme vor dem Stop (%s)." % (liq, stop))
    elif t["liq_distance_pct"] < cfg.get("liq_buffer_x", 2) * t["stop_distance_pct"] - 1e-9:
        blocks.append("Liquidation nur %.2f%% weg, braucht %.1fx die Stop-Distanz (%.2f%%)."
                      % (t["liq_distance_pct"], cfg["liq_buffer_x"], cfg["liq_buffer_x"] * t["stop_distance_pct"]))
    if t["risk_pct_of_account"] > cfg["risk_per_trade_pct"] * 1.05:
        blocks.append("Risiko %.2f%% vom Konto, erlaubt %.2f%%." % (t["risk_pct_of_account"], cfg["risk_per_trade_pct"]))
    rr = t.get("reward_risk") or 0
    if rr + 1e-9 < cfg.get("min_reward_risk", 0):
        blocks.append("Chance-Risiko %.2f unter deinem Minimum %.2f." % (rr, cfg["min_reward_risk"]))
    if t["stop_distance_pct"] < cfg.get("min_stop_pct", 0):
        blocks.append("Stop nur %.2f%% weg (min %.2f%%): das ist Scalping im Rauschen."
                      % (t["stop_distance_pct"], cfg["min_stop_pct"]))
    if t["stop_distance_pct"] > cfg.get("max_stop_pct", 100):
        warns.append("Stop %.2f%% weg: sehr weit." % t["stop_distance_pct"])
    if quote_vol is not None and quote_vol < cfg.get("min_quote_vol_24h", 0):
        blocks.append("Zu wenig Umsatz: %.0f USDT in 24h (min %.0f)." % (quote_vol, cfg["min_quote_vol_24h"]))

    # the clock
    for w in cfg.get("blocked_hours", []):
        if in_window(now, w):
            why = "US-Wirtschaftsdaten (14:30)" if cfg["asset_class"] == "metals" else "dein schlechtestes Zeitfenster"
            blocks.append("Gesperrte Zeit %s (%s): %s." % (w, cfg.get("timezone"), why))

    # gold and silver: the real market's hours
    if t["symbol"] in bx.METALS_SESSION:
        if not bx.market_open(t["symbol"], now):
            blocks.append("Goldmarkt geschlossen (Wochenende oder Tagespause): Bitunix-Preise sind jetzt dünn, beim Öffnen droht ein Gap.")
        else:
            left = (bx.next_close(t["symbol"], now) - now).total_seconds() / 3600
            nb = cfg.get("no_entries_hours_before_close", 0)
            if nb and left < nb:
                blocks.append("Nur noch %.1fh bis zum Wochenend-Schluss (Fr 17:00 New York). Keine neuen Gold-Trades mehr." % left)
            elif not cfg.get("allow_weekend_hold", False):
                hz = (t.get("plan") or {}).get("horizon_hours")
                if hz and hz > left:
                    warns.append("Dein Horizont (%dh) reicht über den Wochenend-Schluss in %.1fh: vorher schliessen." % (hz, left))

    # the day and the week
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week0 = day0 - datetime.timedelta(days=now.weekday())
    today = [p for p in positions if p["closed"].astimezone(tz) >= day0]
    opened_today = [p for p in positions if p["opened"] and p["opened"].astimezone(tz) >= day0]
    week = [p for p in positions if p["closed"].astimezone(tz) >= week0]
    confirmed_today = [e for e in log if e.get("date") == now.strftime("%Y-%m-%d")]
    n_today = max(len(opened_today), len(confirmed_today))
    if n_today >= cfg["max_trades_per_day"]:
        blocks.append("Schon %d Trades heute (max %d)." % (n_today, cfg["max_trades_per_day"]))
    lost_today = -sum(p["pnl"] for p in today)
    day_lim = acct * cfg["max_daily_loss_pct"] / 100
    if lost_today + t["max_loss_usdt"] > day_lim + 1e-9:
        blocks.append("Tageslimit: heute %.2f USDT verloren, mit diesem Trade bis %.2f, Limit %.2f."
                      % (lost_today, lost_today + t["max_loss_usdt"], day_lim))
    lost_week = -sum(p["pnl"] for p in week)
    week_lim = acct * cfg.get("max_weekly_loss_pct", 100) / 100
    if lost_week >= week_lim:
        blocks.append("Wochenlimit erreicht: %.2f USDT Verlust diese Woche (Limit %.2f). Pause bis Montag."
                      % (lost_week, week_lim))

    # streak and cooldown (revenge)
    kind, n = jr.streak(positions)
    mx = cfg.get("max_consecutive_losses", 0)
    if mx and kind == "loss" and n >= mx:
        last = positions[-1]["closed"].astimezone(tz)
        if last >= day0:
            blocks.append("%d Verluste in Folge, der letzte heute. Schluss für heute." % n)
        elif n >= 2 * mx:
            warns.append("%d Verluste in Folge. Erst die Fehler im Journal anschauen, dann halbe Grösse." % n)
    cd = cfg.get("cooldown_after_loss_min", 0)
    losses = [p for p in positions if p["pnl"] < 0]
    if cd and losses:
        since = (now - losses[-1]["closed"].astimezone(tz)).total_seconds() / 60
        if 0 <= since < cd:
            blocks.append("Letzter Verlust vor %.0f Min. Pause bis %d Min um sind (Revenge-Schutz)." % (since, cd))

    # open positions
    if len(open_pos) >= cfg.get("max_open_positions", 99):
        blocks.append("Schon %d offene Position(en) (max %d)." % (len(open_pos), cfg["max_open_positions"]))
    same = [o for o in open_pos if o.get("side") == side and bx.asset_class(o.get("symbol", "")) == cfg["asset_class"]]
    if len(same) >= cfg.get("max_same_side_positions", 99):
        blocks.append("Schon %d %s offen (%s). Mehrere gleiche Richtung = eine grosse Wette." % (len(same), side, cfg["asset_class"]))
    if any(o.get("symbol") == sym for o in open_pos):
        blocks.append("%s ist schon offen. Nicht nachkaufen." % sym)

    return {"verdict": "BLOCK" if blocks else "PASS", "blocks": blocks, "warnings": warns,
            "symbol": sym, "side": side, "asset_class": cfg["asset_class"], "checked_at": now.strftime("%Y-%m-%d %H:%M %Z"),
            "fingerprint": fingerprint(t)}


def fingerprint(t):
    return "%s|%s|%s|%s|%s|%s|%s" % (t["symbol"], t["side"], t["qty"], t["leverage"], t["entry"], t["stop"], t["target"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Risk guard for a Bitunix futures ticket")
    ap.add_argument("--ticket")
    ap.add_argument("--now")
    ap.add_argument("--no-market", action="store_true", help="skip the 24h volume check")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    tz = bx.zone(cfg.get("timezone", "Europe/Zurich"))
    if a.ticket:
        with open(a.ticket, encoding="utf-8") as fh:
            t = json.load(fh)
    else:
        t = bx.load_json("ticket.json")
    if not t:
        print("Fehler: kein Ticket. Zuerst size.py --write", file=sys.stderr)
        return 2
    qv = None
    if not a.no_market:
        try:
            qv = bx.tickers([t["symbol"]]).get(t["symbol"], {}).get("quote_vol24")
        except bx.DataError as e:
            print("Hinweis: Umsatz nicht geprüft (%s)" % e, file=sys.stderr)
    res = check(t, cfg, jr.load_positions(), bx.load_json("open.json", []) or [],
                bx.load_json("log.json", []) or [], parse_now(a.now, tz), qv)
    bx.save_json("guard.json", res)
    if a.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("%s  %s %s" % (res["verdict"], res["side"].upper(), res["symbol"]))
        for b in res["blocks"]:
            print("  x %s" % b)
        for w in res["warnings"]:
            print("  ! %s" % w)
    return 0 if res["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
