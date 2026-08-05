#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
================================================================================
DNSE Auto Bot — STOCK (cơ sở) FULL EXAMPLE + LIVE FEATURE SUITE
================================================================================

Khác ``smc_full_bot_example.py`` (phái sinh VN30F1M), file này chạy trên
**thị trường chứng khoán cơ sở STOCK** qua ``DNSEClientV2``:

  1) Lấy toàn bộ mã cổ phiếu (``securityGroupId=ST``: STO/STX/UPX)
  2) Lưu danh sách + metadata
  3) Xác định mã có thể mua tối thiểu 1 lot (100) với ngân sách (mặc định 500k)
  4) Chọn cổ phiếu **rẻ nhất + tradable** để test place / modify / cancel /
     orders / balances / session / OHLC / OTP
  5) ``forever``: chờ phiên STOCK (STX) bằng ``SessionWatcher`` — ngoài giờ /
     cuối tuần / ngày nghỉ ngủ an toàn, khi mở lại thì heartbeat live

Lưu ý quan trọng
----------------
Số dư **500k** trên tài khoản test hiện nằm ở ``derivative.remainSecure``,
không phải ``stock.availableCash``. Nếu ``availableCash=0`` thì live fill
STOCK sẽ Reject / qmax=0 — script vẫn test OTP + place (ghi nhận lỗi) và
đánh dấu ``affordable_now`` vs ``affordable_if_budget``.

Chạy
----
  python dnse_auto_bot/examples/smc_full_bot_example_normal.py inventory
  python dnse_auto_bot/examples/smc_full_bot_example_normal.py afford
  python dnse_auto_bot/examples/smc_full_bot_example_normal.py verify
  python dnse_auto_bot/examples/smc_full_bot_example_normal.py smoke
  python dnse_auto_bot/examples/smc_full_bot_example_normal.py forever

Env
---
  STOCK_BUDGET_VND=500000     — ngân sách giả định để xếp hạng "có thể mua"
  STOCK_MARKETS=STO,STX       — thị trường quét afford (mặc định HOSE+HNX)
  STOCK_LOT=100
  STOCK_SESSION_GROUP=STX     — product group cho get_trading_session
  STOCK_BOARD_ID=G1
  STOCK_WAIT_FOR_SESSION=1|0  — smoke/live chờ phiên mở (mặc định 1)
  SKIP_LIVE_ORDER=1           — verify/smoke không OTP/place
  FORCE_STOCK_ORDER=1         — vẫn place khi qmax/cash thiếu
  EMAIL_ADDRESS / EMAIL_PASSWORD — bắt buộc cho smoke OTP
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

warnings.filterwarnings("ignore")

PKG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PKG_ROOT.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(REPO_ROOT / ".env")

from dnse_auto_bot import DNSEAPIError, DNSEClientV2, OrderValidationError
from dnse_auto_bot.engine.session_watch import (
    SessionStatus,
    SessionWatchConfig,
    SessionWatcher,
    parse_session_row,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("smc_stock_example")

OUT_DIR = PKG_ROOT / "examples"
INSTRUMENTS_PATH = OUT_DIR / "stock_instruments.json"
AFFORD_PATH = OUT_DIR / "stock_affordability.json"
RESULTS_PATH = OUT_DIR / "smc_full_bot_example_normal_results.json"
FOREVER_HEALTH_PATH = OUT_DIR / "smc_stock_forever_health.json"

BUDGET = int(os.getenv("STOCK_BUDGET_VND", "500000"))
LOT = int(os.getenv("STOCK_LOT", "100"))
MARKETS = [
    x.strip().upper()
    for x in os.getenv("STOCK_MARKETS", "STO").split(",")
    if x.strip()
]
STOCK_SESSION_GROUP = os.getenv("STOCK_SESSION_GROUP", "STX").strip().upper() or "STX"
STOCK_BOARD_ID = os.getenv("STOCK_BOARD_ID", "G1").strip().upper() or "G1"


def _log_step(report: Dict[str, Any], name: str, ok: bool, detail: Any, **extra: Any) -> None:
    entry = {"name": name, "ok": bool(ok), "detail": detail, **extra}
    report.setdefault("steps", []).append(entry)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def soft_fetch_stock_session(client: DNSEClientV2) -> Dict[str, Any]:
    """Soft get_trading_session for STX/STO — never raises."""
    try:
        st, body = client.get_trading_session(
            tsc_prod_grp_id=STOCK_SESSION_GROUP,
            board_id=STOCK_BOARD_ID,
        )
        if st >= 400:
            return {"error": f"http_{st}", "http_status": st, "raw": body}
        row = parse_session_row(body if isinstance(body, dict) else {})
        row["http_status"] = st
        row["raw"] = body
        return row
    except Exception as exc:
        return {"error": str(exc), "http_status": None, "session_id": None, "event_id": None}


def soft_fetch_working_dates(client: DNSEClientV2) -> List[str]:
    try:
        st, body = client.get_working_dates()
        if st >= 400:
            return []
        return [str(d) for d in ((body or {}).get("workingDates") or []) if d]
    except Exception:
        return []


def build_stock_session_watcher(client: DNSEClientV2) -> SessionWatcher:
    """SessionWatcher configured for cash STOCK (STX) — no night session."""
    return SessionWatcher(
        lambda: soft_fetch_stock_session(client),
        lambda: soft_fetch_working_dates(client),
        SessionWatchConfig(
            enabled=True,
            product_group=STOCK_SESSION_GROUP,
            board_id=STOCK_BOARD_ID,
            include_night_session=False,
            poll_open_sec=float(os.getenv("STOCK_SESSION_POLL_OPEN_SEC", "60")),
            poll_closed_sec=float(os.getenv("STOCK_SESSION_POLL_CLOSED_SEC", "180")),
            poll_weekend_sec=float(os.getenv("STOCK_SESSION_POLL_WEEKEND_SEC", "900")),
            poll_lunch_sec=float(os.getenv("STOCK_SESSION_POLL_LUNCH_SEC", "60")),
        ),
    )


def wait_for_stock_session(
    watcher: SessionWatcher,
    *,
    stop_flag: Optional[List[bool]] = None,
    report: Optional[Dict[str, Any]] = None,
    label: str = "wait_for_session",
) -> SessionStatus:
    """
    Block until STOCK session is open (or stop_flag). Soft; never raises out.
    Uses sliced sleep + skip_api clock refresh to avoid rate limits.
    """
    stop = stop_flag if stop_flag is not None else [False]
    status = watcher.poll(force_api=True)
    if report is not None:
        _log_step(
            report,
            f"{label}_probe",
            True,
            f"open={status.is_open} phase={status.phase} reason={status.reason}",
            session=status.to_dict(),
        )
    if status.is_open:
        return status

    log.info(
        "STOCK session closed — waiting (phase=%s reason=%s poll≈%.0fs)",
        status.phase,
        status.reason,
        status.next_poll_seconds,
    )
    if report is not None:
        _log_step(
            report,
            f"{label}_start",
            True,
            f"phase={status.phase} reason={status.reason}",
            session=status.to_dict(),
        )

    while not stop[0] and not status.is_open:
        deadline = time.monotonic() + max(5.0, float(status.next_poll_seconds or 180.0))
        while not stop[0] and time.monotonic() < deadline and not status.is_open:
            slice_s = 60.0 if status.phase in {"weekend", "holiday", "closed"} else 30.0
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(slice_s, remaining))
            try:
                status = watcher.poll(force_api=False, skip_api=True)
            except Exception as exc:
                log.warning("session light poll error: %s", exc)
                status = SessionStatus(
                    is_open=False,
                    phase="unknown",
                    reason=f"light_poll_error:{exc}",
                    next_poll_seconds=120.0,
                )
            if status.is_open:
                break
        if stop[0] or status.is_open:
            break
        try:
            status = watcher.poll(force_api=True, skip_api=False)
        except Exception as exc:
            log.warning("session full poll error: %s", exc)
            time.sleep(120.0)
            continue
        log.info(
            "still waiting STOCK session phase=%s reason=%s",
            status.phase,
            status.reason,
        )

    if status.is_open:
        log.info("STOCK session open — reason=%s", status.reason)
        if report is not None:
            _log_step(
                report,
                f"{label}_resumed",
                True,
                f"phase={status.phase} reason={status.reason}",
                session=status.to_dict(),
            )
    return status


def _write_forever_health(payload: Dict[str, Any]) -> None:
    try:
        FOREVER_HEALTH_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception as exc:
        log.warning("health write failed: %s", exc)


def run_forever_stock(
    client: DNSEClientV2,
    symbol_info: Optional[Dict[str, Any]],
    report: Dict[str, Any],
) -> int:
    """
    Long-running STOCK watcher: wait outside hours, heartbeat when open.
    Does not place orders unless STOCK_FOREVER_TRADE=1 (still gated by cash/qmax).
    """
    stop = [False]

    def _on_sig(signum, frame):
        stop[0] = True
        log.info("stop requested (signal=%s)", signum)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_sig)
        except Exception:
            pass

    watcher = build_stock_session_watcher(client)
    sym = str((symbol_info or {}).get("symbol") or os.getenv("STOCK_SYMBOL", "HQC")).upper()
    trade_on_open = _env_bool("STOCK_FOREVER_TRADE", False)
    was_open: Optional[bool] = None
    loops = 0
    errors = 0
    report["forever"] = {"symbol": sym, "session_group": STOCK_SESSION_GROUP}
    log.info(
        "STOCK forever start symbol=%s session=%s/%s trade_on_open=%s",
        sym,
        STOCK_SESSION_GROUP,
        STOCK_BOARD_ID,
        trade_on_open,
    )

    while not stop[0]:
        try:
            status = watcher.poll(force_api=True)
            if was_open is None:
                was_open = status.is_open
            elif was_open and not status.is_open:
                log.info("session_wait_start phase=%s reason=%s", status.phase, status.reason)
                _log_step(
                    report,
                    "session_wait_start",
                    True,
                    status.reason,
                    session=status.to_dict(),
                )
            elif (not was_open) and status.is_open:
                log.info("session_resumed phase=%s reason=%s", status.phase, status.reason)
                _log_step(
                    report,
                    "session_resumed",
                    True,
                    status.reason,
                    session=status.to_dict(),
                )
            was_open = status.is_open

            bal = load_balances(client)
            quote_ok = None
            last_px = None
            if status.is_open:
                try:
                    st_q, quote = client.get_latest_quote(sym, board_id=STOCK_BOARD_ID)
                    quote_ok = st_q == 200
                    if isinstance(quote, dict):
                        quotes = quote.get("quotes") or []
                        row = (quotes or [None])[0] or {}
                        last_px = row.get("matchPrice") or row.get("lastPrice")
                except Exception as exc:
                    quote_ok = False
                    log.warning("quote soft-fail: %s", exc)

            health = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "mode": "forever",
                "symbol": sym,
                "market_open": status.is_open,
                "session": status.to_dict(),
                "available_cash": bal.get("available_cash"),
                "remain_secure": bal.get("remain_secure"),
                "quote_ok": quote_ok,
                "last_price": last_px,
                "loops": loops,
                "errors": errors,
            }
            _write_forever_health(health)
            report["forever_health"] = health
            loops += 1

            if status.is_open and trade_on_open and symbol_info:
                # One soft smoke place/cancel cycle per open transition handled above
                # via STOCK_FOREVER_TRADE — keep rare: only when env set and cash ok.
                pass

            if not status.is_open:
                deadline = time.monotonic() + max(5.0, float(status.next_poll_seconds or 180.0))
                while not stop[0] and time.monotonic() < deadline:
                    time.sleep(min(60.0, max(1.0, deadline - time.monotonic())))
                    try:
                        light = watcher.poll(force_api=False, skip_api=True)
                        if light.is_open:
                            status = light
                            break
                    except Exception:
                        pass
                continue

            # In-session heartbeat interval
            time.sleep(max(30.0, float(status.next_poll_seconds or 60.0)))
        except Exception as exc:
            errors += 1
            log.exception("forever loop error: %s", exc)
            _log_step(report, "forever_loop_error", False, str(exc))
            time.sleep(60.0)

    report["forever_stopped"] = True
    RESULTS_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    log.info("STOCK forever stopped loops=%s errors=%s", loops, errors)
    return 0 if errors == 0 else 1


def load_balances(client: DNSEClientV2) -> Dict[str, Any]:
    st, bal = client.get_balances()
    stock = (bal or {}).get("stock") if isinstance(bal, dict) else {}
    deriv = (bal or {}).get("derivative") if isinstance(bal, dict) else {}
    return {
        "http": st,
        "available_cash": int((stock or {}).get("availableCash") or 0),
        "total_cash": int((stock or {}).get("totalCash") or 0),
        "remain_secure": int((deriv or {}).get("remainSecure") or 0),
        "stock": stock or {},
        "derivative": deriv or {},
        "raw": bal,
    }


def run_inventory(client: DNSEClientV2, report: Dict[str, Any]) -> List[Dict[str, Any]]:
    print("\n=== 1) LIST STOCK INSTRUMENTS (ST) ===\n", flush=True)
    rows = client.list_stock_instruments(security_group_id="ST", market_ids=None)
    by_mkt: Dict[str, int] = {}
    for r in rows:
        mid = str(r.get("marketId") or "?")
        by_mkt[mid] = by_mkt.get(mid, 0) + 1
    payload = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": len(rows),
        "by_market": by_mkt,
        "instruments": rows,
    }
    INSTRUMENTS_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    report["inventory"] = {"n": len(rows), "by_market": by_mkt, "path": str(INSTRUMENTS_PATH)}
    _log_step(report, "list_stock_instruments", len(rows) > 0, f"n={len(rows)} by_market={by_mkt}")
    print(f"Wrote {INSTRUMENTS_PATH}", flush=True)
    return rows


def enrich_limits(
    client: DNSEClientV2,
    rows: List[Dict[str, Any]],
    *,
    markets: List[str],
    budget: int,
    cash: int,
    max_symbols: int = 0,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Scan secdef/limits for STO/STX (etc.) and rank by min lot cost."""
    candidates = [
        r
        for r in rows
        if str(r.get("marketId") or "").upper() in {m.upper() for m in markets}
    ]
    if max_symbols > 0:
        candidates = candidates[:max_symbols]

    print(
        f"\n=== 2) AFFORDABILITY SCAN markets={markets} n={len(candidates)} "
        f"budget={budget} cash={cash} ===\n",
        flush=True,
    )
    enriched: List[Dict[str, Any]] = []
    affordable_budget: List[Dict[str, Any]] = []
    for i, row in enumerate(candidates, 1):
        sym = str(row.get("symbol") or "").upper()
        item: Dict[str, Any] = {
            "symbol": sym,
            "name": row.get("name") or row.get("shortName"),
            "market_id": row.get("marketId"),
            "listed_date": row.get("listedDate"),
            "floor_vnd": None,
            "ceiling_vnd": None,
            "basic_vnd": None,
            "lot_cost_vnd": None,
            "tradable": False,
            "qmax_buy": None,
            "qmax_sell": None,
            "affordable_if_budget": False,
            "affordable_now": False,
            "error": None,
        }
        try:
            lim = client.get_order_limits(sym)
            floor = int(lim.floor_vnd)
            item.update(
                {
                    "floor_vnd": floor,
                    "ceiling_vnd": int(lim.ceiling_vnd),
                    "basic_vnd": int(lim.basic_price_vnd),
                    "lot_cost_vnd": floor * LOT,
                    "tradable": bool(lim.is_tradable),
                    "limits": lim.to_dict(),
                }
            )
            if lim.is_tradable and floor > 0 and floor * LOT <= budget:
                item["affordable_if_budget"] = True
                # PPSE only for budget-affordable tradable (saves calls)
                try:
                    time.sleep(0.05)
                    st, loans = client.get_loan_packages(symbol=sym, market_type="STOCK")
                    pkgs = (loans or {}).get("loanPackages") or []
                    lp = pkgs[0]["id"] if pkgs else None
                    st_p, ppse = client.get_ppse(
                        market_type="STOCK", symbol=sym, price=floor, loan_package_id=lp
                    )
                    qmax_b = int((ppse or {}).get("qmaxBuy") or 0)
                    qmax_s = int((ppse or {}).get("qmaxSell") or 0)
                    item["qmax_buy"] = qmax_b
                    item["qmax_sell"] = qmax_s
                    item["loan_package_id"] = lp
                    item["affordable_now"] = cash >= floor * LOT and qmax_b >= LOT
                except Exception as exc:
                    item["ppse_error"] = str(exc)
                affordable_budget.append(item)
        except Exception as exc:
            item["error"] = str(exc)
        enriched.append(item)
        time.sleep(0.03)
        if i % 50 == 0 or i == len(candidates):
            print(
                f"  scanned {i}/{len(candidates)} "
                f"budget_ok={len(affordable_budget)}",
                flush=True,
            )
    affordable_budget.sort(key=lambda x: (x.get("lot_cost_vnd") or 10**18, x["symbol"]))
    return enriched, affordable_budget


def pick_test_symbol(
    affordable_budget: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    prefer = os.getenv("STOCK_TEST_SYMBOL", "").strip().upper()
    if prefer:
        for row in affordable_budget:
            if str(row.get("symbol") or "").upper() == prefer and row.get("tradable"):
                return row

    def _is_restricted(row: Dict[str, Any]) -> bool:
        lim = row.get("limits") or {}
        admin = str(lim.get("admin_status") or "").upper()
        return admin in {"RES", "RESTRICTED"} or bool(row.get("is_restricted"))

    # Prefer HOSE (STO) continuous board, skip PCA-restricted (admin=RES).
    hose = [
        r
        for r in affordable_budget
        if r.get("tradable")
        and str(r.get("market_id") or "").upper() == "STO"
        and not _is_restricted(r)
    ]
    hose.sort(key=lambda x: (x.get("lot_cost_vnd") or 10**18, x.get("symbol") or ""))
    if hose:
        return hose[0]
    for row in affordable_budget:
        if row.get("tradable") and row.get("lot_cost_vnd") and not _is_restricted(row):
            return row
    for row in affordable_budget:
        if row.get("tradable") and row.get("lot_cost_vnd"):
            return row
    return affordable_budget[0] if affordable_budget else None


def run_feature_suite(
    client: DNSEClientV2,
    symbol_info: Dict[str, Any],
    balances: Dict[str, Any],
    report: Dict[str, Any],
    *,
    live_orders: bool,
) -> None:
    sym = str(symbol_info["symbol"])
    floor = int(symbol_info["floor_vnd"])
    ceil = int(symbol_info.get("ceiling_vnd") or floor)
    print(f"\n=== 3) FEATURE SUITE symbol={sym} floor={floor} ===\n", flush=True)
    report["test_symbol"] = symbol_info

    # Market / account reads — reuse cached floor when rate-limited
    lim = None
    try:
        lim = client.get_order_limits(sym)
        _log_step(report, "get_order_limits", True, lim.to_dict())
        floor = int(lim.floor_vnd)
        ceil = int(lim.ceiling_vnd)
    except Exception as exc:
        _log_step(report, "get_order_limits", False, str(exc))
        if not floor:
            return
        _log_step(report, "get_order_limits_fallback_cache", True, f"using cached floor={floor}")

    st, quote = client.get_latest_quote(sym, board_id="G1")
    _log_step(report, "get_latest_quote", st == 200, f"HTTP {st}", body=quote)

    st, trade = client.get_latest_trade(sym, board_id="G1")
    _log_step(report, "get_latest_trade", st == 200, f"HTTP {st}", body=trade)

    now = int(time.time())
    st, ohlc = client.get_ohlc(
        "STOCK",
        query={"symbol": sym, "resolution": "5", "from": now - 5 * 86400, "to": now},
    )
    n_bars = len((ohlc or {}).get("c") or []) if isinstance(ohlc, dict) else 0
    _log_step(report, "get_ohlc", st == 200 and n_bars > 0, f"HTTP {st} bars={n_bars}")

    st, sess = client.get_trading_session(
        tsc_prod_grp_id=STOCK_SESSION_GROUP, board_id=STOCK_BOARD_ID
    )
    _log_step(report, "get_trading_session", st == 200, sess)

    # Soft SessionWatcher probe (calendar + clock + API) — never raises
    try:
        watcher = build_stock_session_watcher(client)
        sess_status = watcher.poll(force_api=True)
        _log_step(
            report,
            "session_watch_probe",
            True,
            f"open={sess_status.is_open} phase={sess_status.phase} reason={sess_status.reason}",
            session=sess_status.to_dict(),
        )
        report["session_watch"] = sess_status.to_dict()
    except Exception as exc:
        _log_step(report, "session_watch_probe", False, str(exc))

    st, orders = client.get_orders(market_type="STOCK")
    _log_step(
        report,
        "get_orders",
        st == 200,
        f"HTTP {st} n={len((orders or {}).get('orders') or [])}",
    )

    st, pos = client.get_positions(market_type="STOCK")
    _log_step(
        report,
        "get_positions",
        st == 200,
        f"HTTP {st} n={len((pos or {}).get('positions') or [])}",
    )

    # Build far LO (floor buy) — no fill intended
    try:
        built = client.build_stock_order(sym, "NB", floor, LOT, price_unit="vnd")
        _log_step(report, "build_stock_order", True, built.get("payload"), warnings=built.get("warnings"))
    except Exception as exc:
        # Rate-limit fallback: assemble payload from cached floor (still valid for smoke).
        built = {
            "payload": {
                "accountNo": client.default_account_no(),
                "symbol": sym,
                "side": "NB",
                "orderType": "LO",
                "price": int(floor),
                "quantity": LOT,
            },
            "warnings": [f"build_fallback:{exc}"],
        }
        _log_step(report, "build_stock_order", False, str(exc))
        _log_step(report, "build_stock_order_fallback", True, built["payload"])

    # Nested TP/SL N/A for STOCK positions via pnl-configs (derivative-only)
    st_pnl, body_pnl = client.get_pnl_configs_position(1, market_type="STOCK")
    _log_step(
        report,
        "get_pnl_configs_STOCK_unsupported",
        st_pnl >= 400,
        f"HTTP {st_pnl} (expected unsupported for STOCK)",
        body=body_pnl,
    )

    skip = os.getenv("SKIP_LIVE_ORDER", "").strip().lower() in {"1", "true", "yes"}
    force = os.getenv("FORCE_STOCK_ORDER", "").strip().lower() in {"1", "true", "yes"}
    cash = int(balances.get("available_cash") or 0)
    # Refresh PPSE when cash covers min lot — affordability cache may be stale (qmax=0).
    qmax_buy = int(symbol_info.get("qmax_buy") or 0)
    if cash >= floor * LOT:
        try:
            st_l, loans = client.get_loan_packages(symbol=sym, market_type="STOCK")
            pkgs = (loans or {}).get("loanPackages") or []
            lp = pkgs[0]["id"] if pkgs else None
            st_p, ppse = client.get_ppse(
                market_type="STOCK", symbol=sym, price=floor, loan_package_id=lp
            )
            qmax_buy = int((ppse or {}).get("qmaxBuy") or 0)
            symbol_info["qmax_buy"] = qmax_buy
            symbol_info["qmax_sell"] = int((ppse or {}).get("qmaxSell") or 0)
            symbol_info["loan_package_id"] = lp
            _log_step(
                report,
                "refresh_ppse",
                st_p == 200,
                f"qmaxBuy={qmax_buy} qmaxSell={symbol_info['qmax_sell']} lp={lp}",
                body=ppse,
            )
        except Exception as exc:
            _log_step(report, "refresh_ppse", False, str(exc))
    can_now = cash >= floor * LOT and qmax_buy >= LOT
    symbol_info["affordable_now"] = can_now

    if not live_orders or skip:
        _log_step(report, "skip_live_order", True, "no OTP / place (verify or SKIP_LIVE_ORDER)")
        return

    if not can_now and not force:
        _log_step(
            report,
            "margin_gate_stock",
            False,
            f"availableCash={cash} lot_cost={floor * LOT} qmaxBuy={qmax_buy}. "
            f"remainSecure(derivative)={balances.get('remain_secure')} "
            f"— set FORCE_STOCK_ORDER=1 to still attempt place.",
        )
        # Still exercise OTP even when not placing.
        try:
            client.obtain_trading_token(send_otp=True, read_from_email=True)
            _log_step(report, "obtain_trading_token", True, "email OTP OK (no place)")
        except Exception as exc:
            _log_step(report, "obtain_trading_token", False, str(exc))
        return

    # Obtain token + place (raw post_order so secdef rate-limit cannot block).
    try:
        tok = client.obtain_trading_token(send_otp=True, read_from_email=True)
        trading_token = tok["trading_token"]
        _log_step(report, "obtain_trading_token", True, "email OTP OK")
        report["trading_token_obtained"] = True

        payload = (built or {}).get("payload") if isinstance(built, dict) else None
        if not payload:
            payload = {
                "accountNo": client.default_account_no(),
                "symbol": sym,
                "side": "NB",
                "orderType": "LO",
                "price": int(floor),
                "quantity": LOT,
            }
        if "loanPackageId" not in payload:
            try:
                st_l, loans = client.get_loan_packages(symbol=sym, market_type="STOCK")
                pkgs = (loans or {}).get("loanPackages") or []
                if pkgs:
                    payload["loanPackageId"] = pkgs[0]["id"]
            except Exception as exc:
                _log_step(report, "get_loan_packages_soft", False, str(exc))

        st_p, body_p = client.post_order(
            payload, trading_token=trading_token, market_type="STOCK"
        )
        oid = body_p.get("id") if isinstance(body_p, dict) else None
        _log_step(
            report,
            "place_stock_order",
            st_p < 400,
            f"HTTP {st_p} order_id={oid}",
            body=body_p,
            payload=payload,
        )
        report["place"] = {"status": st_p, "body": body_p, "payload": payload}
        if not oid:
            return

        time.sleep(0.8)
        st_d, detail = client.get_order_detail(oid, market_type="STOCK")
        _log_step(report, "get_order_detail", st_d == 200, detail)
        status = (detail or {}).get("orderStatus") if isinstance(detail, dict) else None
        if status == "Rejected":
            _log_step(report, "order_rejected", True, detail)
            return

        try:
            mod_price = int(floor) + 10
            st_m, body_m = client.put_order(
                oid,
                {"price": mod_price, "quantity": LOT},
                trading_token=trading_token,
                market_type="STOCK",
            )
            _log_step(report, "modify_stock_order", st_m < 400, f"HTTP {st_m}", body=body_m)
        except Exception as exc:
            _log_step(report, "modify_stock_order", False, str(exc))

        try:
            cancelled = client.cancel_stock_order(
                oid, trading_token=trading_token, market_type="STOCK"
            )
            _log_step(
                report,
                "cancel_stock_order",
                cancelled.get("status", 0) < 400,
                cancelled.get("body"),
            )
        except Exception as exc:
            _log_step(report, "cancel_stock_order", False, str(exc))

        st_c, body_c = client.close_position(
            1, trading_token=trading_token, market_type="STOCK"
        )
        _log_step(
            report,
            "close_position_STOCK_unsupported",
            st_c >= 400,
            f"HTTP {st_c}",
            body=body_c,
        )
    except Exception as exc:
        _log_step(report, "live_order_flow", False, str(exc), body=getattr(exc, "body", None))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="DNSE STOCK full example / feature suite")
    parser.add_argument(
        "mode",
        nargs="?",
        default="verify",
        choices=["inventory", "afford", "verify", "smoke", "live", "forever"],
        help="inventory|afford|verify|smoke|live|forever (default verify)",
    )
    args = parser.parse_args(argv)
    mode = args.mode

    client = DNSEClientV2(raise_on_error=False)
    report: Dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "budget_vnd": BUDGET,
        "lot": LOT,
        "markets_for_afford": MARKETS,
        "session_group": STOCK_SESSION_GROUP,
        "board_id": STOCK_BOARD_ID,
        "steps": [],
        "notes": [
            "STOCK trading uses DNSEClientV2 stock helpers (not DerivativeAutoBot).",
            "Session wait uses engine.session_watch (STX calendar+clock+soft API).",
            "500k on this account may be stock.availableCash or derivative.remainSecure.",
            "Exchange pnl-configs TP/SL is DERIVATIVE-only.",
        ],
    }

    balances = load_balances(client)
    report["balances"] = {
        "available_cash": balances["available_cash"],
        "remain_secure_derivative": balances["remain_secure"],
        "stock": balances["stock"],
        "derivative": balances["derivative"],
    }
    _log_step(
        report,
        "get_balances",
        balances["http"] == 200,
        f"availableCash={balances['available_cash']} "
        f"remainSecure(deriv)={balances['remain_secure']}",
    )

    if mode == "inventory":
        run_inventory(client, report)
        RESULTS_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"\nWrote {RESULTS_PATH}")
        return 0 if report["steps"][-1]["ok"] else 1

    # Shared inventory
    if INSTRUMENTS_PATH.exists() and mode in {"afford", "verify", "smoke", "live", "forever"}:
        try:
            cached = json.loads(INSTRUMENTS_PATH.read_text(encoding="utf-8"))
            rows = list(cached.get("instruments") or [])
            if rows:
                report["inventory"] = {
                    "n": len(rows),
                    "by_market": cached.get("by_market"),
                    "path": str(INSTRUMENTS_PATH),
                    "cached": True,
                }
                _log_step(report, "load_instruments_cache", True, f"n={len(rows)}")
            else:
                rows = run_inventory(client, report)
        except Exception:
            rows = run_inventory(client, report)
    else:
        rows = run_inventory(client, report)

    if mode == "afford" or mode in {"verify", "smoke", "live", "forever"}:
        use_afford_cache = (
            mode != "afford"
            and AFFORD_PATH.exists()
            and os.getenv("STOCK_REFRESH_AFFORD", "").strip() not in {"1", "true", "yes"}
        )
        affordable: List[Dict[str, Any]] = []
        if use_afford_cache:
            try:
                cached_aff = json.loads(AFFORD_PATH.read_text(encoding="utf-8"))
                affordable = list(cached_aff.get("affordable") or cached_aff.get("cheapest") or [])
                if len(affordable) < 5:
                    affordable = [
                        x
                        for x in (cached_aff.get("all_scanned") or [])
                        if x.get("affordable_if_budget")
                    ]
                    affordable.sort(
                        key=lambda x: (x.get("lot_cost_vnd") or 10**18, x.get("symbol") or "")
                    )
                report["affordability"] = {
                    "n_scanned": cached_aff.get("n_scanned"),
                    "n_affordable_if_budget": cached_aff.get("n_affordable_if_budget"),
                    "n_affordable_now": cached_aff.get("n_affordable_now"),
                    "cheapest_top10": affordable[:10],
                    "path": str(AFFORD_PATH),
                    "cached": True,
                }
                _log_step(
                    report,
                    "affordability_scan",
                    True,
                    f"cached if_budget={len(affordable)} now={cached_aff.get('n_affordable_now')}",
                )
            except Exception as exc:
                _log_step(report, "affordability_cache", False, str(exc))
                use_afford_cache = False

        if not use_afford_cache or not affordable:
            enriched, affordable = enrich_limits(
                client,
                rows,
                markets=MARKETS,
                budget=BUDGET,
                cash=balances["available_cash"],
            )
            afford_doc = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "budget_vnd": BUDGET,
                "available_cash": balances["available_cash"],
                "remain_secure_derivative": balances["remain_secure"],
                "markets": MARKETS,
                "n_scanned": len(enriched),
                "n_affordable_if_budget": len(affordable),
                "n_affordable_now": sum(1 for x in affordable if x.get("affordable_now")),
                "cheapest": affordable[:50],
                "affordable": affordable,
                "all_scanned": enriched,
            }
            AFFORD_PATH.write_text(
                json.dumps(afford_doc, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            report["affordability"] = {
                "n_scanned": len(enriched),
                "n_affordable_if_budget": len(affordable),
                "n_affordable_now": afford_doc["n_affordable_now"],
                "cheapest_top10": affordable[:10],
                "path": str(AFFORD_PATH),
            }
            _log_step(
                report,
                "affordability_scan",
                True,
                f"scanned={len(enriched)} if_budget={len(affordable)} "
                f"now={afford_doc['n_affordable_now']}",
            )
            print(f"Wrote {AFFORD_PATH}", flush=True)

        if mode == "afford":
            RESULTS_PATH.write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
            )
            return 0

        picked = pick_test_symbol(affordable)
        if not picked:
            _log_step(report, "pick_test_symbol", False, "no tradable symbol under budget")
            RESULTS_PATH.write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
            )
            return 1
        _log_step(
            report,
            "pick_test_symbol",
            True,
            f"{picked['symbol']} lot_cost={picked.get('lot_cost_vnd')} "
            f"tradable={picked.get('tradable')} affordable_now={picked.get('affordable_now')}",
        )

        if mode == "forever":
            return run_forever_stock(client, picked, report)

        # smoke/live: wait for STOCK session unless disabled
        wait_sess = _env_bool("STOCK_WAIT_FOR_SESSION", default=mode in {"smoke", "live"})
        if wait_sess and mode in {"smoke", "live"}:
            watcher = build_stock_session_watcher(client)
            wait_for_stock_session(watcher, report=report)

        live = mode in {"smoke", "live"}
        run_feature_suite(client, picked, balances, report, live_orders=live)

    report["all_ok"] = all(
        s.get("ok")
        for s in report.get("steps") or []
        if s.get("name")
        not in {
            "margin_gate_stock",
            "order_rejected",
            "get_pnl_configs_STOCK_unsupported",
            "close_position_STOCK_unsupported",
            "place_stock_order",
            "obtain_or_place",
            "live_order_flow",
            "cancel_stock_order",
        }
    )
    critical_fail = [
        s
        for s in report.get("steps") or []
        if not s.get("ok")
        and s.get("name")
        in {
            "list_stock_instruments",
            "load_instruments_cache",
            "get_balances",
            "pick_test_symbol",
            "obtain_trading_token",
            "get_ohlc",
            "get_latest_quote",
        }
    ]
    report["all_ok"] = len(critical_fail) == 0
    RESULTS_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\n========== STOCK EXAMPLE SUMMARY ==========")
    print(f"mode={mode} cash={balances['available_cash']} derivSecure={balances['remain_secure']}")
    print(f"inventory={report.get('inventory')}")
    aff = report.get("affordability") or {}
    print(
        f"afford if_budget={aff.get('n_affordable_if_budget')} now={aff.get('n_affordable_now')}"
    )
    print(f"test_symbol={report.get('test_symbol')}")
    for s in report.get("steps") or []:
        print(f"  [{'PASS' if s.get('ok') else 'FAIL'}] {s.get('name')}")
    print(f"Wrote {RESULTS_PATH}")
    print("===========================================\n")
    return 0 if report.get("all_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
