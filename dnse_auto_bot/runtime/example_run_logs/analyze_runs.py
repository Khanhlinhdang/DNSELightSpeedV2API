#!/usr/bin/env python3
"""Summarize example_run_logs after batch run."""
from __future__ import annotations

import json
import re
from pathlib import Path

LOG_DIR = Path("dnse_auto_bot/runtime/example_run_logs")
NAMES = [
    "dnse_upstream_smoke",
    "dnse_reverify_all",
    "derivative_auto_trade_bot_paper",
    "smc_full_bot_example_verify",
    "smc_full_bot_example_normal_verify",
    "derivative_ema_strategy",
    "test_set_tp_sl_nested",
    "test_set_tp_sl_position",
    "test_otp_email_token_flow",
    "live_feature_test",
]

RESULT_HINTS = {
    "dnse_upstream_smoke": "dnse_auto_bot/runtime/dnse_sdk_smoke_report.json",
    "dnse_reverify_all": "dnse_auto_bot/runtime/dnse_reverify_report.json",
    "derivative_ema_strategy": "dnse_auto_bot/examples/derivative_ema_results.json",
    "test_set_tp_sl_nested": "dnse_auto_bot/examples/set_tp_sl_nested_results.json",
    "test_set_tp_sl_position": "dnse_auto_bot/examples/set_tp_sl_position_results.json",
    "test_otp_email_token_flow": "dnse_auto_bot/examples/otp_email_token_flow_results.json",
    "live_feature_test": "dnse_auto_bot/examples/live_feature_test_results.json",
    "smc_full_bot_example_verify": "dnse_auto_bot/examples/smc_full_verify_report.json",
    "smc_full_bot_example_normal_verify": "dnse_auto_bot/examples/smc_stock_verify_report.json",
}


def analyze_text(text: str) -> dict:
    fails = []
    passes = 0
    skips = 0
    for ln in text.splitlines():
        u = ln.upper()
        if "INSECUREREQUEST" in u.replace(" ", ""):
            continue
        if re.search(r"\bFAIL\b|TRACEBACK|EXCEPTION:", u) and "WARNING" not in u[:20]:
            fails.append(ln.strip()[:220])
        if re.search(r"\bPASS\b|\bOK\b", u) and "FAIL" not in u:
            passes += 1
        if re.search(r"\bSKIP\b", u):
            skips += 1
    return {"pass_lines": passes, "skip_lines": skips, "fail_lines": fails}


def main() -> None:
    rows = []
    for name in NAMES:
        log = LOG_DIR / f"{name}.log"
        err = LOG_DIR / f"{name}.log.err"
        out = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        er = err.read_text(encoding="utf-8", errors="replace") if err.exists() else ""
        # Drop urllib3 noise from err analysis for crash detection
        er_clean = "\n".join(
            ln for ln in er.splitlines() if "InsecureRequestWarning" not in ln and "warnings.warn" not in ln
        )
        a = analyze_text(out + "\n" + er_clean)
        crash = "Traceback" in er_clean or "Traceback" in out
        hint = RESULT_HINTS.get(name)
        result_ok = None
        result_detail = None
        if hint and Path(hint).exists():
            try:
                data = json.loads(Path(hint).read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if "summary" in data and isinstance(data["summary"], dict):
                        result_ok = data["summary"].get("fail", 0) == 0
                        result_detail = data["summary"]
                    elif "all_ok" in data:
                        result_ok = bool(data["all_ok"])
                        result_detail = {"all_ok": data["all_ok"]}
                    elif "ok" in data:
                        result_ok = bool(data["ok"])
                        result_detail = {"ok": data["ok"], "checks": len(data.get("checks") or [])}
                    elif "errors" in data:
                        result_ok = len(data.get("errors") or []) == 0
                        result_detail = {"errors": data.get("errors"), "rest": list((data.get("rest") or {}).keys())}
                    elif "steps" in data:
                        steps = data["steps"]
                        bad = [s for s in steps if not s.get("ok")]
                        result_ok = len(bad) == 0
                        result_detail = {"steps": len(steps), "failed": [s.get("name") for s in bad]}
            except Exception as exc:
                result_detail = str(exc)

        # Heuristic overall
        if crash:
            status = "CRASH"
        elif result_ok is True:
            status = "OK"
        elif result_ok is False:
            status = "FAIL"
        elif a["fail_lines"] and not a["pass_lines"]:
            status = "FAIL"
        elif a["fail_lines"]:
            status = "PARTIAL"
        elif a["pass_lines"] or "SUMMARY" in out.upper() or "Wrote" in out or "WROTE" in out:
            status = "OK"
        elif len(out.strip()) < 20 and "Error" in er_clean:
            status = "FAIL"
        else:
            status = "UNKNOWN"

        rows.append(
            {
                "name": name,
                "status": status,
                "crash": crash,
                "result_ok": result_ok,
                "result_detail": result_detail,
                "fail_samples": a["fail_lines"][:6],
                "stdout_bytes": len(out),
                "stderr_clean_bytes": len(er_clean),
                "tail_out": "\n".join(out.splitlines()[-12:]),
                "tail_err": "\n".join(er_clean.splitlines()[-8:]),
            }
        )

    outp = LOG_DIR / "analysis.json"
    outp.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"WROTE {outp}\n")
    for r in rows:
        print(f"{r['status']:8} {r['name']}")
        if r["result_detail"]:
            print(f"         result={r['result_detail']}")
        for f in r["fail_samples"][:4]:
            print(f"         ! {f}")
        if r["status"] in {"FAIL", "CRASH", "PARTIAL", "UNKNOWN"} and r["tail_out"]:
            for ln in r["tail_out"].splitlines()[-5:]:
                print(f"         > {ln[:180]}")
        if r["status"] in {"FAIL", "CRASH"} and r["tail_err"]:
            for ln in r["tail_err"].splitlines()[-5:]:
                print(f"         E {ln[:180]}")


if __name__ == "__main__":
    main()
