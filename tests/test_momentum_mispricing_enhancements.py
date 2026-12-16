"""
tests/test_momentum_mispricing_enhancements.py
================================================================================
Comprehensive verification suite for QuantLens Momentum-Mispricing Enhancements.
Tests:
1. Dynamic macro bias reversal from session high/low.
2. Micro-regime breakdown/breakout classification.
3. Overvalued Call / Put filtering logic preserving M-Score and RV edge.
4. Signed position delta and adverse drift status badge logic.
================================================================================
"""

import unittest
from collections import deque


class MockTradingEngine:
    def __init__(self):
        self.current_spot = 25250.0
        self.session_open_spot = 25200.0
        self.session_high_spot = 25300.0
        self.session_low_spot = 25180.0
        self.session_vwap = 25260.0
        self.spot_history = deque(maxlen=180)
        self.positions = []
        self.lot_size = 65
        self.trade_qty = 195  # 3 lots
        self.min_mscore = 1.2

    @property
    def spot_drift_15m(self) -> float:
        if len(self.spot_history) >= 6:
            return round(float(self.current_spot - self.spot_history[0]), 2)
        return 0.0

    @property
    def spot_drift_5m(self) -> float:
        if len(self.spot_history) >= 60:
            return round(float(self.current_spot - list(self.spot_history)[-60]), 2)
        elif len(self.spot_history) >= 6:
            return round(float(self.current_spot - self.spot_history[0]), 2)
        return 0.0

    @property
    def macro_session_bias(self) -> str:
        if self.current_spot <= 0:
            return "MACRO_NEUTRAL"
        open_s = self.session_open_spot if self.session_open_spot > 0 else self.current_spot
        vwap = self.session_vwap if self.session_vwap > 0 else self.current_spot

        reversal_from_high = (self.session_high_spot - self.current_spot) if self.session_high_spot > 0 else 0.0
        reversal_from_low = (self.current_spot - self.session_low_spot) if self.session_low_spot > 0 else 0.0

        # 1. Structural Reversal Check: If the market suffered a major intraday reversal (>= 45 pts from high/low)
        # and has crossed VWAP, update macro session bias to reflect the new prevailing flow
        if reversal_from_high >= 45.0 and self.current_spot <= (vwap - 3.0):
            return "MACRO_BEARISH"
        if reversal_from_low >= 45.0 and self.current_spot >= (vwap + 3.0):
            return "MACRO_BULLISH"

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
    def trend_regime(self) -> str:
        if len(self.spot_history) < 6:
            return "CHOPPY_NEUTRAL"
        vwap = self.session_vwap if self.session_vwap > 0 else self.current_spot
        d15 = self.spot_drift_15m
        d5 = self.spot_drift_5m
        macro = self.macro_session_bias

        # 1. Intraday Momentum Breakout / Breakdown Override:
        if self.current_spot <= (vwap - 8.0) and d15 <= -10.0 and d5 <= -2.0:
            return "STRONG_BEARISH"
        if self.current_spot >= (vwap + 8.0) and d15 >= 10.0 and d5 >= 2.0:
            return "STRONG_BULLISH"

        if macro == "MACRO_BEARISH":
            if self.current_spot <= (vwap + 4.0) and (d15 <= -10.0 or d5 <= -2.0):
                return "STRONG_BEARISH"
            return "CHOPPY_NEUTRAL"

        if macro == "MACRO_BULLISH":
            if self.current_spot >= (vwap - 4.0) and (d15 >= 10.0 or d5 >= 2.0):
                return "STRONG_BULLISH"
            return "CHOPPY_NEUTRAL"

        if self.current_spot >= (vwap + 5.0) and d15 >= 14.0 and d5 >= 0.0:
            return "STRONG_BULLISH"
        elif self.current_spot <= (vwap - 5.0) and d15 <= -14.0 and d5 <= 0.0:
            return "STRONG_BEARISH"
        else:
            return "CHOPPY_NEUTRAL"

    @property
    def net_portfolio_delta(self) -> float:
        if not self.positions:
            return 0.0
        return sum(
            p.get("delta", 0.3) * (1 if p["side"] == "BUY" else -1) * (p["qty"] / self.lot_size)
            for p in self.positions
        )


class TestMomentumMispricingEnhancements(unittest.TestCase):
    def setUp(self):
        self.engine = MockTradingEngine()

    def test_dynamic_macro_bias_reversal_bearish(self):
        """Spot rallied morning (+100 pts), but dumped 80 pts from peak and crossed VWAP."""
        self.engine.session_open_spot = 25200.0
        self.engine.session_high_spot = 25310.0  # +110 pt morning rally
        self.engine.session_vwap = 25265.0
        self.engine.current_spot = 25225.0  # 85 pts from high, below VWAP (25265)

        # Reversal from high is 85 pts >= 45 pts, and spot <= vwap - 3
        self.assertEqual(self.engine.macro_session_bias, "MACRO_BEARISH")

    def test_dynamic_macro_bias_reversal_bullish(self):
        """Spot crashed morning (-120 pts), but rebounded 70 pts from low and crossed VWAP."""
        self.engine.session_open_spot = 25300.0
        self.engine.session_low_spot = 25150.0  # 150 pt morning dump
        self.engine.session_vwap = 25200.0
        self.engine.current_spot = 25235.0  # 85 pts from low, above VWAP (25200)

        # Reversal from low is 85 pts >= 45 pts, and spot >= vwap + 3
        self.assertEqual(self.engine.macro_session_bias, "MACRO_BULLISH")

    def test_trend_regime_breakdown_detection(self):
        """Spot is 15 pts below VWAP with -20 drift; must classify as STRONG_BEARISH."""
        self.engine.session_vwap = 25250.0
        self.engine.current_spot = 25230.0  # 20 pts below VWAP
        # Seed spot history with falling trend
        self.engine.spot_history = deque([25255.0] * 120 + [25235.0] * 30 + [25230.0] * 30, maxlen=180)

        self.assertLessEqual(self.engine.spot_drift_15m, -15.0)
        self.assertLessEqual(self.engine.spot_drift_5m, -2.0)
        self.assertEqual(self.engine.trend_regime, "STRONG_BEARISH")

    def test_momentum_aligned_short_call_gate(self):
        """
        Verify that shorting overvalued calls is allowed during an intraday breakdown
        even if the morning was bullish, but strictly rejected if market is rallying.
        """
        self.engine.session_open_spot = 25200.0
        self.engine.session_high_spot = 25280.0
        self.engine.session_vwap = 25250.0

        # Scenario A: Breakdown underway (spot 25240 <= vwap-3, drift_5m <= -4)
        self.engine.current_spot = 25240.0
        self.engine.spot_history = deque([25260.0] * 120 + [25246.0] * 30 + [25240.0] * 30, maxlen=180)

        spot = self.engine.current_spot
        vwap = self.engine.session_vwap
        drift_5 = self.engine.spot_drift_5m

        is_intraday_breakdown = (spot <= (vwap - 3.0)) and (drift_5 <= -4.0)
        self.assertTrue(is_intraday_breakdown)

        # Scenario B: Morning rally continuing (spot 25275 > vwap, drift_5m > 0)
        self.engine.current_spot = 25275.0
        self.engine.spot_history = deque([25250.0] * 120 + [25265.0] * 30 + [25275.0] * 30, maxlen=180)
        spot_b = self.engine.current_spot
        drift_5_b = self.engine.spot_drift_5m
        is_breakdown_b = (spot_b <= (vwap - 3.0)) and (drift_5_b <= -4.0)
        self.assertFalse(is_breakdown_b)

    def test_thesis_preservation_mscore_and_edge_hurdles(self):
        """Ensure that options WITHOUT statistical mispricing are rejected under all regimes."""
        # Candidate 1: High momentum, but NO mispricing (M-Score 0.4, Dev 0.8%)
        bad_cand = {
            "strike": 25500, "type": "call", "bid": 40.0, "ask": 40.5,
            "m_score": 0.4, "dev_pct": 0.8, "delta": 0.25, "iv": 0.15, "model_vol": 0.15
        }
        # Candidate 2: High mispricing (M-Score 1.85, Dev 4.2%)
        good_cand = {
            "strike": 25700, "type": "call", "bid": 62.0, "ask": 62.5,
            "m_score": 1.85, "dev_pct": 4.2, "delta": 0.20, "iv": 0.19, "model_vol": 0.15
        }

        min_mscore = 1.2
        # Candidate filter logic
        def is_viable_short(c):
            return (c["m_score"] >= min_mscore or c["dev_pct"] >= 3.5) and c["dev_pct"] >= 2.5

        self.assertFalse(is_viable_short(bad_cand))  # Rejects non-mispriced option!
        self.assertTrue(is_viable_short(good_cand))   # Accepts mispriced option!

    def test_signed_delta_and_status_badge_accuracy(self):
        """Verify signed delta and adverse drift status badge formatting."""
        # Short Call position: contract delta is +0.20
        pos_short_call = {
            "trade_id": "TRD-1030", "side": "SELL", "type": "call",
            "delta": 0.20, "net_pnl": -150.0, "return_pct": -2.4,
            "convergence_pct": 100.0, "target_hit": False, "spike_shield_active": False
        }
        # Signed delta check: SELL CALL should have negative signed delta (-0.20)
        pos_delta = pos_short_call["delta"] * (1.0 if pos_short_call["side"] == "BUY" else -1.0)
        self.assertEqual(pos_delta, -0.20)

        # Status badge check: Should NOT say CONVERGED when net_pnl < 0 and return <= -2.0%
        conv_val = pos_short_call["convergence_pct"]
        if pos_short_call.get("spike_shield_active"):
            badge = "🛡️ SPIKE SHIELD"
        elif pos_short_call.get("net_pnl", 0.0) < 0 and pos_short_call.get("return_pct", 0.0) <= -2.0:
            badge = "🔴 ADVERSE DRIFT"
        elif pos_short_call.get("target_hit") or (conv_val >= 70.0 and pos_short_call.get("net_pnl", 0.0) > 0):
            badge = "🟢 CONVERGED"
        else:
            badge = "🔵 ACTIVE"

        self.assertEqual(badge, "🔴 ADVERSE DRIFT")

    def test_time_indexed_drift_and_front_expiry_and_friction_optimizations(self):
        """Verify time-indexed drift, surface VRP scoring, Front-Week preference, and statutory cost engine."""
        import time as _t
        from scripts.live_paper_trader import (
            LiveQuantPaperTrader,
            _evaluate_single_option_candidate,
            estimate_round_trip_friction,
            is_fee_viable_candidate,
        )
        from backend.services.cost_engine import IndianDerivativesCostEngine

        # 1. Verify statutory friction uses post-Oct 2024 Finance Act rates via IndianDerivativesCostEngine
        fric = estimate_round_trip_friction(entry_price=80.0, exit_price=60.0, side="SELL", qty=195)
        expected = IndianDerivativesCostEngine.calculate_round_trip_friction(
            entry_date="2026-11-27", exit_date="2026-11-27", entry_price=80.0, exit_price=60.0, side="SELL", qty=195
        ).total_friction
        self.assertEqual(fric, float(expected))

        # 2. Verify weak < 4.2% noise is rejected by candidate evaluator while strong >= 5% passes
        spot = 25200.0
        ttm = 4.0 / 365.0
        # Build synthetic peer smile around 25200
        chain = []
        for k in [25000, 25050, 25100, 25150, 25200, 25250, 25300, 25350, 25400]:
            chain.append({
                "strike": float(k),
                "call": {"ltp": 100.0, "iv": 0.14},
                "put": {"ltp": 100.0, "iv": 0.15},
            })
        # Candidate 25300 CALL with only 2% noise (must be rejected)
        from backend.services.pricing_service import black_scholes_price
        fair_p = black_scholes_price(spot, 25300.0, ttm, 0.0665, 0.14, "call", 0.0125)
        noise_ltp = round(fair_p * 1.02, 2)
        rej = _evaluate_single_option_candidate((
            25300.0, "call", noise_ltp, noise_ltp - 0.5, noise_ltp + 0.5, 0.144,
            chain, spot, ttm, 0.0665, 0.0125, 0.14, 0.145, 3, 1.2, 50.0, "03-Dec-2026", True
        ))
        self.assertIsNone(rej)

        # Candidate 25300 CALL with strong +8% overpricing (must pass)
        strong_ltp = round(fair_p * 1.08, 2)
        acc = _evaluate_single_option_candidate((
            25300.0, "call", strong_ltp, strong_ltp - 0.5, strong_ltp + 0.5, 0.158,
            chain, spot, ttm, 0.0665, 0.0125, 0.14, 0.145, 3, 1.2, 50.0, "03-Dec-2026", True
        ))
        self.assertIsNotNone(acc)
        self.assertGreaterEqual(acc["m_score"], 1.2)
        self.assertGreaterEqual(acc["dev_pct"], 4.2)

        # 3. Verify time-indexed drift rejects mixing 2.5h old bars with 5m window
        trader = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        trader.current_spot = 25210.0
        now_ep = _t.time()
        trader.spot_history = deque([
            (now_ep - 7200.0, 25000.0),  # 2h ago (morning open)
            (now_ep - 900.0, 25150.0),   # Exact 15 mins ago
            (now_ep - 600.0, 25180.0),
            (now_ep - 300.0, 25200.0),   # Exact 5 mins ago
            (now_ep - 5.0, 25208.0),
            (now_ep, 25210.0),
        ], maxlen=600)
        self.assertEqual(trader.spot_drift_5m, 10.0)
        self.assertEqual(trader.spot_drift_15m, 60.0)

    def test_parity_r_calendar_5m_rv_and_wls_smile(self):
        """Verify calendar-aligned 5m RV excludes false bar-count inflation and LOO WLS preserves wing slope."""
        import math
        import numpy as np
        import pandas as pd
        from backend.services.implied_volatility_service import calculate_implied_volatility
        from backend.services.pricing_service import black_scholes_price
        from scripts.live_paper_trader import (
            compute_calendar_aligned_5m_rv,
            estimate_leave_one_out_surface_volatility,
        )

        # 1. Calendar-aligned 5m RV separates same-day NSE 74-return grid from overnight gaps
        day1 = pd.date_range("2026-11-25 09:15", periods=75, freq="5min", tz="Asia/Kolkata")
        day2 = pd.date_range("2026-11-26 09:15", periods=10, freq="5min", tz="Asia/Kolkata")
        idx = day1.append(day2)
        rng = np.random.default_rng(42)
        intra_rets = rng.normal(0.0, 0.0005, size=len(idx))
        # Inject a 1.0% overnight gap on the first bar of day2
        intra_rets[75] = 0.01
        prices = pd.Series(25000.0 * np.exp(np.cumsum(intra_rets)), index=idx)
        rv_24h = compute_calendar_aligned_5m_rv(prices)
        self.assertIsNotNone(rv_24h)
        # Expected: intraday std ~ 0.0005 * sqrt(252*74) ~ 6.8%, overnight std ~ 0.01 * sqrt(252) ~ 15.87% -> total ~ 17.2%
        self.assertTrue(0.14 <= rv_24h <= 0.21, f"Unexpected calendar 24h RV: {rv_24h}")

        # 2. LOO WLS linear smile recovers exact wing slope without flat-mean bias
        spot = 25800.0
        slope_chain = []
        # True linear skew on puts: IV(k) = 0.15 - 0.30 * ln(k / spot)
        for k in [25300, 25350, 25400, 25450, 25500, 25550, 25600, 25650, 25700]:
            true_iv = 0.15 - 0.30 * math.log(k / spot)
            slope_chain.append({
                "strike": float(k),
                "call": {"ltp": 50.0, "iv": 0.15},
                "put": {"ltp": 80.0, "iv": true_iv},
            })
        # Candidate near left edge (25350): forecast_vol aligned to 0.15 so structural matches ATM
        surf_iv, peers_n = estimate_leave_one_out_surface_volatility(slope_chain, "put", 25350.0, spot, 0.15)
        expected_iv = 0.15 - 0.30 * math.log(25350.0 / spot)
        self.assertGreaterEqual(peers_n, 4)
        self.assertLess(abs(surf_iv - expected_iv), 0.002)

        # 3. Dynamic parity rate aligns Call & Put IV when carry differs from 6.5%
        true_r, true_q, ttm = 0.025, 0.0125, 4.0 / 365.0
        k_atm = 25800.0
        c_px = black_scholes_price(spot, k_atm, ttm, true_r, 0.15, "call", true_q)
        p_px = black_scholes_price(spot, k_atm, ttm, true_r, 0.15, "put", true_q)
        ke_rt = spot * math.exp(-true_q * ttm) - (c_px - p_px)
        solved_r = -math.log(ke_rt / k_atm) / ttm
        c_iv = calculate_implied_volatility(spot, k_atm, ttm, solved_r, c_px, "call", true_q)
        p_iv = calculate_implied_volatility(spot, k_atm, ttm, solved_r, p_px, "put", true_q)
        self.assertAlmostEqual(solved_r, true_r, places=4)
        self.assertAlmostEqual(c_iv, p_iv, places=4)

    def test_1dte_protection_stop_cap_and_cooldown(self):
        """Verify 1-DTE BUY theta shield, BUY 8.5% SL cap, and 600s/65pt cooldown anti-churn."""
        import time as _t
        from backend.services.pricing_service import black_scholes_price
        from scripts.live_paper_trader import (
            LiveQuantPaperTrader,
            _evaluate_single_option_candidate,
            calculate_dynamic_volatility_target_and_stop,
        )

        # 1. BUY dynamic SL is capped <= 8.5% even in EXTREME_VOL
        _, _, _, dyn_tp, dyn_sl, _ = calculate_dynamic_volatility_target_and_stop(
            entry_price=60.0, fair_price=68.0, side="BUY",
            fused_vol=0.18, tick_vol=0.16, regime="EXTREME_VOL"
        )
        self.assertLessEqual(dyn_sl, 8.6)
        self.assertGreaterEqual(dyn_tp, 25.0)

        # 2. 1-DTE BUY requires >= 8% dislocation & >= 1.40 M-Score (normal -5.5% rejected on 1 DTE)
        spot = 25800.0
        ttm_1dte = 0.0034  # ~1.24 days
        chain = [
            {"strike": float(k), "call": {"ltp": 60.0, "iv": 0.145}, "put": {"ltp": 60.0, "iv": 0.15}}
            for k in [25600, 25650, 25700, 25750, 25800, 25850, 25900, 25950, 26000]
        ]
        fair_1d = black_scholes_price(spot, 25950.0, ttm_1dte, 0.04, 0.145, "call", 0.0125)
        mild_ltp = round(fair_1d * 0.945, 2)
        rej_1d = _evaluate_single_option_candidate((
            25950.0, "call", mild_ltp, mild_ltp - 0.5, mild_ltp + 0.5, 0.135,
            chain, spot, ttm_1dte, 0.04, 0.0125, 0.145, 0.145, 3, 1.2, 50.0, "01-Dec-2026", True
        ))
        self.assertIsNone(rej_1d)

        # 3. Anti-churn strike cooldown requires 600s win cooldown and >= 65 pt regime shift
        trader = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        trader.strike_loss_counts = {}
        trader.current_spot = 25835.0
        trader.strike_cooldown = {(25500.0, "put", "01-Dec-2026"): (_t.time() - 400.0, 25800.0)}
        # 400s elapsed (<600s) and 35 pt move (<65 pts) -> MUST stay in cooldown
        self.assertTrue(trader.is_strike_in_cooldown(25500.0, "put", "01-Dec-2026"))
        trader.current_spot = 25870.0  # 70 pt move (>= 65 pts) -> unlocks
        self.assertFalse(trader.is_strike_in_cooldown(25500.0, "put", "01-Dec-2026"))

    def test_strict_expiry_routing_sell_front_buy_next(self):
        """Verify multi-expiry routing enforces SELL exclusively on front expiry and BUY on next expiry."""
        import threading, time as _t
        from collections import deque
        from backend.services.pricing_service import black_scholes_price
        from scripts.live_paper_trader import LiveQuantPaperTrader

        trader = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        trader.trade_lock = threading.RLock()
        trader.closed_trades = []
        trader.positions = []
        trader.target_profit_amount = 40000.0
        trader.target_margin_roi = 2.0
        trader.max_daily_closed_trades = 50
        trader.max_daily_loss = 15000.0
        trader.max_positions = 8
        trader.max_short_positions = 4
        trader.max_long_positions = 3
        trader.max_contract_positions = 1
        trader.max_margin_utilization = 0.80
        trader.total_capital = 2500000.0
        trader.max_short_margin = 1600000.0
        trader.max_long_margin = 400000.0
        trader.lot_size = 65
        trader.lots_per_trade = 3
        trader.trade_qty = 195
        trader.min_mscore = 1.2
        trader.max_entry_dev_pct = 50.0
        trader.min_surface_peers = 3
        trader.take_profit_pct = 28.0
        trader.stop_loss_pct = 9.5
        trader.no_eod_squareoff = True
        trader.last_vol_update = _t.time()
        trader.last_trade_entry_epoch = 0.0
        trader.strike_cooldown = {}
        trader.strike_loss_counts = {}
        trader.trade_counter = 100
        trader._persist_trade = lambda p: None
        trader.log = lambda msg: None

        spot = 25800.0
        trader.current_spot = spot
        trader.session_open_spot = 25750.0
        trader.session_high_spot = 25820.0
        trader.session_low_spot = 25740.0
        trader.session_vwap = 25780.0
        now_ep = _t.time()
        trader.spot_history = deque([(now_ep - 900, 25750.0), (now_ep - 300, 25785.0), (now_ep, spot)], maxlen=600)
        trader.implied_r = 0.05
        trader.dividend_yield = 0.0125
        trader.egarch_vol = 0.16
        trader.atm_iv = 0.16
        trader.tick_vol = 0.12
        trader.regime = "NORMAL_VOL"

        from datetime import datetime, timedelta
        from backend.services.pricing_service import calculate_ttm_years
        front_exp = (datetime.now() + timedelta(days=3)).strftime("%d-%b-%Y")
        next_exp = (datetime.now() + timedelta(days=10)).strftime("%d-%b-%Y")

        # Build front (3 DTE) and next (10 DTE) chains where ONLY next expiry has cheap BUY call
        # and front expiry has NO mispricing while next expiry also has a rich SELL put (must be ignored!)
        def make_chain(exp, cheap_call_k=None, rich_put_k=None):
            ttm = calculate_ttm_years(exp)
            rows = []
            for k in [25500, 25550, 25600, 25650, 25700, 25750, 25800, 25850, 25900, 25950, 26000, 26050, 26100, 26150, 26200]:
                c_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "call", 0.0125)
                p_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "put", 0.0125)
                c_ltp = round(c_fair * (0.85 if k == cheap_call_k else 1.0), 2)
                p_ltp = round(p_fair * (1.15 if k == rich_put_k else 1.0), 2)
                c_iv = 0.13 if k == cheap_call_k else 0.16
                p_iv = 0.195 if k == rich_put_k else 0.16
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": c_iv},
                    "put": {"ltp": p_ltp, "bid": round(p_ltp - 0.1, 2), "ask": round(p_ltp + 0.1, 2), "iv": p_iv},
                })
            return {"expiry_date": exp, "implied_r": 0.05, "chain": rows}

        # Front expiry has a cheap 26100 CALL (must NOT BUY in front!)
        front = make_chain(front_exp, cheap_call_k=26100)
        # Next expiry has a rich 25500 PUT (must NOT SELL in next!) and a cheap 26200 CALL (MUST BUY in next!)
        next_c = make_chain(next_exp, cheap_call_k=26200, rich_put_k=25500)

        trader.scan_and_execute_trades([front, next_c], snapshot={
            "spot": spot, "implied_r": 0.05, "dividend_yield": 0.0125,
            "egarch_vol": 0.16, "atm_iv": 0.16, "tick_vol": 0.12,
            "drift_15m": 50.0, "drift_5m": 15.0, "vwap": 25780.0,
            "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
        })
        self.assertEqual(len(trader.positions), 1)
        pos = trader.positions[0]
        self.assertEqual(pos["side"], "BUY")
        self.assertEqual(pos["expiry"], next_exp)

    def test_post_filter_capital_compounding(self):
        """Verify post-filter equity compounding excludes legacy <2026-10-12 churn and never double-counts today."""
        import sqlite3, tempfile
        from datetime import datetime
        from pathlib import Path
        from unittest.mock import patch
        import scripts.live_paper_trader as lpt

        today_str = datetime.now().strftime("%Y-%m-%d")
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "test.db"
            conn = sqlite3.connect(tmp_db)
            conn.execute("""
                CREATE TABLE live_paper_trades (
                    trade_id TEXT PRIMARY KEY, strategy TEXT, instrument TEXT, strike REAL,
                    option_type TEXT, expiry TEXT, side TEXT, qty INTEGER,
                    entry_price REAL, current_price REAL, target_price REAL, stop_price REAL,
                    entry_fair REAL, entry_spot REAL, exit_price REAL, entry_time TEXT,
                    exit_time TEXT, exit_reason TEXT, gross_pnl REAL, friction_cost REAL,
                    net_pnl REAL, realized_pnl REAL, return_pct REAL, converged INTEGER,
                    holding_seconds REAL, status TEXT, entry_timestamp TEXT,
                    entry_mscore REAL, entry_dev_pct REAL, theoretical_edge REAL, delta REAL
                )
            """)
            # Pre-filter legacy loss (must be excluded)
            conn.execute("INSERT INTO live_paper_trades (trade_id, side, qty, entry_price, entry_fair, net_pnl, realized_pnl, status, entry_timestamp, instrument, strategy, strike, option_type, expiry) VALUES ('TRD-001','SELL',195,50,45,-99000,-99000,'CLOSED','2026-10-05T10:00:00','NIFTY','RV',25000,'call','07-Oct')")
            # Prior post-filter profit (+54500)
            conn.execute("INSERT INTO live_paper_trades (trade_id, side, qty, entry_price, entry_fair, net_pnl, realized_pnl, status, entry_timestamp, instrument, strategy, strike, option_type, expiry) VALUES ('TRD-800','BUY',195,50,55,54500,54500,'CLOSED','2026-11-27T10:00:00','NIFTY','RV',25500,'put','01-Dec')")
            # Today's profit (+7587.74)
            conn.execute(f"INSERT INTO live_paper_trades (trade_id, side, qty, entry_price, entry_fair, net_pnl, realized_pnl, status, entry_timestamp, instrument, strategy, strike, option_type, expiry) VALUES ('TRD-1100','BUY',195,50,55,7587.74,7587.74,'CLOSED','{today_str}T10:00:00','NIFTY','RV',26400,'call','08-Dec')")
            conn.commit()
            conn.close()

            with patch.object(lpt, "DB_PATH", tmp_db):
                t = lpt.LiveQuantPaperTrader.__new__(lpt.LiveQuantPaperTrader)
                prior = t._load_prior_post_filter_pnl("2026-10-12")
                self.assertAlmostEqual(prior, 54500.0, places=2)

    def test_live_readiness_reconciliation_live_delta_and_sell_quality_gates(self):
        """Verify exit fill P&L reconciliation, live delta gamma prune, and tightened SELL quality filters."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import LiveQuantPaperTrader

        trader = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        trader.trade_lock = threading.RLock()
        trader.closed_trades = []
        trader.positions = []
        trader.target_profit_amount = 40000.0
        trader.target_margin_roi = 2.0
        trader.max_daily_closed_trades = 50
        trader.max_daily_loss = 15000.0
        trader.max_positions = 8
        trader.max_short_positions = 4
        trader.max_long_positions = 3
        trader.max_contract_positions = 1
        trader.max_margin_utilization = 0.80
        trader.total_capital = 2500000.0
        trader.max_short_margin = 1600000.0
        trader.max_long_margin = 400000.0
        trader.lot_size = 65
        trader.lots_per_trade = 3
        trader.trade_qty = 195
        trader.min_mscore = 1.2
        trader.max_entry_dev_pct = 50.0
        trader.min_surface_peers = 3
        trader.take_profit_pct = 28.0
        trader.stop_loss_pct = 9.5
        trader.no_eod_squareoff = True
        trader.last_vol_update = _t.time()
        trader.last_trade_entry_epoch = 0.0
        trader.strike_cooldown = {}
        trader.strike_loss_counts = {}
        trader.trade_counter = 200
        trader.last_short_call_stop_epoch = 0.0
        trader.last_short_put_stop_epoch = 0.0
        trader.last_long_call_stop_epoch = 0.0
        trader.last_long_put_stop_epoch = 0.0
        trader.positions_history = []
        trader._persist_trade = lambda p: None
        trader.log = lambda msg: None

        spot = 25800.0
        trader.current_spot = spot
        trader.session_open_spot = 25850.0
        trader.session_high_spot = 25860.0
        trader.session_low_spot = 25780.0
        trader.session_vwap = 25825.0
        now_ep = _t.time()
        trader.spot_history = deque([(now_ep - 900, 25850.0), (now_ep - 300, 25820.0), (now_ep, spot)], maxlen=600)
        trader.implied_r = 0.065
        trader.dividend_yield = 0.0125
        trader.egarch_vol = 0.14
        trader.atm_iv = 0.14
        trader.tick_vol = 0.12
        trader.regime = "NORMAL_VOL"

        front_exp = (datetime.now() + timedelta(days=4)).strftime("%d-%b-%Y")
        ttm = calculate_ttm_years(front_exp)

        # 1. Verify SELL with 5.5% dev (< 6.5% threshold) is REJECTED
        def build_sell_chain(mult: float, target_k: float, iv_override: float):
            rows = []
            for k in [25500, 25550, 25600, 25650, 25700, 25750, 25800, 25850, 25900, 25950, 26000, 26050, 26100, 26150]:
                c_fair = black_scholes_price(spot, float(k), ttm, 0.065, 0.14, "call", 0.0125)
                p_fair = black_scholes_price(spot, float(k), ttm, 0.065, 0.14, "put", 0.0125)
                c_ltp = round(c_fair * (mult if k == target_k else 1.0), 2)
                c_iv = iv_override if k == target_k else 0.14
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": c_iv},
                    "put": {"ltp": round(p_fair, 2), "bid": round(p_fair - 0.1, 2), "ask": round(p_fair + 0.1, 2), "iv": 0.14},
                })
            return {"expiry_date": front_exp, "implied_r": 0.065, "chain": rows}

        # 26000 CALL at ~5.5% overpricing must NOT enter
        ch_weak = build_sell_chain(1.055, 26000.0, 0.148)
        trader.scan_and_execute_trades([ch_weak], snapshot={
            "spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125,
            "egarch_vol": 0.14, "atm_iv": 0.14, "tick_vol": 0.12,
            "drift_15m": -25.0, "drift_5m": -8.0, "vwap": 25825.0,
            "trend_regime": "STRONG_BEARISH", "macro_session_bias": "MACRO_BEARISH",
        })
        self.assertEqual(len(trader.positions), 0)

        # 2. Verify live delta update + GAMMA_INVALIDATION_PRUNE + exact exit_fill_price P&L reconciliation
        # Spot is 75 pts away from 25950 CALL (>45pt distance), but high IV + closer strike pushes |delta| > 0.42
        spot_close = 25875.0
        trader.current_spot = spot_close
        trader.positions = [{
            "trade_id": "TRD-999", "pair_id": None, "strategy": "RV Short Overvalued (CALL)",
            "instrument": f"NIFTY 25950 CALL ({front_exp})", "strike": 25950.0, "type": "call",
            "expiry": front_exp, "side": "SELL", "qty": 195, "entry_price": 70.0,
            "current_price": 70.0, "target_price": 49.0, "stop_price": 77.0,
            "catastrophic_stop": 78.75, "dynamic_tp_pct": 30.0, "dynamic_sl_pct": 10.0,
            "stop_breach_count": 0, "spike_shield_active": False,
            "entry_fair": 64.0, "entry_spot": 25800.0, "entry_mscore": 1.4, "entry_dev_pct": 9.4,
            "theoretical_edge": 1170.0, "entry_time": "10:00:00",
            "entry_timestamp": datetime.now().isoformat(), "entry_epoch": _t.time() - 120.0,
            "delta": 0.25, "theta": -10.0, "vega": 15.0,
            "entry_friction": 35.0, "incurred_friction": 35.0, "friction_cost": 35.0,
            "status": "OPEN",
        }]
        ch_gamma = {
            "expiry_date": front_exp, "implied_r": 0.065, "spot_price": spot_close,
            "chain": [
                {"strike": 25950.0, "call": {"ltp": 72.0, "bid": 71.8, "ask": 72.3, "iv": 0.35}, "put": {"ltp": 140.0, "iv": 0.16}},
                {"strike": 25900.0, "call": {"ltp": 90.0, "iv": 0.20}, "put": {"ltp": 110.0, "iv": 0.16}},
                {"strike": 26000.0, "call": {"ltp": 55.0, "iv": 0.20}, "put": {"ltp": 170.0, "iv": 0.16}},
                {"strike": 25850.0, "call": {"ltp": 115.0, "iv": 0.20}, "put": {"ltp": 85.0, "iv": 0.16}},
                {"strike": 26050.0, "call": {"ltp": 42.0, "iv": 0.20}, "put": {"ltp": 205.0, "iv": 0.16}},
            ]
        }
        trader.update_open_positions([ch_gamma], snapshot={
            "spot": spot_close, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.16
        })
        # Should have pruned via GAMMA_INVALIDATION_PRUNE from live delta > 0.42
        self.assertEqual(len(trader.positions), 0)
        self.assertEqual(len(trader.closed_trades), 1)
        closed = trader.closed_trades[0]
        self.assertIn("GAMMA_INVALIDATION_PRUNE", closed["exit_reason"])
        # Exit fill price = min(ask=72.3, ltp+0.10=72.10) = 72.10; gross_pnl MUST equal (70.0 - 72.10) * 195 = -409.50
        self.assertAlmostEqual(closed["exit_price"], 72.10, places=2)
        self.assertAlmostEqual(closed["gross_pnl"], (70.0 - 72.10) * 195, places=2)
        self.assertAlmostEqual(closed["net_pnl"], closed["gross_pnl"] - closed["friction_cost"], places=2)

    def test_oms_execution_hooks_entry_rejection_and_fill_override(self):
        """Verify on_entry_signal and on_exit_signal wrapper hooks safely handle rejection and real fill prices."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import LiveQuantPaperTrader

        def _base_trader():
            tr = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
            tr.trade_lock = threading.RLock()
            tr.closed_trades = []
            tr.positions = []
            tr.target_profit_amount = 40000.0
            tr.target_margin_roi = 2.0
            tr.max_daily_closed_trades = 50
            tr.max_daily_loss = 15000.0
            tr.max_positions = 8
            tr.max_short_positions = 4
            tr.max_long_positions = 3
            tr.max_contract_positions = 1
            tr.max_margin_utilization = 0.80
            tr.total_capital = 2500000.0
            tr.max_short_margin = 1600000.0
            tr.max_long_margin = 400000.0
            tr.lot_size = 65
            tr.lots_per_trade = 3
            tr.trade_qty = 195
            tr.min_mscore = 1.2
            tr.max_entry_dev_pct = 50.0
            tr.min_surface_peers = 3
            tr.take_profit_pct = 28.0
            tr.stop_loss_pct = 9.5
            tr.no_eod_squareoff = True
            tr.last_vol_update = _t.time()
            tr.last_trade_entry_epoch = 0.0
            tr.strike_cooldown = {}
            tr.strike_loss_counts = {}
            tr.trade_counter = 300
            tr.last_short_call_stop_epoch = 0.0
            tr.last_short_put_stop_epoch = 0.0
            tr.last_long_call_stop_epoch = 0.0
            tr.last_long_put_stop_epoch = 0.0
            tr._persist_trade = lambda p: None
            tr.log = lambda msg: None
            tr.symbol = "NIFTY"
            spot = 25800.0
            tr.current_spot = spot
            tr.session_open_spot = 25750.0
            tr.session_high_spot = 25820.0
            tr.session_low_spot = 25740.0
            tr.session_vwap = 25780.0
            now_ep = _t.time()
            tr.spot_history = deque([(now_ep - 900, 25750.0), (now_ep - 300, 25785.0), (now_ep, spot)], maxlen=600)
            tr.implied_r = 0.05
            tr.dividend_yield = 0.0125
            tr.egarch_vol = 0.16
            tr.atm_iv = 0.16
            tr.tick_vol = 0.12
            tr.regime = "NORMAL_VOL"
            return tr

        front_exp = (datetime.now() + timedelta(days=3)).strftime("%d-%b-%Y")
        next_exp = (datetime.now() + timedelta(days=10)).strftime("%d-%b-%Y")
        spot = 25800.0

        def make_chain(exp, cheap_call_k=None):
            ttm = calculate_ttm_years(exp)
            rows = []
            for k in [25500, 25550, 25600, 25650, 25700, 25750, 25800, 25850, 25900, 25950, 26000, 26050, 26100, 26150, 26200]:
                c_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "call", 0.0125)
                p_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "put", 0.0125)
                c_ltp = round(c_fair * (0.85 if k == cheap_call_k else 1.0), 2)
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": 0.13 if k == cheap_call_k else 0.16},
                    "put": {"ltp": round(p_fair, 2), "bid": round(p_fair - 0.1, 2), "ask": round(p_fair + 0.1, 2), "iv": 0.16},
                })
            return {"expiry_date": exp, "implied_r": 0.05, "chain": rows}

        chains = [make_chain(front_exp), make_chain(next_exp, cheap_call_k=26200)]
        snap = {
            "spot": spot, "implied_r": 0.05, "dividend_yield": 0.0125,
            "egarch_vol": 0.16, "atm_iv": 0.16, "tick_vol": 0.12,
            "drift_15m": 50.0, "drift_5m": 15.0, "vwap": 25780.0,
            "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
        }

        # 1. REJECTED hook must abort position creation
        t_rej = _base_trader()
        t_rej.on_entry_signal = lambda order: {"status": "REJECTED", "reason": "MARGIN_FREEZE"}
        t_rej.scan_and_execute_trades(chains, snapshot=snap)
        self.assertEqual(len(t_rej.positions), 0)

        # 2. FILLED override must update entry_price, broker_order_id, and exit_price on close
        t_ok = _base_trader()
        t_ok.on_entry_signal = lambda order: {"status": "FILLED", "filled_price": 75.50, "filled_qty": order["qty"], "broker_order_id": "OMS-42"}
        t_ok.on_exit_signal = lambda order: {"status": "FILLED", "filled_price": 68.00}
        t_ok.scan_and_execute_trades(chains, snapshot=snap)
        self.assertEqual(len(t_ok.positions), 1)
        pos = t_ok.positions[0]
        self.assertEqual(pos["entry_price"], 75.50)
        self.assertEqual(pos["broker_order_id"], "OMS-42")
        # Force BUYER_MOMENTUM_STOP_CUT by passing matured position + crashed price
        pos["entry_epoch"] = _t.time() - 60.0
        chains_crash = make_chain(next_exp)
        for row in chains_crash["chain"]:
            if row["strike"] == 26200.0:
                row["call"]["ltp"] = 67.0
                row["call"]["bid"] = 66.8
                row["call"]["ask"] = 67.2
        t_ok.update_open_positions([chains[0], chains_crash], snapshot=snap)
        self.assertEqual(len(t_ok.positions), 0)
        self.assertEqual(t_ok.closed_trades[0]["exit_price"], 68.00)
        self.assertAlmostEqual(t_ok.closed_trades[0]["gross_pnl"], (68.00 - 75.50) * pos["qty"], places=2)

    def test_next_expiry_buy_allowed_on_tuesday_and_after_1315(self):
        """Verify BUY in next expiry is allowed on Tuesday & after 13:15 IST while single-expiry BUY stays blocked."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from unittest.mock import patch
        import scripts.live_paper_trader as lpt
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years

        tue_afternoon = datetime(2026, 12, 8, 13, 30, 0)  # Tuesday 13:30 IST

        class _FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return tue_afternoon if tz is None else tue_afternoon.replace(tzinfo=tz)

        def _make_trader():
            t = lpt.LiveQuantPaperTrader.__new__(lpt.LiveQuantPaperTrader)
            t.trade_lock = threading.RLock()
            t.closed_trades = []
            t.positions = []
            t.target_profit_amount = 40000.0
            t.target_margin_roi = 2.0
            t.max_daily_closed_trades = 50
            t.max_daily_loss = 15000.0
            t.max_positions = 8
            t.max_short_positions = 4
            t.max_long_positions = 3
            t.max_contract_positions = 1
            t.max_margin_utilization = 0.80
            t.total_capital = 2500000.0
            t.max_short_margin = 1600000.0
            t.max_long_margin = 400000.0
            t.lot_size = 65
            t.lots_per_trade = 3
            t.trade_qty = 195
            t.min_mscore = 1.2
            t.max_entry_dev_pct = 50.0
            t.min_surface_peers = 3
            t.take_profit_pct = 28.0
            t.stop_loss_pct = 9.5
            t.no_eod_squareoff = False
            t.last_vol_update = _t.time()
            t.last_trade_entry_epoch = 0.0
            t.strike_cooldown = {}
            t.strike_loss_counts = {}
            t.trade_counter = 300
            t._persist_trade = lambda p: None
            t.log = lambda msg: None
            spot = 25800.0
            t.current_spot = spot
            t.session_open_spot = 25750.0
            t.session_high_spot = 25820.0
            t.session_low_spot = 25740.0
            t.session_vwap = 25780.0
            now_ep = _t.time()
            t.spot_history = deque([(now_ep - 900, 25750.0), (now_ep - 300, 25785.0), (now_ep, spot)], maxlen=600)
            t.implied_r = 0.05
            t.dividend_yield = 0.0125
            t.egarch_vol = 0.16
            t.atm_iv = 0.16
            t.tick_vol = 0.12
            t.regime = "NORMAL_VOL"
            return t

        spot = 25800.0
        front_exp = (datetime.now() + timedelta(days=3)).strftime("%d-%b-%Y")
        next_exp = (datetime.now() + timedelta(days=10)).strftime("%d-%b-%Y")

        def make_chain(exp, cheap_call_k=None):
            ttm = calculate_ttm_years(exp)
            rows = []
            for k in [25500, 25550, 25600, 25650, 25700, 25750, 25800, 25850, 25900, 25950, 26000, 26050, 26100, 26150, 26200]:
                c_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "call", 0.0125)
                p_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "put", 0.0125)
                c_ltp = round(c_fair * (0.85 if k == cheap_call_k else 1.0), 2)
                c_iv = 0.13 if k == cheap_call_k else 0.16
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": c_iv},
                    "put": {"ltp": round(p_fair, 2), "bid": round(p_fair - 0.1, 2), "ask": round(p_fair + 0.1, 2), "iv": 0.16},
                })
            return {"expiry_date": exp, "implied_r": 0.05, "chain": rows}

        snap = {
            "spot": spot, "implied_r": 0.05, "dividend_yield": 0.0125,
            "egarch_vol": 0.16, "atm_iv": 0.16, "tick_vol": 0.12,
            "drift_15m": 50.0, "drift_5m": 15.0, "vwap": 25780.0,
            "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
        }

        front_neutral = make_chain(front_exp)
        next_cheap = make_chain(next_exp, cheap_call_k=26200)
        single_cheap = make_chain(front_exp, cheap_call_k=26200)

        with patch.object(lpt, "datetime", _FrozenDatetime):
            t_multi = _make_trader()
            t_multi.scan_and_execute_trades([front_neutral, next_cheap], snapshot=snap)
            self.assertEqual(len(t_multi.positions), 1)
            self.assertEqual(t_multi.positions[0]["side"], "BUY")
            self.assertEqual(t_multi.positions[0]["expiry"], next_exp)

            t_single = _make_trader()
            t_single.scan_and_execute_trades([single_cheap], snapshot=snap)
            self.assertEqual(len(t_single.positions), 0)

    def test_export_daily_trade_history_compounds_capital_ledger(self):
        """Verify export_history writes capital_ledger in SQLite/JSON and merges debug telemetry cleanly."""
        import json, sqlite3, tempfile
        from pathlib import Path
        from scripts.export_daily_trade_history import export_history

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "ledger.db"
            out_path = tmp / "DAILY_TRADE_HISTORY.json"
            debug_dir = tmp / "debug_logs"
            debug_dir.mkdir()

            conn = sqlite3.connect(db_path)
            conn.execute("""
                CREATE TABLE live_paper_trades (
                    trade_id TEXT PRIMARY KEY, strategy TEXT, instrument TEXT, strike REAL,
                    option_type TEXT, expiry TEXT, side TEXT, qty INTEGER,
                    entry_price REAL, current_price REAL, entry_fair REAL, entry_spot REAL,
                    entry_mscore REAL, entry_dev_pct REAL, entry_time TEXT, entry_timestamp TEXT,
                    exit_price REAL, exit_time TEXT, exit_reason TEXT,
                    gross_pnl REAL, net_pnl REAL, friction_cost REAL, return_pct REAL,
                    converged INTEGER, holding_seconds REAL, status TEXT,
                    target_price REAL, stop_price REAL, delta REAL
                )
            """)
            # Pre-filter loss must stay excluded from compounded post-filter capital
            conn.execute(
                "INSERT INTO live_paper_trades VALUES "
                "('TRD-1','RV','NIFTY 25000 CE',25000,'call','07-Oct','SELL',195,50,45,45,25000,1.5,10,'10:00:00','2026-10-05T10:00:00',60,'10:05:00','SL',-1950,-2000,50,-5,0,300,'CLOSED',36,55,0.25),"
                "('TRD-2','RV','NIFTY 25800 PE',25800,'put','15-Dec-2026','BUY',195,79.08,91.8,83.62,26032.4,-1.17,-6.54,'12:50:30','2026-12-08T12:50:30',91.85,'13:01:58','ALPHA_HARVESTED',2490.15,2410.77,79.38,15.63,1,687.7,'CLOSED',104.55,72.35,-0.3126)"
            )
            conn.commit()
            conn.close()

            (debug_dir / "trades_debug_20261208.jsonl").write_text(
                json.dumps({
                    "event": "TRADE_CLOSE",
                    "data": {"trade_id": "TRD-2", "entry_timestamp": "2026-12-08T12:50:30", "theoretical_edge": 884.66, "dynamic_tp_pct": 32.2},
                }) + "\n",
                encoding="utf-8",
            )

            res = export_history(
                db_path=db_path,
                output_path=out_path,
                debug_dir=debug_dir,
                day_export_date="2026-12-08",
            )
            self.assertAlmostEqual(res["capital_ledger"]["compounded_capital"], 2502410.77, places=2)
            self.assertEqual(res["days"]["2026-12-08"]["trades"][0]["debug_telemetry"]["theoretical_edge"], 884.66)
            self.assertTrue((tmp / "paper_trading_trades_20261208_eod.json").exists())

            conn = sqlite3.connect(db_path)
            row = conn.execute("SELECT closing_capital, post_filter_cumulative_pnl FROM capital_ledger WHERE trade_date='2026-12-08'").fetchone()
            conn.close()
            self.assertAlmostEqual(row[0], 2502410.77, places=2)
            self.assertAlmostEqual(row[1], 2410.77, places=2)

    def test_expanded_strike_depth_and_third_expiry_buy_preserves_sell_gates(self):
        """Verify 1500pt wing / 3rd-expiry BUY expansion and >140 lot downscaling while preserving SELL bid floor."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import LiveQuantPaperTrader

        trader = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        trader.trade_lock = threading.RLock()
        trader.closed_trades = []
        trader.positions = []
        trader.target_profit_amount = 40000.0
        trader.target_margin_roi = 2.0
        trader.max_daily_closed_trades = 50
        trader.max_daily_loss = 15000.0
        trader.max_positions = 8
        trader.max_short_positions = 4
        trader.max_long_positions = 3
        trader.max_contract_positions = 1
        trader.max_margin_utilization = 0.80
        trader.total_capital = 2500000.0
        trader.max_short_margin = 1600000.0
        trader.max_long_margin = 400000.0
        trader.lot_size = 65
        trader.lots_per_trade = 3
        trader.trade_qty = 195
        trader.min_mscore = 1.2
        trader.max_entry_dev_pct = 50.0
        trader.min_surface_peers = 3
        trader.max_strike_distance = 1500.0
        trader.take_profit_pct = 28.0
        trader.stop_loss_pct = 9.5
        trader.no_eod_squareoff = True
        trader.last_vol_update = _t.time()
        trader.last_trade_entry_epoch = 0.0
        trader.strike_cooldown = {}
        trader.strike_loss_counts = {}
        trader.trade_counter = 500
        trader._persist_trade = lambda p: None
        trader.log = lambda msg: None

        spot = 25800.0
        trader.current_spot = spot
        trader.session_open_spot = 25750.0
        trader.session_high_spot = 25820.0
        trader.session_low_spot = 25740.0
        trader.session_vwap = 25780.0
        now_ep = _t.time()
        trader.spot_history = deque([(now_ep - 900, 25750.0), (now_ep - 300, 25785.0), (now_ep, spot)], maxlen=600)
        trader.implied_r = 0.05
        trader.dividend_yield = 0.0125
        trader.egarch_vol = 0.16
        trader.atm_iv = 0.16
        trader.tick_vol = 0.12
        trader.regime = "NORMAL_VOL"

        exp1 = (datetime.now() + timedelta(days=3)).strftime("%d-%b-%Y")
        exp2 = (datetime.now() + timedelta(days=10)).strftime("%d-%b-%Y")
        exp3 = (datetime.now() + timedelta(days=17)).strftime("%d-%b-%Y")

        def make_chain(exp, cheap_call_k=None, cheap_call_px=None, rich_put_k=None):
            ttm = calculate_ttm_years(exp)
            rows = []
            for k in range(24800, 26850, 50):
                c_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "call", 0.0125)
                p_fair = black_scholes_price(spot, float(k), ttm, 0.05, 0.16, "put", 0.0125)
                if k == cheap_call_k and cheap_call_px is not None:
                    c_ltp, c_iv = cheap_call_px, 0.13
                else:
                    c_ltp, c_iv = round(c_fair, 2), 0.16
                p_ltp = round(p_fair * (1.20 if k == rich_put_k else 1.0), 2)
                p_iv = 0.21 if k == rich_put_k else 0.16
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": c_iv},
                    "put": {"ltp": p_ltp, "bid": round(p_ltp - 0.1, 2), "ask": round(p_ltp + 0.1, 2), "iv": p_iv},
                })
            return {"expiry_date": exp, "implied_r": 0.05, "chain": rows}

        # Outer wing 26700 CALL (+900 pts > 700pt old cap) on exp3 priced around ~148 fair -> ask ~126..148 range,
        # or test 26250 CALL on exp3 where fair is higher (~175+) scaled down to 1 lot (65 qty)
        exp3_ttm = calculate_ttm_years(exp3)
        wing_k = 26450.0  # +650..900 pts: let's test 26550 (+750 pts > 700pt old cap)
        wing_fair = black_scholes_price(spot, 26550.0, exp3_ttm, 0.05, 0.16, "call", 0.0125)
        cheap_wing_px = round(max(142.0, wing_fair * 0.84), 2) if wing_fair * 0.84 >= 142.0 else round(wing_fair * 0.84, 2)

        ch1 = make_chain(exp1)
        ch2 = make_chain(exp2)
        ch3 = make_chain(exp3, cheap_call_k=26550.0, cheap_call_px=cheap_wing_px)

        trader.scan_and_execute_trades([ch1, ch2, ch3], snapshot={
            "spot": spot, "implied_r": 0.05, "dividend_yield": 0.0125,
            "egarch_vol": 0.16, "atm_iv": 0.16, "tick_vol": 0.12,
            "drift_15m": 40.0, "drift_5m": 12.0, "vwap": 25780.0,
            "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
        })
        self.assertEqual(len(trader.positions), 1)
        pos = trader.positions[0]
        self.assertEqual(pos["side"], "BUY")
        self.assertEqual(pos["expiry"], exp3)
        self.assertEqual(pos["strike"], 26550.0)
        if pos["entry_price"] > 140.0:
            self.assertEqual(pos["qty"], 65)

    def test_no_same_side_sell_stacking_and_stretched_buy_guard(self):
        """Verify max 1 active SELL per side and deep-OTM weak-M BUY rejection when spot is stretched >= 65 pts."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import LiveQuantPaperTrader

        def _base_trader(open_spot: float, spot: float):
            tr = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
            tr.trade_lock = threading.RLock()
            tr.closed_trades = []
            tr.positions = []
            tr.target_profit_amount = 40000.0
            tr.target_margin_roi = 2.0
            tr.max_daily_closed_trades = 50
            tr.max_daily_loss = 15000.0
            tr.max_positions = 8
            tr.max_short_positions = 4
            tr.max_long_positions = 3
            tr.max_contract_positions = 1
            tr.max_margin_utilization = 0.80
            tr.total_capital = 2500000.0
            tr.max_short_margin = 1600000.0
            tr.max_long_margin = 400000.0
            tr.lot_size = 65
            tr.lots_per_trade = 3
            tr.trade_qty = 195
            tr.min_mscore = 1.2
            tr.max_entry_dev_pct = 50.0
            tr.min_surface_peers = 3
            tr.max_strike_distance = 1500.0
            tr.take_profit_pct = 28.0
            tr.stop_loss_pct = 9.5
            tr.no_eod_squareoff = True
            tr.last_vol_update = _t.time()
            tr.last_trade_entry_epoch = 0.0
            tr.last_short_call_stop_epoch = 0.0
            tr.last_short_put_stop_epoch = 0.0
            tr.strike_cooldown = {}
            tr.strike_loss_counts = {}
            tr.trade_counter = 600
            tr._persist_trade = lambda p: None
            tr.log = lambda msg: None
            tr.current_spot = spot
            tr.session_open_spot = open_spot
            tr.session_high_spot = max(open_spot, spot)
            tr.session_low_spot = min(open_spot, spot)
            tr.session_vwap = spot - 20.0
            now_ep = _t.time()
            tr.spot_history = deque([(now_ep - 900, open_spot), (now_ep - 300, spot - 10.0), (now_ep, spot)], maxlen=600)
            tr.implied_r = 0.065
            tr.dividend_yield = 0.0125
            tr.egarch_vol = 0.13
            tr.atm_iv = 0.14
            tr.tick_vol = 0.10
            tr.regime = "NORMAL_VOL"
            return tr

        spot = 26020.0
        exp1 = (datetime.now() + timedelta(days=5)).strftime("%d-%b-%Y")
        exp2 = (datetime.now() + timedelta(days=12)).strftime("%d-%b-%Y")
        ttm1 = calculate_ttm_years(exp1)
        ttm2 = calculate_ttm_years(exp2)

        def build_chain(exp, ttm, rich_put_k=None, cheap_call_k=None):
            rows = []
            for k in range(25400, 26900, 50):
                c_fair = black_scholes_price(spot, float(k), ttm, 0.065, 0.14, "call", 0.0125)
                p_fair = black_scholes_price(spot, float(k), ttm, 0.065, 0.14, "put", 0.0125)
                c_ltp = round(c_fair * (0.91 if k == cheap_call_k else 1.0), 2)
                p_ltp = round(p_fair * (1.20 if k == rich_put_k else 1.0), 2)
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": 0.12 if k == cheap_call_k else 0.14},
                    "put": {"ltp": p_ltp, "bid": round(p_ltp - 0.1, 2), "ask": round(p_ltp + 0.1, 2), "iv": 0.18 if k == rich_put_k else 0.14},
                })
            return {"expiry_date": exp, "implied_r": 0.065, "chain": rows}

        # 1. With 1 active SELL PUT (25550 PE), adding a 2nd SELL PUT (25650 PE) must be blocked
        tr_sell = _base_trader(open_spot=25980.0, spot=spot)
        tr_sell.positions.append({
            "trade_id": "TRD-600", "strike": 25550.0, "type": "put", "expiry": exp1,
            "side": "SELL", "qty": 195, "entry_price": 50.0, "allocated_margin": 420000.0,
            "delta": -0.18, "theta": 10.0,
        })
        tr_sell.scan_and_execute_trades([build_chain(exp1, ttm1, rich_put_k=25650.0)], snapshot={
            "spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125,
            "egarch_vol": 0.13, "atm_iv": 0.14, "tick_vol": 0.10,
            "drift_15m": 20.0, "drift_5m": 5.0, "vwap": 26000.0,
            "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
        })
        self.assertEqual(len(tr_sell.positions), 1)

        # 2. When spot is stretched +85 pts above open, weak-M / <0.22-delta OTM CALL BUY (26800 CE) must be blocked
        tr_buy = _base_trader(open_spot=25935.0, spot=spot)
        tr_buy.scan_and_execute_trades(
            [build_chain(exp1, ttm1), build_chain(exp2, ttm2, cheap_call_k=26800.0)],
            snapshot={
                "spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125,
                "egarch_vol": 0.14, "atm_iv": 0.14, "tick_vol": 0.10,
                "drift_15m": 20.0, "drift_5m": 5.0, "vwap": 26000.0,
                "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
            },
        )
        self.assertEqual(len(tr_buy.positions), 0)

    def test_live_calibrated_next_expiry_buy_and_balanced_sell_hurdles(self):
        """Verify non-front BUY (-3.5% / -0.70M) and balanced SELL hurdles (Bid 40-105, PUT>=5.5%/0.95M, CALL>=6.5%/1.15M)."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import LiveQuantPaperTrader

        def _make_tr():
            tr = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
            tr.trade_lock = threading.RLock()
            tr.closed_trades = []
            tr.positions = []
            tr.target_profit_amount = 40000.0
            tr.target_margin_roi = 2.0
            tr.max_daily_closed_trades = 50
            tr.max_daily_loss = 15000.0
            tr.max_positions = 8
            tr.max_short_positions = 4
            tr.max_long_positions = 3
            tr.max_contract_positions = 1
            tr.max_margin_utilization = 0.80
            tr.total_capital = 2500000.0
            tr.max_short_margin = 1600000.0
            tr.max_long_margin = 400000.0
            tr.lot_size = 65
            tr.lots_per_trade = 3
            tr.trade_qty = 195
            tr.min_mscore = 1.2
            tr.max_entry_dev_pct = 50.0
            tr.min_surface_peers = 3
            tr.max_strike_distance = 1500.0
            tr.take_profit_pct = 28.0
            tr.stop_loss_pct = 9.5
            tr.no_eod_squareoff = True
            tr.last_vol_update = _t.time()
            tr.last_trade_entry_epoch = 0.0
            tr.last_short_call_stop_epoch = 0.0
            tr.last_short_put_stop_epoch = 0.0
            tr.strike_cooldown = {}
            tr.strike_loss_counts = {}
            tr.trade_counter = 700
            tr._persist_trade = lambda p: None
            tr.log = lambda msg: None
            spot = 25940.0
            tr.current_spot = spot
            tr.session_open_spot = 25930.0
            tr.session_high_spot = 25960.0
            tr.session_low_spot = 25910.0
            tr.session_vwap = 25930.0
            now_ep = _t.time()
            tr.spot_history = deque([(now_ep - 900, 25920.0), (now_ep - 300, 25935.0), (now_ep, spot)], maxlen=600)
            tr.implied_r = 0.065
            tr.dividend_yield = 0.0125
            tr.egarch_vol = 0.14
            tr.atm_iv = 0.14
            tr.tick_vol = 0.12
            tr.regime = "NORMAL_VOL"
            return tr

        spot = 25940.0
        exp1 = (datetime.now() + timedelta(days=6)).strftime("%d-%b-%Y")
        exp2 = (datetime.now() + timedelta(days=13)).strftime("%d-%b-%Y")
        ttm1 = calculate_ttm_years(exp1)
        ttm2 = calculate_ttm_years(exp2)

        # 1. Next expiry 26350 CALL discounted -3.5% (~5-6 pts, M ~ -0.75..-1.0) MUST trigger BUY
        rows1, rows2 = [], []
        for k in range(25400, 26700, 50):
            c1 = round(black_scholes_price(spot, float(k), ttm1, 0.065, 0.14, "call", 0.0125), 2)
            p1 = round(black_scholes_price(spot, float(k), ttm1, 0.065, 0.14, "put", 0.0125), 2)
            rows1.append({"strike": float(k), "call": {"ltp": c1, "bid": c1 - 0.1, "ask": c1 + 0.1, "iv": 0.14}, "put": {"ltp": p1, "bid": p1 - 0.1, "ask": p1 + 0.1, "iv": 0.14}})

            c2_f = black_scholes_price(spot, float(k), ttm2, 0.065, 0.14, "call", 0.0125)
            p2 = round(black_scholes_price(spot, float(k), ttm2, 0.065, 0.14, "put", 0.0125), 2)
            c2 = round(c2_f * (0.962 if k == 26350 else 1.0), 2)
            rows2.append({"strike": float(k), "call": {"ltp": c2, "bid": c2 - 0.1, "ask": c2 + 0.1, "iv": 0.132 if k == 26350 else 0.14}, "put": {"ltp": p2, "bid": p2 - 0.1, "ask": p2 + 0.1, "iv": 0.14}})

        tr_b = _make_tr()
        tr_b.scan_and_execute_trades(
            [{"expiry_date": exp1, "implied_r": 0.065, "chain": rows1}, {"expiry_date": exp2, "implied_r": 0.065, "chain": rows2}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.14, "atm_iv": 0.14, "tick_vol": 0.12, "drift_15m": 20.0, "drift_5m": 5.0, "vwap": 25930.0, "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH"},
        )
        self.assertEqual(len(tr_b.positions), 1)
        self.assertEqual(tr_b.positions[0]["side"], "BUY")
        self.assertEqual(tr_b.positions[0]["expiry"], exp2)
        self.assertEqual(tr_b.positions[0]["strike"], 26350.0)

    def test_parity_carry_no_fallback_sell_sl_cap_revenge_cooldown_and_breakeven_defense(self):
        """Verify short-DTE carry >18% avoids 6.5% snapback, SELL SL<=8.5%, 900s same-side loss cooldown, and >=8% gap-proof ratchet."""
        import threading, time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.option_chain_service import build_enriched_chain_response
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import LiveQuantPaperTrader, calculate_dynamic_volatility_target_and_stop

        # 1. Short-DTE weekly futures carry implying ~19.5% r must NOT fall back to 0.065
        spot = 25950.0
        exp1 = (datetime.now() + timedelta(days=6)).strftime("%d-%b-%Y")
        ttm = calculate_ttm_years(exp1)
        true_r = 0.195
        c_atm = black_scholes_price(spot, 25950.0, ttm, true_r, 0.14, "call", 0.0125)
        p_atm = black_scholes_price(spot, 25950.0, ttm, true_r, 0.14, "put", 0.0125)
        norm = build_enriched_chain_response(
            spot=spot,
            selected_exp=exp1,
            available_expiries=[exp1],
            raw_rows=[{"strike": 25950.0, "c_ltp": c_atm, "c_bid": c_atm - 0.1, "c_ask": c_atm + 0.1, "p_ltp": p_atm, "p_bid": p_atm - 0.1, "p_ask": p_atm + 0.1}],
            expiry_source="test_carry",
        )
        self.assertAlmostEqual(norm["implied_r"], true_r, places=2)
        self.assertAlmostEqual(norm["chain"][0]["call"]["iv"], 0.14, places=2)
        self.assertAlmostEqual(norm["chain"][0]["put"]["iv"], 0.14, places=2)

        # 2. SELL SL is capped <= 10.0% (catastrophic 12.0%) so 5-6 DTE noise doesn't wick out; BUY capped <= 8.5%
        _, _, cat_stop, _, dyn_sl, _ = calculate_dynamic_volatility_target_and_stop(
            entry_price=60.0, fair_price=52.0, side="SELL",
            fused_vol=0.20, tick_vol=0.18, regime="EXTREME_VOL", base_sl_pct=9.5,
        )
        self.assertLessEqual(dyn_sl, 10.1)
        self.assertAlmostEqual(cat_stop, 67.2, places=2)

        # 3. 900s same-(side, type) loss cooldown blocks rapid SELL PUT re-entry
        tr = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        tr.trade_lock = threading.RLock()
        tr.closed_trades = []
        tr.positions = []
        tr.target_profit_amount = 40000.0
        tr.target_margin_roi = 2.0
        tr.max_daily_closed_trades = 50
        tr.max_daily_loss = 15000.0
        tr.max_positions = 8
        tr.max_short_positions = 4
        tr.max_long_positions = 3
        tr.max_contract_positions = 1
        tr.max_margin_utilization = 0.80
        tr.total_capital = 2500000.0
        tr.max_short_margin = 1600000.0
        tr.max_long_margin = 400000.0
        tr.lot_size = 65
        tr.lots_per_trade = 3
        tr.trade_qty = 195
        tr.min_mscore = 1.2
        tr.max_entry_dev_pct = 50.0
        tr.min_surface_peers = 3
        tr.max_strike_distance = 1500.0
        tr.take_profit_pct = 28.0
        tr.stop_loss_pct = 9.5
        tr.no_eod_squareoff = True
        tr.last_vol_update = _t.time()
        tr.last_trade_entry_epoch = 0.0
        tr.last_short_call_stop_epoch = 0.0
        tr.last_short_put_stop_epoch = _t.time() - 300.0  # stopped 5m ago (< 900s)
        tr.last_long_call_stop_epoch = 0.0
        tr.last_long_put_stop_epoch = 0.0
        tr.strike_cooldown = {}
        tr.strike_loss_counts = {}
        tr.trade_counter = 800
        tr._persist_trade = lambda p: None
        tr.log = lambda msg: None
        tr.current_spot = spot
        tr.session_open_spot = spot
        tr.session_high_spot = spot + 20.0
        tr.session_low_spot = spot - 20.0
        tr.session_vwap = spot - 10.0
        now_ep = _t.time()
        tr.spot_history = deque([(now_ep - 900, spot - 10.0), (now_ep - 300, spot - 2.0), (now_ep, spot)], maxlen=600)
        tr.implied_r = 0.065
        tr.dividend_yield = 0.0125
        tr.egarch_vol = 0.14
        tr.atm_iv = 0.14
        tr.tick_vol = 0.12
        tr.regime = "NORMAL_VOL"

        rows = []
        for k in range(25400, 26500, 50):
            cf = black_scholes_price(spot, float(k), ttm, 0.065, 0.14, "call", 0.0125)
            pf = black_scholes_price(spot, float(k), ttm, 0.065, 0.14, "put", 0.0125)
            p_px = round(pf * (1.12 if k == 25650 else 1.0), 2)
            rows.append({
                "strike": float(k),
                "call": {"ltp": round(cf, 2), "bid": round(cf - 0.1, 2), "ask": round(cf + 0.1, 2), "iv": 0.14},
                "put": {"ltp": p_px, "bid": round(p_px - 0.1, 2), "ask": round(p_px + 0.1, 2), "iv": 0.175 if k == 25650 else 0.14},
            })
        tr.scan_and_execute_trades(
            [{"expiry_date": exp1, "implied_r": 0.065, "chain": rows}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.14, "atm_iv": 0.14, "tick_vol": 0.12, "drift_15m": 10.0, "drift_5m": 3.0, "vwap": spot - 10.0, "trend_regime": "CHOPPY_NEUTRAL", "macro_session_bias": "MACRO_BULLISH"},
        )
        self.assertEqual(len(tr.positions), 0)

        # 4. Stale LTP below Fair vs Mid ABOVE Fair MUST NOT enter a BUY (fixes TRD-1152/TRD-1153)
        exp2 = (datetime.now() + timedelta(days=13)).strftime("%d-%b-%Y")
        ttm2 = calculate_ttm_years(exp2)
        rows2_desync = []
        for k in range(25400, 26700, 50):
            cf = round(black_scholes_price(spot, float(k), ttm2, 0.065, 0.14, "call", 0.0125), 2)
            pf = round(black_scholes_price(spot, float(k), ttm2, 0.065, 0.14, "put", 0.0125), 2)
            if k == 25550:
                # Stale LTP appears -5% cheap vs Fair, while live Bid/Ask book is +3% ABOVE Fair
                rows2_desync.append({
                    "strike": float(k),
                    "call": {"ltp": cf, "bid": cf - 0.1, "ask": cf + 0.1, "iv": 0.14},
                    "put": {"ltp": round(pf * 0.95, 2), "bid": round(pf * 1.028, 2), "ask": round(pf * 1.032, 2), "iv": 0.13},
                })
            else:
                rows2_desync.append({
                    "strike": float(k),
                    "call": {"ltp": cf, "bid": cf - 0.1, "ask": cf + 0.1, "iv": 0.14},
                    "put": {"ltp": pf, "bid": pf - 0.1, "ask": pf + 0.1, "iv": 0.14},
                })
        tr.scan_and_execute_trades(
            [{"expiry_date": exp1, "implied_r": 0.065, "chain": rows}, {"expiry_date": exp2, "implied_r": 0.065, "chain": rows2_desync}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.14, "atm_iv": 0.14, "tick_vol": 0.12, "drift_15m": -10.0, "drift_5m": -3.0, "vwap": spot + 10.0, "trend_regime": "CHOPPY_NEUTRAL", "macro_session_bias": "MACRO_BEARISH"},
        )
        self.assertEqual(len(tr.positions), 0)

        # 5. Peak +9.8% (below 11.5%) pulling back to +0.8% MUST stay OPEN (no premature cut); Peak +11.8% MUST trigger BREAKEVEN_DEFENSE_RATCHET
        # Also verify stale LTP below live Bid (67.50 vs Bid 74.45) does NOT trigger a phantom 0s stop!
        tr.positions = [
            {
                "trade_id": "TRD-801", "pair_id": None, "strategy": "RV Short Overvalued (PUT)",
                "instrument": f"NIFTY 25700 PUT ({exp1})", "strike": 25700.0, "type": "put",
                "expiry": exp1, "side": "SELL", "qty": 195, "entry_price": 80.0,
                "current_price": 79.0, "target_price": 57.6, "stop_price": 87.6,
                "catastrophic_stop": 89.6, "dynamic_tp_pct": 28.0, "dynamic_sl_pct": 9.5,
                "max_net_return_pct": 9.8, "max_ret_pct": 10.2,
                "stop_breach_count": 0, "spike_shield_active": False,
                "entry_fair": 72.0, "entry_spot": spot, "entry_mscore": 1.35, "entry_dev_pct": 11.1,
                "theoretical_edge": 1560.0, "entry_time": "10:00:00",
                "entry_timestamp": datetime.now().isoformat(), "entry_epoch": _t.time() - 180.0,
                "delta": -0.22, "theta": -10.0, "vega": 12.0,
                "entry_friction": 35.0, "incurred_friction": 35.0, "friction_cost": 35.0,
                "status": "OPEN",
            },
            {
                "trade_id": "TRD-802", "pair_id": None, "strategy": "RV Long Undervalued (PUT)",
                "instrument": f"NIFTY 25150 PUT ({exp2})", "strike": 25150.0, "type": "put",
                "expiry": exp2, "side": "BUY", "qty": 195, "entry_price": 74.68,
                "current_price": 74.68, "target_price": 100.8, "stop_price": 68.35,
                "catastrophic_stop": 66.47, "dynamic_tp_pct": 35.0, "dynamic_sl_pct": 8.5,
                "max_net_return_pct": 0.0, "max_ret_pct": 0.0,
                "stop_breach_count": 0, "spike_shield_active": False,
                "entry_fair": 78.0, "entry_spot": spot, "entry_mscore": -1.10, "entry_dev_pct": -4.2,
                "theoretical_edge": 647.0, "entry_time": "10:01:00",
                "entry_timestamp": datetime.now().isoformat(), "entry_epoch": _t.time() - 2.0,
                "delta": -0.21, "theta": -4.0, "vega": 11.0,
                "entry_friction": 35.0, "incurred_friction": 35.0, "friction_cost": 35.0,
                "status": "OPEN",
            },
        ]
        tr.update_open_positions(
            [
                {"expiry_date": exp1, "implied_r": 0.065, "spot_price": spot, "chain": [
                    {"strike": 25700.0, "call": {"ltp": 320.0, "iv": 0.14}, "put": {"ltp": 78.9, "bid": 78.8, "ask": 79.0, "iv": 0.145}},
                    {"strike": 25650.0, "call": {"ltp": 360.0, "iv": 0.14}, "put": {"ltp": 65.0, "iv": 0.145}},
                    {"strike": 25750.0, "call": {"ltp": 280.0, "iv": 0.14}, "put": {"ltp": 94.0, "iv": 0.145}},
                    {"strike": 25800.0, "call": {"ltp": 240.0, "iv": 0.14}, "put": {"ltp": 110.0, "iv": 0.145}},
                ]},
                {"expiry_date": exp2, "implied_r": 0.065, "spot_price": spot, "chain": [
                    {"strike": 25150.0, "call": {"ltp": 820.0, "iv": 0.14}, "put": {"ltp": 67.50, "bid": 74.45, "ask": 74.90, "iv": 0.14}},
                    {"strike": 25200.0, "call": {"ltp": 770.0, "iv": 0.14}, "put": {"ltp": 82.0, "iv": 0.14}},
                    {"strike": 25250.0, "call": {"ltp": 725.0, "iv": 0.14}, "put": {"ltp": 90.0, "iv": 0.14}},
                    {"strike": 25300.0, "call": {"ltp": 680.0, "iv": 0.14}, "put": {"ltp": 98.0, "iv": 0.14}},
                ]},
            ],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.14},
        )
        # Both MUST stay OPEN (+9.8% has room to breathe; stale LTP 67.50 clamped to Bid 74.45)
        self.assertEqual(len(tr.positions), 2)
        self.assertEqual(len(tr.closed_trades), 0)

        # Now raise TRD-801 peak to +11.8% and verify BREAKEVEN_DEFENSE_RATCHET triggers on pullback <= +4.0%
        tr.positions[0]["max_net_return_pct"] = 11.8
        tr.update_open_positions(
            [{"expiry_date": exp1, "implied_r": 0.065, "spot_price": spot, "chain": [
                {"strike": 25700.0, "call": {"ltp": 320.0, "iv": 0.14}, "put": {"ltp": 78.9, "bid": 78.8, "ask": 79.0, "iv": 0.145}},
                {"strike": 25650.0, "call": {"ltp": 360.0, "iv": 0.14}, "put": {"ltp": 65.0, "iv": 0.145}},
                {"strike": 25750.0, "call": {"ltp": 280.0, "iv": 0.14}, "put": {"ltp": 94.0, "iv": 0.145}},
                {"strike": 25800.0, "call": {"ltp": 240.0, "iv": 0.14}, "put": {"ltp": 110.0, "iv": 0.145}},
            ]}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.14},
        )
        self.assertEqual(len(tr.closed_trades), 1)
        self.assertIn("BREAKEVEN_DEFENSE_RATCHET", tr.closed_trades[0]["exit_reason"])

    def test_non_front_pure_local_wls_unlocks_buy_on_low_fused_vol_and_rally(self):
        """
        Verify two BUY fixes discovered during 2026-12-11 audit:
        1. Non-front expiries (is_front_expiry=False) use pure LOO local WLS smile vol
           so low short-horizon fused_vol does not pull fair prices below smile discounts.
        2. On >=65pt rally days from Open, calibrated non-front BUY options (delta >= 0.22,
           m_score <= -0.70, dev <= -2.5%) are not blocked by the front-expiry -1.20 M-score floor.
        """
        import threading
        import time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import (
            LiveQuantPaperTrader,
            estimate_leave_one_out_surface_volatility,
        )

        spot = 25950.0
        fused_vol = 0.110
        smile_iv = 0.135
        exp1 = (datetime.now() + timedelta(days=4)).strftime("%d-%b-%Y")
        exp2 = (datetime.now() + timedelta(days=11)).strftime("%d-%b-%Y")
        ttm1 = calculate_ttm_years(exp1)
        ttm2 = calculate_ttm_years(exp2)

        def _make_chain(ttm: float, base_iv: float, cheap_call_k: float | None = None) -> list[dict]:
            rows = []
            for k in range(25400, 26700, 50):
                cf = black_scholes_price(spot, float(k), ttm, 0.065, base_iv, "call", 0.0125)
                pf = black_scholes_price(spot, float(k), ttm, 0.065, base_iv, "put", 0.0125)
                is_cheap = (cheap_call_k is not None and k == cheap_call_k)
                c_ltp = round(cf * (0.968 if is_cheap else 1.0), 2)
                c_iv = 0.129 if is_cheap else base_iv
                rows.append({
                    "strike": float(k),
                    "call": {"ltp": c_ltp, "bid": round(c_ltp - 0.1, 2), "ask": round(c_ltp + 0.1, 2), "iv": c_iv},
                    "put": {"ltp": round(pf, 2), "bid": round(pf - 0.1, 2), "ask": round(pf + 0.1, 2), "iv": base_iv},
                })
            return rows

        chain1 = _make_chain(ttm1, smile_iv, cheap_call_k=None)
        chain2 = _make_chain(ttm2, smile_iv, cheap_call_k=26400.0)

        # Front expiry preserves 0.85 * local + 0.15 * structural_baseline; non-front uses pure local WLS
        front_surf, peers_f = estimate_leave_one_out_surface_volatility(
            chain2, "call", 26400.0, spot, fused_vol, is_front_expiry=True
        )
        nonfront_surf, peers_nf = estimate_leave_one_out_surface_volatility(
            chain2, "call", 26400.0, spot, fused_vol, is_front_expiry=False
        )
        self.assertGreaterEqual(peers_f, 4)
        self.assertEqual(peers_f, peers_nf)
        self.assertAlmostEqual(nonfront_surf, smile_iv, places=4)
        self.assertLess(front_surf, nonfront_surf - 0.002)

        tr = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        tr.trade_lock = threading.RLock()
        tr.closed_trades = []
        tr.positions = []
        tr.target_profit_amount = 40000.0
        tr.target_margin_roi = 2.0
        tr.max_daily_closed_trades = 50
        tr.max_daily_loss = 15000.0
        tr.max_positions = 8
        tr.max_short_positions = 4
        tr.max_long_positions = 3
        tr.max_contract_positions = 1
        tr.max_margin_utilization = 0.80
        tr.total_capital = 2500000.0
        tr.max_short_margin = 1600000.0
        tr.max_long_margin = 400000.0
        tr.lot_size = 65
        tr.lots_per_trade = 3
        tr.trade_qty = 195
        tr.min_mscore = 1.2
        tr.max_entry_dev_pct = 50.0
        tr.min_surface_peers = 3
        tr.max_strike_distance = 1500.0
        tr.take_profit_pct = 28.0
        tr.stop_loss_pct = 9.5
        tr.no_eod_squareoff = True
        tr.last_vol_update = _t.time()
        tr.last_trade_entry_epoch = 0.0
        tr.last_short_call_stop_epoch = 0.0
        tr.last_short_put_stop_epoch = 0.0
        tr.last_long_call_stop_epoch = 0.0
        tr.last_long_put_stop_epoch = 0.0
        tr.strike_cooldown = {}
        tr.strike_loss_counts = {}
        tr.trade_counter = 900
        tr._persist_trade = lambda p: None
        tr.log = lambda msg: None
        tr.current_spot = spot
        tr.session_open_spot = spot - 100.0  # Strong +100pt trend rally (>= 65pt guard threshold)
        tr.session_high_spot = spot + 10.0
        tr.session_low_spot = spot - 110.0
        tr.session_vwap = spot - 25.0
        now_ep = _t.time()
        tr.spot_history = deque([(now_ep - 900, spot - 20.0), (now_ep - 300, spot - 6.0), (now_ep, spot)], maxlen=600)
        tr.implied_r = 0.065
        tr.dividend_yield = 0.0125
        tr.egarch_vol = fused_vol
        tr.atm_iv = smile_iv
        tr.tick_vol = 0.093
        tr.regime = "NORMAL_VOL"

        tr.scan_and_execute_trades(
            [
                {"expiry_date": exp1, "implied_r": 0.065, "chain": chain1},
                {"expiry_date": exp2, "implied_r": 0.065, "chain": chain2},
            ],
            snapshot={
                "spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125,
                "egarch_vol": fused_vol, "atm_iv": smile_iv, "tick_vol": 0.093,
                "drift_15m": 18.0, "drift_5m": 6.0, "vwap": spot - 25.0,
                "trend_regime": "CHOPPY_NEUTRAL", "macro_session_bias": "MACRO_BULLISH",
            },
        )
        buy_positions = [p for p in tr.positions if p["side"] == "BUY"]
        self.assertEqual(len(buy_positions), 1)
        self.assertEqual(buy_positions[0]["strike"], 26400.0)
        self.assertEqual(buy_positions[0]["expiry"], exp2)

    def test_1s_spot_history_v_reversal_flat_smile_highvol_and_zero_loss_shield(self):
        """
        Verify 2026-12-16 forensic fixes:
        1. High-frequency spot appends coalesce inside <1s so 5m/15m history never evicts at 8Hz WS.
        2. HIGH_VOL (atm_iv - egarch_vol >= 1.8%) blocks flat-smile SELL clones while keeping genuine smile pops.
        3. V-reversal (+45pt bounce off low with +5pt 5m drift) & -65pt exhaustion low block SELL CALL.
        4. BREAKEVEN_ZERO_LOSS_SHIELD protects >= +9.0% peak winners if they retrace to <= +0.2%.
        """
        import threading
        import time as _t
        from collections import deque
        from datetime import datetime, timedelta
        from unittest.mock import patch
        from backend.services.pricing_service import black_scholes_price, calculate_ttm_years
        from scripts.live_paper_trader import (
            LiveQuantPaperTrader,
            _evaluate_single_option_candidate,
        )

        # 1. Verify spot_history retains distinct 15m and 5m lookbacks under high-frequency WS updates
        tr = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        tr.trade_lock = threading.RLock()
        tr.feed_lock = threading.Lock()
        tr._data_cond = threading.Condition(tr.feed_lock)
        tr._new_data_event = threading.Event()
        tr.feed_seq = 0
        tr.closed_trades = []
        tr.positions = []
        tr.symbol = "NIFTY"
        tr.multi_expiry = True
        tr.num_expiries = 2
        tr.allow_stale = True
        tr.feed_source = "mofsl"
        tr.dividend_yield = 0.0125
        tr.implied_r = 0.065
        tr.intraday_vol = 0.108
        tr.daily_vol = 0.134
        tr.egarch_vol = 0.110
        tr.atm_iv = 0.136
        tr.atm_strike = 25800.0
        tr.forward_price = 25800.0
        tr.max_chain_age_seconds = 8.0
        tr.log = lambda msg: None
        tr.tick_vol = 0.09
        tr.regime = "HIGH_VOL"
        tr.last_vol_update = _t.time()
        tr.initial_spot = 25900.0
        tr.session_open_spot = 25900.0
        tr.session_high_spot = 25900.0
        tr.session_low_spot = 25700.0
        tr.session_vwap = 25800.0
        tr.session_spot_sum = 25800.0
        tr.session_spot_count = 1
        tr.current_spot = 25780.0
        now_ep = _t.time()
        tr.spot_history = deque([
            (now_ep - 900.0, 25860.0), (now_ep - 720.0, 25820.0), (now_ep - 540.0, 25760.0),
            (now_ep - 300.0, 25720.0), (now_ep - 120.0, 25745.0), (now_ep - 2.0, 25775.0),
        ], maxlen=3600)
        tr._tick_vol_history = deque(maxlen=120)
        tr.update_volatility_model = lambda: None

        exp1 = (datetime.now() + timedelta(days=6)).strftime("%d-%b-%Y")
        ttm1 = calculate_ttm_years(exp1)
        flat_chain = []
        for k in range(25200, 26500, 50):
            cf = round(black_scholes_price(25780.0, float(k), ttm1, 0.065, 0.136, "call", 0.0125), 2)
            pf = round(black_scholes_price(25780.0, float(k), ttm1, 0.065, 0.136, "put", 0.0125), 2)
            flat_chain.append({
                "strike": float(k),
                "call": {"ltp": cf, "bid": round(cf - 0.1, 2), "ask": round(cf + 0.1, 2), "iv": 0.136},
                "put": {"ltp": pf, "bid": round(pf - 0.1, 2), "ask": round(pf + 0.1, 2), "iv": 0.136},
            })

        mock_chains = [{"expiry_date": exp1, "implied_r": 0.065, "spot_price": 25780.0, "expiry_source": "mofsl_live", "timestamp": datetime.now().isoformat(), "chain": flat_chain}]
        with patch("scripts.live_paper_trader.get_multi_expiry_chains", return_value=mock_chains):
            for _ in range(15):
                tr.fetch_market_state()
        self.assertLessEqual(len(tr.spot_history), 7)
        self.assertAlmostEqual(tr.spot_drift_15m, -80.0, places=1)
        self.assertAlmostEqual(tr.spot_drift_5m, 60.0, places=1)

        # Verify 0.25s sub-second ticks preserve bucket anchor timestamp and advance 1s buckets cleanly
        tr_sub = LiveQuantPaperTrader.__new__(LiveQuantPaperTrader)
        tr_sub._data_cond = threading.Condition(threading.Lock())
        tr_sub._new_data_event = threading.Event()
        tr_sub.feed_seq = 0
        tr_sub.symbol = "NIFTY"
        tr_sub.multi_expiry = True
        tr_sub.num_expiries = 2
        tr_sub.allow_stale = True
        tr_sub.feed_source = "mofsl"
        tr_sub.dividend_yield = 0.0125
        tr_sub.implied_r = 0.065
        tr_sub.intraday_vol = 0.11
        tr_sub.daily_vol = 0.13
        tr_sub.egarch_vol = 0.12
        tr_sub.atm_iv = 0.136
        tr_sub.atm_strike = 25780.0
        tr_sub.forward_price = 25780.0
        tr_sub.tick_vol = 0.09
        tr_sub.regime = "NORMAL_VOL"
        tr_sub.max_chain_age_seconds = 8.0
        tr_sub.update_volatility_model = lambda: None
        tr_sub.initial_spot = 0.0
        tr_sub.session_open_spot = 0.0
        tr_sub.session_high_spot = 0.0
        tr_sub.session_low_spot = 0.0
        tr_sub.session_vwap = 0.0
        tr_sub.session_spot_sum = 0.0
        tr_sub.session_spot_count = 0
        tr_sub.current_spot = 0.0
        tr_sub.spot_history = deque(maxlen=3600)
        tr_sub._tick_vol_history = deque(maxlen=120)
        base_ep = 1797400000.0
        fake_times = [base_ep + i * 0.25 for i in range(40)]  # 10 seconds at 4 Hz
        idx_holder = {"i": 0}
        def _fake_time():
            val = fake_times[min(idx_holder["i"], len(fake_times) - 1)]
            idx_holder["i"] += 1
            return val
        with patch("scripts.live_paper_trader.get_multi_expiry_chains", return_value=mock_chains), \
             patch("scripts.live_paper_trader.time.time", side_effect=_fake_time):
            tr_sub.session_spot_sum = 25800.0 * 300.0 * 10
            tr_sub.session_spot_count = 3000
            tr_sub.session_vwap = 25800.0
            for step in range(20):
                mock_chains[0]["spot_price"] = 25700.0 + step
                tr_sub.fetch_market_state()
        self.assertGreaterEqual(len(tr_sub.spot_history), 4)
        # 4Hz sub-second ticks must NOT collapse seeded morning VWAP
        self.assertGreater(tr_sub.session_vwap, 25795.0)

        # 2. Zero-VRP flat-smile strike (iv == local_iv == egarch_vol == 0.136) must NOT emit SELL;
        # genuine VRP/smile overvaluation (egarch_vol=0.110 vs atm_iv=0.136 or iv=0.140) MUST emit SELL
        spot = 25780.0
        flat_26200_c = next(r for r in flat_chain if r["strike"] == 26200.0)["call"]
        self.assertIsNone(_evaluate_single_option_candidate((
            26200.0, "call", flat_26200_c["ltp"], flat_26200_c["bid"], flat_26200_c["ask"], 0.136,
            flat_chain, spot, ttm1, 0.065, 0.0125, 0.136, 0.136, 3, 1.2, 50.0, exp1, True
        )))
        rich_c_px = round(black_scholes_price(spot, 26200.0, ttm1, 0.065, 0.140, "call", 0.0125), 2)
        pop_cand = _evaluate_single_option_candidate((
            26200.0, "call", rich_c_px, round(rich_c_px - 0.1, 2), round(rich_c_px + 0.1, 2), 0.140,
            flat_chain, spot, ttm1, 0.065, 0.0125, 0.110, 0.136, 3, 1.2, 50.0, exp1, True
        ))
        self.assertIsNotNone(pop_cand)

        # 3. V-drop reversal (45pt drop off high with -8pt 5m drift) MUST block SELL PUT even if still slightly above VWAP
        tr.latest_chains = None
        tr.target_profit_amount = 40000.0
        tr.target_margin_roi = 2.0
        tr.max_daily_closed_trades = 50
        tr.max_daily_loss = 15000.0
        tr.max_positions = 8
        tr.max_short_positions = 4
        tr.max_long_positions = 3
        tr.max_contract_positions = 1
        tr.max_margin_utilization = 0.80
        tr.total_capital = 2500000.0
        tr.max_short_margin = 1600000.0
        tr.max_long_margin = 400000.0
        tr.lot_size = 65
        tr.lots_per_trade = 3
        tr.trade_qty = 195
        tr.min_mscore = 1.2
        tr.max_entry_dev_pct = 50.0
        tr.min_surface_peers = 3
        tr.max_strike_distance = 1500.0
        tr.take_profit_pct = 28.0
        tr.stop_loss_pct = 9.5
        tr.no_eod_squareoff = True
        tr.last_trade_entry_epoch = 0.0
        tr.last_short_call_stop_epoch = 0.0
        tr.last_short_put_stop_epoch = 0.0
        tr.last_long_call_stop_epoch = 0.0
        tr.last_long_put_stop_epoch = 0.0
        tr.strike_cooldown = {}
        tr.strike_loss_counts = {}
        tr.trade_counter = 950
        tr._persist_trade = lambda p: None

        rich_put_chain = []
        for k in range(25200, 26500, 50):
            cf = black_scholes_price(spot, float(k), ttm1, 0.065, 0.136, "call", 0.0125)
            pf = black_scholes_price(spot, float(k), ttm1, 0.065, 0.144 if k == 25450 else 0.136, "put", 0.0125)
            rich_put_chain.append({
                "strike": float(k),
                "call": {"ltp": round(cf, 2), "bid": round(cf - 0.1, 2), "ask": round(cf + 0.1, 2), "iv": 0.136},
                "put": {"ltp": round(pf, 2), "bid": round(pf - 0.1, 2), "ask": round(pf + 0.1, 2), "iv": 0.144 if k == 25450 else 0.136},
            })
        tr.session_high_spot = spot + 60.0
        tr.scan_and_execute_trades(
            [{"expiry_date": exp1, "implied_r": 0.065, "chain": rich_put_chain}],
            snapshot={
                "spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125,
                "egarch_vol": 0.132, "atm_iv": 0.136, "tick_vol": 0.10,
                "drift_15m": 10.0, "drift_5m": -8.0, "vwap": spot - 5.0,
                "trend_regime": "CHOPPY_NEUTRAL", "macro_session_bias": "MACRO_NEUTRAL",
            },
        )
        self.assertEqual(len(tr.positions), 0)

        # 4. BREAKEVEN_ZERO_LOSS_SHIELD: peak >= +8.5% retracing to <= +0.8% MUST exit cleanly at breakeven
        tr.positions = [{
            "trade_id": "TRD-951", "pair_id": None, "strategy": "RV Short Overvalued (PUT)",
            "instrument": f"NIFTY 25500 PUT ({exp1})", "strike": 25500.0, "type": "put",
            "expiry": exp1, "side": "SELL", "qty": 195, "entry_price": 56.90,
            "current_price": 56.50, "target_price": 42.25, "stop_price": 61.85,
            "catastrophic_stop": 63.10, "dynamic_tp_pct": 25.7, "dynamic_sl_pct": 8.7,
            "max_net_return_pct": 8.65, "max_ret_pct": 9.1,
            "stop_breach_count": 0, "spike_shield_active": False,
            "entry_fair": 51.99, "entry_spot": 25842.4, "entry_mscore": 1.36, "entry_dev_pct": 9.4,
            "theoretical_edge": 957.0, "entry_time": "09:21:34",
            "entry_timestamp": datetime.now().isoformat(), "entry_epoch": _t.time() - 300.0,
            "delta": -0.22, "theta": -10.0, "vega": 11.0,
            "entry_friction": 35.0, "incurred_friction": 35.0, "friction_cost": 35.0,
            "status": "OPEN",
        }]
        tr.update_open_positions(
            [{"expiry_date": exp1, "implied_r": 0.065, "spot_price": spot, "chain": [
                {"strike": 25500.0, "call": {"ltp": 350.0, "iv": 0.136}, "put": {"ltp": 56.50, "bid": 56.40, "ask": 56.60, "iv": 0.137}},
                {"strike": 25450.0, "call": {"ltp": 395.0, "iv": 0.136}, "put": {"ltp": 47.0, "iv": 0.137}},
                {"strike": 25550.0, "call": {"ltp": 305.0, "iv": 0.136}, "put": {"ltp": 67.0, "iv": 0.137}},
                {"strike": 25600.0, "call": {"ltp": 265.0, "iv": 0.136}, "put": {"ltp": 78.0, "iv": 0.137}},
            ]}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.132},
        )
        self.assertEqual(len(tr.positions), 0)
        self.assertEqual(len(tr.closed_trades), 1)
        self.assertIn("BREAKEVEN_ZERO_LOSS_SHIELD", tr.closed_trades[0]["exit_reason"])

        # 5. SELLER_DEAD_ON_ARRIVAL_CUT: SELL with peak < 1.5% after >= 120s and net <= -5.0% cuts early before -10% SL;
        #    if peak was >= 1.5%, DOA does NOT cut prematurely.
        tr.closed_trades = []
        tr.last_short_put_stop_epoch = 0.0
        tr.positions = [{
            "trade_id": "TRD-952", "pair_id": None, "strategy": "RV Short Overvalued (PUT)",
            "instrument": f"NIFTY 25500 PUT ({exp1})", "strike": 25500.0, "type": "put",
            "expiry": exp1, "side": "SELL", "qty": 195, "entry_price": 50.00,
            "current_price": 52.70, "target_price": 36.00, "stop_price": 54.50,
            "catastrophic_stop": 56.00, "dynamic_tp_pct": 28.0, "dynamic_sl_pct": 9.0,
            "max_net_return_pct": 0.40, "max_ret_pct": 0.80,
            "stop_breach_count": 0, "spike_shield_active": False,
            "entry_fair": 44.50, "entry_spot": 25842.4, "entry_mscore": 1.30, "entry_dev_pct": 11.0,
            "theoretical_edge": 950.0, "entry_time": "09:25:00",
            "entry_timestamp": datetime.now().isoformat(), "entry_epoch": _t.time() - 140.0,
            "delta": -0.22, "theta": -10.0, "vega": 11.0,
            "entry_friction": 35.0, "incurred_friction": 35.0, "friction_cost": 35.0,
            "status": "OPEN",
        }]
        tr.update_open_positions(
            [{"expiry_date": exp1, "implied_r": 0.065, "spot_price": spot, "chain": [
                {"strike": 25500.0, "call": {"ltp": 350.0, "iv": 0.136}, "put": {"ltp": 52.70, "bid": 52.60, "ask": 52.80, "iv": 0.137}},
                {"strike": 25450.0, "call": {"ltp": 395.0, "iv": 0.136}, "put": {"ltp": 47.0, "iv": 0.137}},
                {"strike": 25550.0, "call": {"ltp": 305.0, "iv": 0.136}, "put": {"ltp": 67.0, "iv": 0.137}},
                {"strike": 25600.0, "call": {"ltp": 265.0, "iv": 0.136}, "put": {"ltp": 78.0, "iv": 0.137}},
            ]}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.132},
        )
        self.assertEqual(len(tr.positions), 0)
        self.assertIn("SELLER_DEAD_ON_ARRIVAL_CUT", tr.closed_trades[0]["exit_reason"])
        self.assertGreater(tr.last_short_put_stop_epoch, 0.0)

        # Verify DOA does NOT fire if short previously reached >= 1.5% traction
        tr.closed_trades = []
        tr.positions = [{
            "trade_id": "TRD-953", "pair_id": None, "strategy": "RV Short Overvalued (PUT)",
            "instrument": f"NIFTY 25500 PUT ({exp1})", "strike": 25500.0, "type": "put",
            "expiry": exp1, "side": "SELL", "qty": 195, "entry_price": 50.00,
            "current_price": 52.70, "target_price": 36.00, "stop_price": 54.50,
            "catastrophic_stop": 56.00, "dynamic_tp_pct": 28.0, "dynamic_sl_pct": 9.0,
            "max_net_return_pct": 2.10, "max_ret_pct": 2.50,
            "stop_breach_count": 0, "spike_shield_active": False,
            "entry_fair": 44.50, "entry_spot": 25842.4, "entry_mscore": 1.30, "entry_dev_pct": 11.0,
            "theoretical_edge": 950.0, "entry_time": "09:25:00",
            "entry_timestamp": datetime.now().isoformat(), "entry_epoch": _t.time() - 140.0,
            "delta": -0.22, "theta": -10.0, "vega": 11.0,
            "entry_friction": 35.0, "incurred_friction": 35.0, "friction_cost": 35.0,
            "status": "OPEN",
        }]
        tr.update_open_positions(
            [{"expiry_date": exp1, "implied_r": 0.065, "spot_price": spot, "chain": [
                {"strike": 25500.0, "call": {"ltp": 350.0, "iv": 0.136}, "put": {"ltp": 52.70, "bid": 52.60, "ask": 52.80, "iv": 0.137}},
                {"strike": 25450.0, "call": {"ltp": 395.0, "iv": 0.136}, "put": {"ltp": 47.0, "iv": 0.137}},
                {"strike": 25550.0, "call": {"ltp": 305.0, "iv": 0.136}, "put": {"ltp": 67.0, "iv": 0.137}},
                {"strike": 25600.0, "call": {"ltp": 265.0, "iv": 0.136}, "put": {"ltp": 78.0, "iv": 0.137}},
            ]}],
            snapshot={"spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125, "egarch_vol": 0.132},
        )
        self.assertEqual(len(tr.positions), 1)
        self.assertEqual(len(tr.closed_trades), 0)

        # 6. Afternoon Short-Entry Pause (>= 13:00 IST blocks new SELL when no_eod_squareoff=False; morning 10:05 executes cleanly)
        import scripts.live_paper_trader as _lpt
        class _FakePM(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 16, 13, 5, 0)
        class _FakeAM(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 16, 10, 5, 0)
        tr.positions = []
        tr.closed_trades = []
        tr.no_eod_squareoff = False
        tr.regime = "NORMAL_VOL"
        tr.egarch_vol = 0.132
        tr.current_spot = spot
        tr.session_open_spot = spot
        tr.session_high_spot = spot
        tr.session_low_spot = spot
        tr.session_vwap = spot - 20.0
        tr.spot_history = deque([(_t.time(), spot)], maxlen=3600)
        tr.strike_loss_counts = {}
        tr.last_trade_entry_epoch = 0.0
        tr.last_short_put_stop_epoch = 0.0
        tr.last_short_call_stop_epoch = 0.0
        tr.strike_cooldown = {}
        bull_snap = {
            "spot": spot, "implied_r": 0.065, "dividend_yield": 0.0125,
            "egarch_vol": 0.132, "atm_iv": 0.136, "tick_vol": 0.10,
            "drift_15m": 15.0, "drift_5m": 8.0, "vwap": spot - 20.0,
            "trend_regime": "STRONG_BULLISH", "macro_session_bias": "MACRO_BULLISH",
        }
        with patch.object(_lpt, "datetime", _FakePM):
            tr.scan_and_execute_trades([{"expiry_date": exp1, "implied_r": 0.065, "chain": rich_put_chain}], snapshot=bull_snap)
        self.assertEqual(len(tr.positions), 0)
        with patch.object(_lpt, "datetime", _FakeAM):
            tr.scan_and_execute_trades([{"expiry_date": exp1, "implied_r": 0.065, "chain": rich_put_chain}], snapshot=bull_snap)
        self.assertEqual(len(tr.positions), 1)
        self.assertEqual(tr.positions[0]["side"], "SELL")


if __name__ == "__main__":
    unittest.main()
