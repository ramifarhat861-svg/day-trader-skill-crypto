#!/usr/bin/env python3
"""Crypto headlines for the coins you trade, from free RSS feeds.

  python3 news.py BTC ETH RENDER --hours 12
  python3 news.py XAU --hours 24
  python3 news.py --from-ticket

Feeds: CoinDesk and Cointelegraph RSS for crypto, FXStreet for gold, silver,
the dollar and the Fed. Gold moves against the dollar and real yields, so for
XAU the "dollar" and "macro" tags matter as much as the word gold. A coin matches by ticker or name
(BTC/Bitcoin, ETH/Ether/Ethereum, ...). Macro words (Fed, CPI, ETF, SEC,
liquidation, hack, delist) are tagged: they move the whole market at once.
Offline: TRADER_CRYPTO_OFFLINE=<dir> reads <dir>/rss-<name>.xml.
"""
import argparse
import datetime
import email.utils
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

import bitunix as bx

FEEDS = {"coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
         "cointelegraph": "https://cointelegraph.com/rss",
         "fxstreet": "https://www.fxstreet.com/rss/news"}   # gold, silver, the dollar, the Fed
NAMES = {"BTC": ["bitcoin"], "ETH": ["ether", "ethereum"], "SOL": ["solana"], "XRP": ["ripple"],
         "RENDER": ["render network"], "SUI": ["sui network"], "HBAR": ["hedera"], "DOGE": ["dogecoin"],
         "ADA": ["cardano"], "AVAX": ["avalanche"], "LINK": ["chainlink"], "HYPE": ["hyperliquid"],
         "BNB": ["binance coin", "bnb chain"],
         "XAU": ["gold", "xau/usd"], "PAXG": ["gold", "pax gold"], "XAUT": ["gold", "tether gold"],
         "XAG": ["silver", "xag/usd"]}
TAGS = {"macro": r"\b(fed|fomc|cpi|pce|inflation|rate cut|rate hike|powell|jobs report|nonfarm|payrolls|nfp)\b",
        "dollar": r"\b(us dollar|dxy|dollar index|treasury yields?|us yields)\b",
        "etf": r"\betfs?\b", "regulation": r"\b(sec|cftc|lawsuit|regulat\w*|ban)\b",
        "risk": r"\b(hack\w*|exploit\w*|delist\w*|liquidat\w*|depeg\w*|outage)\b"}


def fetch(name, url):
    off = bx.offline_dir()
    if off:
        p = os.path.join(off, "rss-%s.xml" % name)
        with open(p, "rb") as fh:
            return fh.read()
    req = urllib.request.Request(url, headers={"User-Agent": bx.UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def parse(xml_bytes, source):
    items = []
    root = ET.fromstring(xml_bytes)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        try:
            when = email.utils.parsedate_to_datetime(pub) if pub else None
        except (TypeError, ValueError):
            when = None
        items.append({"title": title, "link": link, "at": when, "source": source,
                      "summary": re.sub(r"<[^>]+>", "", it.findtext("description") or "")[:300]})
    return items


def matches(item, coin):
    text = (item["title"] + " " + item["summary"]).lower()
    words = [coin.lower()] + NAMES.get(coin.upper(), [])
    return any(re.search(r"\b%s\b" % re.escape(w), text) for w in words)


def tags(item):
    text = (item["title"] + " " + item["summary"]).lower()
    return [k for k, rx in TAGS.items() if re.search(rx, text)]


def name_feed_ok(item, coins):
    """FXStreet is mostly currencies: keep its items only for gold/silver or macro."""
    if item["source"] != "fxstreet":
        return True
    return any(bx.asset_class(c) == "metals" for c in coins) or not coins


def collect(coins, hours, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    items, errors = [], {}
    for name, url in FEEDS.items():
        try:
            items += parse(fetch(name, url), name)
        except Exception as e:  # one dead feed must not stop the other
            errors[name] = str(e)
    cutoff = now - datetime.timedelta(hours=hours)
    out = []
    for it in items:
        if it["at"] and it["at"] < cutoff:
            continue
        hit = [c for c in coins if matches(it, c)]
        tg = tags(it)
        metal = any(bx.asset_class(c) == "metals" for c in coins)
        relevant_tags = {"macro", "risk"} | ({"dollar"} if metal else set())
        if name_feed_ok(it, coins) and (hit or (not coins) or relevant_tags & set(tg)):
            it = dict(it, coins=hit, tags=tg)
            out.append(it)
    out.sort(key=lambda x: x["at"] or now, reverse=True)
    return out, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description="Crypto headlines")
    ap.add_argument("coins", nargs="*")
    ap.add_argument("--hours", type=int, default=12)
    ap.add_argument("--from-ticket", action="store_true")
    a = ap.parse_args(argv)
    coins = [c.upper().replace("USDT", "") for c in a.coins]
    if a.from_ticket:
        t = bx.load_json("ticket.json") or bx.load_json("plan.json")
        if t:
            coins.append(t["symbol"].replace("USDT", ""))
    tz = bx.zone(bx.load_config().get("timezone", "Europe/Zurich"))
    out, errors = collect(coins, a.hours)
    for it in out[:40]:
        when = it["at"].astimezone(tz).strftime("%d.%m. %H:%M") if it["at"] else "?"
        lab = ",".join(it["coins"] + it["tags"])
        print("%s [%s] %s (%s)" % (when, lab, it["title"], it["source"]))
    if not out:
        print("Keine passenden Schlagzeilen in den letzten %dh." % a.hours)
    for k, e in errors.items():
        print("(Feed %s nicht erreichbar: %s)" % (k, e), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
