#!/usr/bin/env python3
"""
Confirm the ONLY auto-bot trading-token flow:

  send_email_otp → IMAP read OTP → create_trading_token

Then optionally exercise set_tp_sl_position(+GET verify) if a deal exists / can open.

Writes: otp_email_token_flow_results.json
"""
from __future__ import annotations

import json
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.token_manager import TokenManager
from dnse_auto_bot.sdk.client import DNSEAPIError, DNSEClientV2
from dnse_auto_bot.sdk.trading import DerivativeTrading

OUT = Path(__file__).resolve().parent / "otp_email_token_flow_results.json"


def main() -> int:
    report: dict = {"flow": "send_email_otp→IMAP→create_trading_token", "checks": [], "ok": False}

    def check(name: str, ok: bool, **extra) -> None:
        report["checks"].append({"name": name, "ok": bool(ok), **extra})
        print(("OK  " if ok else "FAIL"), name, {k: v for k, v in extra.items() if k != "token"}, flush=True)

    client = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    trader = DerivativeTrading(client=client, default_symbol="VN30F1M")
    # Ensure no env TRADING_TOKEN shortcut is used
    trader.trading_token = None
    tokens = TokenManager(trader, obtain_on_start=False)

    # --- Core flow ---
    t0 = time.time()
    try:
        tok = tokens.ensure(force=True)
        elapsed = round(time.time() - t0, 2)
        report["token_meta"] = {
            "has_token": bool(tok),
            "token_len": len(tok or ""),
            "elapsed_sec": elapsed,
            "refresh_count": tokens.state.refresh_count,
            "snapshot": tokens.snapshot(),
        }
        check("email_otp_token_flow", bool(tok) and len(tok) > 10, elapsed_sec=elapsed)
    except Exception as exc:
        check("email_otp_token_flow", False, error=str(exc))
        report["ok"] = False
        OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        print("WROTE", OUT)
        return 1

    # Token works for a trading-auth endpoint (close missing deal → not INVALID_TRADING_TOKEN)
    st, body = client.close_position(1, trading_token=tok, market_type="DERIVATIVE")
    code = (body or {}).get("code") if isinstance(body, dict) else None
    # Expect 404 deal not found OR similar — NOT invalid token
    token_accepted = code != "INVALID_TRADING_TOKEN" and "INVALID_TRADING_TOKEN" not in str(body)
    check(
        "trading_token_accepted_by_api",
        token_accepted,
        status=st,
        code=code,
        note="close fake id: 404 ok, INVALID_TRADING_TOKEN = fail",
    )

    # set_tp_sl path uses same token via trading wrapper
    bal = trader.get_balances()
    last = trader.get_last_price("VN30F1M")
    ppse = trader.get_ppse("VN30F1M", price=last)
    positions = trader.get_positions()
    report["account"] = {
        "remain_secure": bal.get("remain_secure"),
        "last_price": last,
        "qmax_buy": ppse.get("qmax_buy"),
        "qmax_sell": ppse.get("qmax_sell"),
        "n_positions": len(positions),
    }

    if positions:
        pid = positions[0].get("id")
        entry = float(
            positions[0].get("averagePrice")
            or positions[0].get("costPrice")
            or positions[0].get("price")
            or last
            or 0
        )
        side = str(positions[0].get("side") or positions[0].get("positionSide") or "LONG")
        try:
            out = trader.set_tp_sl_position(
                pid,
                entry_price=entry,
                side=side,
                stop_loss_delta=3.0,
                take_profit_delta=5.0,
                obtain_token=True,
                verify=True,
            )
            report["set_tp_sl"] = {
                "verified": out.get("verified"),
                "status": out.get("status"),
                "config": out.get("config"),
            }
            check("set_tp_sl_verified", bool(out.get("verified")), status=out.get("status"))
        except DNSEAPIError as exc:
            check("set_tp_sl_verified", False, error=str(exc), body=exc.body)
    else:
        # Probe POST without deal (token must be accepted)
        st2, body2 = client.set_tp_sl_position(
            1,
            trading_token=tok,
            stop_loss_delta_price=3.0,
            take_profit_delta_price=5.0,
            verify=False,
        )
        code2 = (body2 or {}).get("code") if isinstance(body2, dict) else None
        ok_probe = st2 in {400, 403, 404} and code2 != "INVALID_TRADING_TOKEN"
        check(
            "set_tp_sl_token_probe",
            ok_probe,
            status=st2,
            code=code2,
            skipped_verify_reason="no_open_deal",
        )
        check(
            "set_tp_sl_verified",
            False,
            skipped=True,
            reason="no_open_deal_qmax_or_margin",
            qmax_buy=ppse.get("qmax_buy"),
        )

    critical = {"email_otp_token_flow", "trading_token_accepted_by_api"}
    report["ok"] = all(
        x["ok"] for x in report["checks"] if x["name"] in critical
    )
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print("WROTE", OUT)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
