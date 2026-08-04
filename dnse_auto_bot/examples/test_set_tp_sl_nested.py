#!/usr/bin/env python3
"""
Live test nested OpenAPI pnl-config body for set_tp_sl_position.

Flow:
  1) Unit nested body + matcher
  2) Email OTP → trading token
  3) POST nested body (existing deal or missing-deal probe)
  4) GET verify when deal exists

Writes: set_tp_sl_nested_results.json
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dnse_auto_bot.engine.token_manager import TokenManager
from dnse_auto_bot.sdk.client import DNSEAPIError, DNSEClientV2
from dnse_auto_bot.sdk.trading import DerivativeTrading

OUT = Path(__file__).resolve().parent / "set_tp_sl_nested_results.json"


def main() -> int:
    report: dict = {"checks": [], "ok": False, "schema": "nested_openapi"}

    def check(name: str, ok: bool, **extra) -> None:
        report["checks"].append({"name": name, "ok": bool(ok), **extra})
        print(("OK  " if ok else "FAIL"), name, {k: v for k, v in extra.items() if k not in {"token", "config"}}, flush=True)

    # --- nested body builder ---
    body = DNSEClientV2.build_pnl_config_body(
        entry_price=1900.0,
        side="LONG",
        stop_loss=1895.0,
        take_profit=1910.0,
        trailing_enabled=False,
    )
    report["built_body"] = body
    nested_ok = (
        isinstance(body.get("takeProfit"), dict)
        and isinstance(body.get("stopLoss"), dict)
        and body["takeProfit"].get("deltaPrice") == 10.0
        and body["stopLoss"].get("deltaPrice") == 5.0
        and body["takeProfit"].get("orderMethod") == "FASTEST"
        and body["stopLoss"].get("strategy") == "DELTA_PRICE"
        and body.get("trailingEnabled") is False
    )
    check("build_nested_body", nested_ok, body=body)

    fake_get = {
        "status": "ACTIVE",
        "dealId": 1,
        "takeProfit": {
            "enabled": True,
            "strategy": "DELTA_PRICE",
            "deltaPrice": 10.0,
            "orderMethod": "FASTEST",
            "orderDeltaPrice": 0,
        },
        "stopLoss": {
            "enabled": True,
            "strategy": "DELTA_PRICE",
            "deltaPrice": 5.0,
            "orderMethod": "FASTEST",
            "orderDeltaPrice": 0,
        },
        "trailingEnabled": False,
    }
    check("matcher_nested_positive", DNSEClientV2.pnl_config_matches(body, fake_get))
    bad = json.loads(json.dumps(fake_get))
    bad["takeProfit"]["deltaPrice"] = 99
    check("matcher_nested_negative", not DNSEClientV2.pnl_config_matches(body, bad))

    client = DNSEClientV2(env_file=ROOT / ".env", raise_on_error=False)
    trader = DerivativeTrading(client=client, default_symbol="VN30F1M")
    trader.trading_token = None
    tokens = TokenManager(trader, obtain_on_start=False)

    try:
        tok = tokens.ensure(force=True)
        check("email_otp_token", bool(tok) and len(tok) > 10, token_len=len(tok or ""))
    except Exception as exc:
        check("email_otp_token", False, error=str(exc))
        report["ok"] = False
        OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 1

    positions = trader.get_positions()
    report["n_positions"] = len(positions)

    if positions:
        pid = positions[0]["id"]
        entry = float(
            positions[0].get("averagePrice")
            or positions[0].get("costPrice")
            or positions[0].get("price")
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
                trailing_enabled=False,
                obtain_token=True,
                verify=True,
            )
            report["set_verify"] = out
            check(
                "set_nested_and_get_verify",
                bool(out.get("verified")),
                status=out.get("status"),
                expected=out.get("expected"),
                config=out.get("config"),
            )
        except DNSEAPIError as exc:
            check("set_nested_and_get_verify", False, error=str(exc), body=exc.body)
    else:
        # Probe: nested body must be accepted by gateway (not schema validation error)
        st, resp = client.set_tp_sl_position(
            1,
            trading_token=tok,
            body=body,
            verify=False,
        )
        report["post_probe"] = {"status": st, "body": resp}
        code = (resp or {}).get("code") if isinstance(resp, dict) else None
        msg = str((resp or {}).get("message") if isinstance(resp, dict) else resp)
        # Success criteria without deal: route works, token ok, NOT invalid schema
        schema_rejected = any(
            x in msg.upper()
            for x in ("SCHEMA", "VALIDATION", "INVALID_BODY", "BAD_REQUEST", "DESERIAL")
        ) and code not in {"RESOURCE_NOT_FOUND"}
        ok_probe = (
            st in {400, 403, 404}
            and code != "INVALID_TRADING_TOKEN"
            and not schema_rejected
            and "ROUTE NOT FOUND" not in msg
        )
        check(
            "nested_body_accepted_by_api",
            ok_probe,
            status=st,
            code=code,
            note="404/RESOURCE_NOT_FOUND = schema OK, deal missing",
        )
        check(
            "set_nested_and_get_verify",
            False,
            skipped=True,
            reason="no_open_deal",
        )

    critical = {"build_nested_body", "matcher_nested_positive", "matcher_nested_negative", "email_otp_token"}
    if positions:
        critical.add("set_nested_and_get_verify")
    else:
        critical.add("nested_body_accepted_by_api")
    report["ok"] = all(x["ok"] for x in report["checks"] if x["name"] in critical)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print("WROTE", OUT)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
