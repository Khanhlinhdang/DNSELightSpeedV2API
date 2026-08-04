#!/usr/bin/env python3
"""Probe balance and find a symbol affordable with ~500k VND for lot=100."""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from dnse_auto_bot import DNSEClientV2


def main() -> None:
    c = DNSEClientV2()
    st, bal = c.get_balances()
    print("BALANCES", json.dumps(bal, ensure_ascii=False, indent=2))
    print("account", c.default_account_no())

    candidates = [
        "AAA", "HAG", "HQC", "ITA", "OGC", "DLG", "SCR", "AMD", "FIT", "APC",
        "DST", "VIX", "SHS", "HBC", "CEO", "DIG", "DXG", "PDR", "NLG", "KBC",
        "CII", "TCH", "FLC", "ROS", "PVX", "BFC", "EVG", "TNI", "TNA", "VHG",
        "KLF", "TGG", "KSA", "API", "BTS", "L14", "TCH", "HHS", "HAR", "HAI",
    ]
    rows = []
    for sym in candidates:
        try:
            limits = c.get_order_limits(sym)
            floor = limits.floor_vnd
            st, loans = c.get_loan_packages(symbol=sym)
            pkgs = (loans or {}).get("loanPackages") or []
            if not pkgs:
                continue
            # Prefer cash package if present else first
            pkg = next((p for p in pkgs if p.get("initialRate") == 1.0), pkgs[0])
            lp = pkg["id"]
            st, ppse = c.get_ppse(symbol=sym, price=floor, loan_package_id=lp)
            qmax = int((ppse or {}).get("qmaxBuy") or 0)
            row = {
                "symbol": sym,
                "basic": limits.basic_price_vnd,
                "floor": floor,
                "ceil": limits.ceiling_vnd,
                "cost100": floor * 100,
                "qmaxBuy": qmax,
                "lp": lp,
                "lp_name": pkg.get("name"),
                "initialRate": pkg.get("initialRate"),
            }
            rows.append(row)
            print(row)
        except Exception as exc:
            print(sym, "ERR", type(exc).__name__, exc)

    print("\n=== qmaxBuy > 0 ===")
    for r in rows:
        if r["qmaxBuy"] > 0:
            print(r)

    print("\n=== cheapest cost100 ===")
    for r in sorted(rows, key=lambda x: x["cost100"])[:15]:
        print(r)


if __name__ == "__main__":
    main()
