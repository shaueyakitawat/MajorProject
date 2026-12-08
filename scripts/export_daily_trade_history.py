#!/usr/bin/env python3
"""Export the persistent paper-trade ledger and compounded capital history to JSON & SQLite."""

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "nifty_live_snapshots.db"
DEBUG_LOGS_DIR = PROJECT_ROOT / "outputs" / "debug_logs"
OUTPUT_PATH = PROJECT_ROOT / "outputs" / "DAILY_TRADE_HISTORY.json"
DEFAULT_SEED_CAPITAL = 2500000.0
POST_FILTER_START_DATE = "2026-10-12"

_EXTRA_DEBUG_FIELDS = (
    "pair_id",
    "theoretical_edge",
    "entry_model_vol",
    "current_model_vol",
    "surface_peer_count",
    "entry_surface_peer_count",
    "dynamic_tp_pct",
    "dynamic_sl_pct",
    "catastrophic_stop",
    "allocated_margin",
    "entry_friction",
    "estimated_close_cost",
    "max_ret_pct",
    "max_net_return_pct",
    "mispricing_narrowed_pct",
    "theta",
    "vega",
    "broker_order_id",
)


def money(value: float) -> str:
    return f"₹{value:,.2f}" if value >= 0 else f"-₹{abs(value):,.2f}"


def _load_debug_telemetry(debug_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Collect extra debug telemetry keyed by (trade_id, entry_date) from trades_debug_*.jsonl logs."""
    telemetry: dict[tuple[str, str], dict[str, Any]] = {}
    if not debug_dir.exists():
        return telemetry
    for path in sorted(debug_dir.glob("trades_debug_*.jsonl")):
        try:
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("event") not in ("TRADE_OPEN", "TRADE_CLOSE"):
                        continue
                    data = rec.get("data") or {}
                    tid = data.get("trade_id")
                    ets = str(data.get("entry_timestamp") or "")[:10]
                    if not tid or not ets:
                        continue
                    entry = telemetry.setdefault((tid, ets), {})
                    for key in _EXTRA_DEBUG_FIELDS:
                        if data.get(key) is not None:
                            entry[key] = data[key]
        except OSError:
            continue
    return telemetry


def _upsert_capital_ledger(conn: sqlite3.Connection, ledger_rows: list[dict[str, Any]]) -> None:
    """Persist daily compounded capital snapshots inside SQLite nifty_live_snapshots.db."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS capital_ledger (
            trade_date TEXT PRIMARY KEY,
            regime TEXT NOT NULL,
            opening_capital REAL NOT NULL,
            gross_pnl REAL NOT NULL,
            friction_cost REAL NOT NULL,
            net_pnl REAL NOT NULL,
            closing_capital REAL NOT NULL,
            post_filter_cumulative_pnl REAL NOT NULL,
            trades_count INTEGER NOT NULL,
            wins INTEGER NOT NULL,
            losses INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    now_iso = datetime.now().isoformat(timespec="seconds")
    for row in ledger_rows:
        conn.execute(
            """
            INSERT OR REPLACE INTO capital_ledger (
                trade_date, regime, opening_capital, gross_pnl, friction_cost,
                net_pnl, closing_capital, post_filter_cumulative_pnl,
                trades_count, wins, losses, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["date"],
                row["regime"],
                row["opening_capital"],
                row["gross_pnl"],
                row["friction_cost"],
                row["net_pnl"],
                row["closing_capital"],
                row["post_filter_cumulative_pnl"],
                row["trades_count"],
                row["wins"],
                row["losses"],
                now_iso,
            ),
        )
    conn.commit()


def _summarize_day_trades(day_trades: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    side_breakdown: dict[str, dict[str, Any]] = {}
    exit_breakdown: dict[str, dict[str, Any]] = {}
    for tr in day_trades:
        if tr.get("status") != "CLOSED":
            continue
        net = float(tr.get("net_pnl") or 0.0)
        gross = float(tr.get("gross_pnl") or 0.0)
        fric = float(tr.get("friction_cost") or 0.0)
        side = str(tr.get("side") or "UNKNOWN").upper()
        sb = side_breakdown.setdefault(
            side, {"trades": 0, "wins": 0, "losses": 0, "gross_pnl": 0.0, "fees": 0.0, "net_pnl": 0.0}
        )
        sb["trades"] += 1
        sb["wins"] += 1 if net > 0 else 0
        sb["losses"] += 1 if net <= 0 else 0
        sb["gross_pnl"] = round(sb["gross_pnl"] + gross, 2)
        sb["fees"] = round(sb["fees"] + fric, 2)
        sb["net_pnl"] = round(sb["net_pnl"] + net, 2)

        raw_reason = str(tr.get("exit_reason") or "UNKNOWN")
        reason_tag = raw_reason.split("(", 1)[0].strip()
        eb = exit_breakdown.setdefault(reason_tag, {"trades": 0, "net_pnl": 0.0})
        eb["trades"] += 1
        eb["net_pnl"] = round(eb["net_pnl"] + net, 2)
    return side_breakdown, exit_breakdown


def export_history(
    db_path: Path = DB_PATH,
    output_path: Path = OUTPUT_PATH,
    debug_dir: Path = DEBUG_LOGS_DIR,
    seed_capital: float = DEFAULT_SEED_CAPITAL,
    post_filter_start: str = POST_FILTER_START_DATE,
    day_export_date: str | None = None,
) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT *
        FROM live_paper_trades
        ORDER BY substr(entry_timestamp, 1, 10) DESC,
                 entry_timestamp DESC,
                 CAST(REPLACE(trade_id, 'TRD-', '') AS INTEGER) DESC
        """
    ).fetchall()

    debug_telemetry = _load_debug_telemetry(debug_dir)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        item = dict(row)
        tid = item.get("trade_id")
        day_key = (item.get("entry_timestamp") or "unknown")[:10]
        if tid and (tid, day_key) in debug_telemetry:
            item["debug_telemetry"] = debug_telemetry[(tid, day_key)]
        grouped[day_key].append(item)

    # Walk chronologically to compute opening/closing compounded capital per session
    running_equity = round(float(seed_capital), 2)
    post_filter_cum = 0.0
    pre_filter_net = 0.0
    ledger_rows: list[dict[str, Any]] = []
    daily_capital_map: dict[str, dict[str, Any]] = {}

    for day in sorted(grouped):
        day_rows = grouped[day]
        closed = [r for r in day_rows if r.get("status") == "CLOSED"]
        gross = round(sum(float(r.get("gross_pnl") or 0.0) for r in closed), 2)
        fees = round(sum(float(r.get("friction_cost") or 0.0) for r in closed), 2)
        net = round(sum(float(r.get("net_pnl") or 0.0) for r in closed), 2)
        wins = sum(1 for r in closed if float(r.get("net_pnl") or 0.0) > 0)
        losses = len(closed) - wins
        is_post = (day != "unknown" and day >= post_filter_start)
        opening_cap = running_equity
        if is_post:
            post_filter_cum = round(post_filter_cum + net, 2)
            closing_cap = round(seed_capital + post_filter_cum, 2)
            running_equity = closing_cap
            regime = "POST_FILTER"
        else:
            pre_filter_net = round(pre_filter_net + net, 2)
            closing_cap = opening_cap
            regime = "PRE_FILTER_EXCLUDED"

        ledger_row = {
            "date": day,
            "regime": regime,
            "opening_capital": opening_cap,
            "gross_pnl": gross,
            "friction_cost": fees,
            "net_pnl": net,
            "closing_capital": closing_cap,
            "post_filter_cumulative_pnl": post_filter_cum,
            "trades_count": len(closed),
            "wins": wins,
            "losses": losses,
        }
        ledger_rows.append(ledger_row)
        daily_capital_map[day] = ledger_row

    _upsert_capital_ledger(conn, ledger_rows)
    conn.close()

    compounded_capital = round(seed_capital + post_filter_cum, 2)
    json_data: dict[str, Any] = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "total_trades": len(rows),
        "capital_ledger": {
            "base_seed_capital": round(seed_capital, 2),
            "post_filter_start_date": post_filter_start,
            "post_filter_cumulative_net_pnl": post_filter_cum,
            "pre_filter_excluded_net_pnl": pre_filter_net,
            "raw_all_time_net_pnl": round(pre_filter_net + post_filter_cum, 2),
            "compounded_capital": compounded_capital,
            "cash_safety_buffer_20pct": round(compounded_capital * 0.20, 2),
            "trading_margin_80pct": round(compounded_capital * 0.80, 2),
            "next_session_target_2pct": round(compounded_capital * 0.80 * 0.02, 2),
            "daily_equity_progression": ledger_rows,
        },
        "days": {},
    }

    for day in sorted(grouped, reverse=True):
        day_rows = grouped[day]
        closed = [r for r in day_rows if r.get("status") == "CLOSED"]
        open_rows = [r for r in day_rows if r.get("status") == "OPEN"]
        cap_info = daily_capital_map[day]
        side_breakdown, exit_breakdown = _summarize_day_trades(day_rows)
        wr = round((cap_info["wins"] / len(closed)) * 100.0, 2) if closed else 0.0
        roi_pct = round((cap_info["net_pnl"] / cap_info["opening_capital"]) * 100.0, 4) if cap_info["opening_capital"] > 0 else 0.0

        json_data["days"][day] = {
            "regime": cap_info["regime"],
            "opening_capital": cap_info["opening_capital"],
            "closing_capital": cap_info["closing_capital"],
            "daily_return_on_capital_pct": roi_pct,
            "closed_trades": len(closed),
            "open_positions": len(open_rows),
            "winning_trades": cap_info["wins"],
            "losing_trades": cap_info["losses"],
            "win_rate_pct": wr,
            "gross_closed_pnl": cap_info["gross_pnl"],
            "fees": cap_info["friction_cost"],
            "net_closed_pnl": cap_info["net_pnl"],
            "side_breakdown": side_breakdown,
            "exit_reason_breakdown": exit_breakdown,
            "trades": day_rows,
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(json_data, f, indent=2, ensure_ascii=False)
    print(
        f"Wrote {output_path} ({len(rows)} trades across {len(grouped)} days | "
        f"Compounded Capital: {money(compounded_capital)})"
    )

    if day_export_date and day_export_date in json_data["days"]:
        day_payload = {
            "generated": json_data["generated"],
            "date": day_export_date,
            "capital_ledger": {
                "base_seed_capital": json_data["capital_ledger"]["base_seed_capital"],
                "prior_post_filter_pnl": round(post_filter_cum - json_data["days"][day_export_date]["net_closed_pnl"], 2),
                "opening_capital": json_data["days"][day_export_date]["opening_capital"],
                "today_net_pnl": json_data["days"][day_export_date]["net_closed_pnl"],
                "closing_capital": json_data["days"][day_export_date]["closing_capital"],
                "cash_safety_buffer_20pct": json_data["capital_ledger"]["cash_safety_buffer_20pct"],
                "trading_margin_80pct": json_data["capital_ledger"]["trading_margin_80pct"],
                "next_session_target_2pct": json_data["capital_ledger"]["next_session_target_2pct"],
            },
            "session_summary": {k: v for k, v in json_data["days"][day_export_date].items() if k != "trades"},
            "trades": json_data["days"][day_export_date]["trades"],
        }
        day_file = output_path.parent / f"paper_trading_trades_{day_export_date.replace('-', '')}_eod.json"
        with day_file.open("w", encoding="utf-8") as df:
            json.dump(day_payload, df, indent=2, ensure_ascii=False)
        print(f"Wrote {day_file} ({len(day_payload['trades'])} trades for {day_export_date})")

    return json_data


def main() -> None:
    parser = argparse.ArgumentParser(description="Export paper-trading ledger and compounded capital history to JSON.")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="Also write single-day EOD debug JSON for YYYY-MM-DD (default: today)")
    args = parser.parse_args()
    export_history(day_export_date=args.date)


if __name__ == "__main__":
    main()
