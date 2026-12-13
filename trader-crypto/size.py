#!/usr/bin/env python3
"""Size a Bitunix futures position from the plan: the stop decides the size,
the liquidation price decides the leverage.

  python3 size.py                    # trader/crypto/plan.json + config.json
  python3 size.py --account 2500     # override the account size
  python3 size.py --write            # -> trader/crypto/ticket.json (a proposal, nothing is placed)

The math:
  risk USDT   = account x risk_per_trade_pct
  qty         = risk USDT / (|entry - stop| + taker fee on entry and on stop)
  leverage    = the LOWEST whole leverage whose margin fits max_margin_pct of the
                account, and never above what keeps the liquidation price at least
                liq_buffer_x times the stop distance away, never above max_leverage
  liquidation (isolated, linear USDT, estimate):
                long  entry x (1 - 1/lev + mmr)
                short entry x (1 + 1/lev - mmr)
The liquidation price is an estimate. Bitunix's own number in the order form wins.
"""
import argparse
import json
import math
import sys

import bitunix as bx


class SizeError(Exception):
    pass


def liq_price(entry, side, lev, mmr_pct):
    mmr = mmr_pct / 100.0
    if side == "long":
        return entry * (1 - 1.0 / lev + mmr)
    return entry * (1 + 1.0 / lev - mmr)


def qty_decimals(entry):
    return max(0, min(8, int(math.ceil(math.log10(entry))))) if entry > 0 else 0


def floor_to(x, d):
    f = 10 ** d
    return math.floor(x * f) / f


def size(plan, cfg, account=None):
    cfg = bx.rules_for(cfg, plan["symbol"])
    acct = float(account or cfg["account_usdt"])
    if acct <= 0:
        raise SizeError("account_usdt must be above 0")
    entry, stop, side = float(plan["entry"]), float(plan["stop"]), plan["side"]
    fee = cfg.get("taker_fee_pct", 0.06) / 100.0
    risk_usd = acct * cfg["risk_per_trade_pct"] / 100.0
    per_unit = abs(entry - stop) + fee * (entry + stop)
    d = qty_decimals(entry)
    qty = floor_to(risk_usd / per_unit, d)
    if qty <= 0:
        raise SizeError("stop too far for a %.2f USDT risk: not even the smallest size fits" % risk_usd)
    notional = qty * entry
    stop_frac = abs(entry - stop) / entry
    mmr = cfg.get("maintenance_margin_pct", 0.5)
    buf = cfg.get("liq_buffer_x", 2.0)
    lev_liq = int(math.floor(1.0 / (buf * stop_frac + mmr / 100.0)))
    lev_cap = max(1, min(int(cfg.get("max_leverage", 10)), lev_liq))
    max_margin = acct * cfg.get("max_margin_pct", 30) / 100.0
    lev_need = max(1, int(math.ceil(notional / max_margin)))
    notes = []
    if lev_need > lev_cap:
        # shrink the position so it fits at the capped leverage
        qty = floor_to(max_margin * lev_cap / entry, d)
        if qty <= 0:
            raise SizeError("account too small for this trade at %dx" % lev_cap)
        notional = qty * entry
        notes.append("Position verkleinert: bei %dx passt nur %.2f USDT Marge (max_margin_pct)." % (lev_cap, max_margin))
        lev = lev_cap
    else:
        lev = lev_need
    margin = notional / lev
    liq = liq_price(entry, side, lev, mmr)
    loss_at_stop = qty * abs(entry - stop) + fee * qty * (entry + stop)
    gain_at_target = qty * abs(float(plan["target"]) - entry) - fee * qty * (entry + float(plan["target"]))
    liq_dist = abs(entry - liq) / entry * 100
    if lev_liq < 1:
        raise SizeError("stop is so far away that even 1x leverage puts liquidation too close")
    if (side == "long" and liq >= stop) or (side == "short" and liq <= stop):
        raise SizeError("liquidation (%.6g) would come BEFORE the stop (%.6g)" % (liq, stop))
    return {
        "symbol": plan["symbol"], "side": side, "qty": qty, "entry": entry, "stop": stop,
        "target": float(plan["target"]), "leverage": lev, "margin_mode": cfg.get("margin_mode", "isolated"),
        "notional_usdt": round(notional, 2), "margin_usdt": round(margin, 2),
        "liq_price_est": round(liq, 8), "liq_distance_pct": round(liq_dist, 2),
        "stop_distance_pct": round(stop_frac * 100, 3),
        "max_loss_usdt": round(loss_at_stop, 2), "gain_at_target_usdt": round(gain_at_target, 2),
        "risk_pct_of_account": round(loss_at_stop / acct * 100, 2),
        "reward_risk": plan.get("reward_risk"), "account_usdt": acct,
        "max_leverage_by_liq": lev_liq, "asset_class": cfg["asset_class"], "notes": notes, "plan": plan}


def show(t):
    print("%s %s  %s Kontrakte (Coins)  %dx %s" % (t["side"].upper(), t["symbol"], t["qty"], t["leverage"], t["margin_mode"]))
    print("  Positionswert   %.2f USDT, Marge %.2f USDT" % (t["notional_usdt"], t["margin_usdt"]))
    print("  Einstieg %s | Stop %s | Ziel %s" % (t["entry"], t["stop"], t["target"]))
    print("  Verlust am Stop  -%.2f USDT (%.2f%% vom Konto, inkl. Gebühren)" % (t["max_loss_usdt"], t["risk_pct_of_account"]))
    print("  Gewinn am Ziel   +%.2f USDT" % t["gain_at_target_usdt"])
    print("  Liquidation ca.  %s (%.2f%% weg, Stop %.2f%% weg)" % (t["liq_price_est"], t["liq_distance_pct"], t["stop_distance_pct"]))
    for n in t["notes"]:
        print("  ! %s" % n)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Size a Bitunix futures position")
    ap.add_argument("--plan", help="path to plan.json (default trader/crypto/plan.json)")
    ap.add_argument("--account", type=float)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = bx.load_config()
    if a.plan:
        with open(a.plan, encoding="utf-8") as fh:
            plan = json.load(fh)
    else:
        plan = bx.load_json("plan.json")
    if not plan:
        print("Fehler: kein Plan. Zuerst plan.py ... --write", file=sys.stderr)
        return 2
    try:
        t = size(plan, cfg, a.account)
    except SizeError as e:
        print("ABGELEHNT: %s" % e, file=sys.stderr)
        return 3
    print(json.dumps(t, indent=2, ensure_ascii=False)) if a.json else show(t)
    if a.write:
        print("-> %s" % bx.save_json("ticket.json", t))
    return 0


if __name__ == "__main__":
    sys.exit(main())
