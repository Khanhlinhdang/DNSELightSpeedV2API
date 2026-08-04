#!/usr/bin/env python3
"""List DNSE derivative symbols and check which are affordable with current remainSecure."""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dnse_auto_bot.sdk.client import DNSEClientV2
from dnse_auto_bot.sdk.trading import DerivativeTrading

OUT = Path(__file__).resolve().parent / "derivative_affordability.json"


def main() -> int:
    client = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    trader = DerivativeTrading(client=client)

    bal = trader.get_balances()
    remain = int(bal.get("remain_secure") or 0)
    print(f"remainSecure={remain}", flush=True)

    rows = trader.list_instruments(enrich_quotes=True)
    print(f"n_instruments={len(rows)}", flush=True)

    affordable = []
    all_rows = []
    for r in rows:
        symbol_type = str(r.get("symbolType") or r.get("trading") or "")
        contract = str(r.get("symbol") or r.get("contract") or "")
        name = str(r.get("name") or "")
        last = r.get("last") or r.get("matchPrice") or r.get("price")
        try:
            last_f = float(last) if last is not None else None
        except (TypeError, ValueError):
            last_f = None

        item = {
            "symbol_type": symbol_type,
            "contract": contract,
            "name": name,
            "last": last_f,
            "qmax_buy": None,
            "qmax_sell": None,
            "loan_package_id": None,
            "est_margin_vnd": None,
            "affordable": False,
            "error": None,
        }
        try:
            if last_f is None or last_f <= 0:
                # try live quote
                last_f = trader.get_last_price(symbol_type or contract)
                item["last"] = last_f
            if not last_f:
                item["error"] = "no_price"
                all_rows.append(item)
                continue
            ppse = trader.get_ppse(symbol_type or contract, price=last_f)
            item["qmax_buy"] = int(ppse.get("qmax_buy") or 0)
            item["qmax_sell"] = int(ppse.get("qmax_sell") or 0)
            item["loan_package_id"] = ppse.get("loan_package_id")
            # rough margin estimate for 1 lot (point value 100k)
            item["est_margin_vnd"] = int(float(last_f) * 100_000)
            item["affordable"] = item["qmax_buy"] >= 1 or item["qmax_sell"] >= 1
            if item["affordable"]:
                affordable.append(item)
                print(
                    f"AFFORDABLE {symbol_type} {contract} last={last_f} "
                    f"qmaxB={item['qmax_buy']} qmaxS={item['qmax_sell']}",
                    flush=True,
                )
        except Exception as exc:
            item["error"] = str(exc)
        all_rows.append(item)

    # Sort: affordable first, then by est margin asc
    all_rows.sort(key=lambda x: (0 if x.get("affordable") else 1, x.get("est_margin_vnd") or 10**18))

    report = {
        "remain_secure": remain,
        "n_instruments": len(all_rows),
        "n_affordable": len(affordable),
        "affordable": affordable,
        "cheapest_by_est_notional": [
            {
                "symbol_type": x["symbol_type"],
                "contract": x["contract"],
                "last": x["last"],
                "est_margin_vnd": x["est_margin_vnd"],
                "qmax_buy": x["qmax_buy"],
                "qmax_sell": x["qmax_sell"],
                "error": x["error"],
            }
            for x in all_rows[:15]
        ],
        "all": all_rows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(
        json.dumps(
            {
                "remain_secure": remain,
                "n_instruments": report["n_instruments"],
                "n_affordable": report["n_affordable"],
                "affordable": affordable,
                "cheapest_by_est_notional": report["cheapest_by_est_notional"],
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )
    print("WROTE", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
