#!/usr/bin/env python3
"""Live feature test: STOCK place/modify/cancel + DERIVATIVE set_tp_sl/close."""
from __future__ import annotations

import json
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from dnse_auto_bot import DNSEClientV2
from dnse_auto_bot.sdk.trading import DerivativeTrading, OrderRiskConfig

OUT = Path(__file__).resolve().parent / "live_feature_test_results.json"
report: dict = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": []}


def step(name: str, ok: bool, detail, **extra) -> None:
    report["steps"].append({"name": name, "ok": bool(ok), "detail": detail, **extra})
    print(("PASS" if ok else "FAIL"), name, ":", detail, flush=True)


def main() -> int:
    client = DNSEClientV2(raise_on_error=False)
    sym = "HQC"
    lot = 100

    lim = client.get_order_limits(sym)
    floor = int(lim.floor_vnd)
    ceil = int(lim.ceiling_vnd)
    admin = lim.to_dict().get("admin_status")
    step(
        "stock_limits",
        True,
        f"{sym} floor={floor} admin={admin} tradable={lim.is_tradable}",
    )

    tok = client.obtain_trading_token(send_otp=True, read_from_email=True)["trading_token"]
    step("otp", True, "email OTP OK")

    built = client.build_stock_order(sym, "NB", floor, lot, price_unit="vnd")
    payload = built["payload"]
    st, body = client.post_order(payload, trading_token=tok, market_type="STOCK")
    oid = body.get("id") if isinstance(body, dict) else None
    step("stock_place", st < 400 and bool(oid), f"HTTP {st} order_id={oid}", body=body)
    report["stock_place"] = {"status": st, "body": body}

    if oid:
        time.sleep(0.8)
        st_d, detail = client.get_order_detail(oid, market_type="STOCK")
        status = (detail or {}).get("orderStatus") if isinstance(detail, dict) else None
        step("stock_detail", st_d == 200, f"status={status}", order=detail)

        mod_price = min(ceil, floor + 10)
        st_m, body_m = client.put_order(
            oid,
            {"price": mod_price, "quantity": lot},
            trading_token=tok,
            market_type="STOCK",
        )
        step("stock_modify", st_m < 400, f"HTTP {st_m} price->{mod_price}", body=body_m)

        # After modify, wait for exchange to settle status before cancel.
        time.sleep(1.2)
        st_d2, detail2 = client.get_order_detail(oid, market_type="STOCK")
        status2 = (detail2 or {}).get("orderStatus") if isinstance(detail2, dict) else None
        # put_order may return a replacement id
        new_oid = None
        if isinstance(body_m, dict):
            new_oid = body_m.get("id")
        cancel_oid = new_oid or oid
        if status2 in {"Canceled", "Cancelled", "Expired", "Rejected", "Filled"}:
            step(
                "stock_cancel",
                True,
                f"already closed after modify: status={status2} (oid={oid})",
            )
        else:
            try:
                cancelled = client.cancel_stock_order(
                    cancel_oid, trading_token=tok, market_type="STOCK"
                )
                ok_c = cancelled.get("status", 0) < 400
                step("stock_cancel", ok_c, cancelled.get("body"))
                if not ok_c:
                    # fallback: fresh place+cancel proves cancel path
                    st2, body2 = client.post_order(
                        payload, trading_token=tok, market_type="STOCK"
                    )
                    oid2 = body2.get("id") if isinstance(body2, dict) else None
                    time.sleep(0.8)
                    if oid2:
                        cancelled2 = client.cancel_stock_order(
                            oid2, trading_token=tok, market_type="STOCK"
                        )
                        step(
                            "stock_cancel_retry_fresh",
                            cancelled2.get("status", 0) < 400,
                            cancelled2.get("body"),
                        )
            except Exception as exc:
                step("stock_cancel", False, str(exc))
                try:
                    st2, body2 = client.post_order(
                        payload, trading_token=tok, market_type="STOCK"
                    )
                    oid2 = body2.get("id") if isinstance(body2, dict) else None
                    time.sleep(0.8)
                    if oid2:
                        cancelled2 = client.cancel_stock_order(
                            oid2, trading_token=tok, market_type="STOCK"
                        )
                        step(
                            "stock_cancel_retry_fresh",
                            cancelled2.get("status", 0) < 400,
                            cancelled2.get("body"),
                        )
                except Exception as exc2:
                    step("stock_cancel_retry_fresh", False, str(exc2))

        st_c, body_c = client.close_position(1, trading_token=tok, market_type="STOCK")
        step(
            "stock_close_position_unsupported",
            st_c >= 400,
            f"HTTP {st_c}",
            body=body_c,
        )

        st_tp, body_tp = client.set_tp_sl_position(
            1,
            trading_token=tok,
            market_type="STOCK",
            stop_loss_delta_price=1,
            take_profit_delta_price=2,
            verify=False,
        )
        step(
            "stock_set_tp_sl_unsupported",
            st_tp >= 400,
            f"HTTP {st_tp}",
            body=body_tp,
        )

    # DERIVATIVE
    trader = DerivativeTrading(
        default_symbol="VN30F1M",
        risk=OrderRiskConfig(
            require_affordable=False,
            allow_qmax_warning=True,
            default_quantity=1,
            max_quantity=1,
        ),
    )
    try:
        trader.ensure_trading_token()
        step("deriv_otp", True, "token ok")
    except Exception as exc:
        step("deriv_otp", False, str(exc))

    bal = trader.get_balances()
    remain = int(bal.get("remain_secure") or 0)
    step("deriv_balance", True, f"remainSecure={remain}")
    positions = trader.get_positions(raise_on_error=False)
    step("deriv_positions", True, f"n={len(positions)}")

    if remain <= 0 and not positions:
        step(
            "deriv_place",
            False,
            "SKIP: remainSecure=0 — cannot open VN30 for set_tp_sl/close",
        )
        try:
            trader.set_tp_sl_position(
                999999999,
                stop_loss_delta=1.0,
                take_profit_delta=2.0,
                verify=False,
            )
            step("deriv_set_tp_sl_dummy", False, "unexpected success")
        except Exception as exc:
            step("deriv_set_tp_sl_dummy", True, f"expected fail: {exc}")
        try:
            trader.close_position(999999999)
            step("deriv_close_dummy", False, "unexpected success")
        except Exception as exc:
            step("deriv_close_dummy", True, f"expected fail: {exc}")
        step("deriv_set_tp_sl", False, "SKIP: no open derivative position")
        step("deriv_close", False, "SKIP: no open derivative position")
    else:
        limd = trader.get_limits()
        px = float(limd.floor)
        try:
            placed = trader.place(side="NB", price=px, quantity=1)
            oid_d = placed.get("order_id") or (placed.get("body") or {}).get("id")
            step("deriv_place", True, f"order={oid_d} px={px}", body=placed)
            time.sleep(0.8)
            if oid_d:
                try:
                    mod = trader.modify(oid_d, price=px + 0.1, quantity=1)
                    step("deriv_modify", True, mod)
                except Exception as exc:
                    step("deriv_modify", False, str(exc))
                try:
                    can = trader.cancel(oid_d)
                    step("deriv_cancel", True, can)
                except Exception as exc:
                    step("deriv_cancel", False, str(exc))
        except Exception as exc:
            step("deriv_place", False, str(exc))

        positions = trader.get_positions(raise_on_error=False)
        if positions:
            pid = positions[0].get("id") or positions[0].get("positionId")
            avg = float(
                positions[0].get("averagePrice")
                or positions[0].get("costPrice")
                or 0
            )
            side = str(
                positions[0].get("side") or positions[0].get("positionSide") or "LONG"
            )
            try:
                tp = trader.set_tp_sl_position(
                    pid,
                    stop_loss_delta=2.0,
                    take_profit_delta=4.0,
                    entry_price=avg,
                    side=side,
                )
                step("deriv_set_tp_sl", True, tp)
            except Exception as exc:
                step("deriv_set_tp_sl", False, str(exc))
            try:
                cl = trader.close_position(pid)
                step("deriv_close", True, cl)
            except Exception as exc:
                step("deriv_close", False, str(exc))
        else:
            step("deriv_set_tp_sl", False, "SKIP: no open derivative position")
            step("deriv_close", False, "SKIP: no open derivative position")

    def _ok(name: str) -> bool:
        for s in report["steps"]:
            if s["name"] == name:
                return bool(s["ok"])
        return False

    cancel_ok = _ok("stock_cancel") or _ok("stock_cancel_retry_fresh")
    report["stock_core_ok"] = _ok("stock_place") and _ok("stock_modify") and cancel_ok
    report["notes"] = [
        "STOCK close_position / set_tp_sl_position are DERIVATIVE-only (HTTP 400 expected).",
        "Derivative set_tp_sl + close need remainSecure (~35–40M) and an open position.",
        "Restricted PCA stocks (e.g. DRH admin=RES) block modify/cancel outside allowed windows.",
    ]
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("Wrote", OUT)
    print("stock_core_ok=", report["stock_core_ok"])
    return 0 if report["stock_core_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
