#!/usr/bin/env python3
"""
scripts/live_paper_trader.py — Autonomous Live Options Mispricing & Paper Trading Engine
========================================================================================
Institutional backend execution terminal for NIFTY 50 options mispricing detection,
delta-neutral paper trading, intraday position management, and statistical accuracy scoring.

Designed for live market testing during NSE market hours (09:15 - 15:30 IST).
Empirical validation engine for IEEE Transactions quantitative paper.
"""

import os
import sys
import time
import math
import json
import queue
import signal
import sqlite3
import argparse
import threading
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from pathlib import Path
from datetime import datetime, timezone
import pandas as pd
import numpy as np

# Ensure project root in python path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.services.option_chain_service import get_spot_price, get_full_chain, get_multi_expiry_chains
from backend.services.volatility_service import forecast_volatility
from backend.services.pricing_service import black_scholes_price, calculate_greeks, calculate_ttm_years
from backend.services.regime_service import classify_volatility_regime
from backend.services.mispricing_service import detect_mispricing
from backend.services.cost_engine import IndianDerivativesCostEngine
from backend.services.debug_log_service import log_trade_event

OUTPUT_DIR = PROJECT_ROOT / "outputs"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = PROJECT_ROOT / "data" / "nifty_live_snapshots.db"
AUDIT_CSV_PATH = OUTPUT_DIR / "live_paper_trades_audit.csv"


PID_FILE = PROJECT_ROOT / "data" / "live_paper_trader.pid"


def acquire_process_lock():
    """Ensure only ONE live paper trader daemon runs at any given time to eliminate file & terminal thrashing."""
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        if PID_FILE.exists():
            try:
                old_pid = int(PID_FILE.read_text().strip())
                if old_pid != os.getpid():
                    os.kill(old_pid, 0)
                    print(f"⚠️ [SINGLETON LOCK] Found existing daemon PID {old_pid}. Terminating old process to prevent duplicate execution & file flickering...")
                    os.kill(old_pid, signal.SIGTERM)
                    time.sleep(1.0)
            except (OSError, ValueError):
                pass
        PID_FILE.write_text(str(os.getpid()))
    except Exception as e:
        print(f"[PID LOCK NOTICE] {e}")


def release_process_lock():
    try:
        if PID_FILE.exists():
            pid = int(PID_FILE.read_text().strip())
            if pid == os.getpid():
                PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def calculate_dynamic_volatility_target_and_stop(
    entry_price: float,
    fair_price: float,
    side: str,
    fused_vol: float = 0.16,
    tick_vol: float = 0.12,
    regime: str = "NORMAL_VOL",
    delta: float = 0.30,
    theta: float = -10.0,
    base_tp_pct: float = 28.0,
    base_sl_pct: float = 9.5
) -> tuple[float, float, float, float, float, str]:
    """
    Dynamic Volatility-Adaptive Target & Stop-Loss Engine with Positive Payoff Asymmetry:
    
    1. Positive Asymmetric Risk:Reward (1 : 2.7 to 1 : 3.5):
       - Stop loss is strictly bounded between 8.5% and 10.5% maximum (hard institutional tight stop).
       - Profit targets expand dynamically between 25.0% and 38.0%.
       - Emergency catastrophic circuit breaker triggers at 12.5% maximum dislocation.
       
    2. Market Fluctuation Violence Scaling:
       - Uses live multi-factor fused volatility (sigma_fused), tick shock volatility (sigma_tick),
         and market regime to dynamically calibrate TP/SL bands within safety bounds.
    """
    tick = 0.05
    baseline_vol = 0.12  # Standard calm annual volatility for NIFTY
    max_stop_loss_pct = 10.0 if side == "SELL" else 8.5

    # 1. Measure market fluctuation violence
    active_vol = max(fused_vol, tick_vol)
    vol_ratio = active_vol / baseline_vol if baseline_vol > 0 else 1.0
    if regime == "EXTREME_VOL":
        vol_ratio += 0.06
    elif regime == "HIGH_VOL":
        vol_ratio += 0.03
    vol_ratio = max(0.92, min(1.25, vol_ratio))

    # 2. Premium / Moneyness elasticity
    if entry_price < 50.0:
        price_factor = 1.04
    elif entry_price <= 120.0:
        price_factor = 1.00
    else:
        price_factor = 0.96

    # 3. Dynamic percentages (Positive Asymmetric R:R 1:2.7 to 1:3.8)
    # BUY capped at <= 8.5% to limit theta drag; SELL allows up to 10.0% so normal 20-25pt intraday noise has room to mean-revert.
    sl_cap = max_stop_loss_pct
    dynamic_sl_pct = (base_sl_pct if side == "SELL" else min(base_sl_pct, 8.5)) * vol_ratio * price_factor
    dynamic_sl_pct = max(8.0 if side == "BUY" else 8.5, min(sl_cap, dynamic_sl_pct))

    dynamic_tp_pct = base_tp_pct * vol_ratio * price_factor
    dynamic_tp_pct = max(25.0, min(38.0, dynamic_tp_pct))

    if side == "SELL":
        mispricing_gap = max(0.0, entry_price - fair_price)
        # Quant Target: Realistic institutional profit capture between 25% and 38% premium decay
        raw_target_decay = max(entry_price * (dynamic_tp_pct / 100.0), mispricing_gap)
        target_decay_pts = min(entry_price * 0.38, max(entry_price * 0.25, raw_target_decay))
        raw_target = max(0.05, entry_price - target_decay_pts)
        target_price = round(round(raw_target / tick) * tick, 2)
        target_decay = entry_price - target_price

        # Strict hard stop (8.5% to 10.0% maximum)
        stop_allowance = entry_price * (dynamic_sl_pct / 100.0)
        raw_stop = entry_price + stop_allowance
        stop_price = round(round(raw_stop / tick) * tick, 2)

        catastrophic_stop = round(entry_price * 1.12, 2)
        dynamic_tp_pct = round((target_decay / entry_price) * 100.0, 1) if entry_price > 0 else 28.0
        dynamic_sl_pct = round((stop_allowance / entry_price) * 100.0, 1) if entry_price > 0 else 9.5

        rationale = (
            f"Quant BSM Fair Target: Captures ₹{target_decay:.2f} Alpha ({dynamic_tp_pct:.1f}% decay), "
            f"Invalidation Bound @ ₹{stop_price:.2f} (+{dynamic_sl_pct:.1f}% tight stop)"
        )
    else:
        mispricing_gap = max(0.0, fair_price - entry_price)
        # For BUY: Target captures at least +28% gain or model fair value
        target_gain_pts = max(entry_price * (dynamic_tp_pct / 100.0), mispricing_gap)
        raw_target = entry_price + target_gain_pts
        target_price = round(round(raw_target / tick) * tick, 2)
        target_gain = target_price - entry_price

        # Strict hard stop (8.0% to 8.5% maximum)
        stop_allowance = entry_price * (dynamic_sl_pct / 100.0)
        raw_stop = max(0.05, entry_price - stop_allowance)
        stop_price = round(round(raw_stop / tick) * tick, 2)

        catastrophic_stop = round(max(0.05, entry_price * 0.89), 2)
        dynamic_tp_pct = round((target_gain / entry_price) * 100.0, 1) if entry_price > 0 else 28.0
        dynamic_sl_pct = round((stop_allowance / entry_price) * 100.0, 1) if entry_price > 0 else 8.5

        rationale = (
            f"Quant BSM Fair Target: Captures ₹{target_gain:.2f} Alpha (+{dynamic_tp_pct:.1f}% gain), "
            f"Invalidation Bound @ ₹{stop_price:.2f} (-{dynamic_sl_pct:.1f}% tight stop)"
        )

    return target_price, stop_price, catastrophic_stop, dynamic_tp_pct, dynamic_sl_pct, rationale


def calculate_realistic_target_and_stop(
    entry_price: float,
    fair_price: float,
    side: str,
    take_profit_pct: float = 25.0,
    stop_loss_pct: float = 20.0,
    delta: float = 0.20,
    theta: float = -10.0,
    fused_vol: float = 0.16,
    tick_vol: float = 0.12,
    regime: str = "NORMAL_VOL"
) -> tuple[float, float, str]:
    tp, sl, _, _, _, rat = calculate_dynamic_volatility_target_and_stop(
        entry_price, fair_price, side, fused_vol, tick_vol, regime, delta, theta, take_profit_pct, stop_loss_pct
    )
    return tp, sl, rat


def format_inr(val: float, include_sign: bool = False) -> str:
    """Format currency in clean, standard Indian Rupee notation (e.g. +₹120.50, -₹320.51, ₹44.32)."""
    if val is None:
        return "₹0.00"
    if val < 0:
        return f"-₹{abs(val):,.2f}"
    elif val > 0 and include_sign:
        return f"+₹{val:,.2f}"
    else:
        return f"₹{val:,.2f}"


def estimate_round_trip_friction(entry_price: float, exit_price: float, side: str, qty: int) -> float:
    """Estimate modeled entry and exit statutory/exchange costs using IndianDerivativesCostEngine."""
    today_str = datetime.now().strftime("%Y-%m-%d")
    breakdown = IndianDerivativesCostEngine.calculate_round_trip_friction(
        entry_date=today_str,
        exit_date=today_str,
        entry_price=entry_price,
        exit_price=exit_price,
        side=side.upper(),
        qty=qty,
    )
    return float(breakdown.total_friction)


def is_fee_viable_candidate(candidate: dict, side: str, qty: int) -> bool:
    """Reject theoretical edges that cannot survive modeled costs, execution spread, and theta bleed."""
    entry_price = candidate["ask"] if side == "BUY" else candidate["bid"]
    fair_price = candidate["fair_price"]
    actual_edge_pts = abs(entry_price - fair_price)
    actual_edge_rupees = actual_edge_pts * qty

    # Discard sub-2.5 point noise that cannot reliably clear bid-ask spread and round-trip slippage
    if actual_edge_pts < 2.5:
        return False

    round_trip_cost = estimate_round_trip_friction(entry_price, fair_price, side, qty)
    min_ratio = 2.2 if side == "SELL" else 2.5
    # Scale minimum gross edge proportionally with position qty so 1-lot/2-lot BUY trades (ask > ₹80)
    # are judged on true per-lot edge (~₹2.3/qty, >= ₹160 floor) instead of a fixed 3-lot ₹450 bar.
    min_gross = min(450.0, max(160.0, float(qty) * 2.3))

    return (actual_edge_rupees >= round_trip_cost * min_ratio) and (actual_edge_rupees >= min_gross)


def compute_calendar_aligned_5m_rv(close_5m: pd.Series | None) -> float | None:
    """
    Compute unbiased NSE 24-hour realized volatility from 5-minute prices by
    separating same-session intraday returns (annualized by 74 five-minute return
    intervals per 375-min NSE session = 18,648/yr) from close-to-open overnight gaps
    (annualized per overnight transition, 252/yr). Prevents fractional-day gap spikes
    and 78-bar US session scaling from distorting NSE intraday volatility.
    """
    if close_5m is None or len(close_5m) < 10:
        return None
    prices = pd.to_numeric(close_5m, errors="coerce").dropna()
    if len(prices) < 10:
        return None

    idx = prices.index
    if isinstance(idx, pd.DatetimeIndex):
        if idx.tz is not None:
            idx = idx.tz_convert("Asia/Kolkata")
        dates = pd.Series(idx.date, index=prices.index)
        log_ret = np.log(prices / prices.shift(1))
        same_day = (dates == dates.shift(1))
        intra_ret = log_ret[same_day].dropna()
        gap_ret = log_ret[~same_day].dropna()

        if len(intra_ret) < 5:
            return None

        var_intra = 252.0 * (74.0 / len(intra_ret)) * float(np.sum(np.square(intra_ret)))
        var_gap = (252.0 * (1.0 / len(gap_ret)) * float(np.sum(np.square(gap_ret)))) if len(gap_ret) > 0 else 0.0
        total_rv = math.sqrt(max(0.0, var_intra + var_gap))
        return float(total_rv) if math.isfinite(total_rv) and total_rv > 0 else None

    # Non-datetime fallback scaled to exact 252 * 74 NSE 5-minute return bars/year
    log_ret = np.log(prices / prices.shift(1)).dropna()
    if len(log_ret) < 5:
        return None
    rv = float(np.sqrt(np.sum(np.square(log_ret)))) * math.sqrt((252.0 * 74.0) / len(log_ret))
    return rv if math.isfinite(rv) and rv > 0 else None


def _estimate_surface_and_local_iv(
    chain_list: list[dict],
    option_type: str,
    strike: float,
    spot: float,
    forecast_volatility: float,
    is_front_expiry: bool = True,
) -> tuple[float, float, int]:
    """Compute (surface_iv, pure_local_iv, peer_count) via leave-one-out weighted regression."""
    if spot <= 0 or strike <= 0 or forecast_volatility <= 0:
        return forecast_volatility, forecast_volatility, 0

    log_moneyness = math.log(strike / spot)
    if option_type.lower() == "put":
        skew_adj = max(-0.015, min(0.080, -0.25 * log_moneyness))
    else:
        skew_adj = max(-0.015, min(0.035, -0.08 * log_moneyness))

    peers = []
    for item in chain_list:
        peer_strike = item.get("strike")
        peer = item.get(option_type)
        if peer_strike is None or peer is None or float(peer_strike) == float(strike):
            continue
        peer_iv = peer.get("iv")
        peer_ltp = peer.get("ltp", 0.0)
        if peer_iv is None or peer_ltp is None:
            continue
        try:
            peer_strike_f = float(peer_strike)
            peer_iv = float(peer_iv)
            peer_ltp = float(peer_ltp)
            signed_dx = math.log(peer_strike_f / strike)
            distance = abs(signed_dx)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if not (0.05 <= peer_iv <= 0.80 and peer_ltp > 0 and 0 < distance <= 0.040):
            continue
        peers.append((distance, signed_dx, peer_iv))

    if len(peers) < 3:
        fair_iv = float(max(0.05, min(0.80, forecast_volatility + skew_adj)))
        return fair_iv, fair_iv, len(peers)

    peers.sort(key=lambda pair: pair[0])
    peers = peers[:8]

    sw = sx = sy = sxx = sxy = 0.0
    min_dx, max_dx = 1e9, -1e9
    for d, dx, piv in peers:
        w = 1.0 / (d + 0.002)
        wx = w * dx
        sw += w
        sx += wx
        sy += w * piv
        sxx += wx * dx
        sxy += wx * piv
        if dx < min_dx:
            min_dx = dx
        if dx > max_dx:
            max_dx = dx

    local_iv = None
    local_fit_ok = False
    if len(peers) >= 4 and (max_dx - min_dx) > 1e-6:
        denom = sw * sxx - sx * sx
        if abs(denom) > 1e-18:
            cand_local = (sxx * sy - sx * sxy) / denom
            if 0.04 <= cand_local <= 0.80 and math.isfinite(cand_local):
                local_iv = cand_local
                local_fit_ok = True

    if local_iv is None:
        local_iv = (sy / sw) if sw > 0.0 else forecast_volatility

    if not is_front_expiry and local_fit_ok:
        surface_iv = local_iv
    else:
        structural_baseline = forecast_volatility + skew_adj
        surface_iv = 0.85 * local_iv + 0.15 * structural_baseline
    clamped_surface = float(max(0.05, min(0.80, surface_iv)))
    clamped_local = float(max(0.05, min(0.80, local_iv)))
    return clamped_surface, clamped_local, len(peers)


def estimate_leave_one_out_surface_volatility(
    chain_list: list[dict],
    option_type: str,
    strike: float,
    spot: float,
    forecast_volatility: float,
    is_front_expiry: bool = True,
) -> tuple[float, int]:
    """
    Estimate local IV from neighboring strikes, excluding the candidate itself,
    using leave-one-out weighted linear regression in log-moneyness to eliminate
    one-sided wing skew distortion, blended lightly with structural volatility.
    """
    surface_iv, _, peer_count = _estimate_surface_and_local_iv(
        chain_list, option_type, strike, spot, forecast_volatility, is_front_expiry=is_front_expiry
    )
    return surface_iv, peer_count


def _evaluate_single_option_candidate(args: tuple) -> dict | None:
    """Worker function for parallel strike mispricing evaluation across CPU worker threads."""
    (
        item_strike, opt_type, ltp, bid, ask, iv,
        ch_list, spot, ch_ttm, r, q, egarch_vol, atm_iv,
        min_surface_peers, min_mscore, max_entry_dev_pct,
        exp_date, is_front_expiry
    ) = args

    try:
        surface_vol, local_iv, peer_count = _estimate_surface_and_local_iv(
            ch_list, opt_type, item_strike, spot, egarch_vol, is_front_expiry=is_front_expiry
        )

        fair_price = black_scholes_price(
            spot=spot,
            strike=item_strike,
            time_to_expiry=ch_ttm,
            risk_free_rate=r,
            volatility=surface_vol,
            option_type=opt_type,
            dividend_yield=q
        )
        if fair_price <= 0:
            return None

        greeks = calculate_greeks(
            spot=spot,
            strike=item_strike,
            time_to_expiry=ch_ttm,
            risk_free_rate=r,
            volatility=iv,
            option_type=opt_type,
            dividend_yield=q
        )
        vega = greeks.get("vega", 15.0)
        gamma = greeks.get("gamma", 0.0003)
        delta_val = greeks.get("delta", 0.5)

        is_rich = (ltp > fair_price)
        # On Expiry Day & 1-DTE (TTM < 0.0045 yrs, ~< 1.65 calendar days), guard against ATM gamma explosions & BUY theta crush
        if ch_ttm < 0.0045:
            if is_rich:
                if abs(item_strike - spot) < 125.0 or abs(delta_val) > 0.25:
                    return None
            else:
                if not (0.28 <= abs(delta_val) <= 0.55):
                    return None
        elif not (0.10 <= abs(delta_val) <= 0.55):
            return None

        mispricing = detect_mispricing(
            market_price=ltp,
            fair_price=fair_price,
            vega=vega,
            gamma=gamma,
            # Compare against local leave-one-out surface vol (already skew-adjusted),
            # preventing OTM put/call skew from distorting VRP and M-Score signs.
            current_vrp=(iv - surface_vol),
            expected_vrp=0.0
        )

        m_score = mispricing.get("m_score", 0.0)
        dev_pct = ((ltp - fair_price) / fair_price) * 100.0
        actual_gap = abs(ltp - fair_price)

        # On 0-1.5 DTE BUY options, require deep statistical dislocation (>= 8.0% dev & >= 1.40 M-score) to overcome rapid theta decay
        if (not is_rich) and ch_ttm < 0.0045:
            if not (abs(dev_pct) >= 8.0 and abs(m_score) >= 1.40):
                return None

        # Require genuine statistical dislocation:
        # - SELL: 5.5%-18.0% & >= 0.95 M-score (CALL enforces stricter >= 6.5% & >= 1.15 M-score in scanner)
        # - Next/Far-expiry BUY: >= 2.5% & <= -0.70 M-score (Pareto-optimal across 25 live sessions)
        # - Front-expiry BUY: >= 4.2% & strong M-score / >= 6.5% extreme dislocation
        strong_mscore = abs(m_score) >= min_mscore
        extreme_dev = abs(dev_pct) >= 6.5 and abs(m_score) >= 0.95
        sell_ok = is_rich and 5.5 <= dev_pct <= 18.0 and m_score >= 0.95
        is_next_buy = (not is_rich) and (not is_front_expiry) and ch_ttm >= 0.0045
        buy_next_ok = is_next_buy and (-18.0 <= dev_pct <= -2.5) and m_score <= -0.70
        buy_front_ok = (not is_rich) and (strong_mscore or extreme_dev) and (-18.0 <= dev_pct <= -4.2)
        if (
            peer_count >= min_surface_peers
            and (sell_ok or buy_next_ok or buy_front_ok)
            and actual_gap >= 2.5
            and abs(dev_pct) <= max_entry_dev_pct
        ):
            return {
                "strike": item_strike,
                "type": opt_type,
                "ltp": ltp,
                "bid": bid,
                "ask": ask,
                "fair_price": fair_price,
                "dev_pct": dev_pct,
                "m_score": m_score,
                "iv": iv,
                "model_vol": surface_vol,
                "surface_peer_count": peer_count,
                "delta": delta_val,
                "theta": greeks.get("theta", -10.0),
                "vega": vega,
                "gamma": gamma,
                "expiry": exp_date,
                "ttm": ch_ttm,
                "is_front_expiry": is_front_expiry
            }
    except Exception:
        return None
    return None


class LiveQuantPaperTrader:
    def __init__(
        self,
        symbol: str = "NIFTY",
        lot_size: int = int(os.getenv("NIFTY_LOT_SIZE", "65")),
        max_positions: int = 8,
        take_profit_pct: float = 28.0,
        stop_loss_pct: float = 9.5,
        min_mscore: float = 1.2,
        update_interval_sec: int = 8,
        auto_trade: bool = True,
        resume_existing: bool = True,
        allow_stale: bool = False,
        multi_expiry: bool = True,
        total_capital: float = 2500000.0,
        no_eod_squareoff: bool = False,
        max_closed_trades: int | None = None,
        target_margin_roi: float | None = None,
        lots_per_trade: int | None = None,
        max_daily_loss: float | None = None,
        on_entry_signal=None,
        on_exit_signal=None,
        feed_source: str | None = None,
    ):
        self.on_entry_signal = on_entry_signal
        self.on_exit_signal = on_exit_signal
        self.feed_source = (feed_source or os.getenv("DATA_FEED_SOURCE", "mofsl")).strip().lower()
        self.symbol = symbol
        self.lot_size = lot_size
        self.lots_per_trade = lots_per_trade if lots_per_trade is not None else int(os.getenv("LOTS_PER_TRADE", "3"))
        self.trade_qty = self.lot_size * self.lots_per_trade
        self.max_positions = max_positions
        self.max_short_positions = int(os.getenv("MAX_SHORT_POSITIONS", "4"))
        self.max_long_positions = int(os.getenv("MAX_LONG_POSITIONS", "3"))
        self.max_daily_closed_trades = max_closed_trades if max_closed_trades is not None else int(os.getenv("MAX_DAILY_TRADES", "50"))
        self.target_margin_roi = target_margin_roi if target_margin_roi is not None else float(os.getenv("TARGET_MARGIN_ROI", "0.50"))
        self.no_eod_squareoff = no_eod_squareoff or (os.getenv("NO_EOD_SQUAREOFF", "0") == "1")
        self.allow_stale = allow_stale or (os.getenv("ALLOW_STALE_CHAIN", "0") == "1")
        self.multi_expiry = multi_expiry
        self.active_chains: list[dict] = []
        self.max_contract_positions = max(1, int(os.getenv("MAX_CONTRACT_POSITIONS", "1")))
        self.max_abs_net_delta = max(1.0, float(os.getenv("MAX_ABS_NET_DELTA", "100")))
        self.max_chain_age_seconds = max(3.0, float(os.getenv("MAX_CHAIN_AGE_SECONDS", "8.0")))
        self.max_entry_dev_pct = max(20.0, float(os.getenv("MAX_ENTRY_DEV_PCT", "50.0")))
        self.min_surface_peers = max(3, int(os.getenv("MIN_SURFACE_PEERS", "3")))
        self.max_strike_distance = max(700.0, float(os.getenv("LIVE_SCAN_MAX_STRIKE_DIST", "1500.0")))
        self.num_expiries = max(2, int(os.getenv("LIVE_NUM_EXPIRIES", "3")))
        self.delta_neutral_mode = os.getenv("DELTA_NEUTRAL_MODE", "0") == "1"
        self.take_profit_pct = take_profit_pct
        self.stop_loss_pct = stop_loss_pct
        self.min_mscore = min_mscore
        self.update_interval = update_interval_sec
        self.auto_trade = auto_trade
        self.resume_existing = resume_existing
        self.running = True

        # Capital & Margin Accounting Engine (Base seed + cumulative post-filter realized P&L prior to today)
        self.base_seed_capital: float = float(os.getenv("TOTAL_CAPITAL", str(total_capital)))
        self.prior_post_filter_pnl: float = self._load_prior_post_filter_pnl("2026-10-12") if resume_existing else 0.0
        self.total_capital: float = round(self.base_seed_capital + self.prior_post_filter_pnl, 2)
        self.max_margin_utilization: float = 0.80  # Max 80% used margin (compounded trading margin)
        self.total_trading_margin: float = round(self.total_capital * self.max_margin_utilization, 2)
        self.target_profit_amount: float = round(self.total_trading_margin * (self.target_margin_roi / 100.0), 2)
        self.max_short_margin: float = round(self.total_capital * 0.64, 2)   # 80% of trading margin (64% of capital)
        self.max_long_margin: float = round(self.total_capital * 0.16, 2)    # 20% of trading margin (16% of capital)
        self.daily_target_min_pct: float = 0.25
        self.daily_target_max_pct: float = 0.50
        self.max_daily_loss: float = float(max_daily_loss) if max_daily_loss is not None else float(os.getenv("MAX_DAILY_LOSS", "15000.0"))  # 0.60% daily loss limit on ₹25L capital
        self.strike_loss_counts: dict[tuple[float, str, str], int] = {}  # Tracks session losses per strike

        # Directional Stop Cooldown Tracking (prevents rapid-fire stacking after a stopout)
        self.last_short_call_stop_epoch: float = 0.0
        self.last_short_put_stop_epoch: float = 0.0
        self.last_long_call_stop_epoch: float = 0.0
        self.last_long_put_stop_epoch: float = 0.0

        # State storage
        self.positions: list[dict] = []
        self.closed_trades: list[dict] = []
        self.strike_cooldown: dict[tuple[float, str, str], tuple[float, float] | float] = {}  # (strike, opt_type, expiry) -> (last exit epoch, exit spot)
        self.last_trade_entry_epoch: float = 0.0
        self.trade_counter = 0
        self.pair_counter = 0
        self.initial_spot = 0.0
        self.current_spot = 0.0
        self.session_open_spot = 0.0
        self.session_high_spot = 0.0
        self.session_low_spot = 0.0
        self.last_chain_data: dict = {}

        # Real-Time Pricing & Volatility Parameters
        # Sample spot_history at 1s resolution (3600 = 60 min) so 5m/15m drift windows never evict on 8 Hz WS ticks
        self.spot_history: deque = deque(maxlen=3600)
        self._tick_vol_history: deque = deque(maxlen=120)
        self.session_spot_sum: float = 0.0
        self.session_spot_count: int = 0
        self.session_vwap: float = 0.0
        self.tick_vol: float = 0.128                  # High-frequency tick realized volatility
        self.atm_iv: float = 0.135                    # Instantaneous ATM Implied Volatility
        self.atm_strike: float = 0.0                  # Closest ATM Strike
        self.implied_r: float = 0.0665                # Real-time implied risk-free rate from put-call parity
        self.forward_price: float = 0.0               # Real-time synthetic forward price
        self.dividend_yield: float = 0.0125           # NIFTY 50 continuous dividend yield (1.25%)
        self.current_ttm: float = 0.0                 # Exact high-precision fractional TTM (years)
        self.egarch_vol: float = 0.128                # Multi-factor fused volatility
        self.intraday_vol: float = 0.132              # 5-minute realized volatility
        self.daily_vol: float = 0.122                 # Baseline daily EGARCH(1,1) volatility
        self.regime: str = "NORMAL_VOL"
        self.last_vol_update: float = 0.0
        self.start_time = datetime.now()

        # Multi-Threaded Parallel Execution Architecture Primitives
        self.trade_lock = threading.RLock()
        self.feed_lock = threading.Lock()
        self._data_cond = threading.Condition(self.feed_lock)
        self._db_lock = threading.Lock()
        self._db_conn: sqlite3.Connection | None = None
        self._persist_queue: queue.SimpleQueue | None = queue.SimpleQueue()
        self._persist_thread: threading.Thread | None = None
        self.latest_chains: list[dict] = []
        self.latest_snapshot: dict | None = None
        self.feed_seq: int = 0
        self._new_data_event = threading.Event()
        self.cycle_count: int = 0
        self.scan_latency_ms: float = 0.0
        self.risk_latency_ms: float = 0.0
        self.feed_latency_ms: float = 0.0

        self._init_sqlite_ledger()
        self._start_persist_worker()
        self._load_session_trades_from_db()
        self._bootstrap_intraday_market_state()
        self._init_signal_handlers()

    def calculate_trade_margin(self, side: str, ltp: float, spot: float = 0.0, qty: int = 65) -> float:
        """
        Calculate realistic NSE margin requirement for NIFTY options.
        - SELL (Short): SPAN + Exposure margin per lot is ~₹1.35L - ₹1.75L.
        - BUY (Long): 100% option premium paid upfront (LTP * Qty).
        """
        if side.upper() == "SELL":
            num_lots = max(1, qty // self.lot_size)
            per_lot_margin = min(175000.0, max(135000.0, 140000.0 + (ltp * self.lot_size)))
            return float(per_lot_margin * num_lots)
        else:
            return float(round(ltp * qty, 2))

    @property
    def used_margin(self) -> float:
        """Total margin currently utilized across all active open positions."""
        total = 0.0
        for p in self.positions:
            total += p.get("allocated_margin") or self.calculate_trade_margin(
                p.get("side", "SELL"), p.get("current_price", p.get("entry_price", 0.0)),
                self.current_spot, p.get("qty", self.lot_size)
            )
        return round(total, 2)

    @property
    def used_short_margin(self) -> float:
        total = 0.0
        for p in self.positions:
            if p.get("side") == "SELL":
                total += p.get("allocated_margin") or self.calculate_trade_margin(
                    "SELL", p.get("current_price", p.get("entry_price", 0.0)),
                    self.current_spot, p.get("qty", self.lot_size)
                )
        return round(total, 2)

    @property
    def used_long_margin(self) -> float:
        total = 0.0
        for p in self.positions:
            if p.get("side") == "BUY":
                total += p.get("allocated_margin") or self.calculate_trade_margin(
                    "BUY", p.get("current_price", p.get("entry_price", 0.0)),
                    self.current_spot, p.get("qty", self.lot_size)
                )
        return round(total, 2)

    @property
    def free_margin(self) -> float:
        """Remaining free margin available for new deployments."""
        max_usable = self.total_capital * self.max_margin_utilization
        return max(0.0, round(max_usable - self.used_margin, 2))

    @property
    def margin_utilization_pct(self) -> float:
        if self.total_capital <= 0:
            return 0.0
        return round((self.used_margin / self.total_capital) * 100.0, 2)

    @property
    def today_realized_pnl(self) -> float:
        return round(sum(t.get("realized_pnl", t.get("net_pnl", 0.0)) for t in self.closed_trades), 2)

    @property
    def today_unrealized_pnl(self) -> float:
        return round(sum(p.get("net_pnl", 0.0) for p in self.positions), 2)

    @property
    def today_net_pnl(self) -> float:
        return round(self.today_realized_pnl + self.today_unrealized_pnl, 2)

    @property
    def account_equity(self) -> float:
        return round(self.total_capital + self.today_net_pnl, 2)

    @property
    def daily_roi_pct(self) -> float:
        if self.total_capital <= 0:
            return 0.0
        return round((self.today_net_pnl / self.total_capital) * 100.0, 3)

    def _spot_at_lookback(self, lookback_sec: float) -> float | None:
        """Return historical spot price closest to (now - lookback_sec) using true timestamps."""
        if len(self.spot_history) < 2 or self.current_spot <= 0:
            return None
        entries = list(self.spot_history)
        if isinstance(entries[0], (tuple, list)):
            now_ep = entries[-1][0]
            target_ep = now_ep - lookback_sec
            # Require at least 40% of the target lookback window to avoid equating 2.5h old bars or 10s ticks
            if (now_ep - entries[0][0]) < min(60.0, lookback_sec * 0.2):
                return float(entries[0][1])
            best = min(entries, key=lambda item: abs(item[0] - target_ep))
            return float(best[1])
        # Legacy float-only fallback
        fallback_n = 60 if lookback_sec <= 360 else 180
        idx = max(0, len(entries) - fallback_n)
        return float(entries[idx])

    @property
    def spot_drift_15m(self) -> float:
        """Rolling spot drift over the true past 15 minutes (900 seconds)."""
        if len(self.spot_history) < 6 or self.current_spot <= 0:
            return 0.0
        ref = self._spot_at_lookback(900.0)
        return round(float(self.current_spot - ref), 2) if ref else 0.0

    @property
    def spot_drift_5m(self) -> float:
        """Rolling spot drift over the true past 5 minutes (300 seconds)."""
        if len(self.spot_history) < 6 or self.current_spot <= 0:
            return 0.0
        ref = self._spot_at_lookback(300.0)
        return round(float(self.current_spot - ref), 2) if ref else 0.0

    @property
    def macro_session_bias(self) -> str:
        """
        Macro intraday directional anchor based on Open price, VWAP, and multi-timeframe spot progression:
        - 'MACRO_BEARISH': Spot is below session open by >= 15 pts AND below VWAP,
                           OR spot has reversed >= 45 pts from session high and is trading below VWAP - 3.
                           In this state, SELL PUT is strictly forbidden.
        - 'MACRO_BULLISH': Spot is above session open by >= 15 pts AND above VWAP,
                           OR spot has reversed >= 45 pts from session low and is trading above VWAP + 3.
                           In this state, SELL CALL is strictly forbidden.
        - 'MACRO_NEUTRAL': Market is within range of open/VWAP without decisive reversal.
        """
        if self.current_spot <= 0:
            return "MACRO_NEUTRAL"
        open_s = self.session_open_spot if self.session_open_spot > 0 else self.current_spot
        vwap = self.session_vwap if self.session_vwap > 0 else self.current_spot

        # Prior intraday extreme moves & reversals from intraday extremes
        reversal_from_high = (self.session_high_spot - self.current_spot) if self.session_high_spot > 0 else 0.0
        reversal_from_low = (self.current_spot - self.session_low_spot) if self.session_low_spot > 0 else 0.0

        # 1. Structural Reversal Check: If the market suffered a major intraday reversal (>= 45 pts from high/low)
        # and has crossed VWAP, update macro session bias to reflect the new prevailing flow
        if reversal_from_high >= 45.0 and self.current_spot <= (vwap - 3.0):
            return "MACRO_BEARISH"
        if reversal_from_low >= 45.0 and self.current_spot >= (vwap + 3.0):
            return "MACRO_BULLISH"

        # 2. Asymmetric range hurdle from session open
        prior_drop = (open_s - self.session_low_spot) if self.session_low_spot > 0 else 0.0
        bull_hurdle = 25.0 if prior_drop >= 35.0 else 15.0

        prior_rally = (self.session_high_spot - open_s) if self.session_high_spot > 0 else 0.0
        bear_hurdle = 25.0 if prior_rally >= 35.0 else 15.0

        if self.current_spot <= (open_s - bear_hurdle) and self.current_spot <= (vwap + 2.0):
            return "MACRO_BEARISH"
        elif self.current_spot >= (open_s + bull_hurdle) and self.current_spot >= (vwap - 2.0):
            return "MACRO_BULLISH"
        return "MACRO_NEUTRAL"

    @property
    def net_portfolio_delta(self) -> float:
        """Normalized net portfolio delta in per-share units (divide by lot_size so it represents net option lots)."""
        if not self.positions:
            return 0.0
        return sum(
            p.get("delta", 0.3) * (1 if p["side"] == "BUY" else -1) * (p["qty"] / self.lot_size)
            for p in self.positions
        )

    @property
    def trend_regime(self) -> str:
        """
        Determine prevailing market trend regime using Spot, Session Benchmark, and Multi-Timeframe Drift.
        Anchored by macro session bias to prevent classifying counter-trend dead-cat bounces as 'STRONG_BULLISH'.
        """
        if len(self.spot_history) < 6:
            return "CHOPPY_NEUTRAL"
        vwap = self.session_vwap if self.session_vwap > 0 else self.current_spot
        d15 = self.spot_drift_15m
        d5 = self.spot_drift_5m
        macro = self.macro_session_bias

        # 1. Intraday Momentum Breakout / Breakdown Override:
        # If spot is decisively below VWAP by >= 8 pts with heavy downward momentum,
        # do not artificially trap the market into CHOPPY_NEUTRAL!
        if self.current_spot <= (vwap - 8.0) and d15 <= -10.0 and d5 <= -2.0:
            return "STRONG_BEARISH"
        if self.current_spot >= (vwap + 8.0) and d15 >= 10.0 and d5 >= 2.0:
            return "STRONG_BULLISH"

        # 2. In a macro bearish session, a short-term bounce is NEVER 'STRONG_BULLISH'
        if macro == "MACRO_BEARISH":
            if self.current_spot <= (vwap + 4.0) and (d15 <= -10.0 or d5 <= -2.0):
                return "STRONG_BEARISH"
            return "CHOPPY_NEUTRAL"

        # 3. In a macro bullish session, a short-term pullback is NEVER 'STRONG_BEARISH'
        if macro == "MACRO_BULLISH":
            if self.current_spot >= (vwap - 4.0) and (d15 >= 10.0 or d5 >= 2.0):
                return "STRONG_BULLISH"
            return "CHOPPY_NEUTRAL"

        # 4. Standard drift thresholds
        if self.current_spot >= (vwap + 5.0) and d15 >= 14.0 and d5 >= 0.0:
            return "STRONG_BULLISH"
        elif self.current_spot <= (vwap - 5.0) and d15 <= -14.0 and d5 <= 0.0:
            return "STRONG_BEARISH"
        else:
            return "CHOPPY_NEUTRAL"

    def is_strike_in_cooldown(self, strike: float, opt_type: str, expiry: str = "", cooldown_seconds: float = 600.0) -> bool:
        """Prevent re-entering the exact same strike/type/expiry within cooldown window unless spot has moved significantly."""
        key = (float(strike), str(opt_type).lower(), str(expiry))
        legacy_key = (float(strike), str(opt_type).lower(), "")

        # Strict Quant Rule: If this specific contract stopped out 2 or more times today, blacklist it for the entire session!
        if self.strike_loss_counts.get(key, 0) >= 2 or self.strike_loss_counts.get(legacy_key, 0) >= 2:
            return True

        entry = self.strike_cooldown.get(key)
        if not entry:
            entry = self.strike_cooldown.get(legacy_key)
            if not entry:
                return False

        if isinstance(entry, (tuple, list)):
            last_exit, exit_spot = entry
        else:
            last_exit, exit_spot = float(entry), self.current_spot

        elapsed = time.time() - last_exit
        # If stopped out once, enforce a 15-minute (900s) cooldown; after wins, 10m (600s) to stop repeat churn
        cooldown_needed = 900.0 if (self.strike_loss_counts.get(key, 0) == 1 or self.strike_loss_counts.get(legacy_key, 0) == 1) else cooldown_seconds
        if elapsed >= cooldown_needed:
            return False
        # Require meaningful >= 65 pt regime shift before overriding active strike cooldown
        if abs(self.current_spot - exit_spot) >= 65.0:
            return False
        return True

    def _load_prior_post_filter_pnl(self, start_date: str = "2026-10-12") -> float:
        """Sum post-filter closed realized net P&L strictly prior to today for seamless equity compounding."""
        try:
            if not DB_PATH.exists():
                return 0.0
            today_str = datetime.now().strftime("%Y-%m-%d")
            conn = sqlite3.connect(DB_PATH, timeout=5.0)
            row = conn.execute(
                """
                SELECT COALESCE(SUM(COALESCE(net_pnl, 0.0)), 0.0)
                FROM live_paper_trades
                WHERE status = 'CLOSED'
                  AND length(entry_timestamp) >= 10
                  AND substr(entry_timestamp, 1, 10) >= ?
                  AND substr(entry_timestamp, 1, 10) < ?
                """,
                (start_date, today_str),
            ).fetchone()
            conn.close()
            return round(float(row[0] or 0.0), 2) if row else 0.0
        except Exception:
            return 0.0

    def _load_session_trades_from_db(self):
        """
        Restore today's complete session state:
        1. Always load ALL closed trades from today so that morning trades are never lost from the live terminal.
        2. If resume_existing is True, load active OPEN positions with their allocated margins.
        3. Restore the highest trade counter so trade IDs continue monotonically.
        """
        try:
            if not DB_PATH.exists():
                return
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()

            today_str = datetime.now().strftime("%Y-%m-%d")
            today_date = datetime.now().date()

            # Auto-close any legacy OPEN positions whose option expiry has already passed
            stale_open_rows = cur.execute(
                "SELECT trade_id, expiry, current_price, entry_price, side, qty, friction_cost FROM live_paper_trades WHERE status = 'OPEN'"
            ).fetchall()
            expired_closed_count = 0
            for sr in stale_open_rows:
                exp_val = str(sr["expiry"] or "").strip()
                if exp_val:
                    try:
                        import dateutil.parser as _dp
                        if _dp.parse(exp_val).date() < today_date:
                            cur.execute(
                                "UPDATE live_paper_trades SET status='CLOSED', exit_time=?, exit_reason=? WHERE trade_id=?",
                                ("15:30:00", "EOD_EXPIRED_STALE_AUTO_CLOSE", sr["trade_id"])
                            )
                            expired_closed_count += 1
                    except Exception:
                        pass
            if expired_closed_count > 0:
                conn.commit()
                self.log(f"🧹 Auto-closed {expired_closed_count} expired legacy OPEN position(s) in SQLite.")

            # Determine highest trade counter
            row = cur.execute(
                "SELECT MAX(CAST(REPLACE(trade_id, 'TRD-', '') AS INTEGER)) FROM live_paper_trades"
            ).fetchone()
            if row and row[0]:
                self.trade_counter = max(self.trade_counter, int(row[0]))

            # 1. Load active OPEN positions if resuming
            if self.resume_existing:
                cur.execute(
                    "SELECT * FROM live_paper_trades WHERE status = 'OPEN' AND (entry_timestamp LIKE ? OR entry_timestamp IS NULL)",
                    (f"{today_str}%",)
                )
                for r in cur.fetchall():
                    d = dict(r)
                    d["type"] = d["option_type"]
                    d["entry_epoch"] = time.time() - d.get("holding_seconds", 0.0)
                    d["converged"] = bool(d.get("converged", 0))
                    # Restore true delta
                    d_delta = d.get("delta")
                    if d_delta is None or d_delta == 0.0 or d_delta == 0.5:
                        t_ttm = calculate_ttm_years(d.get("expiry", ""))
                        g_val = calculate_greeks(
                            self.current_spot or d.get("entry_spot", 25250.0),
                            d["strike"], t_ttm, self.implied_r, self.atm_iv, d["type"], self.dividend_yield
                        )
                        d_delta = g_val.get("delta", 0.25 if str(d["type"]).lower() == "call" else -0.25)
                    d["delta"] = d_delta
                    d.setdefault("theta", -10.0)
                    d.setdefault("vega", 15.0)

                    # Dynamic Volatility-Adaptive Target & Stop with Positive Asymmetry
                    calc_target, calc_stop, cat_stop, dyn_tp, dyn_sl, _ = calculate_dynamic_volatility_target_and_stop(
                        d["entry_price"], d.get("entry_fair", d["entry_price"]), d["side"],
                        fused_vol=self.egarch_vol, tick_vol=self.tick_vol, regime=self.regime,
                        delta=d.get("delta", 0.3), theta=d.get("theta", -10.0),
                        base_tp_pct=self.take_profit_pct, base_sl_pct=self.stop_loss_pct
                    )
                    d["target_price"] = d.get("target_price") or calc_target
                    d["stop_price"] = d.get("stop_price") or calc_stop
                    d["catastrophic_stop"] = d.get("catastrophic_stop") or cat_stop
                    d["dynamic_tp_pct"] = dyn_tp
                    d["dynamic_sl_pct"] = dyn_sl
                    d["stop_breach_count"] = 0
                    d["spike_shield_active"] = False
                    d["allocated_margin"] = self.calculate_trade_margin(
                        d["side"], d.get("current_price", d["entry_price"]), self.current_spot, d.get("qty", self.lot_size)
                    )

                    self.positions.append(d)

            # Pure outright mispricing trades (no pair trading / delta-neutral pairing)
            for p in self.positions:
                p["pair_id"] = None

            # 2. ALWAYS load ALL closed trades from today's session (morning and afternoon)
            cur.execute(
                "SELECT * FROM live_paper_trades WHERE status = 'CLOSED' AND entry_timestamp LIKE ? ORDER BY exit_time ASC, trade_id ASC",
                (f"{today_str}%",)
            )
            for r in cur.fetchall():
                d = dict(r)
                d["type"] = d["option_type"]
                d["converged"] = bool(d.get("converged", 0))
                d["realized_pnl"] = d.get("realized_pnl") if d.get("realized_pnl") is not None else d.get("net_pnl", 0.0)
                d["gross_pnl"] = d.get("gross_pnl") if d.get("gross_pnl") is not None else d["realized_pnl"]
                d["friction_cost"] = d.get("friction_cost", 0.0)
                d["return_pct"] = d.get("return_pct", 0.0)
                d["entry_time"] = d.get("entry_time", "--:--")
                self.closed_trades.append(d)
                pnl_val = d.get("realized_pnl") if d.get("realized_pnl") is not None else d.get("net_pnl", 0.0)
                k = (float(d["strike"]), str(d["type"]).lower(), str(d.get("expiry", "")))
                try:
                    exit_hhmmss = str(d.get("exit_time") or "00:00:00")
                    exit_dt = datetime.strptime(f"{today_str} {exit_hhmmss}", "%Y-%m-%d %H:%M:%S")
                    exit_ep = exit_dt.timestamp()
                except Exception:
                    exit_ep = 0.0
                exit_spot_seed = float(d.get("entry_spot") or self.current_spot or 0.0)
                if exit_ep > 0:
                    prev_cd = self.strike_cooldown.get(k)
                    if not prev_cd or (isinstance(prev_cd, tuple) and exit_ep > prev_cd[0]):
                        self.strike_cooldown[k] = (exit_ep, exit_spot_seed)
                if pnl_val < 0:
                    self.strike_loss_counts[k] = self.strike_loss_counts.get(k, 0) + 1
                    if exit_ep > 0:
                        d_type_l = str(d.get("type", "")).lower()
                        if d.get("side") == "SELL" and d_type_l == "call":
                            self.last_short_call_stop_epoch = max(self.last_short_call_stop_epoch, exit_ep)
                        elif d.get("side") == "SELL" and d_type_l == "put":
                            self.last_short_put_stop_epoch = max(self.last_short_put_stop_epoch, exit_ep)
                        elif d.get("side") == "BUY" and d_type_l == "call":
                            self.last_long_call_stop_epoch = max(self.last_long_call_stop_epoch, exit_ep)
                        elif d.get("side") == "BUY" and d_type_l == "put":
                            self.last_long_put_stop_epoch = max(self.last_long_put_stop_epoch, exit_ep)

            # 3. Seed today's spot history and session VWAP from recorded trades
            cur.execute(
                "SELECT entry_timestamp, entry_spot FROM live_paper_trades WHERE (entry_timestamp LIKE ? OR entry_timestamp IS NULL) AND entry_spot > 0 ORDER BY entry_time ASC",
                (f"{today_str}%",)
            )
            for sr in cur.fetchall():
                s_ts_raw = sr[0]
                s_val = float(sr[1])
                if self.session_open_spot <= 0.0:
                    self.session_open_spot = s_val
                self.session_spot_sum += s_val
                self.session_spot_count += 1
                try:
                    ep = datetime.fromisoformat(str(s_ts_raw)).timestamp() if s_ts_raw else time.time()
                except Exception:
                    ep = time.time()
                self.spot_history.append((ep, s_val))
            if self.session_spot_count > 0:
                self.session_vwap = round(self.session_spot_sum / self.session_spot_count, 2)

            conn.close()
            self.log(f"🔄 Restored session state: {len(self.positions)} active open positions, {len(self.closed_trades)} today's closed trades, and VWAP ₹{self.session_vwap:.2f} from SQLite.")
        except Exception as e:
            self.log(f"Ledger restore notice: {e}")

    def _bootstrap_intraday_market_state(self):
        """Bootstrap true NSE session Open, High, Low, and 5m candle history with accurate timestamps."""
        try:
            from backend.services.data_service import fetch_nifty_data
            df_5m = fetch_nifty_data(self.symbol, timeframe="5m")
            if df_5m is not None and not df_5m.empty:
                today_str = datetime.now().strftime("%Y-%m-%d")
                last_date_str = str(df_5m['Date'].iloc[-1])[:10]
                if last_date_str != today_str:
                    self.log(f"ℹ️ [INTRADAY SEED] Waiting for today's ({today_str}) live NSE open; skipping prior-day ({last_date_str}) VWAP contamination.")
                    return
                session_candles = df_5m[df_5m['Date'].astype(str).str.startswith(today_str)]
                if not session_candles.empty:
                    self.session_open_spot = float(session_candles.iloc[0]['Open'])
                    self.session_high_spot = float(session_candles['High'].max())
                    self.session_low_spot = float(session_candles['Low'].min())
                    # Weight each 5m intraday bar by 300s to match 1s live VWAP/TWAP accumulation (immune to 4Hz restart distortion)
                    self.session_spot_sum = 0.0
                    self.session_spot_count = 0
                    for _, row in session_candles.iterrows():
                        self.session_spot_sum += float(row['Close']) * 300.0
                        self.session_spot_count += 300
                    # Pre-seed rolling spot history with timestamped 5m candle closes (up to last 30 bars)
                    tail_candles = session_candles.tail(30)
                    for _, row in tail_candles.iterrows():
                        c_flt = float(row['Close'])
                        try:
                            c_ep = pd.to_datetime(row['Date']).timestamp()
                        except Exception:
                            c_ep = time.time()
                        self.spot_history.append((c_ep, c_flt))
                    if self.session_spot_count > 0:
                        self.session_vwap = round(self.session_spot_sum / self.session_spot_count, 2)
                    self.log(
                        f"📊 [INTRADAY SEED] Bootstrapped NSE Session ({last_date_str}): Open ₹{self.session_open_spot:.2f} | "
                        f"High ₹{self.session_high_spot:.2f} | Low ₹{self.session_low_spot:.2f} | "
                        f"VWAP ₹{self.session_vwap:.2f} ({len(session_candles)} bars seeded)"
                    )
        except Exception as e:
            self.log(f"⚠️ [INTRADAY SEED NOTICE] Could not bootstrap 5m history: {e}")

    def _init_signal_handlers(self):
        """Trap Ctrl+C (SIGINT) and termination signals for graceful flush."""
        def handle_exit(signum, frame):
            print("\n")
            self.log("Interrupt received! Initiating safe shutdown and exporting report...")
            self.running = False
            self._new_data_event.set()
            try:
                with self._data_cond:
                    self._data_cond.notify_all()
            except Exception:
                pass

        signal.signal(signal.SIGINT, handle_exit)
        signal.signal(signal.SIGTERM, handle_exit)

    def _get_db_conn(self) -> sqlite3.Connection:
        """Return a persistent WAL-mode SQLite connection for low-latency writes."""
        if self._db_conn is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            self._db_conn = conn
        return self._db_conn

    def _init_sqlite_ledger(self):
        """Initialize SQLite table for persistent, crash-proof paper trade audit."""
        try:
            with self._db_lock:
                conn = self._get_db_conn()
                cur = conn.cursor()
                cur.execute("""
            CREATE TABLE IF NOT EXISTS live_paper_trades (
                trade_id TEXT PRIMARY KEY,
                strategy TEXT NOT NULL,
                instrument TEXT NOT NULL,
                strike REAL NOT NULL,
                option_type TEXT NOT NULL,
                expiry TEXT NOT NULL,
                side TEXT NOT NULL,
                qty INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                current_price REAL,
                target_price REAL,
                stop_price REAL,
                entry_fair REAL NOT NULL,
                entry_spot REAL NOT NULL,
                entry_mscore REAL NOT NULL,
                entry_dev_pct REAL NOT NULL,
                entry_time TEXT NOT NULL,
                entry_timestamp TEXT NOT NULL,
                exit_price REAL,
                exit_time TEXT,
                exit_reason TEXT,
                gross_pnl REAL,
                net_pnl REAL,
                friction_cost REAL,
                return_pct REAL,
                converged INTEGER,
                holding_seconds REAL,
                status TEXT NOT NULL
            )
            """)
                for col in ["target_price", "stop_price", "delta"]:
                    try:
                        cur.execute(f"ALTER TABLE live_paper_trades ADD COLUMN {col} REAL")
                    except Exception:
                        pass
                conn.commit()
        except Exception as e:
            self.log(f"SQLite ledger init warning: {e}")

    def _start_persist_worker(self):
        """Launch non-blocking background persistence worker so SQLite & JSONL disk I/O never holds trade_lock."""
        if getattr(self, "_persist_thread", None) is not None and self._persist_thread.is_alive():
            return
        if getattr(self, "_persist_queue", None) is None:
            self._persist_queue = queue.SimpleQueue()

        def _worker():
            while True:
                item = self._persist_queue.get()
                if item is None:
                    break
                kind = item[0]
                if kind == "DB":
                    self._persist_trade_sync(item[1])
                elif kind == "EVENT":
                    log_trade_event(item[1], item[2])
                elif kind == "BARRIER":
                    item[1].set()

        self._persist_thread = threading.Thread(target=_worker, name="PersistWorker", daemon=True)
        self._persist_thread.start()

    def _flush_persist_queue(self, timeout: float = 3.0):
        pq = getattr(self, "_persist_queue", None)
        pt = getattr(self, "_persist_thread", None)
        if pq is not None and pt is not None and pt.is_alive():
            done = threading.Event()
            pq.put(("BARRIER", done))
            done.wait(timeout=timeout)

    def _emit_trade_event_async(self, event_name: str, payload: dict):
        pq = getattr(self, "_persist_queue", None)
        pt = getattr(self, "_persist_thread", None)
        if pq is not None and pt is not None and pt.is_alive():
            pq.put(("EVENT", event_name, payload))
        else:
            log_trade_event(event_name, payload)

    def _persist_trade(self, t: dict):
        """Enqueue non-blocking trade persistence when async worker is live; fallback sync otherwise."""
        pq = getattr(self, "_persist_queue", None)
        pt = getattr(self, "_persist_thread", None)
        if pq is not None and pt is not None and pt.is_alive():
            pq.put(("DB", dict(t)))
        else:
            self._persist_trade_sync(t)

    def _persist_trade_sync(self, t: dict):
        """Save/update trade record in WAL-mode SQLite synchronously under _db_lock."""
        with self._db_lock:
            try:
                conn = self._get_db_conn()
                cur = conn.cursor()
                cur.execute("""
            INSERT OR REPLACE INTO live_paper_trades (
                trade_id, strategy, instrument, strike, option_type, expiry, side, qty,
                entry_price, current_price, target_price, stop_price, entry_fair, entry_spot, entry_mscore, entry_dev_pct,
                entry_time, entry_timestamp, exit_price, exit_time, exit_reason,
                gross_pnl, net_pnl, friction_cost, return_pct, converged, holding_seconds, status, delta
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                    t["trade_id"], t["strategy"], t["instrument"], t["strike"], t["type"], t["expiry"],
                    t["side"], t["qty"], t["entry_price"], t.get("current_price"), t.get("target_price"), t.get("stop_price"),
                    t["entry_fair"], t["entry_spot"], t["entry_mscore"], t["entry_dev_pct"], t["entry_time"],
                    t["entry_timestamp"], t.get("exit_price"), t.get("exit_time"), t.get("exit_reason"),
                    t.get("gross_pnl", 0.0), t.get("net_pnl", 0.0), t.get("friction_cost", 0.0),
                    t.get("return_pct", 0.0), 1 if t.get("converged", False) else 0,
                    t.get("holding_seconds", 0.0), t["status"], t.get("delta", 0.25)
                ))
                conn.commit()
            except Exception as exc:
                self.log(f"Ledger persistence error: {exc}")
                try:
                    if self._db_conn is not None:
                        self._db_conn.close()
                except Exception:
                    pass
                self._db_conn = None


    def get_sorted_closed_trades(self, reverse: bool = True) -> list:
        """
        Sort closed trades in strict, deterministic chronological order:
        Primary key: exit_time (HH:MM:SS)
        Secondary key: trade_id integer index (e.g. TRD-054 -> 54)
        reverse=True: Newest closed trade first (#1 at top)
        """
        def sort_key(t):
            exit_t = t.get("exit_time") or "00:00:00"
            try:
                tid_num = int(str(t.get("trade_id", "")).replace("TRD-", ""))
            except Exception:
                tid_num = 0
            return (exit_t, tid_num)

        return sorted(self.closed_trades, key=sort_key, reverse=reverse)

    def log(self, text: str):
        t = datetime.now().strftime("%H:%M:%S")
        print(f"[{t} IST] {text}")

    def update_volatility_model(self, force: bool = False):
        """
        Multi-Timeframe Volatility Engine:
        Fuses near-term 5-min realized volatility (65%) with daily EGARCH(1,1) (35%).
        Runs asynchronously in a background daemon thread to prevent latency spikes on the main quote loop!
        """
        now_ts = time.time()
        if getattr(self, "_vol_thread_running", False):
            return
        if not force and (now_ts - self.last_vol_update < 300.0) and self.last_vol_update > 0:
            return

        def _worker():
            self._vol_thread_running = True
            try:
                import yfinance as yf
                # 1. Fetch near-term 5-minute intraday bars (last 5 days) to capture intraday volatility spikes
                df_5m = yf.download("^NSEI", period="5d", interval="5m", progress=False)
                if isinstance(df_5m.columns, pd.MultiIndex):
                    df_5m.columns = [c[0] for c in df_5m.columns]
                close_5m = df_5m["Close"] if "Close" in df_5m else None

                # 2. Fetch daily history for baseline EGARCH model
                nifty = yf.download("^NSEI", period="1y", interval="1d", progress=False)
                if isinstance(nifty.columns, pd.MultiIndex):
                    nifty.columns = [c[0] for c in nifty.columns]
                ret_series = np.log(nifty["Close"] / nifty["Close"].shift(1)).dropna()

                sample_annual_vol = float(ret_series.std() * np.sqrt(252))

                # Multi-timeframe Volatility Fusion (Daily EGARCH + Calendar-Aligned 5m NSE 24h RV)
                vol_res = forecast_volatility(pd.Series(ret_series.values.flatten()), close_5m)
                daily_vol = vol_res.get("daily_vol", sample_annual_vol)
                clean_5m_rv = compute_calendar_aligned_5m_rv(close_5m)
                intraday_5m_vol = clean_5m_rv if clean_5m_rv is not None else vol_res.get("intraday_vol")

                self.daily_vol = float(daily_vol) if 0.05 <= daily_vol <= 0.45 else sample_annual_vol

                if intraday_5m_vol and 0.05 <= intraday_5m_vol <= 0.60:
                    self.intraday_vol = float(intraday_5m_vol)
                    fused_vol = (0.65 * self.intraday_vol) + (0.35 * self.daily_vol)
                    self.egarch_vol = float(fused_vol)
                else:
                    self.egarch_vol = float(self.daily_vol)

                self.tci = vol_res.get("tci", 0.0)
                reg_res = classify_volatility_regime(self.egarch_vol, pd.Series(ret_series.values.flatten()))
                self.regime = reg_res.get("regime_label", "NORMAL_VOL")
                self.last_vol_update = time.time()
                self.log(f"⚡ Intraday Volatility Engine Updated (Async): Fused={self.egarch_vol*100:.2f}% (5m Realized={self.intraday_vol*100:.2f}% | Daily={self.daily_vol*100:.2f}%) | Regime={self.regime}")
            except Exception as e:
                self.log(f"Volatility calibration fallback ({e}); using baseline vol {self.egarch_vol*100:.2f}%")
                self.last_vol_update = time.time()
            finally:
                self._vol_thread_running = False

        import threading
        threading.Thread(target=_worker, daemon=True, name="VolWorker").start()


    def fetch_market_state(self) -> list[dict] | None:
        """Fetch live spot and option chains across multiple maturities (Front-Week & Next-Week) and calculate all parameters in real time."""
        try:
            feed_src = getattr(self, "feed_source", None)
            chain_depth = max(5, int(os.getenv("LIVE_CHAIN_DEPTH", "28")))
            n_exp = getattr(self, "num_expiries", max(2, int(os.getenv("LIVE_NUM_EXPIRIES", "3"))))
            if self.multi_expiry:
                chains = get_multi_expiry_chains(self.symbol, num_expiries=n_exp, depth=chain_depth, force_refresh=True, feed_source=feed_src)
            else:
                ch = get_full_chain(self.symbol, depth=chain_depth, force_refresh=True, feed_source=feed_src)
                chains = [ch] if ch else []

            if not chains or not chains[0].get("chain"):
                return None

            primary_chain = chains[0]
            source = primary_chain.get("expiry_source", "unknown")
            now_dt = datetime.now()
            is_weekday = now_dt.weekday() < 5
            is_market_hours = is_weekday and ((now_dt.hour == 9 and now_dt.minute >= 15) or (10 <= now_dt.hour < 15) or (now_dt.hour == 15 and now_dt.minute <= 30))
            allow_stale = self.allow_stale or (not is_market_hours)

            if source not in ("nse_live", "mofsl_live") and not allow_stale:
                self.log(f"⏸️ [DATA QUALITY] Live NSE session active; waiting for fresh live tick (got {source})")
                return None

            timestamp = primary_chain.get("timestamp")
            if timestamp:
                try:
                    parsed_timestamp = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
                    chain_age = time.time() - parsed_timestamp.timestamp()
                    if chain_age > self.max_chain_age_seconds and not allow_stale:
                        self.log(
                            f"⏸️ [DATA QUALITY] Live NSE tick delayed: "
                            f"age={chain_age:.1f}s > {self.max_chain_age_seconds:.1f}s"
                        )
                        return None
                except Exception:
                    pass

            spot_val = float(primary_chain.get("spot_price", self.current_spot) or self.current_spot)
            if spot_val <= 0:
                return None
            chain_list = primary_chain.get("chain", [])
            expiry = primary_chain.get("expiry_date", "")
            ttm_val = calculate_ttm_years(expiry)

            # Compute consistent local metrics first before committing atomically under _data_cond
            calc_tick_vol = self.tick_vol
            calc_atm_strike = self.atm_strike
            calc_atm_iv = self.atm_iv
            calc_r = self.implied_r
            calc_fwd = self.forward_price

            strikes = [x.get("strike", 0.0) for x in chain_list if x.get("strike")]
            if strikes:
                calc_atm_strike = min(strikes, key=lambda k: abs(k - spot_val))
                atm_item = next((x for x in chain_list if x.get("strike") == calc_atm_strike), None)
                if atm_item:
                    call_opt = atm_item.get("call") or {}
                    put_opt = atm_item.get("put") or {}
                    c_iv = call_opt.get("iv") or 0.0
                    p_iv = put_opt.get("iv") or 0.0
                    valid_ivs = [v for v in (c_iv, p_iv) if 0.05 <= v <= 0.80]
                    if valid_ivs:
                        calc_atm_iv = round(sum(valid_ivs) / len(valid_ivs), 4)

                    c_ltp = call_opt.get("ltp")
                    p_ltp = put_opt.get("ltp")
                    ch_implied_r = primary_chain.get("implied_r")
                    if ch_implied_r is not None and -0.12 <= float(ch_implied_r) <= 0.35:
                        calc_r = round(float(ch_implied_r), 4)
                    elif c_ltp and p_ltp and ttm_val > 0 and calc_atm_strike > 0:
                        q = self.dividend_yield
                        t = ttm_val
                        val = (spot_val * math.exp(-q * t) - (c_ltp - p_ltp)) / calc_atm_strike
                        if val > 0:
                            r_est = - (1.0 / t) * math.log(val)
                            if -0.25 <= r_est <= 0.60:
                                calc_r = round(max(-0.12, min(0.35, float(r_est))), 4)
                    if c_ltp and p_ltp and ttm_val > 0 and calc_atm_strike > 0:
                        calc_fwd = round(float(calc_atm_strike + math.exp(calc_r * ttm_val) * (c_ltp - p_ltp)), 2)
                    elif ttm_val > 0:
                        calc_fwd = round(float(spot_val * math.exp((calc_r - self.dividend_yield) * ttm_val)), 2)

            # Background EGARCH update
            self.update_volatility_model()

            # Atomic snapshot commit & condition broadcast (eliminates torn reads across worker threads)
            with self._data_cond:
                self.current_spot = spot_val
                self.last_chain_data = primary_chain
                self.active_chains = chains
                if self.initial_spot == 0 and spot_val > 0:
                    self.initial_spot = spot_val
                if self.session_open_spot <= 0 and spot_val > 0:
                    self.session_open_spot = spot_val
                if self.session_high_spot <= 0 or spot_val > self.session_high_spot:
                    self.session_high_spot = spot_val
                if self.session_low_spot <= 0 or spot_val < self.session_low_spot:
                    self.session_low_spot = spot_val

                if spot_val > 0:
                    now_tick_ep = time.time()
                    if not hasattr(self, "_tick_vol_history"):
                        self._tick_vol_history = deque(maxlen=120)
                    self._tick_vol_history.append((now_tick_ep, spot_val))
                    # Maintain >= 1.0s spacing in spot_history so high-frequency WS bursts never evict 5m/15m lookback
                    rolled_1s = True
                    if self.spot_history and isinstance(self.spot_history[-1], (tuple, list)):
                        last_ep = float(self.spot_history[-1][0])
                        if (now_tick_ep - last_ep) < 1.0:
                            # Keep bucket anchor timestamp `last_ep` fixed so the 1.0s window actually rolls over on sub-second ticks
                            self.spot_history[-1] = (last_ep, spot_val)
                            rolled_1s = False
                        else:
                            self.spot_history.append((now_tick_ep, spot_val))
                    else:
                        self.spot_history.append((now_tick_ep, spot_val))
                    if rolled_1s or self.session_spot_count == 0:
                        self.session_spot_sum += spot_val
                        self.session_spot_count += 1
                        self.session_vwap = round(self.session_spot_sum / self.session_spot_count, 2)
                    tick_src = self._tick_vol_history if len(self._tick_vol_history) >= 5 else self.spot_history
                    if len(tick_src) >= 5:
                        entries = list(tick_src)[-60:]
                        live_rets = []
                        live_dts = []
                        for i in range(1, len(entries)):
                            t0, p0 = entries[i - 1]
                            t1, p1 = entries[i]
                            dt_s = t1 - t0
                            if 0.2 <= dt_s <= 30.0 and p0 > 0 and p1 > 0:
                                live_rets.append(math.log(p1 / p0))
                                live_dts.append(dt_s)
                        if len(live_rets) >= 15:
                            n_r = len(live_rets)
                            mean_r = sum(live_rets) / n_r
                            var_r = sum((lr - mean_r) * (lr - mean_r) for lr in live_rets) / n_r
                            if var_r > 0.0:
                                mean_dt = max(1.0, sum(live_dts) / len(live_dts))
                                periods_per_year = (252.0 * 375.0 * 60.0) / mean_dt
                                c_vol = math.sqrt(var_r * periods_per_year)
                                if 0.04 <= c_vol <= 0.60:
                                    calc_tick_vol = round(c_vol, 4)

                self.tick_vol = calc_tick_vol
                self.atm_strike = calc_atm_strike
                self.atm_iv = calc_atm_iv
                self.implied_r = calc_r
                self.forward_price = calc_fwd
                self.current_ttm = ttm_val

                fused = (0.65 * self.intraday_vol) + (0.35 * self.daily_vol)
                if calc_tick_vol and abs(calc_tick_vol - calc_atm_iv) < 0.15:
                    fused = 0.90 * fused + 0.10 * calc_tick_vol
                self.egarch_vol = float(round(fused, 4))

                self.latest_chains = chains
                self.feed_seq += 1
                self.latest_snapshot = {
                    "seq": self.feed_seq,
                    "chains": chains,
                    "primary_chain": primary_chain,
                    "spot": spot_val,
                    "implied_r": calc_r,
                    "dividend_yield": self.dividend_yield,
                    "forward_price": calc_fwd,
                    "atm_strike": calc_atm_strike,
                    "atm_iv": calc_atm_iv,
                    "egarch_vol": self.egarch_vol,
                    "tick_vol": calc_tick_vol,
                    "ttm": ttm_val,
                    "vwap": self.session_vwap,
                    "drift_5m": self.spot_drift_5m,
                    "drift_15m": self.spot_drift_15m,
                    "trend_regime": self.trend_regime,
                    "macro_session_bias": self.macro_session_bias,
                }
                self._new_data_event.set()
                self._data_cond.notify_all()

            return chains
        except Exception as e:
            self.log(f"⚠️ Error fetching market data: {e}")
            return None

    def scan_and_execute_trades(self, chains_data: list[dict] | dict, snapshot: dict | None = None):
        """Scan active option chains across multiple maturities (lock-free compute) and commit fills atomically under trade_lock."""
        now_dt = datetime.now()
        if not self.no_eod_squareoff:
            # Productive entry window: 09:20 to 14:10 IST (keeps active intraday moves, blocks dead late-day chop)
            if (now_dt.hour == 14 and now_dt.minute >= 10) or (now_dt.hour >= 15) or (now_dt.hour < 9 or (now_dt.hour == 9 and now_dt.minute < 20)):
                return

        today_str = now_dt.strftime("%Y-%m-%d")
        now_epoch = time.time()

        # Quick pre-flight check under trade_lock before computing option chain candidates
        with self.trade_lock:
            today_closed = sum(1 for t in self.closed_trades if str(t.get("entry_timestamp", "")).startswith(today_str))
            if self.today_net_pnl >= self.target_profit_amount:
                if not getattr(self, "_target_profit_logged", False):
                    self.log(
                        f"🎯 [DAILY PROFIT TARGET REACHED] Net Realized P&L {format_inr(self.today_net_pnl, include_sign=True)} "
                        f"hit +{self.target_margin_roi:.2f}% target on trading margin ({format_inr(self.target_profit_amount)}). "
                        f"Freezing new entries to preserve capital!"
                    )
                    self._target_profit_logged = True
                return
            if today_closed >= self.max_daily_closed_trades:
                if not getattr(self, "_trade_ceiling_logged", False):
                    self.log(
                        f"🛑 [TRADE CEILING REACHED] Completed {today_closed}/{self.max_daily_closed_trades} closed trades for today. "
                        f"Halting new entries to prevent overtrading."
                    )
                    self._trade_ceiling_logged = True
                return
            if self.today_net_pnl <= -self.max_daily_loss:
                if not getattr(self, "_circuit_breaker_logged", False):
                    self.log(
                        f"🛑 [DAILY LOSS CIRCUIT BREAKER] Today's Net P&L ({format_inr(self.today_net_pnl, include_sign=True)}) "
                        f"breached max daily loss threshold ({format_inr(-self.max_daily_loss)}). "
                        f"Halting all new trade entries for capital preservation."
                    )
                    self._circuit_breaker_logged = True
                return
            if (now_epoch - getattr(self, "last_trade_entry_epoch", 0.0)) < 45.0:
                return
            if getattr(self, "last_vol_update", 0.0) <= 0.0:
                return
            if len(self.positions) >= self.max_positions or self.free_margin < 2000.0:
                return

        chains_list = chains_data if isinstance(chains_data, list) else [chains_data]
        snap = snapshot or {}
        spot = float(snap.get("spot") or self.current_spot)
        r = float(snap.get("implied_r") or self.implied_r)
        q = float(snap.get("dividend_yield") or self.dividend_yield)
        egarch_v = float(snap.get("egarch_vol") or self.egarch_vol)
        atm_iv_v = float(snap.get("atm_iv") or self.atm_iv)

        # Phase 1: Pure CPU Evaluation OUTSIDE trade_lock (single-thread fast loop avoids 16-thread spawn/GIL churn)
        candidates = []
        for idx, ch in enumerate(chains_list):
            is_front_expiry = (idx == 0)
            ch_list = ch.get("chain", [])
            exp_date = ch.get("expiry_date", "")
            ch_ttm = calculate_ttm_years(exp_date)
            ch_r = float(ch.get("implied_r")) if ch.get("implied_r") is not None else r

            max_dist = getattr(self, "max_strike_distance", 1500.0)
            for item in ch_list:
                strike = item.get("strike", 0.0)
                if abs(strike - spot) > max_dist:
                    continue

                for opt_type in ["call", "put"]:
                    opt = item.get(opt_type)
                    if not opt or opt.get("ltp", 0) < 32.0 or opt.get("ltp", 0) > 280.0:
                        continue

                    ltp = opt["ltp"]
                    iv = opt.get("iv", atm_iv_v)
                    raw_b = opt.get("bid")
                    raw_a = opt.get("ask")
                    bid = float(raw_b) if (raw_b is not None and float(raw_b) > 0) else ltp * 0.995
                    ask = float(raw_a) if (raw_a is not None and float(raw_a) > 0) else ltp * 1.005
                    if bid <= 0 or ask <= 0 or bid > (ask * 1.001):
                        continue

                    # Liquidity & stale-LTP guard: ensure tight Bid/Ask AND reject stale LTP diverging > 2.5% from live mid-book
                    spread_ratio = (ask - bid) / ltp if ltp > 0 else 1.0
                    if is_front_expiry and spread_ratio > 0.05:
                        continue
                    if not is_front_expiry and spread_ratio > 0.075:
                        continue
                    mid_book = 0.5 * (bid + ask)
                    if mid_book <= 0 or abs(ltp - mid_book) / mid_book > 0.025:
                        continue

                    cand = _evaluate_single_option_candidate((
                        strike, opt_type, ltp, bid, ask, iv,
                        ch_list, spot, ch_ttm, ch_r, q, egarch_v, atm_iv_v,
                        self.min_surface_peers, self.min_mscore, self.max_entry_dev_pct,
                        exp_date, is_front_expiry
                    ))
                    if cand is not None:
                        candidates.append(cand)

        if not candidates:
            return

        # Phase 2: Atomic Decision & Commit INSIDE trade_lock (eliminates entry/exit positions race)
        with self.trade_lock:
            now_epoch = time.time()
            today_closed_lock = sum(1 for t in self.closed_trades if str(t.get("entry_timestamp", "")).startswith(today_str))
            if (
                self.today_net_pnl >= self.target_profit_amount
                or self.today_net_pnl <= -self.max_daily_loss
                or today_closed_lock >= self.max_daily_closed_trades
                or (now_epoch - getattr(self, "last_trade_entry_epoch", 0.0)) < 45.0
                or len(self.positions) >= self.max_positions
                or self.free_margin < 2000.0
            ):
                return

            existing_counts = {}
            used_contracts = set()
            for p in self.positions:
                k = (p["strike"], p.get("type", p.get("option_type", "call")), p.get("expiry", ""))
                existing_counts[k] = existing_counts.get(k, 0) + 1
                used_contracts.add(k)

            def _refresh_candidate_from_live(cand: dict) -> bool:
                """Verify & synchronize candidate quote with the newest WS tick in latest_chains before fill commit."""
                latest_chs = getattr(self, "latest_chains", None)
                if not latest_chs:
                    return True
                exp_target = cand.get("expiry", "")
                st_target = cand.get("strike", 0.0)
                t_target = str(cand.get("type", "")).lower()
                for ch_now in latest_chs:
                    if ch_now.get("expiry_date", "") == exp_target:
                        for it_now in ch_now.get("chain", ()):
                            if it_now.get("strike") == st_target:
                                leg_now = it_now.get(t_target)
                                if not leg_now or leg_now.get("ltp", 0.0) <= 0:
                                    return False
                                ltp_n = float(leg_now["ltp"])
                                b_n = float(leg_now.get("bid") or (ltp_n * 0.995))
                                a_n = float(leg_now.get("ask") or (ltp_n * 1.005))
                                if b_n <= 0 or a_n <= 0 or b_n > (a_n * 1.001):
                                    return False
                                mid_n = 0.5 * (b_n + a_n)
                                if abs(ltp_n - mid_n) / mid_n > 0.025:
                                    return False
                                cand["ltp"] = ltp_n
                                cand["bid"] = b_n
                                cand["ask"] = a_n
                                if cand.get("fair_price", 0.0) > 0:
                                    cand["dev_pct"] = ((ltp_n - cand["fair_price"]) / cand["fair_price"]) * 100.0
                                return True
                        return True
                return True

            def _resolve_entry_price(cand: dict, side: str) -> float:
                cand_b = float(cand.get("bid") or 0.0)
                cand_a = float(cand.get("ask") or 0.0)
                cand_ltp = float(cand.get("ltp") or 0.0)
                if cand_b > 0 and cand_a > 0 and (cand_b <= cand_ltp <= cand_a):
                    raw_p = cand_ltp
                elif cand_b > 0 and cand_a > 0:
                    raw_p = (cand_b + cand_a) / 2.0
                else:
                    raw_p = cand_a if side == "BUY" else cand_b
                return round(float(raw_p), 2)

            def _dispatch_entry_hook(cand: dict, side: str, init_price: float, init_qty: int) -> tuple[bool, float, int, str | None]:
                hook = getattr(self, "on_entry_signal", None)
                if not callable(hook):
                    return True, init_price, init_qty, None
                try:
                    resp = hook({
                        "symbol": self.symbol,
                        "strike": float(cand["strike"]),
                        "option_type": str(cand["type"]).upper(),
                        "expiry": str(cand["expiry"]),
                        "side": side.upper(),
                        "qty": int(init_qty),
                        "limit_price": float(init_price),
                        "bid": float(cand.get("bid") or 0.0),
                        "ask": float(cand.get("ask") or 0.0),
                        "ltp": float(cand.get("ltp") or 0.0),
                        "fair_price": float(cand["fair_price"]),
                        "m_score": float(cand.get("m_score", 0.0)),
                        "dev_pct": float(cand.get("dev_pct", 0.0)),
                        "spot": float(spot),
                    })
                    if isinstance(resp, dict):
                        status = str(resp.get("status", "")).upper()
                        if status in ("REJECTED", "FAILED", "CANCELLED"):
                            log_trade_event("OMS_ENTRY_REJECTED", {"side": side, "strike": cand["strike"], "type": cand["type"], "expiry": cand["expiry"], "response": resp})
                            self.log(f"⚠️ [EXECUTION REJECTED] {side} {cand['strike']} {cand['type']} rejected by OMS hook: {resp.get('reason', status)}")
                            return False, init_price, init_qty, None
                        fill_p = float(resp.get("filled_price") or init_price)
                        fill_q = int(resp.get("filled_qty") or init_qty)
                        oid = resp.get("broker_order_id")
                        return True, round(fill_p, 2), max(1, fill_q), str(oid) if oid else None
                except Exception as hook_err:
                    log_trade_event("OMS_HOOK_ERROR", {"side": side, "strike": cand["strike"], "type": cand["type"], "expiry": cand["expiry"], "error": str(hook_err)})
                    self.log(f"⚠️ [EXECUTION HOOK ERROR] {side} {cand['strike']} {cand['type']}: {hook_err}")
                    return False, init_price, init_qty, None
                return True, init_price, init_qty, None

            def _create_pos_record(cand, side, strategy_name, pair_id_str, target_p, stop_p, cat_p, d_tp, d_sl, order_qty: int | None = None, actual_price: float | None = None, broker_order_id: str | None = None):
                use_qty = order_qty if order_qty is not None else self.trade_qty
                exec_p = round(float(actual_price if actual_price is not None else _resolve_entry_price(cand, side)), 2)
                fair_p = cand["fair_price"]
                entry_date_str = datetime.now().strftime("%Y-%m-%d")
                fric_bd = IndianDerivativesCostEngine.calculate_order_friction(
                    trade_date=entry_date_str, price=exec_p, qty=use_qty, side=side.upper()
                )
                fric = float(fric_bd.total_friction)
                edge = round(abs(exec_p - fair_p) * use_qty, 2)
                gap = round(abs(exec_p - fair_p), 2)
                req_margin = self.calculate_trade_margin(side, exec_p, spot, use_qty)
                self.trade_counter += 1
                rec = {
                    "trade_id": f"TRD-{self.trade_counter:03d}",
                    "pair_id": pair_id_str,
                    "strategy": strategy_name,
                    "instrument": f"NIFTY {int(cand['strike'])} {cand['type'].upper()} ({cand['expiry']})",
                    "strike": cand["strike"],
                    "type": cand["type"],
                    "expiry": cand["expiry"],
                    "side": side,
                    "qty": use_qty,
                    "entry_price": round(exec_p, 2),
                    "current_price": round(exec_p, 2),
                    "target_price": target_p,
                    "stop_price": stop_p,
                    "catastrophic_stop": cat_p,
                    "dynamic_tp_pct": d_tp,
                    "dynamic_sl_pct": d_sl,
                    "stop_breach_count": 0,
                    "spike_shield_active": False,
                    "dist_to_target": round(abs(exec_p - target_p), 2),
                    "target_hit": False,
                    "entry_fair": round(fair_p, 2),
                    "entry_model_vol": round(cand.get("model_vol", egarch_v), 4),
                    "entry_surface_peer_count": cand.get("surface_peer_count", 0),
                    "entry_spot": round(spot, 2),
                    "entry_mscore": round(cand.get("m_score", 0.0), 2),
                    "entry_dev_pct": round(cand.get("dev_pct", 0.0), 2),
                    "theoretical_edge": edge,
                    "current_fair": round(fair_p, 2),
                    "mispricing_gap": gap,
                    "convergence_pct": 0.0,
                    "pair_delta": round(cand["delta"], 2),
                    "entry_time": datetime.now().strftime("%H:%M:%S"),
                    "entry_timestamp": datetime.now().isoformat(),
                    "entry_epoch": time.time(),
                    "delta": cand["delta"],
                    "theta": cand["theta"],
                    "vega": cand["vega"],
                    "allocated_margin": req_margin,
                    "entry_friction": fric,
                    "incurred_friction": fric,
                    "estimated_close_cost": 0.0,
                    "friction_cost": fric,
                    "gross_pnl": 0.0,
                    "net_pnl": -fric,
                    "unrealized_pnl": -fric,
                    "return_pct": 0.0,
                    "converged": False,
                    "holding_seconds": 0.0,
                    "status": "OPEN",
                }
                if broker_order_id:
                    rec["broker_order_id"] = broker_order_id
                return rec

            current_shorts = sum(1 for p in self.positions if p["side"] == "SELL")
            current_longs = sum(1 for p in self.positions if p["side"] == "BUY")
            spot_drift_15 = float(snap.get("drift_15m") if "drift_15m" in snap else self.spot_drift_15m)
            spot_drift_5 = float(snap.get("drift_5m") if "drift_5m" in snap else self.spot_drift_5m)
            regime = snap.get("trend_regime") or self.trend_regime
            macro_bias = snap.get("macro_session_bias") or self.macro_session_bias
            vwap_s = float(snap.get("vwap") or self.session_vwap)
            vwap = vwap_s if vwap_s > 0 else spot
            tick_v = float(snap.get("tick_vol") or self.tick_vol)

            active_short_call_strikes = [p["strike"] for p in self.positions if p["side"] == "SELL" and p["type"].lower() == "call"]
            active_short_put_strikes = [p["strike"] for p in self.positions if p["side"] == "SELL" and p["type"].lower() == "put"]
            active_long_call_strikes = [p["strike"] for p in self.positions if p["side"] == "BUY" and p["type"].lower() == "call"]
            active_long_put_strikes = [p["strike"] for p in self.positions if p["side"] == "BUY" and p["type"].lower() == "put"]

            open_anchor = float(getattr(self, "session_open_spot", 0.0) or 0.0)
            ses_high = float(getattr(self, "session_high_spot", 0.0) or 0.0)
            rev_from_high = (ses_high - spot) if ses_high > 0 else 0.0
            v_bear_active = (rev_from_high >= 40.0 and spot_drift_5 <= -5.0)
            counter_vwap_buf = 12.0 if (now_dt.hour == 9 and now_dt.minute < 45 and not self.no_eod_squareoff) else 8.0

            # STRATEGY 1: OUTRIGHT OVERVALUED SHORT ARBITRAGE (SELL Rich Premium ONLY in Front Expiry ₹40–₹105; paused after 13:00 IST to avoid afternoon gamma whipsaws)
            sell_window_open = self.no_eod_squareoff or (now_dt.hour < 13)
            if sell_window_open and len(self.positions) < self.max_positions and current_shorts < self.max_short_positions and self.free_margin >= 175000.0:
                overpriced_cands = [
                    c for c in candidates
                    if c["is_front_expiry"]
                    and 40.0 <= c["bid"] <= 105.0
                    and 0.10 <= abs(c.get("delta", 0.5)) <= 0.36
                    and 5.5 <= c["dev_pct"] <= 18.0
                    and c["m_score"] >= 0.95
                    and (c["strike"], c["type"], c["expiry"]) not in used_contracts
                    and not self.is_strike_in_cooldown(c["strike"], c["type"], c["expiry"])
                    and existing_counts.get((c["strike"], c["type"], c["expiry"]), 0) < self.max_contract_positions
                    and is_fee_viable_candidate(c, "SELL", self.trade_qty)
                ]
                overpriced_cands.sort(
                    key=lambda item: item["dev_pct"] * 0.5 + item["m_score"] * 5.0,
                    reverse=True
                )

                for c_sell in overpriced_cands:
                    if len(self.positions) >= self.max_positions or current_shorts >= self.max_short_positions:
                        break

                    cand_type = c_sell["type"].lower()
                    cand_delta = abs(c_sell.get("delta", 0.25))

                    if cand_type == "call":
                        if now_dt.hour == 9 and now_dt.minute < 25 and not self.no_eod_squareoff:
                            continue
                        if len(active_short_call_strikes) >= 1:
                            continue
                        if (now_epoch - getattr(self, "last_short_call_stop_epoch", 0.0)) < 900.0:
                            continue
                        if macro_bias == "MACRO_BULLISH":
                            is_intraday_breakdown = (spot <= (vwap - 3.0)) and (spot_drift_5 <= -4.0)
                            if not is_intraday_breakdown:
                                continue
                        if spot > (vwap + 3.0):
                            continue
                        if regime == "STRONG_BULLISH" or spot_drift_5 >= 5.0 or (spot_drift_15 > 6.0 and spot_drift_5 > 0.0):
                            continue
                        if c_sell["m_score"] < 1.15 or c_sell["dev_pct"] < 6.5:
                            continue
                        short_call_delta_impact = cand_delta * (self.trade_qty / self.lot_size)
                        if (self.net_portfolio_delta - short_call_delta_impact) < -1.50:
                            continue
                        if any(abs(c_sell["strike"] - s) < 100 for s in active_short_call_strikes):
                            continue

                    elif cand_type == "put":
                        if len(active_short_put_strikes) >= 1:
                            continue
                        if (now_epoch - getattr(self, "last_short_put_stop_epoch", 0.0)) < 900.0:
                            continue
                        if v_bear_active:
                            continue
                        if macro_bias == "MACRO_BEARISH":
                            is_intraday_breakout = (spot >= (vwap + counter_vwap_buf)) and (spot_drift_5 >= 6.0)
                            if not is_intraday_breakout:
                                continue
                        if now_dt.hour >= 12:
                            if macro_bias == "MACRO_BEARISH" or spot < (vwap - 1.0) or spot_drift_5 < -3.0:
                                continue
                        if spot < (vwap - 3.0):
                            continue
                        if regime == "STRONG_BEARISH" or spot_drift_5 <= -5.0 or (spot_drift_15 < -6.0 and spot_drift_5 < 0.0):
                            continue
                        if c_sell["m_score"] < 0.95 or c_sell["dev_pct"] < 5.5:
                            continue
                        short_put_delta_impact = cand_delta * (self.trade_qty / self.lot_size)
                        if (self.net_portfolio_delta + short_put_delta_impact) > +1.50:
                            continue
                        if any(abs(c_sell["strike"] - s) < 100 for s in active_short_put_strikes):
                            continue

                    if not _refresh_candidate_from_live(c_sell):
                        continue
                    exec_price = _resolve_entry_price(c_sell, "SELL")
                    sell_min_req = 6.5 if cand_type == "call" else 5.5
                    exec_dev_sell = ((exec_price - c_sell["fair_price"]) / c_sell["fair_price"]) * 100.0 if c_sell["fair_price"] > 0 else 0.0
                    if exec_price <= c_sell["fair_price"] or exec_dev_sell < sell_min_req:
                        continue
                    req_margin = self.calculate_trade_margin("SELL", exec_price, spot, self.trade_qty)
                    if (self.used_margin + req_margin) > (self.total_capital * self.max_margin_utilization):
                        break
                    if (self.used_short_margin + req_margin) > self.max_short_margin:
                        break

                    ok_fill, exec_price, fill_qty, broker_oid = _dispatch_entry_hook(c_sell, "SELL", exec_price, self.trade_qty)
                    if not ok_fill:
                        continue
                    req_margin = self.calculate_trade_margin("SELL", exec_price, spot, fill_qty)

                    target, stop, catastrophic, dyn_tp, dyn_sl, _ = calculate_dynamic_volatility_target_and_stop(
                        exec_price, c_sell["fair_price"], "SELL",
                        fused_vol=egarch_v, tick_vol=tick_v, regime=self.regime,
                        delta=c_sell["delta"], theta=c_sell["theta"],
                        base_tp_pct=self.take_profit_pct, base_sl_pct=self.stop_loss_pct
                    )
                    position = _create_pos_record(
                        c_sell, "SELL", f"RV Short Overvalued ({c_sell['type'].upper()})",
                        "ALPHA-SHORT", target, stop, catastrophic, dyn_tp, dyn_sl,
                        order_qty=fill_qty, actual_price=exec_price, broker_order_id=broker_oid
                    )
                    self.positions.append(position)
                    self._persist_trade(position)
                    self._emit_trade_event_async("TRADE_OPEN", dict(position))
                    used_contracts.add((c_sell["strike"], c_sell["type"], c_sell["expiry"]))
                    existing_counts[(c_sell["strike"], c_sell["type"], c_sell["expiry"])] = existing_counts.get((c_sell["strike"], c_sell["type"], c_sell["expiry"]), 0) + 1
                    current_shorts += 1
                    if c_sell["type"].lower() == "call":
                        active_short_call_strikes.append(c_sell["strike"])
                    else:
                        active_short_put_strikes.append(c_sell["strike"])

                    self.last_trade_entry_epoch = time.time()
                    self.log(
                        f"📉 [OVERPRICED SHORT FILLED] SELL NIFTY {int(c_sell['strike'])} "
                        f"{c_sell['type'].upper()} ({c_sell['expiry']}) @ ₹{position['entry_price']:.2f} "
                        f"(Margin ₹{req_margin:,.0f} • Fair ₹{position['entry_fair']:.2f} • Dev {c_sell['dev_pct']:+.1f}% • M-Score {c_sell['m_score']:+.2f})"
                    )
                    break

            # STRATEGY 2: OUTRIGHT UNDERVALUED LONG ARBITRAGE (BUY Cheap Premium in Next Expiry anytime during session; front/near-expiry halted Tuesdays & after 13:15 IST)
            near_buy_window_open = self.no_eod_squareoff or (
                now_dt.weekday() != 1 and (now_dt.hour < 13 or (now_dt.hour == 13 and now_dt.minute < 15))
            )
            has_next_expiry = len(chains_list) > 1
            buy_window_open = has_next_expiry or near_buy_window_open
            if (
                buy_window_open
                and len(self.positions) < self.max_positions
                and current_longs < self.max_long_positions
                and self.free_margin >= 3000.0
            ):
                def _buy_qty_for(ask_p: float) -> int:
                    if ask_p > 140.0:
                        lots = max(1, self.lots_per_trade - 2)
                    elif ask_p > 80.0:
                        lots = max(1, self.lots_per_trade - 1)
                    else:
                        lots = self.lots_per_trade
                    return self.lot_size * lots

                underpriced_cands = [
                    c for c in candidates
                    if (((not c["is_front_expiry"]) and c["ttm"] >= 0.0045) if has_next_expiry else (c["ttm"] >= 0.0045 and near_buy_window_open))
                    and 35.0 <= c["ask"] <= 195.0
                    and (
                        (0.20 <= abs(c.get("delta", 0.5)) <= 0.42)
                        or (0.15 <= abs(c.get("delta", 0.5)) < 0.20 and c["dev_pct"] <= -10.0 and c["m_score"] <= -1.40)
                    )
                    and (
                        (not c["is_front_expiry"] and -18.0 <= c["dev_pct"] <= -2.5 and c["m_score"] <= -0.70)
                        or (-18.0 <= c["dev_pct"] <= -4.5 and (c["m_score"] <= -self.min_mscore or (c["dev_pct"] <= -6.5 and c["m_score"] <= -0.95)))
                    )
                    and (c["strike"], c["type"], c["expiry"]) not in used_contracts
                    and not self.is_strike_in_cooldown(c["strike"], c["type"], c["expiry"])
                    and existing_counts.get((c["strike"], c["type"], c["expiry"]), 0) < self.max_contract_positions
                    and is_fee_viable_candidate(c, "BUY", _buy_qty_for(c["ask"]))
                ]
                underpriced_cands.sort(
                    key=lambda item: abs(item["dev_pct"]) * 0.5 + abs(item["m_score"]) * 5.0,
                    reverse=True
                )

                for c_buy in underpriced_cands:
                    if len(self.positions) >= self.max_positions or current_longs >= self.max_long_positions:
                        break

                    buy_delta = abs(c_buy.get("delta", 0.5))
                    if c_buy["type"].lower() == "call":
                        if len(active_long_call_strikes) >= 1:
                            continue
                        if (now_epoch - getattr(self, "last_long_call_stop_epoch", 0.0)) < 900.0:
                            continue
                        if macro_bias == "MACRO_BEARISH":
                            if not (spot >= (vwap + 5.0) and spot_drift_5 >= 5.0):
                                continue
                        if regime == "STRONG_BEARISH" or spot_drift_5 <= -5.0:
                            continue
                        if not (spot >= (vwap - 3.0) or spot_drift_15 >= 3.0):
                            continue
                        if open_anchor > 0 and (spot - open_anchor) >= 65.0:
                            req_m = -0.70 if not c_buy["is_front_expiry"] else -self.min_mscore
                            if buy_delta < 0.22 or c_buy.get("m_score", 0.0) > req_m:
                                continue

                    if c_buy["type"].lower() == "put":
                        if len(active_long_put_strikes) >= 1:
                            continue
                        if (now_epoch - getattr(self, "last_long_put_stop_epoch", 0.0)) < 900.0:
                            continue
                        if macro_bias == "MACRO_BULLISH":
                            if not (spot <= (vwap - 5.0) and spot_drift_5 <= -5.0):
                                continue
                        if regime == "STRONG_BULLISH" or spot_drift_5 >= 5.0:
                            continue
                        if not (spot <= (vwap + 3.0) or spot_drift_15 <= -3.0):
                            continue
                        if open_anchor > 0 and (open_anchor - spot) >= 65.0:
                            req_m = -0.70 if not c_buy["is_front_expiry"] else -self.min_mscore
                            if buy_delta < 0.22 or c_buy.get("m_score", 0.0) > req_m:
                                continue

                    if not _refresh_candidate_from_live(c_buy):
                        continue
                    exec_price = _resolve_entry_price(c_buy, "BUY")
                    buy_min_req = -2.5 if not c_buy["is_front_expiry"] else -4.2
                    exec_dev_buy = ((exec_price - c_buy["fair_price"]) / c_buy["fair_price"]) * 100.0 if c_buy["fair_price"] > 0 else 0.0
                    if exec_price >= c_buy["fair_price"] or exec_dev_buy > buy_min_req:
                        continue
                    buy_qty = _buy_qty_for(exec_price)
                    req_margin = self.calculate_trade_margin("BUY", exec_price, spot, buy_qty)
                    if (self.used_margin + req_margin) > (self.total_capital * self.max_margin_utilization):
                        break
                    if (self.used_long_margin + req_margin) > self.max_long_margin:
                        break

                    ok_fill, exec_price, buy_qty, broker_oid = _dispatch_entry_hook(c_buy, "BUY", exec_price, buy_qty)
                    if not ok_fill:
                        continue
                    req_margin = self.calculate_trade_margin("BUY", exec_price, spot, buy_qty)

                    target, stop, catastrophic, dyn_tp, dyn_sl, _ = calculate_dynamic_volatility_target_and_stop(
                        exec_price, c_buy["fair_price"], "BUY",
                        fused_vol=egarch_v, tick_vol=tick_v, regime=self.regime,
                        delta=c_buy["delta"], theta=c_buy["theta"],
                        base_tp_pct=self.take_profit_pct, base_sl_pct=self.stop_loss_pct
                    )
                    position = _create_pos_record(
                        c_buy, "BUY", f"RV Long Undervalued ({c_buy['type'].upper()})",
                        "ALPHA-LONG", target, stop, catastrophic, dyn_tp, dyn_sl,
                        order_qty=buy_qty, actual_price=exec_price, broker_order_id=broker_oid
                    )
                    self.positions.append(position)
                    self._persist_trade(position)
                    self._emit_trade_event_async("TRADE_OPEN", dict(position))
                    used_contracts.add((c_buy["strike"], c_buy["type"], c_buy["expiry"]))
                    existing_counts[(c_buy["strike"], c_buy["type"], c_buy["expiry"])] = existing_counts.get((c_buy["strike"], c_buy["type"], c_buy["expiry"]), 0) + 1
                    current_longs += 1
                    if c_buy["type"].lower() == "call":
                        active_long_call_strikes.append(c_buy["strike"])
                    else:
                        active_long_put_strikes.append(c_buy["strike"])

                    self.last_trade_entry_epoch = time.time()
                    self.log(
                        f"🚀 [UNDERVALUED LONG FILLED] BUY NIFTY {int(c_buy['strike'])} "
                        f"{c_buy['type'].upper()} ({c_buy['expiry']}) @ ₹{position['entry_price']:.2f} "
                        f"(Cost ₹{req_margin:,.0f} • Target ₹{position['target_price']:.2f} • Fair ₹{position['entry_fair']:.2f} • Dev {c_buy['dev_pct']:+.1f}% • M-Score {c_buy['m_score']:+.2f})"
                    )
                    break

            if (now_epoch - getattr(self, "_last_scan_debug_ts", 0.0)) >= 60.0:
                self._last_scan_debug_ts = now_epoch
                log_trade_event(
                    "SCAN_SUMMARY",
                    {
                        "spot": round(spot, 2),
                        "vwap": round(vwap, 2),
                        "regime": regime,
                        "macro_bias": macro_bias,
                        "egarch_vol": round(egarch_v, 4),
                        "mispriced_candidates": len(candidates),
                        "open_positions": len(self.positions),
                        "feed_source": getattr(self, "feed_source", "auto"),
                    },
                )

    def update_open_positions(self, chains_data: list[dict] | dict, snapshot: dict | None = None):
        """Update live LTPs, calculate unrealized P&L, check convergence, and enforce TP/SL across multi-expiry contracts."""
        chains_list = chains_data if isinstance(chains_data, list) else [chains_data]
        snap = snapshot or {}
        spot = float(snap.get("spot") or self.current_spot)
        r = float(snap.get("implied_r") or self.implied_r)
        q = float(snap.get("dividend_yield") or self.dividend_yield)
        now_ts = time.time()

        chains_map = {ch.get("expiry_date", ""): ch for ch in chains_list}
        front_exp = chains_list[0].get("expiry_date", "") if chains_list else ""

        # Multi-expiry price lookup: (strike, opt_type, expiry) -> quote
        lookup = {}
        for ch in chains_list:
            ch_exp = ch.get("expiry_date", "")
            for item in ch.get("chain", []):
                st = item.get("strike")
                if st is None:
                    continue
                try:
                    st_val = float(st)
                except (ValueError, TypeError):
                    continue
                for t in ["call", "put"]:
                    opt = item.get(t)
                    if opt:
                        raw_l = float(opt.get("ltp") or 0.0)
                        raw_b = opt.get("bid")
                        raw_a = opt.get("ask")
                        bid_v = float(raw_b) if (raw_b is not None and float(raw_b) > 0) else (raw_l * 0.995 if raw_l > 0 else 0.0)
                        ask_v = float(raw_a) if (raw_a is not None and float(raw_a) > 0) else (raw_l * 1.005 if raw_l > 0 else 0.0)
                        q_data = {
                            "ltp": raw_l,
                            "bid": bid_v,
                            "ask": ask_v,
                            "iv": opt.get("iv", self.atm_iv),
                            "expiry": ch_exp
                        }
                        lookup[(st_val, t.lower(), ch_exp)] = q_data

        remaining_positions = []

        for p in self.positions:
            p_exp = p.get("expiry", "")
            p_strike = float(p.get("strike", 0.0))
            p_type = str(p.get("type", "")).lower()

            # Strict contract matching by exact maturity:
            # Under NO circumstance should a position ever be evaluated against a different expiry's option price!
            market_quote = lookup.get((p_strike, p_type, p_exp))
            if not market_quote and not p_exp:
                # Only if position had no expiry recorded (legacy single-expiry mode), try first chain's expiry
                for ch in chains_list:
                    cand_quote = lookup.get((p_strike, p_type, ch.get("expiry_date", "")))
                    if cand_quote:
                        market_quote = cand_quote
                        break

            if not market_quote or market_quote.get("ltp", 0.0) <= 0:
                # If strike temporarily dropped out of depth window or feed lagged, hold position safely at last known price
                remaining_positions.append(p)
                continue

            # Smart Quant Exit Execution:
            raw_curr_ltp = float(market_quote["ltp"])
            quote_b = float(market_quote.get("bid") or (raw_curr_ltp * 0.995))
            quote_a = float(market_quote.get("ask") or (raw_curr_ltp * 1.005))
            # Clamp stale LTP print inside tight live Bid/Ask book so a stale print below Bid never triggers a 0s phantom stop
            if quote_b > 0 and quote_a >= quote_b and ((quote_a - quote_b) / quote_b) <= 0.08:
                curr_ltp = round(min(quote_a, max(quote_b, raw_curr_ltp)), 2)
            else:
                curr_ltp = raw_curr_ltp

            # Anomaly & Discontinuity Shield:
            # If quote dislocates by > 45% in a single tick without a large macro spot dislocation, treat as spurious tick
            prev_price = float(p.get("current_price") or p.get("entry_price") or 0.0)
            if prev_price > 0 and abs(curr_ltp - prev_price) > (prev_price * 0.45):
                entry_spot = float(p.get("entry_spot") or spot)
                if abs(spot - entry_spot) < 120.0:
                    self.log(f"⚠️ [ANOMALY SHIELD] Spurious quote rejected for {p['trade_id']} (Quote ₹{curr_ltp:.2f} vs Prev ₹{prev_price:.2f}). Holding position safely.")
                    remaining_positions.append(p)
                    continue

            today_date_str = datetime.now().strftime("%Y-%m-%d")
            if p["side"] == "BUY":
                # Realized fill on sell: competitive near touch bounded by bid
                exit_fill_price = round(max(quote_b, curr_ltp - 0.10), 2)
                gross_pnl = (curr_ltp - p["entry_price"]) * p["qty"]
                ltp_ret_pct = ((curr_ltp - p["entry_price"]) / p["entry_price"]) * 100.0
                ret_pct = ((exit_fill_price - p["entry_price"]) / p["entry_price"]) * 100.0
                exit_friction = float(IndianDerivativesCostEngine.calculate_order_friction(
                    trade_date=today_date_str, price=exit_fill_price, qty=p["qty"], side="SELL"
                ).total_friction)
            else:
                # Realized fill on buy: competitive near touch bounded by ask
                exit_fill_price = round(min(quote_a, curr_ltp + 0.10), 2)
                gross_pnl = (p["entry_price"] - curr_ltp) * p["qty"]
                ltp_ret_pct = ((p["entry_price"] - curr_ltp) / p["entry_price"]) * 100.0
                ret_pct = ((p["entry_price"] - exit_fill_price) / p["entry_price"]) * 100.0
                exit_friction = float(IndianDerivativesCostEngine.calculate_order_friction(
                    trade_date=today_date_str, price=exit_fill_price, qty=p["qty"], side="BUY"
                ).total_friction)

            total_friction = round(p.get("entry_friction", 0.0) + exit_friction, 2)
            net_pnl = round(gross_pnl - total_friction, 2)
            net_return_pct = (net_pnl / (p["entry_price"] * p["qty"]) * 100.0) if p["entry_price"] > 0 else 0.0

            p["current_price"] = round(curr_ltp, 2)
            p["holding_seconds"] = round(now_ts - p.get("entry_epoch", now_ts), 1)
            p["gross_pnl"] = round(gross_pnl, 2)
            p["net_pnl"] = round(net_pnl, 2)
            p["incurred_friction"] = round(p.get("entry_friction", 0.0), 2)
            p["estimated_close_cost"] = round(exit_friction, 2)
            p["friction_cost"] = round(total_friction, 2)
            p["unrealized_pnl"] = round(net_pnl, 2)
            # Reconcile display Return % directly with Net Unrealized P&L (so Net P&L / Cost == Return %)
            p["return_pct"] = round(net_return_pct, 2)
            p["ltp_ret_pct"] = round(ltp_ret_pct, 2)
            p["net_return_pct"] = round(net_return_pct, 2)
            p["max_ret_pct"] = max(p.get("max_ret_pct", ret_pct), ret_pct)
            p["max_net_return_pct"] = max(p.get("max_net_return_pct", net_return_pct), net_return_pct)

            # Dynamic Convergence Evaluation with Real-Time r, q, pos_ttm and contract's smile:
            pos_chain_obj = chains_map.get(p_exp) or (chains_list[0] if chains_list else {})
            pos_chain_list = pos_chain_obj.get("chain", [])
            pos_ttm = calculate_ttm_years(p_exp) if p_exp else (calculate_ttm_years(pos_chain_obj.get("expiry_date", "")) if pos_chain_obj.get("expiry_date") else (7.0 / 365.0))
            pos_r = float(pos_chain_obj.get("implied_r")) if pos_chain_obj.get("implied_r") is not None else r
            pos_is_front = (not p_exp) or (not front_exp) or (p_exp == front_exp)
            current_surface_vol, surface_peer_count = estimate_leave_one_out_surface_volatility(
                pos_chain_list, p["type"], p["strike"], spot, self.egarch_vol, is_front_expiry=pos_is_front
            )
            curr_fair = black_scholes_price(
                spot=spot,
                strike=p["strike"],
                time_to_expiry=pos_ttm,
                risk_free_rate=pos_r,
                volatility=current_surface_vol,
                option_type=p["type"],
                dividend_yield=q
            )
            live_iv_val = float(market_quote.get("iv") or current_surface_vol or self.atm_iv)
            live_greeks = calculate_greeks(
                spot=spot,
                strike=p["strike"],
                time_to_expiry=pos_ttm,
                risk_free_rate=pos_r,
                volatility=max(0.05, live_iv_val),
                option_type=p["type"],
                dividend_yield=q,
            )
            if live_greeks.get("delta") is not None:
                p["delta"] = round(float(live_greeks["delta"]), 4)
            if live_greeks.get("theta") is not None:
                p["theta"] = round(float(live_greeks["theta"]), 2)
            if live_greeks.get("vega") is not None:
                p["vega"] = round(float(live_greeks["vega"]), 2)
            p["current_model_vol"] = round(current_surface_vol, 4)
            p["surface_peer_count"] = surface_peer_count
            dist_entry = abs(p["entry_price"] - p["entry_fair"])
            dist_curr = max(0.0, exit_fill_price - curr_fair) if p["side"] == "SELL" else max(0.0, curr_fair - exit_fill_price)
            p["converged"] = dist_curr < dist_entry
            mispricing_narrowed = (dist_entry - dist_curr) / dist_entry if dist_entry > 0 else 0.0
            p["mispricing_narrowed_pct"] = round(mispricing_narrowed * 100, 1)
            p["current_fair"] = round(curr_fair, 2)
            p["mispricing_gap"] = round(dist_curr, 2)
            p["convergence_pct"] = round(mispricing_narrowed * 100, 1)

            # Dynamic Target & Stop prices scaled with live volatility violence
            if not p.get("target_price") or not p.get("stop_price") or not p.get("catastrophic_stop"):
                target_price, stop_price, cat_stop, dyn_tp, dyn_sl, _ = calculate_dynamic_volatility_target_and_stop(
                    p["entry_price"], p.get("entry_fair", p["entry_price"]), p["side"],
                    fused_vol=self.egarch_vol, tick_vol=self.tick_vol, regime=self.regime,
                    delta=p.get("delta", 0.3), theta=p.get("theta", -10.0),
                    base_tp_pct=self.take_profit_pct, base_sl_pct=self.stop_loss_pct
                )
                p["target_price"] = target_price
                p["stop_price"] = stop_price
                p["catastrophic_stop"] = cat_stop
                p["dynamic_tp_pct"] = dyn_tp
                p["dynamic_sl_pct"] = dyn_sl
            else:
                target_price = p["target_price"]
                stop_price = p["stop_price"]
                cat_stop = p.get("catastrophic_stop", round(p["entry_price"] * 1.15 if p["side"] == "SELL" else p["entry_price"] * 0.85, 2))
                dyn_tp = p.get("dynamic_tp_pct", self.take_profit_pct)
                dyn_sl = p.get("dynamic_sl_pct", self.stop_loss_pct)

            # Distance to target & Target Hit Flag:
            # Distance to target & Target Hit Flag (evaluated on clean market price):
            if p["side"] == "SELL":
                dist_to_target = curr_ltp - target_price
                target_hit = curr_ltp <= target_price
                stop_breached = curr_ltp >= stop_price
                catastrophic_breach = curr_ltp >= cat_stop
            else:
                dist_to_target = target_price - curr_ltp
                target_hit = curr_ltp >= target_price
                stop_breached = curr_ltp <= stop_price
                catastrophic_breach = curr_ltp <= cat_stop

            p["dist_to_target"] = round(dist_to_target, 2)
            p["target_hit"] = target_hit

            # Prune toxic approaching ITM positions before gamma explosions occur
            curr_delta = p.get("delta", 0.25)
            is_toxic_itm = False
            if p["side"] == "SELL":
                if p["type"] == "call" and (spot >= (p["strike"] - 45.0) or abs(curr_delta) > 0.42):
                    is_toxic_itm = True
                elif p["type"] == "put" and (spot <= (p["strike"] + 45.0) or abs(curr_delta) > 0.42):
                    is_toxic_itm = True

            # Pure Quantitative Relative-Value Mispricing Exit Rules
            # (Exits are governed strictly by mathematical convergence to Black-Scholes Fair Value)
            conv_pct = p["convergence_pct"]
            max_p = p.get("max_ret_pct", 0.0)
            exit_reason = None

            # Anti-Churn Discipline: Minimum 60s holding window required for all non-emergency exits!
            holding_secs = p.get("holding_seconds", 0.0)
            is_matured = holding_secs >= 90.0

            vwap_cur = self.session_vwap if self.session_vwap > 0 else spot
            immediate_sl_bypass = -(float(dyn_sl) + 1.5)
            # 0. Emergency Circuit Breakers (Can exit anytime on true market price dislocation)
            if catastrophic_breach or ltp_ret_pct <= -12.5:
                exit_reason = f"CATASTROPHIC_STOP (Hard safety bound cut @ LTP ₹{curr_ltp:.2f} • {ltp_ret_pct:.1f}%)"
            elif is_toxic_itm:
                exit_reason = f"GAMMA_INVALIDATION_PRUNE (Delta: {p.get('delta', 0.5):.2f} | Strike {p['strike']} vs Spot {spot:.1f} • Cut before gamma spike)"
            elif p["side"] == "BUY" and holding_secs >= 45.0 and ltp_ret_pct <= -8.5:
                # Fast Stop Cut for Long Option Buyers (Negative Theta Protection)
                exit_reason = f"BUYER_MOMENTUM_STOP_CUT (Fast cut at {ltp_ret_pct:+.1f}% to prevent theta erosion • LTP ₹{curr_ltp:.2f})"
            elif p["side"] == "BUY" and holding_secs >= 120.0 and ltp_ret_pct <= -6.8 and (
                (p["type"] == "call" and self.spot_drift_5m <= -22.0 and spot < (vwap_cur - 3.0)) or
                (p["type"] == "put" and self.spot_drift_5m >= 22.0 and spot > (vwap_cur + 3.0))
            ):
                # Trend Momentum Invalidation for Long Option Buyers (requires genuine 5m reversal + VWAP break)
                drift_dir = "negative" if p["type"] == "call" else "positive"
                exit_reason = f"MOMENTUM_REVERSAL_CUT (Spot drift turned {drift_dir} {self.spot_drift_5m:+.1f} pts against Long {p['type'].upper()} • Cut at {ltp_ret_pct:+.1f}%)"
            elif p["side"] == "SELL" and holding_secs >= 120.0 and p.get("max_net_return_pct", net_return_pct) < 1.5 and net_return_pct <= -5.0:
                # Seller Dead-On-Arrival Cut: backtest-verified on Dec + Oct/Nov OOS sessions;
                # shorts with zero +1.5% traction after 120s sitting <= -5.0% net rarely mean-revert via theta
                exit_reason = f"SELLER_DEAD_ON_ARRIVAL_CUT (No +1.5% traction in {holding_secs:.0f}s • Cut at {net_return_pct:+.1f}%)"
            elif stop_breached and ltp_ret_pct <= immediate_sl_bypass:
                # Immediate hard stop only if drawdown exceeds SL + 1.5% buffer (lets Spike Shield absorb 1-tick noise!)
                exit_reason = f"STATISTICAL_DIVERGENCE_EXIT (Hard Stop Hit @ LTP ₹{curr_ltp:.2f} vs Bound ₹{stop_price:.2f} • {ltp_ret_pct:.1f}%)"
            elif stop_breached:
                # 1-tick confirmation noise shield: require 2 consecutive ticks beyond stop bound before exiting
                breach_count = p.get("stop_breach_count", 0) + 1
                p["stop_breach_count"] = breach_count
                if breach_count < 2 and ltp_ret_pct > immediate_sl_bypass:
                    p["spike_shield_active"] = True
                    self.log(f"🛡️ [SPIKE SHIELD] {p['trade_id']} touched invalidation bound (LTP ₹{curr_ltp:.2f} vs Bound ₹{stop_price:.2f}). Absorbing noise ({breach_count}/2)...")
                else:
                    exit_reason = f"STATISTICAL_DIVERGENCE_EXIT (Model Invalidation @ LTP ₹{curr_ltp:.2f} vs Bound ₹{stop_price:.2f} • {ltp_ret_pct:.1f}%)"
            elif p["side"] == "BUY" and target_hit and (net_return_pct >= 18.0 and net_pnl >= 600.0):
                # Target hit for Long Option Buyer
                exit_reason = f"BUY_TARGET_CONVERGED ({conv_pct:.0f}% Alpha Captured • Exit ₹{exit_fill_price:.2f} ≈ Target ₹{target_price:.2f} • Net +{net_return_pct:.1f}%)"
            elif p["side"] == "BUY" and is_matured and (((conv_pct >= 85.0 and net_return_pct >= 14.0) or net_return_pct >= 24.0) and net_pnl >= 500.0):
                # Harvest only on full convergence or extreme +24%+ gain; allow +16%..+24% runners to trail upward!
                exit_reason = f"MOMENTUM_ALPHA_HARVEST (Captured gain +{net_return_pct:.1f}% at {conv_pct:.0f}% convergence)"
            elif target_hit and (net_return_pct >= 14.0 or (p["side"] == "SELL" and ret_pct >= 24.0)):
                # 1. Primary Objective: Target Fair Price Reached WITH Substantial Profit
                exit_reason = f"TARGET_CONVERGED ({conv_pct:.0f}% Alpha Captured • Exit ₹{exit_fill_price:.2f} ≈ Target ₹{target_price:.2f} • Net +{net_return_pct:.1f}%)"
            # 2. Dynamic Trailing Profit Ratchet & Zero-Loss Reversal Shield:
            elif is_matured and p.get("max_net_return_pct", net_return_pct) >= 25.0 and net_return_pct <= (p.get("max_net_return_pct", net_return_pct) - 5.0):
                exit_reason = f"TRAILING_PROFIT_LOCK_TIER3 (Peak: +{p.get('max_net_return_pct', net_return_pct):.1f}% -> Secured +{net_return_pct:.1f}% • Locked Tier 3)"
            elif is_matured and p.get("max_net_return_pct", net_return_pct) >= 17.0 and net_return_pct <= (p.get("max_net_return_pct", net_return_pct) - 3.5):
                exit_reason = f"TRAILING_PROFIT_LOCK_TIER2 (Peak: +{p.get('max_net_return_pct', net_return_pct):.1f}% -> Secured +{net_return_pct:.1f}% • Locked Tier 2)"
            elif is_matured and p.get("max_net_return_pct", net_return_pct) >= 12.0 and net_return_pct <= (p.get("max_net_return_pct", net_return_pct) - 3.0):
                exit_reason = f"TRAILING_PROFIT_LOCK_TIER1 (Peak: +{p.get('max_net_return_pct', net_return_pct):.1f}% -> Secured +{net_return_pct:.1f}% • Locked Tier 1)"
            elif is_matured and p.get("max_net_return_pct", net_return_pct) >= 11.5 and net_return_pct <= 4.0:
                # Confirmed Breakeven Defense: protects >= +4% once trade crosses +11.5%
                exit_reason = f"BREAKEVEN_DEFENSE_RATCHET (Peak was +{p.get('max_net_return_pct', net_return_pct):.1f}% -> Defended at {net_return_pct:+.1f}% • Fees Covered)"
            elif is_matured and p.get("max_net_return_pct", net_return_pct) >= 8.5 and net_return_pct <= 0.8:
                # Zero-Loss Reversal Shield: never let a +8.5%+ winner turn into a full -10% stop while preserving net-green exit
                exit_reason = f"BREAKEVEN_ZERO_LOSS_SHIELD (Peak was +{p.get('max_net_return_pct', net_return_pct):.1f}% -> Protected at {net_return_pct:+.1f}%)"
            elif is_matured and conv_pct >= 85.0 and net_return_pct >= 15.0:
                # 3. Mathematical Mispricing Gap Narrowed >= 85% after all costs
                exit_reason = f"MISPRICING_SQUEEZE_CONVERGED ({conv_pct:.0f}% Alpha Extracted • Net +{net_return_pct:.1f}%)"
            elif is_matured and p.get("theoretical_edge") and net_pnl >= p["theoretical_edge"] * 0.85 and net_return_pct >= 15.0:
                # 4. Theoretical Rupee Alpha Edge Secured >= 85%
                exit_reason = f"ALPHA_HARVESTED (Secured ₹{net_pnl:.0f} of ₹{p['theoretical_edge']:.0f} Initial Edge • +{net_return_pct:.1f}%)"
            elif is_matured and abs(market_quote.get("iv", self.atm_iv) - self.egarch_vol) <= 0.008 and net_return_pct >= 15.0:
                # 5. Volatility Risk Premium (VRP) Collapse to Model Fair Volatility
                exit_reason = f"VRP_COLLAPSE (Implied Vol {market_quote['iv']*100:.1f}% -> Model Fair Vol {self.egarch_vol*100:.1f}%)"
            else:
                if p.get("stop_breach_count", 0) > 0:
                    p["stop_breach_count"] = 0
                    p["spike_shield_active"] = False

            # Auto square-off near market close (15:25 IST)
            now_dt = datetime.now()
            if not self.no_eod_squareoff:
                if (now_dt.hour == 15 and now_dt.minute >= 25) or (now_dt.hour >= 16):
                    exit_reason = "EOD_SQUAREOFF"

            if exit_reason:
                exit_hook = getattr(self, "on_exit_signal", None)
                if callable(exit_hook):
                    try:
                        exit_resp = exit_hook({
                            "trade_id": p["trade_id"],
                            "symbol": self.symbol,
                            "strike": float(p["strike"]),
                            "option_type": str(p["type"]).upper(),
                            "expiry": str(p.get("expiry", "")),
                            "exit_side": "BUY" if p["side"] == "SELL" else "SELL",
                            "qty": int(p["qty"]),
                            "limit_price": float(exit_fill_price),
                            "ltp": float(curr_ltp),
                            "reason": exit_reason,
                            "broker_order_id": p.get("broker_order_id"),
                        })
                        if isinstance(exit_resp, dict):
                            if str(exit_resp.get("status", "")).upper() in ("REJECTED", "FAILED"):
                                self.log(f"⚠️ [EXIT REJECTED] {p['trade_id']} exit rejected by OMS hook: {exit_resp.get('reason', 'REJECTED')}. Keeping OPEN for retry.")
                                remaining_positions.append(p)
                                continue
                            if exit_resp.get("filled_price"):
                                exit_fill_price = round(float(exit_resp["filled_price"]), 2)
                                close_side = "BUY" if p["side"] == "SELL" else "SELL"
                                exit_friction = float(IndianDerivativesCostEngine.calculate_order_friction(
                                    trade_date=today_date_str, price=exit_fill_price, qty=p["qty"], side=close_side
                                ).total_friction)
                                total_friction = round(p.get("entry_friction", 0.0) + exit_friction, 2)
                                p["friction_cost"] = total_friction
                    except Exception as exit_err:
                        self.log(f"⚠️ [EXIT HOOK ERROR] {p['trade_id']}: {exit_err}. Keeping OPEN for retry.")
                        remaining_positions.append(p)
                        continue

                # Reconcile closed realized P&L strictly with actual exit_fill_price BEFORE updating loss cooldown counters
                realized_gross = ((exit_fill_price - p["entry_price"]) * p["qty"]) if p["side"] == "BUY" else ((p["entry_price"] - exit_fill_price) * p["qty"])
                realized_net = round(realized_gross - total_friction, 2)
                realized_ret_pct = (realized_net / (p["entry_price"] * p["qty"]) * 100.0) if p["entry_price"] > 0 else 0.0
                p["gross_pnl"] = round(realized_gross, 2)
                p["net_pnl"] = realized_net
                p["unrealized_pnl"] = realized_net
                p["return_pct"] = round(realized_ret_pct, 2)
                p["net_return_pct"] = round(realized_ret_pct, 2)

                # Record strike cooldown with spot at exit to prevent immediate whipsaw re-entry!
                k = (float(p["strike"]), str(p["type"]).lower(), str(p.get("expiry", "")))
                self.strike_cooldown[k] = (time.time(), spot)
                if realized_net < 0:
                    self.strike_loss_counts[k] = self.strike_loss_counts.get(k, 0) + 1
                    now_ep = time.time()
                    p_type_l = str(p.get("type", "")).lower()
                    if p["side"] == "SELL" and p_type_l == "call":
                        self.last_short_call_stop_epoch = now_ep
                    elif p["side"] == "SELL" and p_type_l == "put":
                        self.last_short_put_stop_epoch = now_ep
                    elif p["side"] == "BUY" and p_type_l == "call":
                        self.last_long_call_stop_epoch = now_ep
                    elif p["side"] == "BUY" and p_type_l == "put":
                        self.last_long_put_stop_epoch = now_ep

                # Close trade
                p["status"] = "CLOSED"
                p["exit_price"] = round(exit_fill_price, 2)
                p["exit_time"] = now_dt.strftime("%H:%M:%S")
                p["exit_reason"] = exit_reason
                p["realized_pnl"] = realized_net
                self.closed_trades.append(p)
                self._persist_trade(p)
                self._emit_trade_event_async("TRADE_CLOSE", dict(p))
                self.log(f"🔔 [EXIT TRIGGERED] {p['trade_id']} | {p['instrument']} closed @ ₹{exit_fill_price:.2f} | Net P&L: {'+' if realized_net >= 0 else ''}₹{realized_net:,.2f} ({realized_ret_pct:+.1f}%) | Reason: {exit_reason}")
            else:
                # Only write open position to SQLite when price changed or every 2.5s (avoids 4x/sec disk thrashing)
                if p.get("_last_persisted_ltp") != p["current_price"] or (now_ts - p.get("_last_persist_ts", 0.0)) >= 2.5:
                    p["_last_persisted_ltp"] = p["current_price"]
                    p["_last_persist_ts"] = now_ts
                    self._persist_trade(p)
                remaining_positions.append(p)

        self.positions = remaining_positions

    def print_terminal_dashboard(self):
        """Institutional Bloomberg-terminal-style dense ASCII dashboard (lock-free I/O via atomic <0.2ms snapshot)."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self.trade_lock:
            pos_snap = [dict(p) for p in self.positions]
            closed_snap = list(self.closed_trades)
            used_margin_v = self.used_margin
            used_short_margin_v = self.used_short_margin
            used_long_margin_v = self.used_long_margin
            free_margin_v = self.free_margin
            margin_util_v = self.margin_utilization_pct
            today_net_pnl_v = self.today_net_pnl
            account_eq_v = self.account_equity
            daily_roi_v = self.daily_roi_pct

        with self.feed_lock:
            chain_snap = dict(self.last_chain_data) if self.last_chain_data else {}
            cur_spot = self.current_spot
            init_spot = self.initial_spot
            fwd_price = self.forward_price
            atm_st = self.atm_strike
            imp_r = self.implied_r
            div_y = self.dividend_yield
            cur_ttm = self.current_ttm
            eg_vol = self.egarch_vol
            a_iv = self.atm_iv
            t_vol = self.tick_vol
            i_vol = self.intraday_vol
            d_vol = self.daily_vol
            reg_str = self.regime
            tr_reg = self.trend_regime
            m_bias = self.macro_session_bias
            d15 = self.spot_drift_15m
            d5 = self.spot_drift_5m
            s_vwap = self.session_vwap
            s_open = self.session_open_spot

        total_realized_net = sum(t.get("realized_pnl", t.get("net_pnl", 0.0)) for t in closed_snap)
        total_unrealized_net = sum(p["net_pnl"] for p in pos_snap)
        total_net_pnl = total_realized_net + total_unrealized_net

        total_realized_gross = sum(t.get("gross_pnl", t.get("realized_pnl", t.get("net_pnl", 0.0))) for t in closed_snap)
        total_unrealized_gross = sum(p.get("gross_pnl", 0.0) for p in pos_snap)
        total_gross_pnl = total_realized_gross + total_unrealized_gross
        total_friction_incurred = sum(t.get("friction_cost", 0.0) for t in closed_snap) + sum(p.get("incurred_friction", p.get("entry_friction", 0.0)) for p in pos_snap)

        all_trades_count = len(closed_snap)
        winning_trades = sum(1 for t in closed_snap if t.get("realized_pnl", t.get("net_pnl", 0.0)) > 0)
        win_rate = (winning_trades / all_trades_count * 100) if all_trades_count > 0 else 0.0

        # Convergence score
        total_positions_evaluated = len(pos_snap) + len(closed_snap)
        converged_positions = sum(1 for p in pos_snap if p["converged"]) + sum(1 for t in closed_snap if t.get("converged", False))
        convergence_pct = (converged_positions / total_positions_evaluated * 100) if total_positions_evaluated > 0 else 0.0

        net_delta = sum(p.get("delta", 0.5) * (1 if p["side"] == "BUY" else -1) * p["qty"] for p in pos_snap)
        net_theta = sum(p.get("theta", -10.0) * (1 if p["side"] == "BUY" else -1) * p["qty"] for p in pos_snap)

        out = []
        out.append("=" * 118)
        out.append(f"  QUANT NIFTY 50 OPTIONS MISPRICING & PAPER TRADING ENGINE  │  {now_str} IST")
        out.append("=" * 118)
        out.append(f"  SPOT PRICE:       ₹{cur_spot:,.2f} (Δ {cur_spot - init_spot:+.2f})  │  SYNTHETIC FORWARD: ₹{fwd_price:,.2f}  │  ATM STRIKE: {atm_st}")
        out.append(f"  IMPLIED RATE (r): {imp_r*100:.2f}% (Put-Call Parity)  │  DIVIDEND YIELD (q): {div_y*100:.2f}%  │  TTM: {cur_ttm*365:.2f}d ({cur_ttm:.5f}y)")
        out.append(f"  VOLATILITY (σ):   Fused: {eg_vol*100:.2f}%  │  ATM IV: {a_iv*100:.2f}%  │  Tick Vol: {t_vol*100:.2f}%  │  5m Realized: {i_vol*100:.2f}%")
        trend_status = f"{tr_reg} [Bias: {m_bias}] (15m: {d15:+.1f} | 5m: {d5:+.1f} | VWAP: ₹{s_vwap:.1f} | Open: ₹{s_open:.1f})"
        out.append(f"  MARKET REGIME:    Vol: {reg_str:<11} │ Trend: {trend_status}")
        out.append(f"  CAPITAL & MARGIN: Used: ₹{used_margin_v:,.0f} ({margin_util_v:.1f}%) │ Free: ₹{free_margin_v:,.0f} │ Net Delta: {net_delta:+.1f} Δ │ Net Theta: ₹{net_theta:+.1f}/day")
        out.append("-" * 118)
        out.append(f"  NET REALIZED P&L: {'+' if total_realized_net >= 0 else ''}₹{total_realized_net:,.2f}  │  UNREALIZED: {'+' if total_unrealized_net >= 0 else ''}₹{total_unrealized_net:,.2f}  │  TOTAL P&L: {'+' if total_net_pnl >= 0 else ''}₹{total_net_pnl:,.2f}")
        out.append(f"  ACCURACY (WINS):  {win_rate:5.1f}% ({winning_trades}/{all_trades_count})  │  CONVERGENCE: {convergence_pct:5.1f}% ({converged_positions}/{total_positions_evaluated})  │  POSITIONS: {len(pos_snap)}/{self.max_positions}")
        out.append("=" * 118)

        out.append("\n[LIVE NSE OPTION CHAIN - MOFSL]")
        out.append(f"  Source: {chain_snap.get('expiry_source', 'unavailable')} | Timestamp: {chain_snap.get('timestamp', '--')} | Expiry: {chain_snap.get('expiry_date', '--')}")
        out.append(f"  {'STRIKE':>8} {'CALL LTP':>9} {'CALL BID':>9} {'CALL ASK':>9} {'CALL IV':>8} │ {'PUT LTP':>9} {'PUT BID':>9} {'PUT ASK':>9} {'PUT IV':>8}")
        out.append("-" * 118)
        raw_print_chain = chain_snap.get("chain", [])
        display_print_chain = (
            [it for it in raw_print_chain if abs(float(it.get("strike", 0)) - cur_spot) <= 500.0]
            if len(raw_print_chain) > 25 else raw_print_chain
        )
        for item in display_print_chain:
            call = item.get("call") or {}
            put = item.get("put") or {}
            out.append(
                f"  {item.get('strike', 0):>8.0f} {call.get('ltp', 0):>9.2f} {call.get('bid', 0):>9.2f} "
                f"{call.get('ask', 0):>9.2f} {call.get('iv', 0) * 100:>7.2f}% │ "
                f"{put.get('ltp', 0):>9.2f} {put.get('bid', 0):>9.2f} {put.get('ask', 0):>9.2f} {put.get('iv', 0) * 100:>7.2f}%"
            )
        out.append("=" * 118)

        # Active Open Positions Table
        out.append("\n[ACTIVE QUANT MISPRICING POSITIONS]")
        out.append(f"  {'ID':<8} {'STRATEGY':<22} {'INSTRUMENT':<17} {'SIDE':<5} {'ENTRY':<7} {'LTP':<7} {'BSM FAIR':<9} {'ALPHA GAP':<10} {'CONV %':<7} {'NET P&L':<10} {'RET %':<8} {'STATUS'}")
        out.append("-" * 128)
        if not pos_snap:
            if today_net_pnl_v <= -self.max_daily_loss:
                out.append(f"  🛑 [CIRCUIT BREAKER HALTED] Today's Net Loss ({format_inr(today_net_pnl_v, include_sign=True)}) exceeded daily limit ({format_inr(-self.max_daily_loss)}).")
            elif today_net_pnl_v >= self.target_profit_amount:
                out.append(f"  🎯 [PROFIT TARGET SECURED] Today's Net Profit ({format_inr(today_net_pnl_v, include_sign=True)}) hit target. Preserving capital.")
            else:
                out.append("  No active positions. Scanning option chain for statistical mispricings...")
        else:
            for p in pos_snap:
                pnl_str = f"{'+' if p['net_pnl'] >= 0 else ''}₹{p['net_pnl']:,.1f}"
                ret_str = f"{'+' if p['return_pct'] >= 0 else ''}{p['return_pct']:.1f}%"
                fair_val = p.get("current_fair", p.get("entry_fair", 0.0))
                gap_val = p.get("mispricing_gap", abs(p["current_price"] - fair_val))
                conv_val = p.get("convergence_pct", 0.0)
                if p.get("spike_shield_active"):
                    status_str = "🛡️ SHIELD"
                elif p.get("net_pnl", 0.0) < 0 and p.get("return_pct", 0.0) <= -2.0:
                    status_str = "🔴 ADVERSE"
                elif p.get("target_hit") or (conv_val >= 70.0 and p.get("net_pnl", 0.0) > 0):
                    status_str = "🟢 CONVERGED"
                elif conv_val >= 30.0 and p.get("net_pnl", 0.0) > 0:
                    status_str = "🟡 CONVERGING"
                else:
                    status_str = "🔵 ACTIVE"
                out.append(f"  {p['trade_id']:<8} {p['strategy'][:21]:<22} {p['instrument']:<17} {p['side']:<5} {p['entry_price']:<7.1f} {p['current_price']:<7.1f} {fair_val:<9.2f} ₹{gap_val:<9.2f} {conv_val:>5.1f}% {pnl_str:<10} {ret_str:<8} {status_str}")

        # Recent Closed Trades Table - Full Complete Un-truncated Ledger
        sorted_closed = sorted(
            closed_snap,
            key=lambda t: (t.get("exit_time") or "00:00:00", int(str(t.get("trade_id", "")).replace("TRD-", "")) if str(t.get("trade_id", "")).replace("TRD-", "").isdigit() else 0),
            reverse=True
        )
        out.append("-" * 155)
        out.append(f"[COMPLETE CLOSED TRADE AUDIT LEDGER] ({len(sorted_closed)} Total Trades Executed — Ordered by Execution Time)")
        if not sorted_closed:
            out.append("  No trades closed yet.")
        else:
            out.append(f" {'#':<3} │ {'Trade ID':<9} │ {'Entry':<8} {'Exit':<8} │ {'Contract':<17} {'Side':<4} │ {'Entry':>7} → {'Exit':>7} ( {'Target':>7} ) │ {'Gross P&L':>11} │ {'Fric':>7} │ {'Net P&L':>11} ({'Return':>7}) │ {'Status':<10} │ {'Exit Reason'}")
            out.append("─" * 155)
            for idx, t in enumerate(sorted_closed):
                pnl_val = t.get('realized_pnl', t.get('net_pnl', 0.0))
                pnl_str = format_inr(pnl_val, include_sign=True)
                gross_str = format_inr(t.get('gross_pnl', pnl_val), include_sign=True)
                fric_str = format_inr(t.get('friction_cost', 0.0))
                ret_pct_val = float(t.get('return_pct') or 0.0)
                ret_str = f"{ret_pct_val:+.1f}%"
                status_icon = "🟢 PROFIT" if (pnl_val or 0.0) >= 0 else "🔴 LOSS"
                clean_reason = str(t.get('exit_reason', '')).replace('|', '•').strip()
                entry_p = float(t.get('entry_price') or 0.0)
                exit_p = float(t.get('exit_price') or 0.0)
                tgt_p = float(t.get('target_price') or 0.0)
                out.append(f" {idx+1:<3} │ {t['trade_id']:<9} │ {t.get('entry_time','--:--'):<8} {t.get('exit_time','--:--'):<8} │ {t['instrument']:<17} {t['side']:<4} │ ₹{entry_p:>6.2f} → ₹{exit_p:>6.2f} ( ₹{tgt_p:>5.2f} ) │ {gross_str:>11} │ {fric_str:>7} │ {pnl_str:>11} ({ret_str:>7}) │ {status_icon:<10} │ {clean_reason}")
            out.append("─" * 155)

        out.append("=" * 155)
        out.append(f"  [Auto-Refresh every {self.update_interval}s | Immediate Exit on Target Touch | Max Capacity: {self.max_positions} Positions]")
        out.append(f"  [⚡ MULTI-THREAD PIPELINE] Feeder: {getattr(self, 'feed_latency_ms', 0):.0f}ms | Risk Exec: {getattr(self, 'risk_latency_ms', 0):.0f}ms | Scan: {getattr(self, 'scan_latency_ms', 0):.0f}ms | Cycle: #{getattr(self, 'cycle_count', 0)} | Mode: SIMULTANEOUS]")
        out.append("=" * 155)

        screen_text = "\n".join(out) + "\n"
        if sys.stdout.isatty():
            sys.stdout.write("\033[H" + screen_text + "\033[J")
        else:
            sys.stdout.write(screen_text)
        sys.stdout.flush()

        # Real-time Markdown Dashboard: Lock-free atomic writes
        try:
            now_mono = time.monotonic()
            pos_count = len(pos_snap)
            closed_count = len(closed_snap)
            last_p_count = getattr(self, "_last_p_count", None)
            last_c_count = getattr(self, "_last_c_count", None)
            trade_state_changed = (pos_count != last_p_count or closed_count != last_c_count)
            time_since_md = now_mono - getattr(self, "_last_md_write_mono", 0.0)
            md_min_gap = max(0.15, float(self.update_interval))

            if not (time_since_md >= md_min_gap or trade_state_changed):
                return

            self._last_md_write_mono = now_mono
            self._last_p_count = pos_count
            self._last_c_count = closed_count

            live_md_path = OUTPUT_DIR / "LIVE_TERMINAL_DASHBOARD.md"
            brain_md_path = Path("/Users/shauryakitavat/.gemini/antigravity/brain/9f41c880-3d96-4f10-8d63-6ee57a91e72a/LIVE_TERMINAL_DASHBOARD.md")

            sorted_positions = sorted(
                pos_snap,
                key=lambda p: int(str(p.get("trade_id", "")).replace("TRD-", "0") if str(p.get("trade_id", "")).replace("TRD-", "").isdigit() else 0),
                reverse=True
            )
            active_rows_list = []
            for idx, p in enumerate(sorted_positions):
                fair_val = p.get("current_fair", p.get("entry_fair", p["entry_price"]))
                gap_val = p.get("mispricing_gap", abs(p["current_price"] - fair_val))
                conv_val = p.get("convergence_pct", 0.0)
                pos_margin = p.get("allocated_margin") or self.calculate_trade_margin(p["side"], p.get("current_price", p["entry_price"]), cur_spot, p.get("qty", self.lot_size))
                pos_delta = p.get('delta', 0.0) * (1.0 if p['side'] == 'BUY' else -1.0)
                if p.get("spike_shield_active"):
                    status_badge = "🛡️ SPIKE SHIELD"
                elif p.get("net_pnl", 0.0) < 0 and p.get("return_pct", 0.0) <= -2.0:
                    status_badge = "🔴 ADVERSE DRIFT"
                elif p.get("target_hit") or (conv_val >= 70.0 and p.get("net_pnl", 0.0) > 0):
                    status_badge = "🟢 CONVERGED"
                elif conv_val >= 30.0 and p.get("net_pnl", 0.0) > 0:
                    status_badge = "🟡 CONVERGING"
                else:
                    status_badge = "🔵 ACTIVE HARVEST"
                active_rows_list.append(
                    f"| {idx+1} | `{p['trade_id']}` | {p.get('strategy', 'Mispricing')} | {p['instrument']} | **{p['side']}** | {p['qty']} | {format_inr(pos_margin)} | ₹{p['entry_price']:.2f} | ₹{p['current_price']:.2f} | **₹{fair_val:.2f}** | ₹{gap_val:.2f} | **{conv_val:+.1f}%** | {pos_delta:+.2f} | {format_inr(p.get('gross_pnl', 0.0), include_sign=True)} | {format_inr(p.get('friction_cost', 0.0))} | **{format_inr(p['net_pnl'], include_sign=True)}** | {p.get('return_pct', 0.0):+.1f}% | {status_badge} |"
                )
            active_rows = "\n".join(active_rows_list) if active_rows_list else "| - | - | - | - | - | - | - | No active positions. Scanning option chain for statistical mispricings... | - | - | - | - | - | - | - | - | - | - |"

            raw_md_chain = chain_snap.get("chain", [])
            display_md_chain = (
                [it for it in raw_md_chain if abs(float(it.get("strike", 0)) - cur_spot) <= 500.0]
                if len(raw_md_chain) > 25 else raw_md_chain
            )
            chain_rows_list = []
            for item in display_md_chain:
                call = item.get("call") or {}
                put = item.get("put") or {}
                chain_rows_list.append(
                    f"| {item.get('strike', 0):.0f} | {call.get('ltp', 0):.2f} | {call.get('bid', 0):.2f} | {call.get('ask', 0):.2f} | {call.get('iv', 0) * 100:.2f}% | {put.get('ltp', 0):.2f} | {put.get('bid', 0):.2f} | {put.get('ask', 0):.2f} | {put.get('iv', 0) * 100:.2f}% |"
                )
            chain_rows = "\n".join(chain_rows_list) if chain_rows_list else "| - | - | - | - | - | - | - | - | - |"

            closed_rows_list = []
            for idx, t in enumerate(sorted_closed):
                pnl_val = t.get('realized_pnl', t.get('net_pnl', 0.0))
                gross_val = t.get('gross_pnl', pnl_val)
                fric_val = t.get('friction_cost', 0.0)
                status_icon = "🟢 PROFIT" if (pnl_val or 0.0) >= 0 else "🔴 LOSS"
                clean_reason = str(t.get('exit_reason', '')).replace('|', '•').strip()
                dur_secs = float(t.get('holding_seconds') or 0.0)
                duration_str = f"{round(dur_secs/60.0, 1)}m"
                entry_p = float(t.get('entry_price') or 0.0)
                exit_p = float(t.get('exit_price') or 0.0)
                tgt_p = float(t.get('target_price') or 0.0)
                stp_p = float(t.get('stop_price') or 0.0)
                ret_pct_val = float(t.get('return_pct') or 0.0)
                closed_rows_list.append(
                    f"| {idx+1} | `{t['trade_id']}` | {t.get('entry_time', '--:--')} | {t.get('exit_time', '--:--')} | {t['instrument']} | **{t['side']}** | {t['qty']} | ₹{entry_p:.2f} | ₹{tgt_p:.2f} | ₹{stp_p:.2f} | ₹{exit_p:.2f} | {format_inr(gross_val, include_sign=True)} | {format_inr(fric_val)} | **{format_inr(pnl_val, include_sign=True)}** | {ret_pct_val:+.1f}% | {duration_str} | {status_icon} | {clean_reason} |"
                )
            closed_rows = "\n".join(closed_rows_list) if closed_rows_list else "| - | - | - | - | - | - | - | No trades closed yet today | - | - | - | - | - | - | - | - | - | - |"

            target_badge = "🏆 TARGET ACHIEVED" if today_net_pnl_v >= self.target_profit_amount else "⏳ IN PROGRESS"
            margin_roi_pct = (today_net_pnl_v / self.total_trading_margin * 100.0) if self.total_trading_margin > 0 else 0.0
            cash_buffer_v = self.total_capital * (1.0 - self.max_margin_utilization)
            feed_lat = getattr(self, 'feed_latency_ms', 0)
            risk_lat = getattr(self, 'risk_latency_ms', 0)
            scan_lat = getattr(self, 'scan_latency_ms', 0)

            md_content = f"""# ⚡ LIVE QUANT TERMINAL — NIFTY 50 OPTIONS ENGINE
**Last Market Tick:** `{now_str} IST` | **Underlying:** `NIFTY 50` | **Auto-Refresh:** Every `{self.update_interval}s` | **Cycle:** `#{getattr(self, 'cycle_count', 0)}`
**Multi-Thread Pipeline:** ⚡ All 4 Workers Active (Feeder: `{feed_lat:.0f}ms` | Risk Exec: `{risk_lat:.0f}ms` | Scan: `{scan_lat:.0f}ms` | Mode: `SIMULTANEOUS`)

---

### 💰 Capital & Margin Allocation ({format_inr(self.total_capital)} Post-Filter Compounded Portfolio)
| Metric | Real-Time Value | Metric | Real-Time Value |
| :--- | :--- | :--- | :--- |
| **Total Base Capital (incl. {format_inr(getattr(self, 'prior_post_filter_pnl', 0.0), include_sign=True)} prior)** | **{format_inr(self.total_capital)}** | **Current Account Equity** | **{format_inr(account_eq_v)}** |
| **Total Utilized Margin** | **{format_inr(used_margin_v)}** ({margin_util_v:.1f}%) | **Free Trading Margin** | **{format_inr(free_margin_v)}** |
| **Short Selling Margin (SPAN+Exp)** | **{format_inr(used_short_margin_v)}** / {format_inr(self.max_short_margin)} max | **Long Buying Margin (Premium)** | **{format_inr(used_long_margin_v)}** / {format_inr(self.max_long_margin)} max |
| **Cash Safety Buffer (20%)** | **{format_inr(cash_buffer_v)}** (Untouchable) | **Today's Net ROI (Total Cap)** | **{daily_roi_v:+.2f}%** ({format_inr(today_net_pnl_v, include_sign=True)}) |
| **Trading Margin Target (+{self.target_margin_roi:.2f}%)** | **{format_inr(self.target_profit_amount)}** (+{self.target_margin_roi:.2f}% of {format_inr(self.total_trading_margin)} Margin) | **Target Status** | **{target_badge}** |

---

### ⚡ Real-Time BSM Pricing & Econometric Parameter Engine
All parameters directly governing option fair value and Greeks are continuously estimated and updated on every live market tick:

| Parameter | Symbol | Live Value | Derivation Methodology & Data Source | Impact on Option Fair Value |
| :--- | :--- | :--- | :--- | :--- |
| **Spot Index Price** | $S$ | **₹{cur_spot:,.2f}** (Δ {cur_spot - init_spot:+.2f}) | Real-time direct tick feed from NSE NIFTY 50 | Governs intrinsic value & contract moneyness $(S - K)$ |
| **Synthetic Forward Price** | $F$ | **₹{fwd_price:,.2f}** | Inverted from ATM Put-Call Parity $F = K_{{\\text{{ATM}}}} + e^{{rT}}(C - P)$ | Unbiased expected spot price at expiration |
| **Nearest ATM Strike** | $K_{{\\text{{ATM}}}}$ | **{atm_st}** | Closest traded strike to current spot index | Benchmark strike for implied volatility & parity inversion |
| **Time-to-Maturity** | $T$ | **{cur_ttm*365:.2f} days** ({cur_ttm:.6f} yrs) | High-precision countdown to 15:30:00 IST expiry | Exponential non-linear time decay ($\\Theta \\propto 1/\\sqrt{{T}}$) |
| **Implied Risk-Free Rate** | $r$ | **{imp_r*100:.2f}%** | Inverted from ATM Put-Call Parity: $e^{{-rT}} = [S e^{{-qT}} - (C - P)] / K$ | Cost of carry & monetary discounting factor |
| **Dividend Yield** | $q$ | **{div_y*100:.2f}%** | NIFTY 50 annualized constituent dividend yield | Lowers theoretical call values, raises put values |
| **Live ATM Implied Vol** | $\\sigma_{{\\text{{ATM}}}}$ | **{a_iv*100:.2f}%** | Mean of live ATM Call & Put Black-Scholes IVs | Market consensus price of near-term uncertainty |
| **Tick Realized Volatility** | $\\sigma_{{\\text{{tick}}}}$ | **{t_vol*100:.2f}%** | Time-normalized live tick returns | Captures micro-structure spikes & high-frequency shocks |
| **5m Intraday Realized Vol** | $\\sigma_{{5\\text{{m}}}}$ | **{i_vol*100:.2f}%** | 5-minute bar returns over past 5 sessions | Realized intraday volatility clusters & session spikes |
| **Daily EGARCH(1,1) Vol** | $\\sigma_{{\\text{{daily}}}}$ | **{d_vol*100:.2f}%** | 1-year daily asymmetric leverage GARCH model | Robust macro baseline correcting for volatility skew |
| **Fused Model Volatility** | $\\sigma_{{\\text{{fused}}}}$ | **{eg_vol*100:.2f}%** | Forecast/realized blend: $65\\% \\sigma_{{5\\text{{m}}}} + 35\\% \\sigma_{{\\text{{daily}}}}$, with bounded tick-vol overlay | Independent pricing volatility for identifying statistical mispricings |
| **Market Volatility Regime** | - | **`{reg_str}`** | Hidden Markov Model volatility state classification | Determines statistical conviction threshold |
| **Trend & Momentum Regime** | - | **`{tr_reg}`** | Macro Bias: **`{m_bias}`** \\| 15m ({d15:+.1f} pts), 5m ({d5:+.1f} pts) vs VWAP (₹{s_vwap:.1f}) & Open (₹{s_open:.1f}) | Direct Gatekeeper: Trend-aligned CALL/PUT routing (Next-Expiry BUY active all week; Near-Expiry BUY paused Tue & >13:15 IST) |

---

### 📊 Portfolio Performance & Risk Summary
| Metric | Real-Time Value | Metric | Real-Time Value |
| :--- | :--- | :--- | :--- |
| **Total Net Realized P&L** | **{format_inr(total_realized_net, include_sign=True)}** | **Total Unrealized P&L** | **{format_inr(total_unrealized_net, include_sign=True)}** |
| **Total Net P&L (All)** | **{format_inr(total_net_pnl, include_sign=True)}** | **Total Gross P&L** | {format_inr(total_gross_pnl, include_sign=True)} |
| **Frictional Costs (STT + Fees)**| {format_inr(total_friction_incurred)} | **Win Rate** | **{win_rate:5.1f}%** ({winning_trades}/{all_trades_count} closed) |
| **Convergence Rate** | **{convergence_pct:5.1f}%** ({converged_positions}/{total_positions_evaluated}) | **Active Concurrent Positions** | **{len(pos_snap)} / {self.max_positions} (Expanded)** |
| **Net Portfolio Delta (Δ)** | **{net_delta:+.1f} Δ** | **Net Portfolio Theta (Θ)** | **₹{net_theta:+.1f}/day** |
| **Today's Margin ROI** | **{margin_roi_pct:+.2f}%** ({format_inr(today_net_pnl_v, include_sign=True)} / {format_inr(self.target_profit_amount)}) | **Today's Closed Trades** | **{len(sorted_closed)} / {self.max_daily_closed_trades} max** |

---

### 🟢 Active Open Positions ({len(pos_snap)} Active | Margin Used: {format_inr(used_margin_v)} / {format_inr(self.total_capital * self.max_margin_utilization)})
*Real-time monitoring of all active positions. Continuously evaluated against 1:2 risk-reward profit targets, breakeven thresholds, and trailing stops.*

| # | Trade ID | Strategy | Contract | Side | Qty | Margin Req | Entry Price | Current LTP | BSM Model Fair | Alpha Gap (₹) | Conv % | Delta (Δ) | Gross P&L | Charges | Net Unrealized P&L | Return % | Status |
| :---: | :---: | :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
{active_rows}

---

### 📈 Live NSE Option Chain (MOFSL)
**Source:** `{chain_snap.get('expiry_source', 'unavailable')}` | **Timestamp:** `{chain_snap.get('timestamp', '--')}` | **Expiry:** `{chain_snap.get('expiry_date', '--')}`

| Strike | Call LTP | Call Bid | Call Ask | Call IV | Put LTP | Put Bid | Put Ask | Put IV |
| :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{chain_rows}

---

### 📜 Complete Audit Ledger of Closed Trades ({len(closed_snap)} Total Trades Executed)
*Complete chronological execution log (newest trades first). Every trade itemizes exact fill prices, target/stop levels, gross P&L, statutory friction & broker charges, net realized P&L, and exit trigger.*

| # | Trade ID | Entry Time | Exit Time | Contract | Side | Qty | Entry Price | Target Price | Stop Loss | Exit Price | Gross P&L | Charges | Net Realized P&L | Return % | Duration | Status | Exit Trigger & Convergence |
| :---: | :---: | :---: | :---: | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :--- |
{closed_rows}

---

### 🏛️ Quantitative Mispricing Exploitation & Asymmetric Alpha Engine
1. **Pure Relative-Value Mispricing Exploitation:**
   - **Outright Statistical Edge:** Exploits econometric mispricings directly by shorting overpriced options (`ALPHA-SHORT`) and buying underpriced options (`ALPHA-LONG`) based on the BSM Local Volatility Surface and fused EGARCH baseline.
   - **Balanced Capacity:** 4 slots guaranteed for `ALPHA-SHORT` and 3 slots for `ALPHA-LONG`, eliminating single-side capacity starvation.
2. **Asymmetric Risk Management & Capital Preservation:**
   - **Positive Payoff Asymmetry ($1 : 2.8+$ R:R):** Base profit target is calibrated at $+28\\%$ decay (expanding to $+25\\%$ to $+38\\%$) against a dynamic $8.5\\%–10.0\\%$ (`SELL`) / $\le 8.5\\%$ (`BUY`) stop-loss bound with a 2-tick Spike Shield.
   - **Catastrophic Emergency Cap:** Hard circuit-breaker at $-12.0\\%$ (`SELL`) / $-11.0\\%$ (`BUY`).
   - **Gamma Invalidation Prune:** Exits short positions immediately if $|\\Delta| > 0.42$ or spot migrates within 45 points of strike before gamma shocks occur.
   - **Multi-Tier Gap-Proof Trailing Profit Ratchet:** Lets early $+0\\%–11.4\\%$ moves breathe and locks in confirmed winners:
     - Peak $\\ge +11.5\\% \\implies$ arms Breakeven Defense (exits on any pullback $\\le +4.0\\%$).
     - Peak $\\ge +12.0\\% \\implies$ Tier 1 trail ($-3.0\\%$ from peak).
     - Peak $\\ge +17.0\\% \\implies$ Tier 2 trail ($-3.5\\%$ from peak).
     - Peak $\\ge +25.0\\% \\implies$ Tier 3 trail ($-5.0\\%$ from peak).
3. **Execution Pacing, Quote Integrity & Anti-Whipsaw Discipline:**
   - **Execution Pacing:** 45s delay between consecutive fills; 900s (15m) same-(side, type) post-loss cooldown (stops revenge churn without blocking opposite legs); 2-loss session strike blacklist.
   - **Quote Consistency & Entry Quality:** Stale `LTP` vs Bid/Ask desync (`>2.5%`) rejected; fill price verified strictly inside mispricing edge; `SELL` Bid ₹40–₹105 (`Dev 5.5%–20%`, `M >= 0.95`, `CALL >= 6.5% & 1.15M`); non-front `BUY` Ask ₹35–₹195 (`Dev <= -2.5%`, `M <= -0.70`, `0.20 <= |Δ| <= 0.42`, or deep wing `-10%/-1.4M`).
   - **Fee-Viability Gate:** Enforces minimum 2.2x (`SELL`) / 2.5x (`BUY`) edge-to-cost ratio and ₹450+ gross alpha.
"""
            live_md_tmp = live_md_path.with_suffix(".tmp")
            live_md_tmp.write_text(md_content)
            live_md_tmp.replace(live_md_path)

            if brain_md_path.parent.exists():
                brain_md_tmp = brain_md_path.with_suffix(".tmp")
                brain_md_tmp.write_text(md_content)
                brain_md_tmp.replace(brain_md_path)

        except Exception as md_err:
            self.log(f"⚠️ Live markdown dashboard write notice: {md_err}")




    def export_audit_report(self):
        """Export comprehensive Model Performance & Trade Logs report in Markdown, CSV, and JSON."""
        self._flush_persist_queue(timeout=5.0)
        now_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_file = OUTPUT_DIR / f"paper_trading_trades_{now_tag}.csv"
        json_file = OUTPUT_DIR / f"paper_trading_summary_{now_tag}.json"

        all_trades = self.closed_trades + self.positions
        if all_trades:
            df = pd.DataFrame(all_trades)
            df.to_csv(csv_file, index=False)
            self.log(f"📁 Exported {len(all_trades)} trades to CSV: {csv_file}")

        all_closed = self.closed_trades
        wins = sum(1 for t in all_closed if t.get("realized_pnl", t.get("net_pnl", 0.0)) > 0)
        losses = sum(1 for t in all_closed if t.get("realized_pnl", t.get("net_pnl", 0.0)) <= 0)
        win_rate = (wins / len(all_closed) * 100) if all_closed else 0.0
        total_net_pnl = sum(t.get("realized_pnl", t.get("net_pnl", 0.0)) for t in all_closed)
        total_gross_pnl = sum(t.get("gross_pnl", t.get("realized_pnl", t.get("net_pnl", 0.0))) for t in all_closed)
        total_friction = sum(t.get("friction_cost", 0.0) for t in all_closed)

        gross_profit = sum(t.get("gross_pnl", t.get("realized_pnl", t.get("net_pnl", 0.0))) for t in all_closed if t.get("gross_pnl", t.get("realized_pnl", t.get("net_pnl", 0.0))) > 0)
        gross_loss = abs(sum(t.get("gross_pnl", t.get("realized_pnl", t.get("net_pnl", 0.0))) for t in all_closed if t.get("gross_pnl", t.get("realized_pnl", t.get("net_pnl", 0.0))) < 0))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 1.0)

        converged_count = sum(1 for t in all_trades if t.get("converged", False))
        convergence_rate = (converged_count / len(all_trades) * 100) if all_trades else 0.0

        trade_returns = [t["return_pct"] for t in all_closed]
        mean_ret = float(np.mean(trade_returns)) if trade_returns else 0.0
        std_ret = float(np.std(trade_returns)) if len(trade_returns) > 1 else 0.0
        sharpe_ratio = (mean_ret / std_ret * np.sqrt(252)) if std_ret > 0 else 0.0

        avg_holding_mins = float(np.mean([t.get("holding_seconds", 0.0) / 60.0 for t in all_closed])) if all_closed else 0.0

        summary = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "symbol": self.symbol,
            "initial_spot": self.initial_spot,
            "final_spot": self.current_spot,
            "egarch_forecast_vol": round(self.egarch_vol, 4),
            "regime": self.regime,
            "total_trades_executed": len(all_closed),
            "open_positions_remaining": len(self.positions),
            "winning_trades": wins,
            "losing_trades": losses,
            "trade_accuracy_win_rate_pct": round(win_rate, 2),
            "mispricing_convergence_rate_pct": round(convergence_rate, 2),
            "total_gross_pnl_inr": round(total_gross_pnl, 2),
            "total_friction_and_costs_inr": round(total_friction, 2),
            "total_net_realized_pnl_inr": round(total_net_pnl, 2),
            "profit_factor": round(profit_factor, 2),
            "mean_trade_return_pct": round(mean_ret, 2),
            "trade_return_std_pct": round(std_ret, 2),
            "annualized_sharpe_ratio": round(sharpe_ratio, 2),
            "average_holding_time_minutes": round(avg_holding_mins, 1),
        }

        with open(json_file, "w") as f:
            json.dump(summary, f, indent=2)
        self.log(f"📊 Exported JSON summary to: {json_file}")

        # Performance summary exported to CSV and JSON

        # Print terminal output
        print("\n" + "=" * 80)
        print("  QUANT MODEL PERFORMANCE & TRADE EXECUTION REPORT")
        print("=" * 80)
        print(f"  Total Trades Closed:          {len(all_closed)}")
        print(f"  Winning Trades:               {wins} ({win_rate:.1f}%)")
        print(f"  Mispricing Convergence Rate:  {convergence_rate:.1f}%")
        print(f"  Total Gross P&L:              {'+' if total_gross_pnl >= 0 else ''}₹{total_gross_pnl:,.2f}")
        print(f"  Transaction Friction & STT:   ₹{total_friction:,.2f}")
        print(f"  Total Net Realized P&L:       {'+' if total_net_pnl >= 0 else ''}₹{total_net_pnl:,.2f}")
        print(f"  Profit Factor:                {profit_factor:.2f}")
        print(f"  Mean Return per Trade:        {mean_ret:+.2f}% (Std: {std_ret:.2f}%)")
        print(f"  Annualized Sharpe Ratio:      {sharpe_ratio:.2f}")
        print(f"  Average Holding Time:         {avg_holding_mins:.1f} mins")
        print("=" * 80 + "\n")


    def run(self, once: bool = False, max_runtime_hours: float | None = None):
        """Main real-time terminal execution loop with decoupled multi-threaded processing."""
        session_deadline = (
            time.monotonic() + max_runtime_hours * 3600.0
            if max_runtime_hours is not None and max_runtime_hours > 0
            else None
        )
        self.log(f"Starting Multi-Threaded Live Quant Paper Trader for {self.symbol}...")
        self.log(f"Refresh Interval: {self.update_interval}s | Max Concurrent Positions: {self.max_positions}")
        if session_deadline is not None:
            self.log(f"Session runtime limit: {max_runtime_hours:.2f} hours")
        if not once:
            self.log("Press Ctrl+C at any time to exit and generate the IEEE accuracy report.\n")
            time.sleep(0.5)

        # Single-pass execution for backtests or offline evaluations
        if once:
            chain_data = self.fetch_market_state()
            if chain_data:
                with self.trade_lock:
                    self.update_open_positions(chain_data)
                    if self.auto_trade:
                        self.scan_and_execute_trades(chain_data)
                    self.print_terminal_dashboard()
            self.export_audit_report()
            return

        # -----------------------------------------------------------------------------------------
        # Decoupled Multi-Threaded Execution Architecture:
        # Thread 1: Market Feeder Pipeline (Continuous ingestion, zero-lag in-memory quotes)
        # Thread 2: Ultra-Low Latency Risk & Position Execution (250ms event wait, immediate cut)
        # Thread 3: Parallel Mispricing Scanner (ThreadPoolExecutor across CPU cores)
        # Main Thread: Live Terminal & Markdown Dashboard Publisher (Smooth cadence, no buffer freeze)
        # -----------------------------------------------------------------------------------------

        # Start live Motilal binary WebSocket stream BEFORE priming initial chain
        if getattr(self, "feed_source", "mofsl") in ("mofsl", "auto"):
            try:
                from backend.services.mofsl_data_service import get_mofsl_adapter
                chain_depth = max(5, int(os.getenv("LIVE_CHAIN_DEPTH", "28")))
                n_exp = getattr(self, "num_expiries", max(2, int(os.getenv("LIVE_NUM_EXPIRIES", "3"))))
                get_mofsl_adapter().start_rest_stream(
                    symbol=self.symbol,
                    num_expiries=n_exp if self.multi_expiry else 1,
                    depth=chain_depth,
                )
                time.sleep(1.0)
            except Exception as stream_err:
                self.log(f"⚠️ MOFSL background streamer notice: {stream_err}")

        # Prime initial state synchronously before launching workers
        self.log("📡 Initializing live market data feed across maturities...")
        init_data = self.fetch_market_state()
        if init_data:
            with self.feed_lock:
                init_snap = self.latest_snapshot
            with self.trade_lock:
                self.update_open_positions(init_data, snapshot=init_snap)
            self.print_terminal_dashboard()

        def _market_feed_worker():
            """Event-driven market feeder: wakes on every live WS tick with zero polling gap."""
            mofsl_adapter = None
            if getattr(self, "feed_source", "mofsl") in ("mofsl", "auto"):
                try:
                    from backend.services.mofsl_data_service import get_mofsl_adapter
                    mofsl_adapter = get_mofsl_adapter()
                except Exception:
                    mofsl_adapter = None

            while self.running:
                try:
                    t0 = time.perf_counter()
                    chain_data = self.fetch_market_state()
                    t1 = time.perf_counter()
                    self.feed_latency_ms = round((t1 - t0) * 1000.0, 1)
                    if mofsl_adapter is not None and getattr(mofsl_adapter, "_ws_connected", False):
                        mofsl_adapter.wait_for_tick(timeout=0.5)
                        time.sleep(0.001)  # minimal 1ms burst coalesce for instant WS sync
                    else:
                        time.sleep(0.25 if chain_data else 1.0)
                except Exception as feed_err:
                    self.log(f"Market feed worker notice: {feed_err}")
                    time.sleep(0.5)

        def _risk_execution_worker():
            """Condition-gated risk monitor: wakes in <1ms on fresh feed_seq with zero 20x/s busy-spinning."""
            last_risk_seq = 0
            while self.running:
                try:
                    with self._data_cond:
                        self._data_cond.wait_for(
                            lambda: (not self.running) or (self.feed_seq != last_risk_seq),
                            timeout=0.5
                        )
                        if not self.running:
                            break
                        if self.feed_seq == last_risk_seq:
                            continue
                        last_risk_seq = self.feed_seq
                        snap = self.latest_snapshot
                        chains = list(snap["chains"]) if snap else list(self.latest_chains)

                    if chains:
                        t0 = time.perf_counter()
                        with self.trade_lock:
                            if self.positions:
                                self.update_open_positions(chains, snapshot=snap)
                        t1 = time.perf_counter()
                        self.risk_latency_ms = round((t1 - t0) * 1000.0, 1)
                except Exception as risk_err:
                    self.log(f"Risk execution worker notice: {risk_err}")
                    time.sleep(0.2)

        def _mispricing_scanner_worker():
            """Condition-gated scanner: evaluates strikes lock-free on fresh ticks and commits atomically under trade_lock."""
            last_scan_seq = 0
            while self.running:
                try:
                    with self._data_cond:
                        self._data_cond.wait_for(
                            lambda: (not self.running) or (self.feed_seq != last_scan_seq),
                            timeout=1.0
                        )
                        if not self.running:
                            break
                        if self.feed_seq == last_scan_seq:
                            continue
                        last_scan_seq = self.feed_seq
                        snap = self.latest_snapshot
                        chains = list(snap["chains"]) if snap else list(self.latest_chains)

                    if chains and self.auto_trade:
                        t0 = time.perf_counter()
                        self.scan_and_execute_trades(chains, snapshot=snap)
                        t1 = time.perf_counter()
                        self.scan_latency_ms = round((t1 - t0) * 1000.0, 1)
                except Exception as scan_err:
                    self.log(f"Scanner worker notice: {scan_err}")
                    time.sleep(0.5)

        # Launch background threads
        feed_t = threading.Thread(target=_market_feed_worker, name="MarketFeedWorker", daemon=True)
        risk_t = threading.Thread(target=_risk_execution_worker, name="RiskExecutionWorker", daemon=True)
        scan_t = threading.Thread(target=_mispricing_scanner_worker, name="MispricingScanWorker", daemon=True)

        feed_t.start()
        risk_t.start()
        scan_t.start()
        self.log("🚀 Multi-Thread Pipeline active: [MarketFeedWorker, RiskExecutionWorker, MispricingScanWorker, DisplayWorker]")

        # Main Thread: Event-Driven Live Terminal & Markdown Dashboard Publisher
        display_interval = max(0.05, float(self.update_interval))
        last_drawn_seq = self.feed_seq
        last_render_mono = 0.0
        while self.running:
            try:
                if session_deadline is not None and time.monotonic() >= session_deadline:
                    self.log("Session runtime limit reached; stopping and exporting report.")
                    self.running = False
                    with self._data_cond:
                        self._data_cond.notify_all()
                    break

                with self._data_cond:
                    self._data_cond.wait_for(
                        lambda: (not self.running) or (self.feed_seq != last_drawn_seq),
                        timeout=display_interval,
                    )
                    has_data = bool(self.latest_chains)
                    new_seq = self.feed_seq

                if has_data and (new_seq != last_drawn_seq or (time.monotonic() - last_render_mono) >= display_interval):
                    # print_terminal_dashboard copies state in <0.2ms under lock and does all I/O lock-free!
                    last_drawn_seq = new_seq
                    last_render_mono = time.monotonic()
                    self.print_terminal_dashboard()
                    self.cycle_count += 1
                    min_frame_gap = min(0.08, display_interval)
                    elapsed_draw = time.monotonic() - last_render_mono
                    if elapsed_draw < min_frame_gap:
                        time.sleep(min_frame_gap - elapsed_draw)

            except Exception as iter_err:
                self.log(f"⚠️ Display iteration notice: {iter_err}")

        self.running = False
        try:
            from backend.services.mofsl_data_service import get_mofsl_adapter
            get_mofsl_adapter().stop_rest_stream()
        except Exception:
            pass
        self._new_data_event.set()
        with self._data_cond:
            self._data_cond.notify_all()
        time.sleep(0.5)
        self.export_audit_report()
        with self._db_lock:
            if getattr(self, "_db_conn", None) is not None:
                try:
                    self._db_conn.close()
                except Exception:
                    pass
                self._db_conn = None


def main():
    acquire_process_lock()
    try:
        parser = argparse.ArgumentParser(description="Live NIFTY Options Quant Paper Trader & Accuracy Engine.")
        parser.add_argument("--symbol", default="NIFTY", help="Underlying index (default: NIFTY)")
        parser.add_argument("--lot-size", type=int, default=int(os.getenv("NIFTY_LOT_SIZE", "65")), help="Lot size for underlying contracts (default: 65 for NIFTY)")
        parser.add_argument("--interval", type=float, default=0.25, help="Loop refresh interval in seconds (default: 0.25s)")
        parser.add_argument("--tp", type=float, default=28.0, help="Take-profit percent (default: 28.0%%)")
        parser.add_argument("--sl", type=float, default=9.5, help="Stop-loss percent (default: 9.5%%)")
        parser.add_argument("--capital", type=float, default=2500000.0, help="Total account trading capital in INR (default: ₹25,00,000)")
        parser.add_argument("--min-mscore", type=float, default=1.2, help="Minimum M-Score to trigger trade (default: 1.2)")
        parser.add_argument("--max-pos", type=int, default=8, help="Maximum concurrent safety ceiling across all open positions (governed primarily by margin)")
        parser.add_argument("--duration-hours", type=float, default=6.0, help="Maximum runtime in hours (default: 6.0)")
        parser.add_argument("--new-session", action="store_true", help="Start with no old positions or P&L while preserving unique trade IDs")
        parser.add_argument("--allow-stale", action="store_true", help="Allow replay/simulation using database snapshots when NSE live is closed")
        parser.add_argument("--once", action="store_true", help="Run single scan and export report without continuous loop")
        parser.add_argument("--no-eod-squareoff", action="store_true", help="Disable automatic 15:25 IST EOD squareoff for off-hours testing/simulation")
        parser.add_argument("--multi-expiry", action="store_true", default=True, help="Scan across Front-Week and Next-Week expiries simultaneously (default: True)")
        parser.add_argument("--no-multi-expiry", dest="multi_expiry", action="store_false", help="Restrict scanning strictly to single nearest expiry")
        parser.add_argument("--max-closed-trades", type=int, default=int(os.getenv("MAX_DAILY_TRADES", "50")), help="Maximum daily closed trades ceiling (default: 50)")
        parser.add_argument("--target-margin-roi", type=float, default=float(os.getenv("TARGET_MARGIN_ROI", "0.50")), help="Daily profit target percent on total trading margin (default: 0.50%% = ₹10,000 on ₹20L margin)")
        parser.add_argument("--lots-per-trade", type=int, default=int(os.getenv("LOTS_PER_TRADE", "3")), help="Lots executed per trade position (default: 3 lots = 195 qty for ₹25L capital)")
        parser.add_argument("--max-daily-loss", type=float, default=float(os.getenv("MAX_DAILY_LOSS", "15000.0")), help="Maximum daily loss limit before circuit breaker halts new entries (default: ₹15,000)")
        parser.add_argument("--feed-source", default=os.getenv("DATA_FEED_SOURCE", "mofsl"), choices=["mofsl", "auto"], help="Market data feed source: mofsl (Motilal Oswal OpenAPI v7/v3, default) or auto")
        args = parser.parse_args()

        engine = LiveQuantPaperTrader(
            symbol=args.symbol,
            lot_size=args.lot_size,
            lots_per_trade=args.lots_per_trade,
            update_interval_sec=args.interval,
            take_profit_pct=args.tp,
            stop_loss_pct=args.sl,
            min_mscore=args.min_mscore,
            max_positions=args.max_pos,
            resume_existing=not args.new_session,
            allow_stale=args.allow_stale,
            multi_expiry=args.multi_expiry,
            total_capital=args.capital,
            no_eod_squareoff=args.no_eod_squareoff,
            max_closed_trades=args.max_closed_trades,
            target_margin_roi=args.target_margin_roi,
            max_daily_loss=args.max_daily_loss,
            feed_source=args.feed_source,
        )
        engine.run(once=args.once, max_runtime_hours=args.duration_hours)
    finally:
        release_process_lock()


if __name__ == "__main__":
    main()
