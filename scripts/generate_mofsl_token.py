#!/usr/bin/env python3
"""
scripts/generate_mofsl_token.py
================================================================================
Headless CLI helper to authenticate via Motilal Oswal OpenAPI v7 (`authdirectapi`),
cache the daily `AuthToken` (valid until 6:00 AM IST) into `token.json`, and
verify live NIFTY spot + scrip master access.
================================================================================
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.services.mofsl_data_service import MofslDataAdapter, _load_env_file  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Headless Motilal Oswal OpenAPI direct login (authdirectapi) saving AuthToken to token.json."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=PROJECT_ROOT / "token.json",
        help="Path to output token JSON file (default: ./token.json)",
    )
    parser.add_argument(
        "--totp",
        default="",
        help="32-char Base32 TOTP secret key OR 6-digit TOTP code.",
    )
    return parser.parse_args()


def main():
    _load_env_file()
    args = parse_args()
    adapter = MofslDataAdapter(token_cache_path=args.output)
    print("=== Motilal Oswal OpenAPI v7 Headless Login (token.json) ===")
    print(
        f"Env={adapter.env_name} | Endpoint={adapter.base_url}/rest/login/v7/authdirectapi | "
        f"ClientCode={adapter.client_code or '(missing)'} | "
        f"ApiKeyLen={len(adapter.api_key)} | ApiSecretLen={len(adapter.api_secret)} | "
        f"PublicIPv4={adapter._public_ip}"
    )

    if not adapter.client_code:
        adapter.client_code = input("Trading Client Code: ").strip().upper()
    if not adapter.password:
        adapter.password = getpass.getpass("Motilal Trading Password (hidden): ").strip()
    if not adapter.two_fa:
        adapter.two_fa = input("2FA (DOB DD/MM/YYYY or PAN): ").strip()

    totp_input = (args.totp or adapter.totp_secret).strip()
    if not totp_input:
        totp_input = input("Paste 32-char TOTP secret key or 6-digit TOTP: ").strip()

    adapter.login(force_refresh=True, totp_override=totp_input)
    spot = adapter.get_spot_price("NIFTY")
    cnt = adapter.load_scrip_master(underlying="NIFTY")
    print(f"✅ Headless authdirectapi login succeeded; cached token to {adapter.token_cache_path}")
    print(f"✅ Live NIFTY Spot = ₹{spot:,.2f} | Indexed NIFTY OPTIDX contracts = {cnt}")


if __name__ == "__main__":
    main()
