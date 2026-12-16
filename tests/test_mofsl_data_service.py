"""
tests/test_mofsl_data_service.py
================================================================================
Unit tests verifying Motilal Oswal (moAPI v7/v3) headless market data adapter:
- Strictly read-only interface (zero order placement methods)
- RFC 6238 TOTP generation (stdlib hmac/hashlib/base64)
- Daily 6:00 AM IST `token.json` caching & `authdirectapi` headless login
- NSEFO Scrip Master filtering (`scripshortname`, `OPTIDX`, `issuspended != Y`) + 1980 epoch
- `/rest/report/v3/getindexltpdata` & `/rest/report/v3/getltpdata` (`clientcode: ""`, paise / 100.0)
- `is_leg_liquid` compatibility when `oi=None` and BSM IV/Greeks enrichment
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.services.mofsl_data_service import (
    IST_TZ,
    MofslDataAdapter,
    compute_token_expiry_ist,
    generate_totp,
    normalize_expiry_date,
    normalize_mofsl_price,
)
from backend.services.option_chain_filters import is_leg_liquid
from backend.services.pricing_service import black_scholes_price, calculate_ttm_years


class TestMofslDataAdapter(unittest.TestCase):
    def test_adapter_is_strictly_read_only(self):
        """Ensure MofslDataAdapter exposes zero order-placement or trade-execution methods."""
        adapter = MofslDataAdapter(access_token="tok_test")
        for forbidden in ("place_order", "PlaceOrder", "modify_order", "cancel_order"):
            self.assertFalse(hasattr(adapter, forbidden))

    def test_totp_rfc6238_and_token_6am_expiry(self):
        """Verify stdlib RFC 6238 TOTP and 6:00 AM IST daily token expiry math."""
        # RFC 6238 SHA1 test vector (20-byte ASCII '12345678901234567890') at t=59 -> 287082 (6-digit)
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.assertEqual(generate_totp(secret, digits=6, for_time=59), "287082")

        before_6am = datetime(2026, 12, 8, 5, 30, tzinfo=IST_TZ)
        self.assertEqual(
            compute_token_expiry_ist(before_6am),
            datetime(2026, 12, 8, 6, 0, 0, tzinfo=IST_TZ),
        )
        after_6am = datetime(2026, 12, 8, 9, 15, tzinfo=IST_TZ)
        self.assertEqual(
            compute_token_expiry_ist(after_6am),
            datetime(2026, 12, 9, 6, 0, 0, tzinfo=IST_TZ),
        )

    def test_price_and_expiry_normalization(self):
        """Verify NSEFO paise / 100.0 conversion and 1980-epoch / string expiry decoding."""
        with patch.dict(os.environ, {"MOFSL_PRICE_DIVISOR": "auto"}):
            self.assertEqual(normalize_mofsl_price(2574525, is_index_spot=True), 25745.25)
            self.assertEqual(normalize_mofsl_price(25745.25, is_index_spot=True), 25745.25)
            self.assertEqual(normalize_mofsl_price(8450, is_index_spot=False), 84.50)
            self.assertEqual(normalize_mofsl_price(15055, is_index_spot=False), 150.55)

        with patch.dict(os.environ, {"MOFSL_PRICE_DIVISOR": "1"}):
            self.assertEqual(normalize_mofsl_price(84.50, is_index_spot=False), 84.50)

        self.assertEqual(normalize_expiry_date("2026-12-08"), "08-Dec-2026")
        self.assertEqual(normalize_expiry_date("15DEC2026"), "15-Dec-2026")
        self.assertEqual(normalize_expiry_date("1481207400"), "08-Dec-2026")

    def test_headless_login_caches_token_json_and_reuses_until_6am(self):
        """Verify authdirectapi payload, headers, token.json caching, and expired token refresh."""
        with tempfile.TemporaryDirectory() as tmp:
            tok_path = Path(tmp) / "token.json"
            with patch.dict(os.environ, {"MOFSL_CLIENT_PUBLIC_IP": "1.2.3.4"}):
                adapter = MofslDataAdapter(
                    client_code="NTW0098",
                    api_key="APIKEY123",
                    api_secret="APISECRET456",
                    password="MYPASS",
                    two_fa="01/01/1995",
                    totp_secret="GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
                    env="PROD",
                    token_cache_path=tok_path,
                )

                mock_resp = MagicMock()
                mock_resp.status_code = 200
                mock_resp.json.return_value = {"status": "SUCCESS", "AuthToken": "AUTH_TOK_LIVE_1"}

                with patch.object(adapter, "_traced_request", return_value=mock_resp) as m_req:
                    self.assertTrue(adapter.ensure_authenticated())
                    self.assertEqual(adapter.auth_token, "AUTH_TOK_LIVE_1")
                    self.assertTrue(tok_path.exists())
                    call_kw = m_req.call_args.kwargs
                    self.assertEqual(call_kw["json_body"]["userid"], "NTW0098")
                    self.assertEqual(call_kw["json_body"]["2FA"], "01/01/1995")
                    self.assertEqual(len(call_kw["json_body"]["totp"]), 6)
                    self.assertEqual(call_kw["headers"]["apikey"], "APIKEY123")
                    self.assertEqual(call_kw["headers"]["apisecretkey"], "APISECRET456")
                    self.assertEqual(call_kw["headers"]["SourceId"], "WEB")
                    self.assertEqual(call_kw["headers"]["SourceName"], "WEB")
                    self.assertEqual(call_kw["headers"]["clientpublicip"], "1.2.3.4")
                    self.assertIn("osname", call_kw["headers"])
                    self.assertIn("installedappid", call_kw["headers"])

                # New adapter instance must reuse valid token.json without calling authdirectapi again
                with patch.dict(os.environ, {"MOFSL_CLIENT_PUBLIC_IP": "1.2.3.4"}):
                    adapter2 = MofslDataAdapter(
                        client_code="NTW0098",
                        api_key="APIKEY123",
                        api_secret="APISECRET456",
                        password="MYPASS",
                        two_fa="01/01/1995",
                        totp_secret="GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
                        env="PROD",
                        token_cache_path=tok_path,
                    )
                self.assertEqual(adapter2.auth_token, "AUTH_TOK_LIVE_1")

                # Expired token.json triggers fresh login
                rec = json.loads(tok_path.read_text(encoding="utf-8"))
                self.assertIn("expires_at", rec)
                rec["expires_at"] = (datetime.now(IST_TZ) - timedelta(minutes=5)).isoformat(timespec="seconds")
                tok_path.write_text(json.dumps(rec), encoding="utf-8")
                adapter2.auth_token = ""
                adapter2._token_expires_at = None
                with patch.object(adapter2, "_traced_request", return_value=mock_resp) as m_req2:
                    self.assertTrue(adapter2.ensure_authenticated())
                    self.assertEqual(m_req2.call_count, 1)

    def test_scrip_master_and_v3_rest_quotes_with_paise_division(self):
        """Verify NSEFO CSV filtering, v3 endpoints, empty clientcode, and paise/100.0 conversion."""
        spot = 25750.0
        exp1_dt = datetime.now() + timedelta(days=3)
        exp2_dt = datetime.now() + timedelta(days=10)
        exp1 = exp1_dt.strftime("%d-%b-%Y")
        exp2 = exp2_dt.strftime("%d-%b-%Y")
        ep1 = int((exp1_dt.replace(hour=15, minute=30, second=0, microsecond=0) - datetime(1980, 1, 1)).total_seconds())
        ep2 = int((exp2_dt.replace(hour=15, minute=30, second=0, microsecond=0) - datetime(1980, 1, 1)).total_seconds())

        lines = [
            "exchange,exchangename,scripcode,scripname,marketlot,scripshortname,issuspended,instrumentname,expirydate,strikeprice,optiontype",
            f"2,NSEFO,99001,NIFTY FUT,65,NIFTY,N,FUTIDX,{ep1},-1.000,XX",
            f"2,NSEFO,99002,BANKNIFTY CE,30,BANKNIFTY,N,OPTIDX,{ep1},54000.000,CE",
            f"2,NSEFO,99003,NIFTY SUSPENDED CE,65,NIFTY,Y,OPTIDX,{ep1},25750.000,CE",
        ]
        strikes = [25600, 25650, 25700, 25750, 25800, 25850, 25900]
        quotes_paise = {}
        tok_id = 50000
        for ep, exp_norm in [(ep1, exp1), (ep2, exp2)]:
            ttm = calculate_ttm_years(exp_norm)
            for k in strikes:
                c_fair = round(black_scholes_price(spot, float(k), ttm, 0.065, 0.16, "call", 0.0125), 2)
                p_fair = round(black_scholes_price(spot, float(k), ttm, 0.065, 0.16, "put", 0.0125), 2)
                tok_id += 1
                c_tok = str(tok_id)
                lines.append(f"2,NSEFO,{c_tok},NIFTY {exp_norm} CE {k},65,NIFTY,N,OPTIDX,{ep},{k}.000,CE")
                quotes_paise[int(c_tok)] = {
                    "ltp": int(round(c_fair * 100)),
                    "bid": int(round((c_fair - 0.15) * 100)),
                    "ask": int(round((c_fair + 0.15) * 100)),
                    "open": int(round(c_fair * 100)),
                    "high": int(round((c_fair + 5.0) * 100)),
                    "low": int(round(max(0.05, c_fair - 5.0) * 100)),
                    "close": int(round(c_fair * 100)),
                    "volume": 450000,
                }
                tok_id += 1
                p_tok = str(tok_id)
                lines.append(f"2,NSEFO,{p_tok},NIFTY {exp_norm} PE {k},65,NIFTY,N,OPTIDX,{ep},{k}.000,PE")
                quotes_paise[int(p_tok)] = {
                    "ltp": int(round(p_fair * 100)),
                    "bid": int(round((p_fair - 0.15) * 100)),
                    "ask": int(round((p_fair + 0.15) * 100)),
                    "open": int(round(p_fair * 100)),
                    "high": int(round((p_fair + 5.0) * 100)),
                    "low": int(round(max(0.05, p_fair - 5.0) * 100)),
                    "close": int(round(p_fair * 100)),
                    "volume": 510000,
                }

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "scripmaster.csv"
            csv_path.write_text("\n".join(lines), encoding="utf-8")
            with patch.dict(os.environ, {"MOFSL_CLIENT_PUBLIC_IP": "1.2.3.4", "MOFSL_SCRIP_MASTER_CSV": str(csv_path)}):
                adapter = MofslDataAdapter(
                    access_token="AUTH_TOK_LIVE",
                    client_code="NTW0098",
                    api_key="KEY1",
                    api_secret="SEC1",
                    scrip_csv_path=csv_path,
                )
                parsed_count = adapter.load_scrip_master(underlying="NIFTY")
                self.assertEqual(parsed_count, len(strikes) * 2 * 2)
                self.assertEqual(adapter.get_available_expiries(), [exp1, exp2])

                seen_payloads = []

                def _fake_request(method, url, *, operation, headers, json_body=None, timeout=5.0, is_auth=False, summarize_text=False):
                    self.assertEqual(headers.get("Authorization"), "AUTH_TOK_LIVE")
                    seen_payloads.append((url, json_body))
                    r = MagicMock()
                    r.status_code = 200
                    r.content = b"{}"
                    if "getindexltpdata" in url:
                        self.assertEqual(json_body, {"clientcode": "", "exchangename": "NSE", "scripcode": "26000"})
                        r.json.return_value = {"status": "SUCCESS", "data": {"ltp": 2575000}}
                    elif "getltpdata" in url:
                        self.assertEqual(json_body["clientcode"], "")
                        self.assertEqual(json_body["exchange"], "NSEFO")
                        sc = int(json_body["scripcode"])
                        r.json.return_value = {"status": "SUCCESS", "data": quotes_paise[sc]}
                    return r

                with patch.object(adapter, "_traced_request", side_effect=_fake_request):
                    c1 = adapter.fetch_option_chain("NIFTY", expiry_date=exp1, depth=3)

        self.assertIsNotNone(c1)
        self.assertEqual(c1["expiry_source"], "mofsl_live")
        self.assertEqual(c1["expiry_date"], exp1)
        self.assertEqual(c1["spot_price"], 25750.0)
        self.assertFalse(c1["data_capabilities"]["oi"])
        self.assertAlmostEqual(c1["implied_r"], 0.065, places=2)
        self.assertEqual(len(c1["chain"]), 7)
        atm_item = next(x for x in c1["chain"] if x["strike"] == 25750.0)
        self.assertIsNone(atm_item["call"]["oi"])
        self.assertAlmostEqual(atm_item["call"]["iv"], 0.16, places=2)
        self.assertAlmostEqual(atm_item["put"]["iv"], 0.16, places=2)
        self.assertIsNotNone(atm_item["call"]["delta"])
        self.assertIsNotNone(atm_item["call"]["open"])
        self.assertTrue(is_leg_liquid(atm_item["call"]))
        self.assertTrue(any("/rest/report/v3/getindexltpdata" in u for u, _ in seen_payloads))
        self.assertTrue(any("/rest/report/v3/getltpdata" in u for u, _ in seen_payloads))

    def test_option_chain_service_routes_mofsl_and_trader_accepts_live_source(self):
        """Verify get_multi_expiry_chains(feed_source='mofsl') and LiveQuantPaperTrader accept mofsl_live."""
        from backend.services.option_chain_service import get_multi_expiry_chains
        from scripts.live_paper_trader import LiveQuantPaperTrader

        exp1 = (datetime.now() + timedelta(days=3)).strftime("%d-%b-%Y")
        exp2 = (datetime.now() + timedelta(days=10)).strftime("%d-%b-%Y")
        fake_c1 = {
            "spot_price": 25750.0,
            "spotPrice": 25750.0,
            "atm_strike": 25750.0,
            "atmStrike": 25750.0,
            "implied_r": 0.065,
            "expiry_date": exp1,
            "available_expiries": [exp1, exp2],
            "pcr": 1.0,
            "timestamp": datetime.now().isoformat(),
            "expiry_source": "mofsl_live",
            "chain": [
                {
                    "strike": 25750.0,
                    "call": {"ltp": 150.0, "bid": 149.8, "ask": 150.2, "iv": 0.16},
                    "put": {"ltp": 140.0, "bid": 139.8, "ask": 140.2, "iv": 0.16},
                }
            ],
        }
        fake_c2 = dict(fake_c1, expiry_date=exp2)

        class _MockAdapter:
            def is_configured(self):
                return True

            def fetch_option_chain(self, symbol="NIFTY", expiry_date=None, depth=15):
                return fake_c2 if expiry_date == exp2 else fake_c1

        self.assertEqual(LiveQuantPaperTrader.__name__, "LiveQuantPaperTrader")
        with patch("backend.services.mofsl_data_service.get_mofsl_adapter", return_value=_MockAdapter()):
            chains = get_multi_expiry_chains("NIFTY", num_expiries=2, depth=10, force_refresh=True, feed_source="mofsl")
            self.assertEqual(len(chains), 2)
            self.assertEqual(chains[0]["expiry_source"], "mofsl_live")
            self.assertEqual(chains[1]["expiry_date"], exp2)

    def test_debug_log_service_masks_secrets_and_writes_jsonl(self):
        """Ensure API & trade debug JSONL logs mask credentials while preserving headers & payloads."""
        import backend.services.debug_log_service as dls

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            with patch.object(dls, "DEBUG_LOG_DIR", tmp_dir):
                api_path = dls.log_api_trace(
                    provider="mofsl",
                    operation="authdirectapi",
                    method="POST",
                    url="https://openapi.motilaloswal.com/rest/login/v7/authdirectapi",
                    request_headers={"ApiKey": "MYSECRETAPIKEY12", "Authorization": "TOKEN_1234567890", "SourceId": "WEB"},
                    request_body={"userid": "NTW0098", "password": "secretpassword", "totp": "123456"},
                    status_code=200,
                    latency_ms=42.5,
                    response_body={"status": "ERROR", "errorcode": "MO1001"},
                    is_auth=True,
                )
                trade_path = dls.log_trade_event("TRADE_OPEN", {"trade_id": "TRD-9999", "side": "BUY"})

                api_rec = json.loads(api_path.read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(api_rec["request_headers"]["SourceId"], "WEB")
                self.assertNotIn("MYSECRETAPIKEY12", str(api_rec))
                self.assertNotIn("secretpassword", str(api_rec))
                self.assertIn("MYSE...EY12 (len=16)", api_rec["request_headers"]["ApiKey"])
                self.assertTrue((tmp_dir / "latest_mofsl_auth_debug.json").exists())

                trade_rec = json.loads(trade_path.read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(trade_rec["event"], "TRADE_OPEN")
                self.assertEqual(trade_rec["data"]["trade_id"], "TRD-9999")

    def test_binary_ws_frame_parsing(self):
        """Verify Motilal 30-byte binary WebSocket packet parsing (H index, A LTP, B depth, G OHLC, m OI)."""
        import struct

        adapter = MofslDataAdapter(access_token="tok_ws", client_code="NTW0098")
        pkt_h = b"N" + (26000).to_bytes(4, "little", signed=True) + (0).to_bytes(4, "little") + b"H" + struct.pack("<f16x", 25950.25)
        pkt_a = (
            b"N" + (42760).to_bytes(4, "little", signed=True) + (0).to_bytes(4, "little") + b"A"
            + struct.pack("<fii", 61.35, 65, 102540100) + struct.pack("<fi", 58.20, 17052685)
        )
        pkt_b = (
            b"N" + (42760).to_bytes(4, "little", signed=True) + (0).to_bytes(4, "little") + b"B"
            + struct.pack("<fih", 61.30, 195, 2) + struct.pack("<fih", 61.45, 260, 3)
        )
        pkt_g = (
            b"N" + (42760).to_bytes(4, "little", signed=True) + (0).to_bytes(4, "little") + b"G"
            + struct.pack("<ffff4x", 50.0, 65.5, 48.0, 52.25)
        )
        pkt_m = (
            b"N" + (42760).to_bytes(4, "little", signed=True) + (0).to_bytes(4, "little") + b"m"
            + struct.pack("<iii8x", 18100000, 18500000, 16900000)
        )

        processed = adapter.ingest_binary_ws_frame(pkt_h + pkt_a + pkt_b + pkt_g + pkt_m)
        self.assertEqual(processed, 5)
        self.assertEqual(adapter._ws_spot[0], 25950.25)
        q = adapter._ws_ticks["42760"]
        self.assertEqual(q["ltp"], 61.35)
        self.assertEqual(q["bid"], 61.30)
        self.assertEqual(q["ask"], 61.45)
        self.assertEqual(q["volume"], 102540100)
        self.assertEqual(q["open"], 50.0)
        self.assertEqual(q["high"], 65.5)
        self.assertEqual(q["low"], 48.0)
        self.assertEqual(q["close"], 52.25)
        self.assertEqual(q["oi"], 18100000)

    def test_dns_fallback_recovers_from_system_gaierror(self):
        """Ensure macOS negative DNS cache gaierror on ws1feed falls back cleanly to UDP A-record lookup."""
        import socket
        from unittest.mock import patch
        import backend.services.mofsl_data_service as mds

        real_orig = mds._ORIG_GETADDRINFO

        def _flaky_orig(host, port, family=0, type=0, proto=0, flags=0):
            if host == "ws1feed.motilaloswal.com":
                raise socket.gaierror(8, "nodename nor servname provided, or not known")
            return real_orig(host, port, family, type, proto, flags)

        with patch.object(mds, "_ORIG_GETADDRINFO", side_effect=_flaky_orig), patch.object(
            mds, "_resolve_ipv4_dns_fallback", return_value="115.112.200.44"
        ) as mock_fb:
            res = socket.getaddrinfo("ws1feed.motilaloswal.com", 443)
            self.assertTrue(len(res) >= 1)
            self.assertEqual(res[0][4][0], "115.112.200.44")
            mock_fb.assert_called_once_with("ws1feed.motilaloswal.com")


if __name__ == "__main__":
    unittest.main()
