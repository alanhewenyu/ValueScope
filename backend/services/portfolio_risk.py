"""Stress grid for already marked positions, signed cash and margin liabilities."""


from backend.services.portfolio_fx import required_rate


def stress(positions, cash_rows, margin_rows, fx):
    cash = [{"account": r["account"], "ccy": r["currency"],
             "cny": r["balance"] * required_rate(fx, r["currency"])} for r in cash_rows if r["balance"]]
    liabs = [{"ccy": r["currency"], "category": r["category"],
              "cny": r["amount"] * required_rate(fx, r["currency"])} for r in margin_rows if r["amount"]]

    def _shock(e: float, f: float) -> dict:
        """Apply equity shock e to all positions and FX shock f to every
        non-CNY exposure (assets and liabilities alike — a JPY loan hedges
        JPY stocks through the same factor)."""
        def fxm(ccy): return 1.0 + (f if ccy != "CNY" else 0.0)
        mv = {}
        for p in positions:
            v = p["mv"] * (1 + e) * fxm(p["ccy"])
            mv[p["broker"]] = mv.get(p["broker"], 0.0) + v
        pos_cash, fin = {}, {}
        for c in cash:
            v = c["cny"] * fxm(c["ccy"])
            if v >= 0:
                pos_cash[c["account"]] = pos_cash.get(c["account"], 0.0) + v
            else:
                fin[c["account"]] = fin.get(c["account"], 0.0) + (-v)
        liab_total = sum(l["cny"] * fxm(l["ccy"]) for l in liabs)
        total_mv = sum(mv.values())
        total_pos_cash = sum(pos_cash.values())
        total_fin = sum(fin.values())
        nav = total_mv + total_pos_cash - total_fin - liab_total
        debt = total_fin + liab_total
        brokers = []
        for b in sorted(set(list(mv) + list(fin) + list(pos_cash))):
            f_amt = fin.get(b, 0.0)
            collateral = mv.get(b, 0.0) + pos_cash.get(b, 0.0)
            brokers.append({
                "broker": b, "mv": mv.get(b, 0.0), "pos_cash": pos_cash.get(b, 0.0),
                "financing": f_amt,
                "coverage": (collateral / f_amt) if f_amt > 1 else None,
            })
        covs = [b["coverage"] for b in brokers if b["coverage"] is not None]
        return {"nav": nav, "debt": debt, "total_assets": total_mv + total_pos_cash,
                "debt_to_nav": debt / nav if nav > 0 else None,
                "gross_to_nav": (total_mv + total_pos_cash) / nav if nav > 0 else None,
                "worst_coverage": min(covs) if covs else None,
                "brokers": brokers}

    base = _shock(0.0, 0.0)

    # Per-broker distance to coverage thresholds (equity move only, FX flat):
    # (MV·(1+x) + posCash) / fin = T  →  x = (T·fin − posCash)/MV − 1
    for b in base["brokers"]:
        if b["coverage"] is not None and b["mv"] > 0:
            b["drop_to_150"] = min(0.0, (1.5 * b["financing"] - b["pos_cash"]) / b["mv"] - 1)
            b["drop_to_130"] = min(0.0, (1.3 * b["financing"] - b["pos_cash"]) / b["mv"] - 1)
        else:
            b["drop_to_150"] = b["drop_to_130"] = None

    # Net exposure by currency (assets − liabilities, signed cash folded in)
    ccy_net: dict[str, float] = {}
    for p in positions:
        ccy_net[p["ccy"]] = ccy_net.get(p["ccy"], 0.0) + p["mv"]
    for c in cash:
        ccy_net[c["ccy"]] = ccy_net.get(c["ccy"], 0.0) + c["cny"]
    for l in liabs:
        ccy_net[l["ccy"]] = ccy_net.get(l["ccy"], 0.0) - l["cny"]
    nav0 = base["nav"]
    exposure = [{"ccy": k, "net_cny": round(v), "pct_nav": round(v / nav0 * 100, 1) if nav0 > 0 else None}
                for k, v in sorted(ccy_net.items(), key=lambda kv: -abs(kv[1]))]

    grid = []
    for e in (0.0, -0.10, -0.20, -0.30, -0.40):
        for f in (-0.10, -0.05, 0.0, 0.05):
            s = _shock(e, f)
            grid.append({
                "equity_shock": e, "fx_shock": f,
                "nav": round(s["nav"]),
                "nav_pct": round((s["nav"] / nav0 - 1) * 100, 1) if nav0 > 0 else None,
                "debt_to_nav": round(s["debt_to_nav"], 3) if s["debt_to_nav"] is not None else None,
                "worst_coverage": round(s["worst_coverage"], 3) if s["worst_coverage"] is not None else None,
                # per-account coverage so the grid isn't a black box that
                # silently tracks whichever broker happens to be worst
                "coverages": {b["broker"]: round(b["coverage"], 3)
                              for b in s["brokers"] if b["coverage"] is not None},
            })

    for b in base["brokers"]:
        for k in ("mv", "pos_cash", "financing"):
            b[k] = round(b[k])
        if b["coverage"] is not None:
            b["coverage"] = round(b["coverage"], 3)

    return {
        "nav": round(base["nav"]),
        "total_assets": round(base["total_assets"]),
        "debt": round(base["debt"]),
        "off_exchange": round(sum(l["cny"] for l in liabs if l["category"] == "off_exchange")),
        "debt_to_nav": round(base["debt_to_nav"], 3) if base["debt_to_nav"] is not None else None,
        "gross_to_nav": round(base["gross_to_nav"], 3) if base["gross_to_nav"] is not None else None,
        "worst_coverage": base["worst_coverage"] and round(base["worst_coverage"], 3),
        "brokers": base["brokers"],
        "currency_exposure": exposure,
        "grid": grid,
    }
