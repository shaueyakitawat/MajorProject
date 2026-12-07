"""
backend/services/risk_service.py
================================================================================
Institutional Portfolio Risk, Scenario Stress-Testing & Greek Sensitivity Engine.
Evaluates portfolio exposure against spot shifts, volatility shocks, and time decay.
================================================================================
"""

import math
from datetime import datetime
from typing import Dict, List, Any
from backend.services.trade_service import get_trades_overview
from backend.services.option_chain_service import get_spot_price
from backend.services.pricing_service import calculate_greeks, calculate_ttm_years
from backend.services.cost_engine import IndianDerivativesCostEngine


def get_portfolio_risk_report() -> Dict[str, Any]:
    """
    Computes real-time portfolio risk telemetry based on active open positions in SQLite.
    Includes Greek sensitivities, stress scenarios, and loss limits.
    """
    trades = get_trades_overview()
    today_date = datetime.now().date()
    active_positions = []
    for pos in trades.get("active_positions", []):
        # Exclude expired legacy open positions whose expiry date has already passed
        exp_str = str(pos.get("expiry") or "").strip()
        if exp_str:
            try:
                import dateutil.parser as _dp
                if _dp.parse(exp_str).date() < today_date:
                    continue
            except Exception:
                pass
        active_positions.append(pos)

    spot = get_spot_price("NIFTY") or 22936.75

    lot_size = 65
    port_delta = 0.0
    port_gamma = 0.0
    port_theta = 0.0
    port_vega = 0.0
    gross_notional = 0.0
    margin_used = 0.0

    for pos in active_positions:
        side = str(pos.get("side") or "BUY").upper()
        side_mult = 1 if side == "BUY" else -1
        qty = pos.get("qty", lot_size)
        strike = float(pos.get("strike") or spot)
        ltp = float(pos.get("current_price") or pos.get("entry_price") or 100.0)
        inst = str(pos.get("instrument") or "").upper()
        opt_type_raw = str(pos.get("option_type") or "").lower()
        is_call = (opt_type_raw == "call") or ("CALL" in inst) or ("CE" in inst)
        opt_type = "call" if is_call else "put"

        ttm = calculate_ttm_years(str(pos.get("expiry") or "")) if pos.get("expiry") else (7.0 / 365.0)
        greeks = calculate_greeks(spot=spot, strike=strike, time_to_expiry=ttm, risk_free_rate=0.0665, volatility=0.145, option_type=opt_type)

        port_delta += greeks["delta"] * side_mult * qty
        port_gamma += greeks["gamma"] * side_mult * qty
        port_theta += greeks["theta"] * side_mult * qty
        port_vega += greeks["vega"] * side_mult * qty
        gross_notional += strike * qty
        if side == "SELL":
            num_lots = max(1, qty // lot_size)
            margin_used += min(175000.0, max(135000.0, 140000.0 + ltp * lot_size)) * num_lots
        else:
            margin_used += ltp * qty

    # Stress Test Matrix: Spot Shocks (-3%, -2%, -1%, 0%, +1%, +2%, +3%) vs Vol Shocks (-20%, 0%, +20%)
    spot_shocks_pct = [-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03]
    vol_shocks_pct = [-0.20, 0.0, 0.20]

    stress_scenarios = []
    for s_pct in spot_shocks_pct:
        row = {"spot_shift_pct": f"{s_pct*100:+.1f}%", "spot_price": round(spot * (1 + s_pct), 2)}
        for v_pct in vol_shocks_pct:
            col_key = f"vol_{int(v_pct*100):+d}%"
            # Delta PnL + Gamma PnL + Vega PnL
            d_spot = spot * s_pct
            d_vol = 0.1543 * v_pct
            pnl_est = (port_delta * d_spot) + (0.5 * port_gamma * (d_spot ** 2)) + (port_vega * (d_vol * 100))
            row[col_key] = round(pnl_est, 2)
        stress_scenarios.append(row)

    summary = trades.get("summary", {})
    capital_base = float(summary.get("capital_base") or 2500000.0)
    cash_floor = round(capital_base * 0.20, 2)
    free_margin = max(0.0, capital_base - cash_floor - margin_used)

    return {
        "status": "COMPLIANT" if abs(port_delta) <= 50.0 else "DELTA_EXCEEDED",
        "underlying_spot": round(spot, 2),
        "capital_base": capital_base,
        "cash_buffer_floor": cash_floor,
        "free_margin": round(free_margin, 2),
        "margin_used": round(margin_used, 2),
        "active_contracts_count": len(active_positions),
        "gross_notional": round(gross_notional, 2),
        "greeks": {
            "portfolio_delta": round(port_delta, 2),
            "portfolio_gamma": round(port_gamma, 5),
            "portfolio_daily_theta": round(port_theta, 2),
            "portfolio_vega": round(port_vega, 2)
        },
        "limits": {
            "delta_neutral_bound": "|Δ| ≤ 50 NIFTY",
            "delta_neutral_status": "COMPLIANT" if abs(port_delta) <= 50.0 else "BREACHED",
            "daily_loss_limit": "₹15,000.00 (0.6%)",
            "max_margin_utilization": "80.0% of Capital Base"
        },
        "stress_scenarios": stress_scenarios,
        "active_positions": active_positions
    }

