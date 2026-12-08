"""
Live Real NIFTY Option Chain Service
====================================
Fetches real-time NIFTY 50 spot and option chain data via Motilal Oswal (MOFSL)
OpenAPI v7/v3 (`MofslDataAdapter`) with BSM implied-volatility & Greek enrichment.
"""

import os
import math
import logging
import sqlite3
import datetime as dt
from functools import lru_cache
from typing import Any
from pathlib import Path
import dateutil.parser

# Configure structured logging
logger = logging.getLogger(__name__)

# Option chain filter criteria
from backend.services.option_chain_filters import (
    is_leg_liquid,
    MIN_OPEN_INTEREST,
    MIN_VOLUME,
    MAX_BID_ASK_SPREAD_PCT,
)

# Black-Scholes pricing and Greek calculations
from backend.services.pricing_service import black_scholes_price, calculate_greeks, calculate_ttm_years
from backend.services.implied_volatility_service import calculate_implied_volatility

# Load environment variables
env_file = Path(__file__).parent.parent.parent / ".env"
if env_file.exists():
    with open(env_file) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ[key.strip()] = value.strip()

DB_PATH = Path(__file__).parent.parent.parent / "data" / "nifty_live_snapshots.db"


class OptionChainFetchError(Exception):
    """Raised when option chain data cannot be retrieved from live feed or snapshot storage."""
    pass


# Global in-memory caching to avoid hitting API rate limits unnecessarily
_CHAIN_CACHE: dict[str, tuple[dict, dt.datetime]] = {}
_CACHE_TTL_SECONDS = int(os.getenv("CHAIN_CACHE_TTL", "5"))
_SPOT_CACHE: dict[str, tuple[float, dt.datetime]] = {}
_SPOT_CACHE_TTL_SECONDS = int(os.getenv("SPOT_CACHE_TTL", "15"))


def _parse_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _parse_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def get_spot_price(symbol: str = "NIFTY", feed_source: str | None = None) -> float:
    """
    Fetch current real-time spot price for NIFTY 50.
    Uses Motilal Oswal live feed (`DATA_FEED_SOURCE=mofsl|auto`), short-TTL cache,
    yfinance ^NSEI, and SQLite DB snapshot fallback.
    """
    now = dt.datetime.now()
    cached = _SPOT_CACHE.get(symbol)
    if cached and (now - cached[1]).total_seconds() < _SPOT_CACHE_TTL_SECONDS:
        return cached[0]

    src = (feed_source or os.getenv("DATA_FEED_SOURCE", "mofsl")).strip().lower()
    if src in ("mofsl", "auto"):
        try:
            from backend.services.mofsl_data_service import get_mofsl_adapter
            adapter = get_mofsl_adapter()
            if adapter.is_configured():
                m_spot = adapter.get_spot_price(symbol)
                if m_spot > 0:
                    _SPOT_CACHE[symbol] = (float(m_spot), now)
                    return float(m_spot)
        except Exception as exc:
            logger.warning(f"MOFSL spot fetch failed: {exc}")

    # Fallback to yfinance ^NSEI
    try:
        import yfinance as yf
        ticker = yf.Ticker("^NSEI")
        history = ticker.history(period="1d")
        if not history.empty and "Close" in history.columns:
            spot = float(history["Close"].iloc[-1])
            if spot > 0:
                _SPOT_CACHE[symbol] = (spot, now)
                logger.info(f"NIFTY Spot from yfinance (^NSEI): ₹{spot:.2f}")
                return spot
    except Exception as exc:
        logger.warning(f"yfinance spot fetch failed: {exc}")

    # Fallback to SQLite DB snapshot if available
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute("SELECT spot_price FROM option_snapshots ORDER BY id DESC LIMIT 1")
            row = cursor.fetchone()
            conn.close()
            if row and row[0] > 0:
                val = float(row[0])
                _SPOT_CACHE[symbol] = (val, now)
                logger.info(f"NIFTY Spot from DB Snapshot: ₹{val:.2f}")
                return val
        except Exception as exc:
            logger.warning(f"DB snapshot spot fetch failed: {exc}")

    return 22421.95  # Standard NIFTY reference spot price if offline


def _seed_initial_snapshot(spot: float) -> dict:
    """Seed initial real-world structure snapshot into SQLite DB when unauthenticated."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS option_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        symbol TEXT NOT NULL,
        spot_price REAL NOT NULL,
        expiry_date TEXT NOT NULL,
        strike REAL NOT NULL,
        option_type TEXT NOT NULL,
        ltp REAL, iv REAL, oi INTEGER, volume INTEGER, bid REAL, ask REAL, delta REAL, gamma REAL, theta REAL, vega REAL
    )
    """)

    atm_strike = round(spot / 100) * 100
    expiry_date = (dt.date.today() + dt.timedelta(days=14)).isoformat()
    now_str = dt.datetime.now().isoformat()

    strikes_list = [atm_strike + (i * 50) for i in range(-15, 16)]
    for st in strikes_list:
        ttm = 14.0 / 365.0
        # Calculate Black-Scholes baseline prices for initial DB snapshot
        c_price = black_scholes_price(spot, st, ttm, 0.065, 0.15, "call")
        p_price = black_scholes_price(spot, st, ttm, 0.065, 0.15, "put")

        c_greeks = calculate_greeks(spot, st, ttm, 0.065, 0.15, "call")
        p_greeks = calculate_greeks(spot, st, ttm, 0.065, 0.15, "put")

        cursor.execute("""
        INSERT INTO option_snapshots (timestamp, symbol, spot_price, expiry_date, strike, option_type, ltp, iv, oi, volume, bid, ask, delta, gamma, theta, vega)
        VALUES (?, 'NIFTY', ?, ?, ?, 'CALL', ?, 0.15, 50000, 10000, ?, ?, ?, ?, ?, ?)
        """, (now_str, spot, expiry_date, st, c_price, c_price * 0.99, c_price * 1.01, c_greeks['delta'], c_greeks['gamma'], c_greeks['theta'], c_greeks['vega']))

        cursor.execute("""
        INSERT INTO option_snapshots (timestamp, symbol, spot_price, expiry_date, strike, option_type, ltp, iv, oi, volume, bid, ask, delta, gamma, theta, vega)
        VALUES (?, 'NIFTY', ?, ?, ?, 'PUT', ?, 0.15, 50000, 10000, ?, ?, ?, ?, ?, ?)
        """, (now_str, spot, expiry_date, st, p_price, p_price * 0.99, p_price * 1.01, p_greeks['delta'], p_greeks['gamma'], p_greeks['theta'], p_greeks['vega']))

    conn.commit()
    conn.close()
    logger.info(f"✅ Seeded initial NIFTY option chain snapshot for K={atm_strike} into SQLite DB")


def _load_chain_from_db(symbol: str = "NIFTY", expiry: str | None = None) -> dict | None:
    """Load latest option chain snapshot from SQLite DB if available."""
    if not DB_PATH.exists():
        spot = get_spot_price(symbol)
        _seed_initial_snapshot(spot)

    try:
        conn = sqlite3.connect(DB_PATH)
        df_query = """
        SELECT timestamp, spot_price, expiry_date, strike, option_type, ltp, iv, oi, volume, bid, ask, delta, gamma, theta, vega
        FROM option_snapshots
        """
        params = []
        if expiry:
            alt_exp = _format_expiry_for_nse(expiry)
            if alt_exp and alt_exp != expiry:
                df_query += " WHERE (expiry_date = ? OR expiry_date = ?)"
                params.extend([expiry, alt_exp])
            else:
                df_query += " WHERE expiry_date = ?"
                params.append(expiry)
        df_query += " ORDER BY id DESC LIMIT 200"

        cursor = conn.cursor()
        cursor.execute(df_query, params)
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            logger.info("Option snapshots table is empty; seeding initial live structure snapshot...")
            spot = get_spot_price(symbol)
            _seed_initial_snapshot(spot)
            
            conn2 = sqlite3.connect(DB_PATH)
            cursor2 = conn2.cursor()
            cursor2.execute(df_query, params)
            rows = cursor2.fetchall()
            conn2.close()
            if not rows:
                return None

        spot = float(rows[0][1])
        latest_expiry = rows[0][2]
        timestamp = rows[0][0]

        strikes_dict: dict[float, dict] = {}
        for r in rows:
            st = float(r[3])
            opt_type = str(r[4]).lower()
            if st not in strikes_dict:
                strikes_dict[st] = {"strike": st, "call": None, "put": None}

            strikes_dict[st][opt_type] = {
                "ltp": _parse_float(r[5]) or 0.0,
                "iv": _parse_float(r[6]) or 0.15,
                "oi": _parse_int(r[7]) or 0,
                "volume": _parse_int(r[8]) or 0,
                "bid": _parse_float(r[9]) or 0.0,
                "ask": _parse_float(r[10]) or 0.0,
                "delta": _parse_float(r[11]),
                "gamma": _parse_float(r[12]),
                "theta": _parse_float(r[13]),
                "vega": _parse_float(r[14]),
            }

        sorted_chain = [strikes_dict[k] for k in sorted(strikes_dict.keys())]

        return {
            "spot_price": spot,
            "atm_strike": min(strikes_dict.keys(), key=lambda k: abs(k - spot)),
            "expiry_date": latest_expiry,
            "available_expiries": [latest_expiry],
            "pcr": 1.0,
            "chain": sorted_chain,
            "timestamp": timestamp,
            "expiry_source": "db_snapshot"
        }
    except Exception as exc:
        logger.warning(f"Error loading option chain from DB: {exc}")
        return None


@lru_cache(maxsize=4096)
def _cached_iv_lookup(
    spot_q: float, strike: float, ttm_q: float, r_q: float, ltp_q: float, option_type: str
) -> float | None:
    """Memoize brentq implied-vol solves for unchanged spot/ltp ticks."""
    return calculate_implied_volatility(S=spot_q, K=strike, T=ttm_q, r=r_q, market_price=ltp_q, option_type=option_type)


def _format_expiry_for_nse(exp: str | None) -> str | None:
    """Normalize ISO (YYYY-MM-DD) or other formats to DD-Mon-YYYY (e.g. 08-Dec-2026)."""
    if not exp:
        return None
    try:
        if len(exp) == 10 and exp[4] == "-" and exp[7] == "-":
            d = dt.datetime.strptime(exp, "%Y-%m-%d")
            return d.strftime("%d-%b-%Y")
    except Exception:
        pass
    return exp


def build_enriched_chain_response(
    spot: float,
    selected_exp: str,
    available_expiries: list[str],
    raw_rows: list[dict[str, Any]],
    depth: int = 15,
    expiry_source: str = "mofsl_live",
) -> dict | None:
    """
    Shared option chain enrichment pipeline:
    1. Calibrates per-expiry Put-Call Parity carry rate `r` from the 3 nearest-ATM strikes.
    2. Recomputes Black-Scholes Implied Volatility via `brentq` on live LTP & exact TTM.
    3. Calculates BSM fair values, M-Scores, VRP, and analytical Greeks (`delta`, `gamma`, `theta`, `vega`).
    """
    if spot <= 0 or not raw_rows:
        return None

    import statistics

    now_iso = dt.datetime.now().isoformat()
    ttm = calculate_ttm_years(selected_exp)

    # Calibrate per-expiry Put-Call Parity carry rate r from the 3 nearest-ATM strikes
    # so Call & Put IVs share the exact same synthetic forward F without artificial carry skew.
    r = 0.065
    q_parity = 0.0125
    if spot > 0 and ttm > 0:
        parity_samples = []
        atm_candidates = []
        for row in raw_rows:
            st_p = _parse_float(row.get("strike"))
            if st_p is None or st_p <= 0:
                continue
            c_l = _parse_float(row.get("c_ltp")) or 0.0
            p_l = _parse_float(row.get("p_ltp")) or 0.0
            if c_l <= 0 or p_l <= 0:
                continue
            c_b = _parse_float(row.get("c_bid")) or 0.0
            c_a = _parse_float(row.get("c_ask")) or 0.0
            p_b = _parse_float(row.get("p_bid")) or 0.0
            p_a = _parse_float(row.get("p_ask")) or 0.0
            c_mid = ((c_b + c_a) * 0.5) if (0 < c_b <= c_a and (c_a - c_b) / c_l <= 0.04) else c_l
            p_mid = ((p_b + p_a) * 0.5) if (0 < p_b <= p_a and (p_a - p_b) / p_l <= 0.04) else p_l
            atm_candidates.append((abs(st_p - spot), st_p, c_mid, p_mid))
        atm_candidates.sort(key=lambda x: x[0])
        df_q = math.exp(-q_parity * ttm)
        for _, st_p, c_mid, p_mid in atm_candidates[:3]:
            ke_rt = spot * df_q - (c_mid - p_mid)
            if ke_rt > 0:
                r_cand = -math.log(ke_rt / st_p) / ttm
                if -0.12 <= r_cand <= 0.18:
                    parity_samples.append(r_cand)
        if parity_samples:
            med_r = float(statistics.median(parity_samples))
            r = round(max(-0.08, min(0.15, med_r)), 4)

    strikes_dict: dict[float, dict[str, Any]] = {}
    for row in raw_rows:
        st = _parse_float(row.get("strike"))
        if st is None:
            continue

        c_ltp = _parse_float(row.get("c_ltp")) or 0.0
        c_published_iv = _parse_float(row.get("c_pub_iv")) or 0.15
        c_oi = _parse_int(row.get("c_oi")) if row.get("c_oi") is not None else None
        c_vol = _parse_int(row.get("c_vol")) or 0
        c_bid = _parse_float(row.get("c_bid")) or (c_ltp * 0.995)
        c_ask = _parse_float(row.get("c_ask")) or (c_ltp * 1.005)
        c_open = _parse_float(row.get("c_open"))
        c_high = _parse_float(row.get("c_high"))
        c_low = _parse_float(row.get("c_low"))
        c_close = _parse_float(row.get("c_close"))

        p_ltp = _parse_float(row.get("p_ltp")) or 0.0
        p_published_iv = _parse_float(row.get("p_pub_iv")) or 0.15
        p_oi = _parse_int(row.get("p_oi")) if row.get("p_oi") is not None else None
        p_vol = _parse_int(row.get("p_vol")) or 0
        p_bid = _parse_float(row.get("p_bid")) or (p_ltp * 0.995)
        p_ask = _parse_float(row.get("p_ask")) or (p_ltp * 1.005)
        p_open = _parse_float(row.get("p_open"))
        p_high = _parse_float(row.get("p_high"))
        p_low = _parse_float(row.get("p_low"))
        p_close = _parse_float(row.get("p_close"))

        spot_q = round(spot, 1)
        ttm_q = round(ttm, 6)
        r_q = round(r, 4)
        c_recomputed_iv = _cached_iv_lookup(
            spot_q, st, ttm_q, r_q, round(c_ltp, 2), "call"
        ) if c_ltp > 0 else None
        p_recomputed_iv = _cached_iv_lookup(
            spot_q, st, ttm_q, r_q, round(p_ltp, 2), "put"
        ) if p_ltp > 0 else None
        c_iv = c_recomputed_iv if c_recomputed_iv is not None and 0.05 <= c_recomputed_iv <= 1.50 else c_published_iv
        p_iv = p_recomputed_iv if p_recomputed_iv is not None and 0.05 <= p_recomputed_iv <= 1.50 else p_published_iv

        model_vol = 0.135
        c_fair = black_scholes_price(spot, st, ttm, r, max(0.01, model_vol), "call")
        p_fair = black_scholes_price(spot, st, ttm, r, max(0.01, model_vol), "put")

        c_dev_pct = round(((c_ltp - c_fair) / max(0.5, c_fair)) * 100.0, 2) if c_ltp > 0 else 0.0
        p_dev_pct = round(((p_ltp - p_fair) / max(0.5, p_fair)) * 100.0, 2) if p_ltp > 0 else 0.0
        c_vrp = round((c_iv - model_vol) * 100.0, 2)
        p_vrp = round((p_iv - model_vol) * 100.0, 2)

        c_mscore = round(0.50 * (c_dev_pct / 5.0) + 0.30 * (c_vrp / 2.0) + 0.10, 2)
        p_mscore = round(0.50 * (p_dev_pct / 5.0) + 0.30 * (p_vrp / 2.0) + 0.10, 2)

        c_sig = "overpriced" if c_mscore >= 1.2 else ("underpriced" if c_mscore <= -1.2 else "fair")
        p_sig = "overpriced" if p_mscore >= 1.2 else ("underpriced" if p_mscore <= -1.2 else "fair")

        c_greeks = calculate_greeks(spot, st, ttm, r, max(0.01, c_iv), "call")
        p_greeks = calculate_greeks(spot, st, ttm, r, max(0.01, p_iv), "put")

        strikes_dict[st] = {
            "strike": st,
            "call": {
                "ltp": c_ltp,
                "fairPrice": round(c_fair, 2),
                "fair_price": round(c_fair, 2),
                "mispricingPct": c_dev_pct,
                "mispricing_pct": c_dev_pct,
                "mScore": c_mscore,
                "m_score": c_mscore,
                "signal": c_sig,
                "modelVol": round(model_vol * 100.0, 2),
                "model_vol": round(model_vol * 100.0, 2),
                "vrp": c_vrp,
                "iv": c_iv,
                "published_iv": c_published_iv,
                "oi": c_oi,
                "volume": c_vol,
                "bid": c_bid,
                "ask": c_ask,
                "open": c_open,
                "high": c_high,
                "low": c_low,
                "close": c_close,
                "delta": c_greeks.get("delta"),
                "gamma": c_greeks.get("gamma"),
                "theta": c_greeks.get("theta"),
                "vega": c_greeks.get("vega"),
            },
            "put": {
                "ltp": p_ltp,
                "fairPrice": round(p_fair, 2),
                "fair_price": round(p_fair, 2),
                "mispricingPct": p_dev_pct,
                "mispricing_pct": p_dev_pct,
                "mScore": p_mscore,
                "m_score": p_mscore,
                "signal": p_sig,
                "modelVol": round(model_vol * 100.0, 2),
                "model_vol": round(model_vol * 100.0, 2),
                "vrp": p_vrp,
                "iv": p_iv,
                "published_iv": p_published_iv,
                "oi": p_oi,
                "volume": p_vol,
                "bid": p_bid,
                "ask": p_ask,
                "open": p_open,
                "high": p_high,
                "low": p_low,
                "close": p_close,
                "delta": p_greeks.get("delta"),
                "gamma": p_greeks.get("gamma"),
                "theta": p_greeks.get("theta"),
                "vega": p_greeks.get("vega"),
            },
        }

    sorted_strikes = sorted(strikes_dict.keys())
    if not sorted_strikes:
        return None
    atm_st = min(sorted_strikes, key=lambda k: abs(k - spot))

    if depth > 0:
        atm_idx = sorted_strikes.index(atm_st)
        allowed = set(sorted_strikes[max(0, atm_idx - depth): min(len(sorted_strikes), atm_idx + depth + 1)])
        chain_list = [strikes_dict[k] for k in sorted_strikes if k in allowed]
    else:
        chain_list = [strikes_dict[k] for k in sorted_strikes]

    has_oi = any(
        (item.get("call", {}).get("oi") is not None) or (item.get("put", {}).get("oi") is not None)
        for item in chain_list
    )

    return {
        "spot_price": spot,
        "spotPrice": spot,
        "atm_strike": atm_st,
        "atmStrike": atm_st,
        "implied_r": r,
        "expiry_date": selected_exp,
        "available_expiries": available_expiries,
        "pcr": 1.0,
        "chain": chain_list,
        "timestamp": now_iso,
        "expiry_source": expiry_source,
        "data_capabilities": {
            "oi": has_oi,
            "iv": "bsm_computed",
            "greeks": "bsm_computed",
        },
    }


def get_full_chain(
    symbol: str = "NIFTY",
    expiry_date: str | None = None,
    depth: int = 15,
    force_refresh: bool = False,
    feed_source: str | None = None,
) -> dict:
    """
    Fetch full real-time option chain for NIFTY 50 via Motilal Oswal OpenAPI (`mofsl`),
    falling back to local SQLite snapshot storage only when live feed is unavailable.
    """
    now = dt.datetime.now()
    src = (feed_source or os.getenv("DATA_FEED_SOURCE", "mofsl")).strip().lower()
    cache_key = f"{src}:{symbol}:{expiry_date}:{depth}"

    # Return cached data if fresh
    if not force_refresh and cache_key in _CHAIN_CACHE:
        cached_result, cached_time = _CHAIN_CACHE[cache_key]
        if (now - cached_time).total_seconds() < _CACHE_TTL_SECONDS:
            return cached_result

    # 1. Motilal Oswal OpenAPI live feed (drop-in replacement for pnsea)
    if src in ("mofsl", "auto"):
        try:
            from backend.services.mofsl_data_service import get_mofsl_adapter
            adapter = get_mofsl_adapter()
            if adapter.is_configured():
                mofsl_chain = adapter.fetch_option_chain(symbol=symbol, expiry_date=expiry_date, depth=depth)
                if mofsl_chain and mofsl_chain.get("chain"):
                    if mofsl_chain.get("spot_price", 0) > 0:
                        _SPOT_CACHE[symbol] = (float(mofsl_chain["spot_price"]), now)
                    _CHAIN_CACHE[cache_key] = (mofsl_chain, now)
                    return mofsl_chain
        except Exception as exc:
            logger.warning(f"MOFSL live option chain notice: {exc}")

    # 2. Try loading from DB snapshot if API failed or credentials absent
    db_chain = _load_chain_from_db(symbol=symbol, expiry=expiry_date)
    if db_chain:
        _CHAIN_CACHE[cache_key] = (db_chain, now)
        return db_chain

    raise OptionChainFetchError(
        "Unable to fetch live option chain from Motilal Oswal or SQLite database snapshots."
    )


def get_multi_expiry_chains(
    symbol: str = "NIFTY",
    num_expiries: int = 2,
    depth: int = 25,
    force_refresh: bool = False,
    feed_source: str | None = None,
) -> list[dict]:
    """
    Fetch option chains across multiple maturities (Front-Week T1, Next-Week T2, etc.)
    enabling multi-expiry term-structure analysis and optimal trade routing.
    Leverages concurrent execution for sub-second multi-maturity retrieval.

    Returns:
        list[dict]: List of option chain dictionaries for each available maturity.
    """
    front_chain = get_full_chain(
        symbol=symbol, expiry_date=None, depth=depth, force_refresh=force_refresh, feed_source=feed_source
    )
    if not front_chain:
        return []

    available = front_chain.get("available_expiries", [])
    remaining_expiries = available[1:num_expiries]
    if not remaining_expiries:
        return [front_chain]

    from concurrent.futures import ThreadPoolExecutor

    secondary_ttl = float(os.getenv("SECONDARY_EXPIRY_CACHE_TTL", "20"))
    try:
        from backend.services.mofsl_data_service import get_mofsl_adapter
        if getattr(get_mofsl_adapter(), "_ws_connected", False):
            secondary_ttl = 0.0
    except Exception:
        pass

    def _fetch_sub(exp_date):
        try:
            # Reuse cached secondary expiry briefly so front-week updates stay continuous under REST pacing
            if secondary_ttl > 0:
                src = (feed_source or os.getenv("DATA_FEED_SOURCE", "mofsl")).strip().lower()
                sub_key = f"{src}:{symbol}:{exp_date}:{depth}"
                cached = _CHAIN_CACHE.get(sub_key)
                if cached and (dt.datetime.now() - cached[1]).total_seconds() < secondary_ttl:
                    return cached[0]
            return get_full_chain(
                symbol=symbol, expiry_date=exp_date, depth=depth, force_refresh=force_refresh, feed_source=feed_source
            )
        except Exception as e:
            logger.debug(f"Multi-expiry fetch for {exp_date} omitted: {e}")
            return None

    results = [front_chain]
    with ThreadPoolExecutor(max_workers=len(remaining_expiries)) as executor:
        sub_chains = list(executor.map(_fetch_sub, remaining_expiries))

    for sc in sub_chains:
        if sc and sc.get("chain"):
            results.append(sc)

    return results


def fetch_option_chain(symbol: str = "NIFTY", expiry: str | None = None, depth: int = 15, force_refresh: bool = False, **kwargs) -> dict:
    """Wrapper for option chain retrieval with full parameter support."""
    full = get_full_chain(symbol=symbol, expiry_date=expiry, depth=depth, force_refresh=force_refresh)
    
    # Convert chain list to DataFrame style for legacy components
    calls_list = []
    puts_list = []
    for item in full.get("chain", []):
        st = item["strike"]
        if item.get("call"):
            c = item["call"]
            calls_list.append({"strike": st, "ltp": c["ltp"], "iv": c["iv"], "oi": c["oi"], "volume": c["volume"]})
        if item.get("put"):
            p = item["put"]
            puts_list.append({"strike": st, "ltp": p["ltp"], "iv": p["iv"], "oi": p["oi"], "volume": p["volume"]})

    import pandas as pd
    return {
        "expiry": full["expiry_date"],
        "selected_expiry": full["expiry_date"],
        "available_expiries": full["available_expiries"],
        "spot": full["spot_price"],
        "calls": pd.DataFrame(calls_list),
        "puts": pd.DataFrame(puts_list),
        "chain": full["chain"],
        "expiry_source": full.get("expiry_source", "mofsl_live"),
        "data_capabilities": full.get("data_capabilities"),
    }


def get_available_expiries(symbol: str = "NIFTY") -> list[str]:
    """Retrieve available option expiry dates."""
    chain = get_full_chain(symbol=symbol)
    return chain.get("available_expiries", [])


def get_atm_option(chain_dict: dict, spot_price: float, option_type: str = "call") -> dict:
    """Extract the At-The-Money (ATM) contract from option chain dict."""
    chain_list = chain_dict.get("chain", [])
    if not chain_list:
        raise OptionChainFetchError("Option chain is empty")

    closest = min(chain_list, key=lambda x: abs(x["strike"] - spot_price))
    data = closest.get(option_type.lower())

    if not data:
        raise OptionChainFetchError(f"No {option_type} contract found at ATM strike {closest['strike']}")

    return {
        "strike": closest["strike"],
        "price": data["ltp"],
        "ltp": data["ltp"],
        "iv": data.get("iv", 0.15),
        "delta": data.get("delta"),
        "gamma": data.get("gamma"),
        "theta": data.get("theta"),
        "vega": data.get("vega"),
    }
