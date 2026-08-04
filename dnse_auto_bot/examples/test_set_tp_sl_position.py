#!/usr/bin/env python3
"""
Live test: set_tp_sl_position + GET get-pnl-configs-position verify.

Flow:
  1) Unit-check pnl_config_matches
  2) If open DERIVATIVE deal exists → POST TP/SL → GET verify
  3) Else try open 1 lot (if qmax + trading token) → set+verify → close
  4) Write set_tp_sl_position_results.json
"""
from __future__ import annotations

import json
import os
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dnse_auto_bot.sdk.client import DNSEAPIError, DNSEClientV2
from dnse_auto_bot.sdk.trading import DerivativeTrading

OUT = Path(__file__).resolve().parent / "set_tp_sl_position_results.json"


def _check(report: dict, name: str, ok: bool, **extra) -> None:
    item = {"name": name, "ok": bool(ok), **extra}
    report["checks"].append(item)
    print(("OK  " if ok else "FAIL"), name, extra if extra else "", flush=True)


def main() -> int:
    report: dict = {"checks": [], "ok": False, "mode": None}
    c = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    trader = DerivativeTrading(client=c, default_symbol="VN30F1M")

    # --- 1) matcher unit ---
    expected = DNSEClientV2.build_pnl_config_body(
        entry_price=1900.0, side="LONG", stop_loss=1895.0, take_profit=1910.0
    )
    good = {
        "status": "ACTIVE",
        "dealId": 1,
        "takeProfitEnabled": True,
        "stopLossEnabled": True,
        "takeProfitStrategy": "DELTA_PRICE",
        "stopLossStrategy": "DELTA_PRICE",
        "takeProfitDeltaPrice": 10.0,
        "stopLossDeltaPrice": 5.0,
    }
    bad = dict(good, takeProfitDeltaPrice=99.0)
    _check(
        report,
        "pnl_config_matches_positive",
        DNSEClientV2.pnl_config_matches(expected, good),
        expected=expected,
    )
    _check(
        report,
        "pnl_config_matches_negative",
        not DNSEClientV2.pnl_config_matches(expected, bad),
    )

    # --- 2) GET route sanity ---
    gst, gbody = c.get_pnl_configs_position(1, market_type="DERIVATIVE")
    _check(
        report,
        "get_pnl_configs_route",
        gst in {200, 404},
        status=gst,
        code=(gbody or {}).get("code") if isinstance(gbody, dict) else None,
    )

    st, pos_body = c.get_positions(market_type="DERIVATIVE")
    positions = (pos_body or {}).get("positions") or [] if isinstance(pos_body, dict) else []
    report["n_positions"] = len(positions)
    report["positions_http"] = st

    opened_for_test = False
    pid = None
    entry = None
    side = "LONG"

    if positions:
        report["mode"] = "existing_position"
        pid = positions[0].get("id")
        entry = float(
            positions[0].get("averagePrice")
            or positions[0].get("costPrice")
            or positions[0].get("price")
            or 0
        )
        side = str(positions[0].get("side") or positions[0].get("positionSide") or "LONG")
    else:
        # Try open a real deal for end-to-end verify (needs margin + token)
        report["mode"] = "try_open_then_set"
        skip_token = os.getenv("SKIP_TOKEN", "").strip().lower() in {"1", "true", "yes"}
        has_env_token = bool(os.getenv("TRADING_TOKEN"))
        bal = trader.get_balances()
        last = trader.get_last_price("VN30F1M")
        ppse = trader.get_ppse("VN30F1M", price=last)
        report["account_peek"] = {
            "remain_secure": bal.get("remain_secure"),
            "last_price": last,
            "qmax_buy": ppse.get("qmax_buy"),
            "qmax_sell": ppse.get("qmax_sell"),
            "has_env_token": has_env_token,
            "skip_token": skip_token,
        }
        can_open = int(ppse.get("qmax_buy") or 0) >= 1 or int(ppse.get("qmax_sell") or 0) >= 1
        if can_open and (has_env_token or not skip_token):
            try:
                if not has_env_token:
                    trader.ensure_trading_token()
                # Aggressive LO near market to seek fill
                buy_side = int(ppse.get("qmax_buy") or 0) >= 1
                side_code = "NB" if buy_side else "NS"
                px = trader.market_order_price(side_code, "VN30F1M", aggressive_ticks=2)
                place = trader.place(side_code, px, 1, symbol="VN30F1M", order_type="LO")
                oid = (place.get("body") or place).get("id") if isinstance(place, dict) else None
                report["open_attempt"] = {"side": side_code, "price": px, "place": place}
                if oid is not None:
                    waited = trader.wait_order(oid, timeout=20.0)
                    report["open_wait"] = waited
                time.sleep(1.0)
                positions = trader.get_positions()
                if positions:
                    opened_for_test = True
                    pid = positions[0].get("id")
                    entry = float(
                        positions[0].get("averagePrice")
                        or positions[0].get("costPrice")
                        or positions[0].get("price")
                        or px
                    )
                    side = "LONG" if side_code == "NB" else "SHORT"
                    _check(report, "opened_test_position", True, position_id=pid, entry=entry)
                else:
                    _check(report, "opened_test_position", False, reason="no_fill")
            except Exception as exc:
                _check(report, "opened_test_position", False, error=str(exc))
        else:
            _check(
                report,
                "opened_test_position",
                False,
                reason="insufficient_qmax_or_no_token",
                peek=report.get("account_peek"),
            )

    # --- 3) set + GET verify ---
    if pid is not None and entry:
        try:
            # Prefer trading wrapper (verify=True default)
            if not trader.trading_token:
                if os.getenv("TRADING_TOKEN"):
                    trader.trading_token = os.getenv("TRADING_TOKEN")
                elif os.getenv("SKIP_TOKEN", "").strip().lower() not in {"1", "true", "yes"}:
                    trader.ensure_trading_token()
            out = trader.set_tp_sl_position(
                pid,
                entry_price=float(entry),
                side=side,
                stop_loss_delta=3.0,
                take_profit_delta=5.0,
                verify=True,
                verify_retries=6,
                verify_delay_sec=0.4,
            )
            report["set_verify"] = out
            verified = bool(out.get("verified"))
            _check(
                report,
                "set_tp_sl_then_get_verify",
                verified,
                status=out.get("status"),
                config=out.get("config"),
                expected=out.get("expected"),
                attempts=out.get("verify_attempts"),
            )
            # Explicit second GET (docs get-pnl-configs-position)
            cfg2 = trader.get_tp_sl_position(pid)
            report["get_after_set"] = cfg2
            match2 = DNSEClientV2.pnl_config_matches(out.get("expected") or expected, cfg2)
            _check(report, "get_pnl_configs_position_confirm", match2, config=cfg2)
        except DNSEAPIError as exc:
            report["set_verify_error"] = {
                "error": str(exc),
                "status": exc.status,
                "code": exc.code,
                "body": exc.body,
            }
            _check(report, "set_tp_sl_then_get_verify", False, error=str(exc), body=exc.body)
        except Exception as exc:
            _check(report, "set_tp_sl_then_get_verify", False, error=str(exc))
    else:
        # No deal: still prove verify raises path is wired (POST on missing deal)
        report["mode"] = report.get("mode") or "no_position"
        token = os.getenv("TRADING_TOKEN") or "invalid-token"
        st2, body2 = c.set_tp_sl_position(
            1,
            trading_token=token,
            stop_loss_delta_price=3.0,
            take_profit_delta_price=5.0,
            verify=False,  # cannot verify missing deal
        )
        report["post_missing_deal"] = {"status": st2, "body": body2}
        route_ok = st2 in {400, 403, 404} and "ROUTE NOT FOUND" not in str(body2)
        _check(report, "post_missing_deal_route", route_ok, status=st2)
        _check(
            report,
            "set_tp_sl_then_get_verify",
            False,
            skipped=True,
            reason="no_open_derivative_deal",
        )

    if opened_for_test and pid is not None:
        try:
            closed = trader.close_position(pid)
            report["cleanup_close"] = closed
            _check(report, "cleanup_close_position", True)
        except Exception as exc:
            _check(report, "cleanup_close_position", False, error=str(exc))

    # overall: matcher + GET route must pass; live verify required when deal available
    critical = [x for x in report["checks"] if x["name"] in {
        "pnl_config_matches_positive",
        "pnl_config_matches_negative",
        "get_pnl_configs_route",
    }]
    live = [x for x in report["checks"] if x["name"] == "set_tp_sl_then_get_verify"]
    base_ok = all(x["ok"] for x in critical)
    if positions or opened_for_test:
        report["ok"] = base_ok and all(x["ok"] for x in live)
    else:
        # Cannot complete live verify without deal — base path OK, live skipped
        report["ok"] = base_ok
        report["live_verify_skipped"] = True

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print("WROTE", OUT)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
