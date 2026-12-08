#!/usr/bin/env python3
"""
scripts/verify_mofsl_feed.py
Read-only live smoke test for Motilal Oswal OpenAPI v7/v3 market data feed.
Verifies headless `authdirectapi` -> `token.json`, NSEFO Scrip Master,
`/rest/report/v3/getindexltpdata`, `/rest/report/v3/getltpdata`, and BSM IV/Greeks enrichment.
"""

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.services.mofsl_data_service import get_mofsl_adapter
from backend.services.option_chain_service import get_multi_expiry_chains


def main():
    adapter = get_mofsl_adapter()
    if not adapter.is_configured():
        print(
            "⚠️  Please set MOFSL_CLIENT_CODE, MOFSL_API_KEY, MOFSL_API_SECRET, "
            "MOFSL_PASSWORD, MOFSL_2FA, and MOFSL_TOTP_SECRET in .env first."
        )
        sys.exit(1)

    t0 = time.perf_counter()
    adapter.ensure_authenticated()
    spot = adapter.get_spot_price("NIFTY")
    spot_ms = (time.perf_counter() - t0) * 1000.0
    print(f"✅ Token cached at: {adapter.token_cache_path} (exists={adapter.token_cache_path.exists()})")
    print(f"✅ NIFTY Spot (MOFSL v3): ₹{spot:,.2f} ({spot_ms:.0f} ms) | PublicIPv4={adapter._public_ip}")

    exp_count = adapter.load_scrip_master(underlying="NIFTY")
    expiries = adapter.get_available_expiries("NIFTY")
    print(f"✅ Scrip Master Indexed: {exp_count} NIFTY OPTIDX contracts | Expiries: {expiries[:4]}")

    t1 = time.perf_counter()
    chains = get_multi_expiry_chains(symbol="NIFTY", num_expiries=2, depth=5, force_refresh=True, feed_source="mofsl")
    chain_ms = (time.perf_counter() - t1) * 1000.0
    print(f"✅ Multi-Expiry Fetch ({len(chains)} chains) completed in {chain_ms:.0f} ms")

    for idx, ch in enumerate(chains):
        rows = ch.get("chain", [])
        atm_row = min(rows, key=lambda r: abs(r["strike"] - ch["spot_price"])) if rows else {}
        c = atm_row.get("call", {})
        p = atm_row.get("put", {})
        caps = ch.get("data_capabilities", {})
        print(
            f"   [{idx}] {ch['expiry_date']} | source={ch['expiry_source']} | r={ch['implied_r']:.4f} | "
            f"caps={caps} | ATM {atm_row.get('strike')}: "
            f"CE LTP=₹{c.get('ltp', 0):.2f} (Bid {c.get('bid', 0):.2f}/Ask {c.get('ask', 0):.2f}, "
            f"IV {c.get('iv', 0)*100:.2f}%, Δ={c.get('delta', 0):+.3f}) | "
            f"PE LTP=₹{p.get('ltp', 0):.2f} (Bid {p.get('bid', 0):.2f}/Ask {p.get('ask', 0):.2f}, "
            f"IV {p.get('iv', 0)*100:.2f}%, Δ={p.get('delta', 0):+.3f})"
        )


if __name__ == "__main__":
    main()
