"""trader-crypto: Bitunix futures, offline on fixtures (synthetic candles, synthetic positions)."""
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import ROOT, FIX

CRYPTO = os.path.join(ROOT, "trader-crypto")
if CRYPTO not in sys.path:
    sys.path.insert(0, CRYPTO)
OFF = os.path.join(FIX, "trader-crypto")
os.environ["TRADER_CRYPTO_OFFLINE"] = OFF

import bitunix as bx  # noqa: E402
import plan as pl  # noqa: E402
import size as sz  # noqa: E402
import replay as rp  # noqa: E402
import journal as jr  # noqa: E402
import guard as gd  # noqa: E402
import scan as sc  # noqa: E402
import alerts as al  # noqa: E402
import news as nw  # noqa: E402

CFG = bx.load_config(os.path.join(OFF, "does-not-exist.json"))
TZ = bx.zone("Europe/Zurich")


def quiet(fn, *a, **k):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a, **k)
    return rc, out.getvalue(), err.getvalue()


def plan_dict(side="long", entry=100.0, stop=98.0, target=104.0, sym="BTCUSDT"):
    return {"symbol": sym, "side": side, "entry": entry, "stop": stop, "target": target,
            "reward_risk": abs(target - entry) / abs(entry - stop), "interval": "15m", "horizon_hours": 24}


class Data(unittest.TestCase):
    def test_klines_oldest_first_and_trimmed(self):
        b = bx.klines("btc", "15m", 300)
        self.assertEqual(len(b), 300)
        self.assertTrue(all(b[i]["t"] < b[i + 1]["t"] for i in range(len(b) - 1)))

    def test_tickers_and_symbol_names(self):
        self.assertEqual(bx.norm_symbol("eth/usdt"), "ETHUSDT")
        self.assertEqual(bx.norm_symbol("RENDER/USDT:USDT"), "RENDERUSDT")
        t = bx.tickers(["BTC"])
        self.assertEqual(list(t), ["BTCUSDT"])
        self.assertAlmostEqual(t["BTCUSDT"]["change_pct"], 1.28, places=2)

    def test_indicators(self):
        self.assertIsNone(bx.rsi([1, 2, 3]))
        self.assertEqual(bx.rsi(list(range(1, 40))), 100.0)
        self.assertGreater(bx.atr(bx.klines("BTCUSDT", "15m", 100)), 0)


class Plan(unittest.TestCase):
    def test_long_swing_stop_below_entry_and_2R_default(self):
        p = pl.make_plan(bx.klines("BTCUSDT", "15m", 120), "long", cfg=CFG, symbol="BTCUSDT")
        self.assertLess(p["stop"], p["entry"])
        self.assertAlmostEqual(p["reward_risk"], 2.0, places=2)

    def test_short_atr_stop_above_entry(self):
        p = pl.make_plan(bx.klines("ETHUSDT", "15m", 120), "short", stop="atr", cfg=CFG, symbol="ETHUSDT")
        self.assertGreater(p["stop"], p["entry"])
        self.assertLess(p["target"], p["entry"])

    def test_wrong_side_stop_refused(self):
        bars = bx.klines("BTCUSDT", "15m", 120)
        with self.assertRaises(pl.PlanError):
            pl.make_plan(bars, "long", entry=100, stop="101", cfg=CFG)
        with self.assertRaises(pl.PlanError):
            pl.make_plan(bars, "short", entry=100, stop="99", cfg=CFG)

    def test_tight_stop_and_low_rr_warn(self):
        bars = bx.klines("BTCUSDT", "15m", 120)
        p = pl.make_plan(bars, "long", entry=100, stop="0.2%", target="1R", cfg=CFG)
        self.assertEqual(len(p["warnings"]), 2)


class Size(unittest.TestCase):
    def test_risk_is_one_percent_including_fees(self):
        t = sz.size(plan_dict(), CFG, account=1000)
        self.assertLessEqual(t["max_loss_usdt"], 10.0)
        self.assertGreater(t["max_loss_usdt"], 9.5)

    def test_leverage_keeps_liquidation_far_behind_the_stop(self):
        t = sz.size(plan_dict(), CFG, account=1000)
        self.assertLessEqual(t["leverage"], CFG["max_leverage"])
        self.assertGreaterEqual(t["liq_distance_pct"], CFG["liq_buffer_x"] * t["stop_distance_pct"])
        self.assertLess(t["liq_price_est"], t["stop"])

    def test_short_liquidation_above(self):
        t = sz.size(plan_dict("short", 100, 102, 96), CFG, account=1000)
        self.assertGreater(t["liq_price_est"], t["stop"])

    def test_margin_cap_shrinks_position(self):
        # a 0.5% stop wants a 2000 USDT position; 30% of 1000 at max leverage still fits, at 1x it would not
        cfg = dict(CFG, max_leverage=2)
        t = sz.size(plan_dict(entry=100, stop=99.5, target=101), cfg, account=1000)
        self.assertLessEqual(t["margin_usdt"], 300.01)
        self.assertTrue(t["notes"])

    def test_liquidation_formula(self):
        self.assertAlmostEqual(sz.liq_price(100, "long", 10, 0.5), 90.5)
        self.assertAlmostEqual(sz.liq_price(100, "short", 10, 0.5), 109.5)


class Replay(unittest.TestCase):
    def test_seeded_and_complete(self):
        bars = bx.klines("BTCUSDT", "15m", 1000)
        p = pl.make_plan(bars, "long", cfg=CFG, symbol="BTCUSDT")
        a = rp.run(p, bars, 2000, 3)
        b = rp.run(p, bars, 2000, 3)
        self.assertEqual(a, b)
        self.assertAlmostEqual(sum(a["monte_carlo_pct"].values()), 100.0, places=0)
        self.assertEqual(a["breakeven_win_rate_pct"], 33.3)

    def test_both_touched_counts_as_stop(self):
        k, _ = rp.outcome(iter([(1.05, 0.95, 1.0)]), "long", 0.97, 1.03)
        self.assertEqual(k, "stop")
        k, _ = rp.outcome(iter([(1.05, 0.95, 1.0)]), "short", 1.03, 0.97)
        self.assertEqual(k, "stop")


class Journal(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(OFF, "positions.json")) as fh:
            self.ps = jr.normalize(json.load(fh))

    def test_normalize_bitunix_rows(self):
        self.assertEqual(len(self.ps), 8)
        self.assertEqual(self.ps[0]["side"], "short")          # side 1
        self.assertEqual(self.ps[2]["side"], "long")           # side 2
        self.assertTrue(self.ps[3]["liquidated"])
        self.assertFalse(self.ps[0]["liquidated"])             # liqAmount NaN
        self.assertEqual(self.ps[0]["duration_s"], 4 * 3600)   # computed when Bitunix sends 0

    def test_review_finds_the_habits(self):
        r = jr.review(self.ps)
        self.assertEqual(r["total"]["pnl"], -960.0)
        self.assertEqual(r["liquidations"]["n"], 2)
        names = " ".join(h["habit"] for h in r["habits"])
        for word in ("Liquidationen", "Revenge", "gleiche Richtung", "Zeitfenster"):
            self.assertIn(word, names)
        self.assertEqual(r["streak"], {"kind": "loss", "n": 2})
        self.assertEqual(r["revenge"]["n"], 1)

    def test_plain_rows_work_too(self):
        ps = jr.normalize([{"symbol": "BTCUSDT", "side": "long", "opened": "2026-12-01T10:00:00Z",
                            "closed": "2026-12-01T12:00:00Z", "pnl": 5}])
        self.assertEqual(ps[0]["duration_s"], 7200)


class Guard(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(OFF, "positions.json")) as fh:
            self.ps = jr.normalize(json.load(fh))
        self.t = sz.size(plan_dict(), CFG, account=1000)

    def at(self, text):
        return gd.parse_now(text, TZ)

    def test_pass_on_a_clean_morning(self):
        r = gd.check(self.t, CFG, self.ps, [], [], self.at("2026-12-14 09:00"), 9e8)
        self.assertEqual(r["verdict"], "PASS", r["blocks"])

    def test_streak_and_cooldown_block(self):
        r = gd.check(self.t, CFG, self.ps, [], [], self.at("2026-12-13 10:00"), 9e8)
        self.assertEqual(r["verdict"], "BLOCK")
        text = " ".join(r["blocks"])
        self.assertIn("Verluste in Folge", text)
        self.assertIn("Revenge", text)

    def test_blocked_hours(self):
        r = gd.check(self.t, CFG, self.ps, [], [], self.at("2026-12-14 14:30"), 9e8)
        self.assertFalse(any("Gesperrte Zeit" in b for b in r["blocks"]))       # crypto: no time block by default
        r = gd.check(self.t, dict(CFG, blocked_hours=["12:00-18:00"]), self.ps, [], [], self.at("2026-12-14 14:30"), 9e8)
        self.assertTrue(any("Gesperrte Zeit" in b for b in r["blocks"]))

    def test_same_side_and_duplicate(self):
        r = gd.check(self.t, CFG, self.ps, [{"symbol": "BTCUSDT", "side": "long"}], [], self.at("2026-12-14 09:00"), 9e8)
        text = " ".join(r["blocks"])
        self.assertIn("offene Position", text)
        self.assertIn("gleiche Richtung", text)
        self.assertIn("nicht nachkaufen".lower(), text.lower())

    def test_no_stop_high_leverage_low_rr_thin_market(self):
        t = dict(self.t, stop=None, leverage=25, reward_risk=1.0)
        r = gd.check(t, CFG, self.ps, [], [], self.at("2026-12-14 09:00"), 1000)
        text = " ".join(r["blocks"])
        for w in ("Kein Stop", "Hebel", "Chance-Risiko", "Umsatz"):
            self.assertIn(w, text)

    def test_liquidation_too_close(self):
        t = dict(self.t, liq_distance_pct=self.t["stop_distance_pct"] * 1.2)
        r = gd.check(t, CFG, self.ps, [], [], self.at("2026-12-14 09:00"), 9e8)
        self.assertTrue(any("Liquidation" in b for b in r["blocks"]))

    def test_daily_loss_limit(self):
        ps = self.ps + jr.normalize([{"symbol": "ETHUSDT", "side": "short", "opened": "2026-12-14T06:00:00Z",
                                      "closed": "2026-12-14T07:00:00Z", "pnl": 25}])
        loss = jr.normalize([{"symbol": "ETHUSDT", "side": "short", "opened": "2026-12-14T06:00:00Z",
                              "closed": "2026-12-14T06:30:00Z", "pnl": -25}])
        r = gd.check(self.t, CFG, sorted(self.ps + loss + ps[-1:], key=lambda p: p["closed"]), [], [],
                     self.at("2026-12-14 11:00"), 9e8)
        self.assertEqual(r["verdict"], "PASS", r["blocks"])   # 25 lost, 25 won, 10 at risk < 30
        r = gd.check(self.t, CFG, sorted(self.ps + loss, key=lambda p: p["closed"]), [], [],
                     self.at("2026-12-14 11:00"), 9e8)
        self.assertTrue(any("Tageslimit" in b for b in r["blocks"]))   # 25 + 10 > 30

    def test_overnight_window(self):
        now = self.at("2026-12-14 23:30")
        self.assertTrue(gd.in_window(now, "22:00-02:00"))
        self.assertFalse(gd.in_window(now, "12:00-18:00"))


class Workflow(unittest.TestCase):
    """plan -> size -> guard -> ticket through the CLIs, in a temp project folder."""

    def setUp(self):
        self.old = os.getcwd()
        self.dir = tempfile.mkdtemp()
        os.chdir(self.dir)
        os.makedirs("trader/crypto")

    def tearDown(self):
        os.chdir(self.old)
        shutil.rmtree(self.dir)

    def test_chain(self):
        import ticket as tk
        self.assertEqual(quiet(pl.main, ["BTCUSDT", "--side", "long", "--write"])[0], 0)
        self.assertEqual(quiet(rp.main, ["--runs", "500", "--write"])[0], 0)
        self.assertEqual(quiet(sz.main, ["--write"])[0], 0)
        rc, out, _ = quiet(tk.main, ["show"])
        self.assertEqual(rc, 1)
        self.assertIn("NICHT BEREIT", out)
        self.assertEqual(quiet(gd.main, ["--now", "2026-12-14 09:00"])[0], 0)
        rc, out, _ = quiet(tk.main, ["show"])
        self.assertEqual(rc, 0)
        self.assertIn("Stop-Loss", out)
        # a changed ticket is no longer ready
        t = bx.load_json("ticket.json")
        t["leverage"] += 1
        bx.save_json("ticket.json", t)
        self.assertEqual(quiet(tk.main, ["show"])[0], 1)

    def test_alerts_from_ticket(self):
        quiet(pl.main, ["BTCUSDT", "--side", "long", "--write"])
        quiet(sz.main, ["--write"])
        self.assertEqual(quiet(al.main, ["add", "--from-ticket"])[0], 0)
        self.assertEqual(len(al.load()), 3)
        rang = al.check(al.load(), {"BTCUSDT": 1.0})
        self.assertEqual(len(rang), 2)   # below the stop and below the liquidation warning


class Scanner(unittest.TestCase):
    def test_breakout_found(self):
        hits, errors = sc.scan(["BTCUSDT"], "1h", 48)
        self.assertFalse(errors)
        self.assertIn(("BTCUSDT", "breakout", "long"), [(h["symbol"], h["setup"], h["side"]) for h in hits])

    def test_missing_symbol_is_reported(self):
        hits, errors = sc.scan(["NOPEUSDT"], "1h", 48)
        self.assertIn("NOPEUSDT", errors)


class News(unittest.TestCase):
    def test_coins_and_tags(self):
        now = datetime.datetime(2026, 12, 13, 8, 0, tzinfo=datetime.timezone.utc)
        out, errors = nw.collect(["BTC", "RENDER"], 12, now)
        self.assertFalse(errors)
        titles = [i["title"] for i in out]
        self.assertIn("Bitcoin climbs as traders price in Fed rate cut", titles)
        self.assertIn("Render Network token slides after unlock", titles)
        self.assertIn("Exchange hack drains hot wallet", titles)        # risk tag, any coin
        self.assertNotIn("NFT art sale breaks record", titles)
        self.assertNotIn("Old story about Ether", titles)                # older than 12h
        self.assertNotIn("Gold heads for weekly loss amid hawkish Fed outlook", titles)  # FX feed: metals only

    def test_gold_news_reads_the_fx_feed(self):
        now = datetime.datetime(2026, 12, 13, 8, 0, tzinfo=datetime.timezone.utc)
        out, _ = nw.collect(["XAU"], 12, now)
        titles = [i["title"] for i in out]
        self.assertIn("Gold heads for weekly loss amid hawkish Fed outlook", titles)
        self.assertIn("US Dollar rally takes a breather", titles)       # the dollar moves gold
        self.assertNotIn("Euro eyes seventh weekly loss", titles)


if __name__ == "__main__":
    unittest.main()


class Gold(unittest.TestCase):
    """XAU/XAG: the metals profile, the real market's hours, the weekend gap."""

    def utc(self, text):
        return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc)

    def test_asset_classes(self):
        self.assertEqual(bx.asset_class("xau"), "metals")
        self.assertEqual(bx.asset_class("PAXG/USDT"), "metals")
        self.assertEqual(bx.asset_class("BTCUSDT"), "crypto")
        r = bx.rules_for(CFG, "XAUUSDT")
        self.assertEqual(r["min_stop_pct"], 0.15)
        self.assertEqual(r["blocked_hours"], ["14:15-15:15"])
        self.assertEqual(bx.rules_for(CFG, "BTCUSDT")["blocked_hours"], [])

    def test_market_hours_new_york(self):
        self.assertFalse(bx.market_open("XAUUSDT", self.utc("2026-12-12T12:00")))   # Saturday
        self.assertFalse(bx.market_open("XAUUSDT", self.utc("2026-12-13T22:00")))   # Sunday before 18:00 NY
        self.assertTrue(bx.market_open("XAUUSDT", self.utc("2026-12-13T23:30")))    # Sunday evening open
        self.assertFalse(bx.market_open("XAUUSDT", self.utc("2026-12-14T22:30")))   # daily break
        self.assertFalse(bx.market_open("XAUUSDT", self.utc("2026-12-11T22:30")))   # Friday after 17:00 NY
        self.assertTrue(bx.market_open("PAXGUSDT", self.utc("2026-12-12T12:00")))   # token trades 24/7
        self.assertTrue(bx.market_open("BTCUSDT", self.utc("2026-12-12T12:00")))
        self.assertTrue(bx.market_open("XAUUSDT", self.utc("2026-07-10T20:30")))    # summer: 16:30 EDT

    def test_session_bars_drop_the_weekend(self):
        raw = bx.klines("XAUUSDT", "1h", 1000)
        kept = bx.session_bars("XAUUSDT", raw)
        self.assertLess(len(kept), len(raw))
        self.assertTrue(all(bx.market_open("XAUUSDT", datetime.datetime.fromtimestamp(b["t"] / 1000, datetime.timezone.utc))
                            for b in kept))
        self.assertEqual(bx.session_bars("BTCUSDT", raw), raw)

    def test_plan_and_size_for_gold(self):
        bars = bx.session_bars("XAUUSDT", bx.klines("XAUUSDT", "15m", 300))
        p = pl.make_plan(bars, "short", stop="atr", cfg=CFG, symbol="XAUUSDT")
        self.assertEqual(p["asset_class"], "metals")
        self.assertGreater(p["stop"], p["entry"])
        t = sz.size(p, CFG, account=1000)
        self.assertLessEqual(t["leverage"], 20)
        self.assertGreaterEqual(t["liq_distance_pct"], 2 * t["stop_distance_pct"])
        self.assertLessEqual(t["max_loss_usdt"], 10.0)

    def test_guard_gold_hours(self):
        t = sz.size(plan_dict(entry=3700, stop=3690, target=3720, sym="XAUUSDT"), CFG, account=1000)
        at = lambda s: gd.parse_now(s, TZ)
        ok = gd.check(t, CFG, [], [], [], at("2026-12-14 10:00"), 4e6)            # Monday morning Zurich
        self.assertEqual(ok["verdict"], "PASS", ok["blocks"])
        self.assertEqual(ok["asset_class"], "metals")
        wk = gd.check(t, CFG, [], [], [], at("2026-12-12 15:00"), 4e6)            # Saturday
        self.assertTrue(any("geschlossen" in b for b in wk["blocks"]))
        fri = gd.check(t, CFG, [], [], [], at("2026-12-18 21:00"), 4e6)           # 2h before the close
        self.assertTrue(any("Wochenend-Schluss" in b for b in fri["blocks"]))
        cpi = gd.check(t, CFG, [], [], [], at("2026-12-15 14:30"), 4e6)           # US data window
        self.assertTrue(any("US-Wirtschaftsdaten" in b for b in cpi["blocks"]))
        afternoon = gd.check(t, CFG, [], [], [], at("2026-12-15 16:00"), 4e6)     # crypto's block does not apply
        self.assertEqual(afternoon["verdict"], "PASS", afternoon["blocks"])
        thin = gd.check(t, CFG, [], [], [], at("2026-12-14 10:00"), 5e5)
        self.assertTrue(any("Umsatz" in b for b in thin["blocks"]))

    def test_horizon_over_the_weekend_warns(self):
        t = sz.size(dict(plan_dict(entry=3700, stop=3690, target=3720, sym="XAUUSDT"), horizon_hours=48), CFG, account=1000)
        r = gd.check(t, CFG, [], [], [], gd.parse_now("2026-12-17 10:00", TZ), 4e6)  # Thursday
        self.assertTrue(any("Wochenend" in w for w in r["warnings"]))

    def test_same_side_counts_per_asset_class(self):
        t = sz.size(plan_dict(entry=3700, stop=3690, target=3720, sym="XAUUSDT"), dict(CFG, max_open_positions=2), account=1000)
        r = gd.check(t, dict(CFG, max_open_positions=2), [], [{"symbol": "BTCUSDT", "side": "long"}], [],
                     gd.parse_now("2026-12-14 10:00", TZ), 4e6)
        self.assertEqual(r["verdict"], "PASS", r["blocks"])   # a BTC long does not stack with a gold long

    def test_scanner_metals_only(self):
        hits, errors = sc.scan(["XAUUSDT"], "1h", 48)
        self.assertFalse(errors)

    def test_replay_on_session_candles(self):
        bars = bx.session_bars("XAUUSDT", bx.klines("XAUUSDT", "15m", 1000))
        p = pl.make_plan(bars, "long", cfg=CFG, symbol="XAUUSDT")
        r = rp.run(p, bars, 1000, 5)
        self.assertAlmostEqual(sum(r["monte_carlo_pct"].values()), 100.0, places=0)


class BrowserScan(unittest.TestCase):
    """browser_scan.js (for scheduled checks through Chrome) must agree with scan.py and size.py."""

    def setUp(self):
        import shutil as sh
        self.node = sh.which("node")
        if not self.node:
            self.skipTest("node not installed")

    def run_js(self, opts):
        import subprocess
        js = ("const zlib=require('zlib'),fs=require('fs');"
              "const {traderScan}=require(%r);const F=%r;const bars={};"
              "for(const s of ['BTCUSDT','ETHUSDT','RENDERUSDT','XAUUSDT'])"
              "bars[s]=JSON.parse(zlib.gunzipSync(fs.readFileSync(F+'/kline-'+s+'-1h.json.gz'))).data;"
              "const tickers=JSON.parse(fs.readFileSync(F+'/tickers.json')).data;"
              "traderScan(Object.assign({bars,tickers},%s)).then(r=>console.log(JSON.stringify(r)));"
              % (os.path.join(CRYPTO, "browser_scan.js"), OFF, json.dumps(opts)))
        out = subprocess.run([self.node, "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_same_setups_as_python(self):
        r = self.run_js({"freshOnly": False, "now": "2026-12-14T09:00:00Z"})
        js = sorted((h["symbol"], h["setup"], h["side"]) for h in r["hits"])
        py, _ = sc.scan(["BTCUSDT", "ETHUSDT", "RENDERUSDT", "XAUUSDT"], "1h", 48)
        self.assertEqual(js, sorted((h["symbol"], h["setup"], h["side"]) for h in py if h["setup"] != "stretched"))

    def test_same_size_as_python(self):
        r = self.run_js({"freshOnly": False, "now": "2026-12-14T09:00:00Z"})
        for h in r["hits"]:
            t = sz.size({"symbol": h["symbol"], "side": h["side"], "entry": h["entry"], "stop": h["stop"],
                         "target": h["target"], "reward_risk": 2}, CFG, account=1000)
            self.assertEqual((h["qty"], h["leverage"]), (t["qty"], t["leverage"]), h["symbol"])
            self.assertAlmostEqual(h["max_loss_usdt"], t["max_loss_usdt"], places=1)

    def test_fresh_only_and_time_rules(self):
        r = self.run_js({"now": "2026-12-14T09:00:00Z"})
        self.assertNotIn("RENDERUSDT", [h["symbol"] for h in r["hits"]])   # pullback already there an hour ago
        r = self.run_js({"freshOnly": False, "now": "2026-12-14T13:00:00Z"})  # 14:00 Zurich
        self.assertTrue(all(h["allowed_now"] for h in r["hits"] if h["asset_class"] == "crypto"))   # no block
        r = self.run_js({"freshOnly": False, "now": "2026-12-14T13:00:00Z", "cryptoBlocked": ["12:00-18:00"]})
        self.assertTrue(all(not h["allowed_now"] for h in r["hits"] if h["asset_class"] == "crypto"))


class Watch(unittest.TestCase):
    """watch.py: the cloud watcher behind the phone notifications."""

    def setUp(self):
        import watch as wt
        self.wt = wt
        self.syms = ["BTCUSDT", "ETHUSDT", "RENDERUSDT", "XAUUSDT"]

    def utc(self, text):
        return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc)

    def test_same_hits_and_sizes_as_the_tools(self):
        r = self.wt.watch(self.syms, CFG, now=self.utc("2026-12-14T09:00"), fresh_only=False)
        self.assertEqual(sorted((h["symbol"], h["setup"], h["side"]) for h in r["hits"]),
                         [("BTCUSDT", "breakout", "long"), ("ETHUSDT", "pullback", "short"),
                          ("RENDERUSDT", "pullback", "long")])
        for h in r["hits"]:
            self.assertLessEqual(h["max_loss"], 10.0)
            self.assertTrue(h["allowed_now"], h)

    def test_fresh_only_drops_old_setups(self):
        r = self.wt.watch(self.syms, CFG, now=self.utc("2026-12-14T09:00"))
        self.assertNotIn("RENDERUSDT", [h["symbol"] for h in r["hits"]])

    def test_gold_closed_and_message(self):
        r = self.wt.watch(["XAUUSDT"], CFG, now=self.utc("2026-12-12T12:00"), fresh_only=False)
        self.assertTrue(all(not h["allowed_now"] for h in r["hits"]))
        self.assertEqual(self.wt.message(r), (None, None))
        r = self.wt.watch(self.syms, CFG, now=self.utc("2026-12-14T09:00"), fresh_only=False)
        title, body = self.wt.message(r)
        self.assertTrue(title.startswith("Einstieg: "))
        self.assertIn("Risiko 10 USDT", body)
        self.assertIn("Keine Anlageberatung", body)

    def test_ntfy_request_shape(self):
        sent = {}

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout=0):
            sent["url"], sent["body"], sent["title"] = req.full_url, req.data.decode(), req.get_header("Title")
            return Resp()

        orig = self.wt.urllib.request.urlopen
        self.wt.urllib.request.urlopen = fake
        try:
            self.assertEqual(self.wt.send_ntfy("abc-topic", "Einstieg: BTC LONG", "x"), 200)
        finally:
            self.wt.urllib.request.urlopen = orig
        self.assertEqual(sent["url"], "https://ntfy.sh/abc-topic")
        self.assertEqual(sent["title"], "Einstieg: BTC LONG")


class Track(unittest.TestCase):
    """track.py: every signal is recorded, settled like the plan, reviewed every 15."""

    def setUp(self):
        import track as tr
        self.tr = tr
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def bar(self, h, l, c=None, t=0):
        return {"t": t, "o": c or h, "h": h, "l": l, "c": c or (h + l) / 2, "v": 1}

    def test_outcomes(self):
        o = self.tr.outcome
        self.assertEqual(o("long", 100, 98, 104, [self.bar(101, 99), self.bar(105, 100)], 24)[0], "target")
        self.assertEqual(o("long", 100, 98, 104, [self.bar(105, 97)], 24)[0], "stop")        # both: stop
        self.assertEqual(o("short", 100, 102, 96, [self.bar(101, 95)], 24)[0], "target")
        t = o("long", 100, 98, 104, [self.bar(101, 99, 101)] * 3, 3)
        self.assertEqual(t[0], "time")
        self.assertAlmostEqual(t[2], 0.5 - 0.0006 * 2 * 100 / 2, places=3)
        self.assertIsNone(o("long", 100, 98, 104, [self.bar(101, 99)], 24))                  # still open
        self.assertLess(o("long", 100, 98, 104, [self.bar(105, 100)], 24)[2], 2.0)          # fees cost R

    def test_record_dedupes_and_skips_blocked(self):
        st = {"signals": [], "reviews": 0}
        h = {"symbol": "BTCUSDT", "setup": "pullback", "side": "long", "entry": 100, "stop": 98, "target": 104,
             "bar_t": 1, "allowed_now": True}
        self.assertEqual(self.tr.record(st, [h, dict(h), dict(h, symbol="ETHUSDT", allowed_now=False)], "now"), 1)
        self.assertEqual(self.tr.record(st, [h], "later"), 0)

    def test_settle_and_review_every_15(self):
        st = {"signals": [], "reviews": 0}
        hits = [{"symbol": "BTCUSDT", "setup": "pullback", "side": "long" if i % 3 else "short", "entry": 100,
                 "stop": 98 if i % 3 else 102, "target": 104 if i % 3 else 96, "bar_t": i, "allowed_now": True}
                for i in range(16)]
        self.tr.record(st, hits, "now")
        fake = [self.bar(105, 99.5, t=100)]                     # longs hit target, shorts hit their stop
        self.assertEqual(self.tr.settle(st, fetch=lambda s, iv: fake), 16)
        rv = self.tr.maybe_review(st, base=self.dir)
        self.assertIsNotNone(rv)
        self.assertTrue(rv[0].startswith("Auswertung 1:"))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "review-1.md")))
        self.assertIsNone(self.tr.maybe_review(st, base=self.dir))   # next one at 30
        self.tr.save(st, self.dir)
        self.assertEqual(self.tr.load(self.dir)["reviews"], 1)

    def test_suggestions_flag_losers(self):
        sig = [{"setup": "pullback", "side": "long", "symbol": "RENDERUSDT", "status": "stop", "r": -1.05}] * 6 + \
              [{"setup": "breakout", "side": "long", "symbol": "BTCUSDT", "status": "target", "r": 1.9}] * 6
        text = " ".join(self.tr.suggestions(sig))
        self.assertIn("RENDERUSDT", text)
        self.assertIn("Abschalten", text)
        self.assertIn("beibehalten", text)


class Backtest(unittest.TestCase):
    def test_runs_walk_forward_on_fixtures(self):
        import backtest as bt
        sig, errors = bt.run(["BTCUSDT", "XAUUSDT"], CFG, bars_n=1000)
        self.assertFalse(errors)
        self.assertGreater(len(sig), 10)
        self.assertTrue(all(s["status"] in ("target", "stop", "time") for s in sig))
        self.assertLessEqual(len(bt.one_at_a_time(sig, 3600000)), len(sig))
        text = bt.report(sig, "1h", 0.5)
        self.assertIn("Eine Position gleichzeitig", text)
        self.assertEqual(bt.max_drawdown([1, -1, -1, 2, -3]), -3.0)


class Ampel(unittest.TestCase):
    """quality.py: green / orange / red from trend, market and stop room."""

    def setUp(self):
        import quality as ql
        self.ql = ql

    def trend_bars(self, up=True, n=200, noise=0.0):
        out, px = [], 100.0
        for i in range(n):
            px *= 1.002 if up else 0.998
            out.append({"t": i, "o": px, "h": px * (1 + 0.003 + noise), "l": px * (1 - 0.003 - noise), "c": px, "v": 1})
        return out

    def test_green_with_trend_market_and_room(self):
        up = self.trend_bars(True)
        e = up[-1]["c"]
        g = self.ql.grade("ETHUSDT", "long", up, e, e * 0.97, btc_bars=self.trend_bars(True))
        self.assertEqual((g["color"], g["score"]), ("green", 3))
        self.assertEqual(self.ql.why_not(g["checks"]), "")

    def test_red_against_trend_and_tight_stop(self):
        up = self.trend_bars(True)
        e = up[-1]["c"]
        g = self.ql.grade("ETHUSDT", "short", up, e, e * 1.0005, btc_bars=self.trend_bars(True))
        self.assertEqual(g["color"], "red")
        self.assertIn("gegen den Trend", self.ql.why_not(g["checks"]))
        self.assertIn("Stop sehr eng", self.ql.why_not(g["checks"]))

    def test_orange_when_btc_disagrees(self):
        up = self.trend_bars(True)
        e = up[-1]["c"]
        g = self.ql.grade("SOLUSDT", "long", up, e, e * 0.97, btc_bars=self.trend_bars(False))
        self.assertEqual(g["color"], "orange")
        self.assertEqual(self.ql.why_not(g["checks"]), "BTC/Markt dagegen")

    def test_gold_uses_its_own_slope(self):
        up = self.trend_bars(True)
        e = up[-1]["c"]
        g = self.ql.grade("XAUUSDT", "long", up, e, e * 0.97, btc_bars=self.trend_bars(False))
        self.assertTrue(g["checks"]["btc"])

    def test_message_puts_green_first_and_explains(self):
        import watch as wt
        hits = [{"symbol": "ETHUSDT", "side": "short", "setup": "pullback", "entry": 1, "stop": 1.1, "target": 0.8,
                 "qty": 1, "leverage": 2, "max_loss": 5, "allowed_now": True, "color": "red",
                 "dot": self.ql.DOTS["red"], "against": "gegen den Trend, Stop sehr eng"},
                {"symbol": "BTCUSDT", "side": "long", "setup": "pullback", "entry": 1, "stop": 0.9, "target": 1.2,
                 "qty": 1, "leverage": 2, "max_loss": 5, "allowed_now": True, "color": "green",
                 "dot": self.ql.DOTS["green"], "against": ""}]
        title, body = wt.message({"hits": hits})
        self.assertTrue(body.startswith(self.ql.DOTS["green"] + " BTC LONG"))
        self.assertIn("dagegen: gegen den Trend", body)
        self.assertIn("Nur Grün traden", body)

    def test_backtest_reports_colours(self):
        import backtest as bt
        sig, _ = bt.run(["BTCUSDT", "ETHUSDT"], CFG, bars_n=1000)
        self.assertTrue({s["color"] for s in sig} <= {"green", "orange", "red"})
        self.assertIn("Nach Ampel", bt.report(sig, "1h", 0.5))


class MultiTimeframe(unittest.TestCase):
    def test_15m_entries_with_1h_trend_filter(self):
        import backtest as bt
        all_sig, _ = bt.run(["BTCUSDT"], CFG, bars_n=1000, interval="15m")
        f_sig, errors = bt.run(["BTCUSDT"], CFG, bars_n=1000, interval="15m", htf="1h")
        self.assertFalse(errors)
        self.assertLess(len(f_sig), len(all_sig))          # the filter removes trades against the 1h trend
        self.assertTrue({s["t"] for s in f_sig} <= {s["t"] for s in all_sig})
