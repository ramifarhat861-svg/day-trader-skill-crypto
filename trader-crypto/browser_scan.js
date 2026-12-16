// trader-crypto browser scanner: the same setups as scan.py, run inside a browser
// tab (Claude in Chrome) when the shell cannot reach Bitunix. Public market data
// only. Returns a small JSON: setups that are allowed RIGHT NOW by the time rules,
// with a planned entry, swing stop and 2R target.
//
// Use (Claude in Chrome, javascript tool):
//   1. open https://fapi.bitunix.com/api/v1/futures/market/tickers?symbols=BTCUSDT
//      (same origin, so fetch works without CORS trouble)
//   2. run this whole file once: it defines window.traderScan
//   3. run: JSON.stringify(await window.traderScan({topAlts: 10}))
// Options (all optional):
//   symbols   ["BTCUSDT","ETHUSDT","XAUUSDT","RENDERUSDT"]   always scanned
//   alts      established altcoins, scanned if Bitunix lists them (default MAJORS)
//   topAlts   0             plus the N biggest other USDT perps by 24h volume (often pump coins)
//   account   1000          USDT, to size each hit: 1% risk, leverage by liquidation (as size.py)
//   cryptoBlocked []        Zurich time windows with no crypto entries, e.g. ["12:00-18:00"]
//   interval  "1h"
//   lookback  48
//   minVol    20000000      crypto 24h volume floor (metals: 1000000)
//   now       ISO time      pin the clock (tests)
//   bars      {SYMBOL: [...]}  offline candles (tests); tickers: offline tickers
//   freshOnly true          report a setup only on the candle where it first appears,
//                           so an hourly check does not repeat yesterday's pullback
//   filters   {trend_tf:"4h", macd:true, rsi:true, fvg:true, w200:true}   entry filters as in
//                           scan.py check_filters (config "entry_filters"): never against the trend
//   weekly    {SYMBOL: [...]}  offline weekly candles (tests)
async function traderScan(opts) {
  opts = opts || {};
  const BASE = "https://fapi.bitunix.com/api/v1/futures/market";
  const METALS_SESSION = ["XAUUSDT", "XAGUSDT"];
  const METALS = METALS_SESSION.concat(["PAXGUSDT", "XAUTUSDT"]);
  const PROFILE = {
    crypto: { minStop: 0.4, maxStop: 8, blocked: opts.cryptoBlocked || [], minVol: opts.minVol || 20e6 },
    metals: { minStop: 0.15, maxStop: 3, blocked: ["14:15-15:15"], minVol: 1e6, hoursBeforeClose: 3 },
  };
  const MAJORS = ["SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "BNBUSDT",
    "SUIUSDT", "LTCUSDT", "HYPEUSDT"];
  const freshOnly = opts.freshOnly !== false;
  const account = opts.account || 1000;
  const now = opts.now ? new Date(opts.now) : new Date();
  const interval = opts.interval || "1h";
  const lookback = opts.lookback || 48;
  const F = Object.assign({ trend_tf: "4h", macd: true, rsi: true, fvg: true, w200: true }, opts.filters || {});
  if (!F.trend_tf || F.trend_tf === "off") F.trend_tf = null;
  const MIN = { "1h": 60, "2h": 120, "4h": 240, "8h": 480, "1d": 1440 };

  const parts = (d, tz) => {
    const f = new Intl.DateTimeFormat("en-US", { timeZone: tz, hour12: false, weekday: "short",
      hour: "2-digit", minute: "2-digit" }).formatToParts(d);
    const g = (t) => f.find((p) => p.type === t).value;
    const wd = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].indexOf(g("weekday"));
    return { wd, h: +g("hour") % 24, m: +g("minute") };
  };
  const marketOpen = (sym, d) => {
    if (!METALS_SESSION.includes(sym)) return true;
    const { wd, h } = parts(d, "America/New_York");
    if (wd === 5) return false;
    if (wd === 6) return h >= 18;
    if (wd === 4 && h >= 17) return false;
    return h !== 17;
  };
  const hoursToClose = (d) => {   // to Friday 17:00 New York
    const { wd, h, m } = parts(d, "America/New_York");
    let days = (4 - wd + 7) % 7;
    let left = days * 24 + (17 - h) - m / 60;
    if (left <= 0) left += 7 * 24;
    return left;
  };
  const inWindow = (d, w) => {
    const { h, m } = parts(d, "Europe/Zurich");
    const [a, b] = w.split("-").map((x) => x.split(":").map(Number));
    const t = h * 60 + m, s = a[0] * 60 + a[1], e = b[0] * 60 + b[1];
    return s <= e ? t >= s && t < e : t >= s || t < e;
  };
  const get = async (path) => {
    const r = await fetch(BASE + path);
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || "Bitunix error");
    return j.data;
  };
  const ema = (v, n) => { const k = 2 / (n + 1); const o = [v[0]]; for (let i = 1; i < v.length; i++) o.push(v[i] * k + o[i - 1] * (1 - k)); return o; };
  const atr = (b, n = 14) => { const tr = []; for (let i = 1; i < b.length; i++) tr.push(Math.max(b[i].h - b[i].l, Math.abs(b[i].h - b[i - 1].c), Math.abs(b[i].l - b[i - 1].c))); return tr.slice(-n).reduce((a, x) => a + x, 0) / n; };
  const rsi = (c, n = 14) => {
    if (c.length < n + 1) return null;
    let g = 0, l = 0;
    for (let i = 1; i <= n; i++) { const d = c[i] - c[i - 1]; g += Math.max(d, 0); l += Math.max(-d, 0); }
    let ag = g / n, al = l / n;
    for (let i = n + 1; i < c.length; i++) { const d = c[i] - c[i - 1]; ag = (ag * (n - 1) + Math.max(d, 0)) / n; al = (al * (n - 1) + Math.max(-d, 0)) / n; }
    return al === 0 ? 100 : 100 - 100 / (1 + ag / al);
  };
  // entry filters, the same as scan.py
  const resample = (b, minutes, base) => {
    const ms = minutes * 60000, bms = base * 60000, out = [];
    for (const x of b) {
      const k = Math.floor(x.t / ms) * ms, o = out[out.length - 1];
      if (o && o.t === k) { o.h = Math.max(o.h, x.h); o.l = Math.min(o.l, x.l); o.c = x.c; o.end = x.t + bms; }
      else out.push({ t: k, h: x.h, l: x.l, c: x.c, end: x.t + bms });
    }
    if (out.length && out[out.length - 1].end < out[out.length - 1].t + ms) out.pop();
    return out;
  };
  const trendOf = (b) => {
    const hb = resample(b, MIN[F.trend_tf], MIN[interval]);
    if (hb.length < 60) return "unknown";
    const c = hb.map((x) => x.c), f = ema(c, 20).pop(), s = ema(c, 50).pop(), last = c[c.length - 1];
    return f > s && last > s ? "up" : f < s && last < s ? "down" : "flat";
  };
  const macdHist = (c) => { const e12 = ema(c, 12), e26 = ema(c, 26), m = e12.map((x, i) => x - e26[i]), sg = ema(m, 9); return m.map((x, i) => x - sg[i]); };
  const fvgRetest = (b, side, look = 24) => {
    const last = b[b.length - 1], start = Math.max(2, b.length - 1 - look);
    for (let j = b.length - 2; j >= start; j--) {
      const a = b[j - 2], c = b[j], between = b.slice(j + 1, -1);
      if (side === "long" && a.h < c.l) {
        const lo = a.h, hi = c.l;
        if (between.some((x) => x.l < lo)) continue;
        if (last.l <= hi && last.c > lo) return true;
      }
      if (side === "short" && a.l > c.h) {
        const lo = c.h, hi = a.l;
        if (between.some((x) => x.h > hi)) continue;
        if (last.h >= lo && last.c < hi) return true;
      }
    }
    return false;
  };
  const week200 = (w, closeMs) => {
    if (!w) return null;
    const done = w.filter((x) => x.t + 7 * 86400000 <= closeMs).map((x) => x.c);
    return done.length >= 200 ? done.slice(-200).reduce((a, x) => a + x, 0) / 200 : null;
  };
  const filterFails = (side, sb, hist, weekly) => {
    const bad = [], c = sb.map((x) => x.c);
    if (F.trend_tf) { const t = trendOf(hist); if (!((side === "long" && t === "up") || (side === "short" && t === "down"))) bad.push(`gegen den ${F.trend_tf}-Trend (${t})`); }
    if (F.macd) { const h = macdHist(c); if (!((side === "long" && h[h.length - 1] > h[h.length - 2]) || (side === "short" && h[h.length - 1] < h[h.length - 2]))) bad.push("MACD dreht nicht mit"); }
    if (F.rsi) { const r = rsi(c); if (r === null || (side === "long" && r >= 70) || (side === "short" && r <= 30)) bad.push("RSI ausgereizt"); }
    if (F.fvg && !fvgRetest(sb, side)) bad.push("kein FVG-Retest");
    if (F.w200) { const w = week200(weekly, sb[sb.length - 1].t + MIN[interval] * 60000); if (w !== null && ((side === "long" && c[c.length - 1] < w) || (side === "short" && c[c.length - 1] > w))) bad.push("falsche Seite der 200-Wochen-Linie"); }
    return bad;
  };
  const toBars = (raw) => raw.map((r) => ({ t: +r.time, o: +r.open, h: +r.high, l: +r.low, c: +r.close, v: +(r.quoteVol || 0) })).sort((x, y) => x.t - y.t);
  const candles = async (sym, iv, n) => {   // pages back 200 at a time, like bitunix.klines
    let out = [], end = null;
    while (out.length < n) {
      const page = toBars(await get(`/kline?symbol=${sym}&interval=${iv}&limit=200` + (end ? `&endTime=${end}` : "")));
      if (!page.length) break;
      out = page.concat(out.filter((x) => x.t > page[page.length - 1].t));
      end = page[0].t;
      if (page.length < 200) break;
    }
    return out.slice(-n);
  };
  const dp = (px) => Math.max(2, 6 - Math.ceil(Math.log10(px)));
  const round = (x, d) => Math.round(x * 10 ** d) / 10 ** d;

  // the universe
  let tickers = opts.tickers;
  if (!tickers) tickers = await get("/tickers");
  const vol = {}; for (const t of tickers) vol[t.symbol] = +t.quoteVol || 0;
  const base = (opts.symbols || ["BTCUSDT", "ETHUSDT", "XAUUSDT", "RENDERUSDT"]).map((s) => s.toUpperCase());
  const majors = (opts.alts || MAJORS).map((s) => s.toUpperCase()).filter((s) => s in vol && !base.includes(s));
  const top = Object.keys(vol).filter((s) => s.endsWith("USDT") && !METALS.includes(s) && !base.includes(s)
    && !majors.includes(s) && vol[s] >= PROFILE.crypto.minVol).sort((a, b) => vol[b] - vol[a]).slice(0, opts.topAlts || 0);
  const symbols = base.concat(majors, top);

  const hits = [], skipped = {}, errors = {};
  for (const sym of symbols) {
    const cls = METALS.includes(sym) ? "metals" : "crypto";
    const P = PROFILE[cls];
    try {
      const need = F.trend_tf ? 1000 : 200;
      let all = opts.bars ? (opts.bars[sym] ? toBars(opts.bars[sym]).slice(-need) : null) : await candles(sym, interval, need);
      if (!all || !all.length) { errors[sym] = "no candles"; continue; }
      const hist = all.filter((x) => marketOpen(sym, new Date(x.t)));
      let b = hist.slice(-200);
      let weekly = null;
      if (F.w200) {
        try { weekly = opts.bars ? (opts.weekly && opts.weekly[sym] ? toBars(opts.weekly[sym]) : null) : await candles(sym, "1w", 210); }
        catch (e) { weekly = null; }
      }
      if (b.length < Math.max(lookback + 2, 60)) { skipped[sym] = "zu wenige Kerzen"; continue; }
      const setupsAt = (bb) => {
        const closes = bb.map((x) => x.c), last = bb[bb.length - 1], prev = bb.slice(0, -1);
        const a = atr(bb), e20 = ema(closes, 20).pop(), e50 = ema(closes, 50).pop(), r = rsi(closes);
        const vavg = prev.slice(-20).reduce((s, x) => s + x.v, 0) / 20 || 1, vx = last.v / vavg;
        const hi = Math.max(...prev.slice(-lookback).map((x) => x.h)), lo = Math.min(...prev.slice(-lookback).map((x) => x.l));
        const found = [];
        if (last.c > hi && vx >= 1.5) found.push(["breakout", "long", `Schluss über ${lookback}-Kerzen-Hoch ${hi}, Volumen ${vx.toFixed(1)}x`]);
        if (last.c < lo && vx >= 1.5) found.push(["breakdown", "short", `Schluss unter ${lookback}-Kerzen-Tief ${lo}, Volumen ${vx.toFixed(1)}x`]);
        if (a && r !== null && r >= 40 && r <= 60) {
          if (e20 > e50 && Math.abs(last.c - e20) <= 0.5 * a && last.c >= e50) found.push(["pullback", "long", `Aufwärtstrend, Rücksetzer an EMA20, RSI ${r.toFixed(0)}`]);
          if (e20 < e50 && Math.abs(last.c - e20) <= 0.5 * a && last.c <= e50) found.push(["pullback", "short", `Abwärtstrend, Anstieg an EMA20, RSI ${r.toFixed(0)}`]);
        }
        return { found, a, last };
      };
      const { found, a, last } = setupsAt(b);
      const before = freshOnly ? setupsAt(b.slice(0, -1)).found.map((f) => f[0] + f[1]) : [];
      for (const [setup, side, why] of found) {
        if (before.includes(setup + side)) continue;   // already there one candle ago
        if (filterFails(side, b, hist, weekly).length) continue;   // against the trend or not confirmed
        const w = b.slice(-10), entry = last.c, d = dp(entry);
        const stop = round(side === "long" ? Math.min(...w.map((x) => x.l)) - 0.2 * a : Math.max(...w.map((x) => x.h)) + 0.2 * a, d);
        const risk = Math.abs(entry - stop), target = round(side === "long" ? entry + 2 * risk : entry - 2 * risk, d);
        const stopPct = risk / entry * 100;
        const blocks = [];
        if (stopPct < P.minStop) blocks.push(`Stop nur ${stopPct.toFixed(2)}% weg`);
        if (stopPct > P.maxStop) blocks.push(`Stop ${stopPct.toFixed(2)}% weg, zu weit`);
        for (const win of P.blocked) if (inWindow(now, win)) blocks.push(`gesperrte Zeit ${win}`);
        if (!marketOpen(sym, now)) blocks.push("Goldmarkt geschlossen");
        else if (P.hoursBeforeClose && METALS_SESSION.includes(sym) && hoursToClose(now) < P.hoursBeforeClose) blocks.push("kurz vor Wochenend-Schluss");
        if ((vol[sym] || 0) < P.minVol) blocks.push("zu wenig Umsatz");
        // size like size.py: 1% risk incl. taker fees, lowest leverage whose margin fits 30% of the
        // account, never above what keeps liquidation 2x the stop distance away, never above the cap
        const fee = 0.0006, mmr = 0.005, cap = cls === "metals" ? 20 : 10;
        const qd = Math.max(0, Math.min(8, Math.ceil(Math.log10(entry))));
        const floorTo = (x) => Math.floor(x * 10 ** qd) / 10 ** qd;
        let qty = floorTo(account * 0.01 / (risk + fee * (entry + stop)));
        const levLiq = Math.floor(1 / (2 * risk / entry + mmr));
        const levCap = Math.max(1, Math.min(cap, levLiq));
        const maxMargin = account * 0.3;
        let lev = Math.max(1, Math.ceil(qty * entry / maxMargin));
        if (lev > levCap) { lev = levCap; qty = floorTo(maxMargin * levCap / entry); }
        const liq = side === "long" ? entry * (1 - 1 / lev + mmr) : entry * (1 + 1 / lev - mmr);
        const maxLoss = qty * risk + fee * qty * (entry + stop);
        if (qty <= 0 || levLiq < 1) blocks.push("Konto zu klein für diesen Stop");
        hits.push({ symbol: sym, asset_class: cls, setup, side, why, entry, stop, target,
          stop_pct: round(stopPct, 2), bar: new Date(last.t).toISOString().slice(0, 16) + "Z",
          qty, leverage: lev, margin_usdt: round(qty * entry / lev, 2), liq_est: round(liq, d),
          max_loss_usdt: round(maxLoss, 2), gain_at_target_usdt: round(qty * 2 * risk - fee * qty * (entry + target), 2),
          allowed_now: blocks.length === 0, blocks });
      }
    } catch (e) { errors[sym] = String(e.message || e); }
  }
  return { checked_at: now.toISOString(), interval, scanned: symbols, hits, skipped, errors };
}

if (typeof module !== "undefined") module.exports = { traderScan };
else window.traderScan = traderScan;
