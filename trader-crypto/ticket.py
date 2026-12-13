#!/usr/bin/env python3
"""The order ticket, to type into the Bitunix app yourself. Nothing is sent anywhere.

  python3 ticket.py show              # only shows a ticket the guard PASSed, unchanged since
  python3 ticket.py placed            # you placed it: log it and mark it open
  python3 ticket.py closed BTCUSDT    # you closed it: remove it from open.json
  python3 ticket.py open              # list what is marked open
"""
import argparse
import datetime
import sys

import bitunix as bx
import guard


def steps(t):
    side_de = "Kaufen/Long" if t["side"] == "long" else "Verkaufen/Short"
    return [
        "Bitunix > Futures > %s" % t["symbol"],
        "Margin-Modus: %s (Isoliert)" % t["margin_mode"],
        "Hebel: %dx" % t["leverage"],
        "Ordertyp: Limit %s (oder Markt, wenn der Kurs dort ist)" % t["entry"],
        "Menge: %s %s (Positionswert ca. %.2f USDT, Marge ca. %.2f USDT)"
        % (t["qty"], t["symbol"].replace("USDT", ""), t["notional_usdt"], t["margin_usdt"]),
        "TP/SL aktivieren: Take-Profit %s, Stop-Loss %s (Auslöser: Mark-Preis)" % (t["target"], t["stop"]),
        "Prüfen: Liquidationspreis im Formular weiter weg als ca. %s" % t["liq_price_est"],
        "Button: %s" % side_de,
    ]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bitunix order ticket (manual entry)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    sub.add_parser("placed")
    c = sub.add_parser("closed")
    c.add_argument("symbol")
    sub.add_parser("open")
    a = ap.parse_args(argv)
    open_pos = bx.load_json("open.json", []) or []

    if a.cmd == "open":
        if not open_pos:
            print("Keine offenen Positionen markiert.")
        for o in open_pos:
            print("%s %s seit %s" % (o["side"].upper(), o["symbol"], o.get("since")))
        return 0
    if a.cmd == "closed":
        sym = bx.norm_symbol(a.symbol)
        rest = [o for o in open_pos if o["symbol"] != sym]
        bx.save_json("open.json", rest)
        print("%s aus open.json entfernt. Tipp: positions.json aktualisieren, damit der Guard den Ausgang kennt." % sym)
        return 0

    t = bx.load_json("ticket.json")
    g = bx.load_json("guard.json")
    if not t:
        print("Kein Ticket (size.py --write).", file=sys.stderr)
        return 2
    if not g or g.get("verdict") != "PASS" or g.get("fingerprint") != guard.fingerprint(t):
        print("NICHT BEREIT: das Ticket hat den Guard nicht bestanden oder wurde danach geändert. guard.py laufen lassen.")
        if g and g.get("blocks"):
            for b in g["blocks"]:
                print("  x %s" % b)
        return 1
    if a.cmd == "show":
        print("BEREIT, Verlust am Stop max. %.2f USDT, Gewinn am Ziel ca. %.2f USDT" % (t["max_loss_usdt"], t["gain_at_target_usdt"]))
        for i, s in enumerate(steps(t), 1):
            print(" %d. %s" % (i, s))
        print("Der Trade gilt erst, wenn DU ihn in Bitunix abschickst. Claude platziert keine Orders.")
        return 0
    # placed
    now = datetime.datetime.now(bx.zone(bx.load_config().get("timezone", "Europe/Zurich")))
    log = bx.load_json("log.json", []) or []
    log.append({"date": now.strftime("%Y-%m-%d"), "at": now.isoformat(timespec="minutes"),
                "symbol": t["symbol"], "side": t["side"], "qty": t["qty"], "leverage": t["leverage"],
                "max_loss": t["max_loss_usdt"]})
    bx.save_json("log.json", log)
    open_pos.append({"symbol": t["symbol"], "side": t["side"], "since": now.isoformat(timespec="minutes"), "stop": t["stop"], "target": t["target"]})
    bx.save_json("open.json", open_pos)
    print("Notiert: %s %s offen. Alarme: alerts.py add --from-ticket" % (t["side"].upper(), t["symbol"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
