#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path

LOG_DIR = Path("dnse_auto_bot/runtime/root_examples_run_logs")
NAMES = [
    "basic_usage",
    "probe_affordable_symbols",
    "place_order_recommended",
    "order_flow",
    "test_all_dnse_client_v2",
    "trading_flow_live_test",
]
RESULT_JSON = {
    "order_flow": "examples/order_flow_results.json",
    "test_all_dnse_client_v2": "examples/test_all_dnse_client_v2_results.json",
    "trading_flow_live_test": "examples/trading_flow_live_test_results.json",
}


def main() -> None:
    summary = json.loads((LOG_DIR / "summary.json").read_text(encoding="utf-8-sig"))
    by_name = {e["name"]: e for e in summary}
    rows = []
    for name in NAMES:
        meta = by_name.get(name, {})
        out = (LOG_DIR / f"{name}.log").read_text(encoding="utf-8", errors="replace") if (LOG_DIR / f"{name}.log").exists() else ""
        err = (LOG_DIR / f"{name}.log.err").read_text(encoding="utf-8", errors="replace") if (LOG_DIR / f"{name}.log.err").exists() else ""
        err_clean = "\n".join(
            ln for ln in err.splitlines()
            if "InsecureRequestWarning" not in ln and "warnings.warn" not in ln
        )
        crash = "Traceback" in out or "Traceback" in err_clean
        fails = [ln.strip() for ln in out.splitlines() if re.search(r"\[FAIL\]|^FAIL\b", ln)]
        passes = [ln.strip() for ln in out.splitlines() if re.search(r"\[PASS\]|^PASS\b|accounts |caught ", ln)]
        result_ok = None
        result_detail = None
        hint = RESULT_JSON.get(name)
        if hint and Path(hint).exists():
            data = json.loads(Path(hint).read_text(encoding="utf-8"))
            if isinstance(data, list):
                bad = [x for x in data if isinstance(x, dict) and x.get("ok") is False]
                good = [x for x in data if isinstance(x, dict) and x.get("ok") is True]
                result_ok = len(bad) == 0
                result_detail = {"pass": len(good), "fail": len(bad), "failed": [x.get("name") for x in bad[:8]]}
            elif isinstance(data, dict) and "steps" in data:
                steps = data["steps"]
                bad = [s for s in steps if not s.get("ok")]
                result_ok = len(bad) == 0
                result_detail = {"steps": len(steps), "failed": [s.get("name") for s in bad]}

        exit_code = meta.get("exit_code")
        if crash:
            status = "CRASH"
        elif exit_code not in (0, None) and exit_code != 0:
            status = "FAIL"
        elif result_ok is False:
            status = "PARTIAL" if passes or (result_detail and result_detail.get("pass", 0) > 0) else "FAIL"
        elif result_ok is True or (exit_code in (0, None) and not fails and not crash):
            status = "OK"
        elif fails:
            status = "PARTIAL"
        else:
            status = "UNKNOWN"

        rows.append({
            "name": name,
            "status": status,
            "exit_code": exit_code,
            "elapsed_sec": meta.get("elapsed_sec"),
            "timed_out": meta.get("timed_out"),
            "result_detail": result_detail,
            "fail_samples": fails[:6],
            "tail": "\n".join(out.splitlines()[-8:]),
            "err_tail": "\n".join(err_clean.splitlines()[-6:]),
        })

    Path(LOG_DIR / "analysis.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    for r in rows:
        print(f"{r['status']:8} {r['name']:28} exit={r['exit_code']} t={r['elapsed_sec']}s")
        if r["result_detail"]:
            print(f"         {r['result_detail']}")
        for f in r["fail_samples"][:4]:
            print(f"         ! {f[:180]}")
        if r["status"] in {"FAIL", "CRASH", "PARTIAL", "UNKNOWN"}:
            for ln in (r["tail"] or "").splitlines()[-4:]:
                print(f"         > {ln[:180]}")
            for ln in (r["err_tail"] or "").splitlines()[-3:]:
                print(f"         E {ln[:180]}")


if __name__ == "__main__":
    main()
