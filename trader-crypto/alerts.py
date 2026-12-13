#!/usr/bin/env python3
"""Price alerts on Bitunix mark prices. Each alert rings once.

  python3 alerts.py add BTCUSDT above 50000
  python3 alerts.py add ETHUSDT below 1400 --note "Stop-Zone"
  python3 alerts.py add --from-ticket        # stop, target, and a warning half way to the liquidation
  python3 alerts.py check                    # rings what hit, marks it done
  python3 alerts.py list | clear

For alerts while you are away, schedule `alerts.py check` (a Claude scheduled task
or cron). The stop and the target belong in Bitunix's own TP/SL: an alert only
tells you, it does not close anything.
"""
import argparse
import datetime
import sys

import bitunix as bx


def load():
    return bx.load_json("alerts.json", []) or []


def add(alerts, symbol, op, price, note=""):
    alerts.append({"symbol": bx.norm_symbol(symbol), "op": op, "price": float(price), "note": note,
                   "done": False, "added": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")})
    return alerts


def from_ticket(alerts, t):
    s, side = t["symbol"], t["side"]
    if side == "long":
        add(alerts, s, "below", t["stop"], "STOP erreicht: Position sollte zu sein")
        add(alerts, s, "above", t["target"], "ZIEL erreicht")
        warn = t["stop"] - (t["stop"] - t["liq_price_est"]) / 2
        add(alerts, s, "below", warn, "Unter dem Stop! Stop gefüllt? Liquidation naht")
    else:
        add(alerts, s, "above", t["stop"], "STOP erreicht: Position sollte zu sein")
        add(alerts, s, "below", t["target"], "ZIEL erreicht")
        warn = t["stop"] + (t["liq_price_est"] - t["stop"]) / 2
        add(alerts, s, "above", warn, "Über dem Stop! Stop gefüllt? Liquidation naht")
    return alerts


def check(alerts, prices):
    rang = []
    for a in alerts:
        if a["done"] or a["symbol"] not in prices:
            continue
        px = prices[a["symbol"]]
        if (a["op"] == "above" and px >= a["price"]) or (a["op"] == "below" and px <= a["price"]):
            a["done"] = True
            a["hit_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            a["hit_price"] = px
            rang.append(a)
    return rang


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bitunix price alerts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("symbol", nargs="?")
    p.add_argument("op", nargs="?", choices=["above", "below"])
    p.add_argument("price", nargs="?", type=float)
    p.add_argument("--note", default="")
    p.add_argument("--from-ticket", action="store_true")
    sub.add_parser("check")
    sub.add_parser("list")
    sub.add_parser("clear")
    a = ap.parse_args(argv)
    alerts = load()
    if a.cmd == "add":
        if a.from_ticket:
            t = bx.load_json("ticket.json")
            if not t:
                print("Kein Ticket.", file=sys.stderr)
                return 2
            from_ticket(alerts, t)
        elif a.symbol and a.op and a.price is not None:
            add(alerts, a.symbol, a.op, a.price, a.note)
        else:
            print("add SYMBOL above|below PREIS  oder  add --from-ticket", file=sys.stderr)
            return 2
        bx.save_json("alerts.json", alerts)
        print("%d Alarme aktiv" % len([x for x in alerts if not x["done"]]))
        return 0
    if a.cmd == "clear":
        bx.save_json("alerts.json", [x for x in alerts if not x["done"]])
        return 0
    if a.cmd == "list":
        for x in alerts:
            print("%s %-12s %-5s %-12s %s" % ("x" if x["done"] else " ", x["symbol"], x["op"], x["price"], x["note"]))
        return 0
    syms = sorted({x["symbol"] for x in alerts if not x["done"]})
    if not syms:
        print("Keine offenen Alarme.")
        return 0
    try:
        tk = bx.tickers(syms)
    except bx.DataError as e:
        print("Fehler: %s" % e, file=sys.stderr)
        return 2
    rang = check(alerts, {s: v["mark"] for s, v in tk.items()})
    bx.save_json("alerts.json", alerts)
    for x in rang:
        print("ALARM %s %s %s (Mark %s) %s" % (x["symbol"], x["op"], x["price"], x["hit_price"], x["note"]))
    if not rang:
        print("Nichts ausgelöst (%d Alarme offen)." % len([x for x in alerts if not x["done"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
