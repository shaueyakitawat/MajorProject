"""
backend/services/mofsl_data_service.py
================================================================================
Read-Only Real-Time Market Data Adapter for Motilal Oswal OpenAPI (moAPI v7/v3).
Replaces `pnsea` with authenticated headless direct login (`authdirectapi`),
daily 6:00 AM IST `token.json` caching, IPv4 enforcement, NSEFO Scrip Master
token mapping, and concurrent `/rest/report/v3/getltpdata` polling.

Contains ZERO order-placement or trade-execution logic.
================================================================================
"""

from __future__ import annotations

import asyncio
import base64
import csv
import datetime as dt
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import math
import os
import platform
import socket
import ssl
import struct
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from backend.services.debug_log_service import log_api_trace

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent
DEFAULT_FO_SCRIP_CSV = PROJECT_ROOT / "data" / "mofsl_nsefo_scripmaster.csv"
DEFAULT_TOKEN_JSON = PROJECT_ROOT / "token.json"

MOFSL_PROD_BASE_URL = "https://openapi.motilaloswal.com"
MOFSL_UAT_BASE_URL = "https://openapi.motilaloswaluat.com"
MOFSL_PROD_WS_FEED_URL = "wss://ws1feed.motilaloswal.com/jwebsocket/jwebsocket"
MOFSL_UAT_WS_FEED_URL = "wss://ws1feeduat.motilaloswal.com/jwebsocket/jwebsocket"
IST_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))

_ORIG_GETADDRINFO = socket.getaddrinfo
_IPV4_FORCED = False
_PUBLIC_IP_CACHE: str | None = None
_PUBLIC_IP_LOCK = threading.Lock()
_DNS_FALLBACK_CACHE: dict[str, tuple[float, str]] = {}
_DNS_FALLBACK_LOCK = threading.Lock()


def _skip_dns_name(buf: bytes, offset: int) -> int:
    """Advance offset past a compressed or uncompressed wire-format DNS name."""
    while offset < len(buf):
        ln = buf[offset]
        if ln == 0:
            return offset + 1
        if (ln & 0xC0) == 0xC0:
            return offset + 2
        offset += 1 + ln
    return len(buf)


def _resolve_ipv4_dns_fallback(hostname: str, servers: tuple[str, ...] = ("8.8.8.8", "1.1.1.1"), timeout: float = 1.5) -> str | None:
    """Resolve an FQDN A record over UDP:53 if macOS mDNSResponder negatively caches a valid host."""
    host = (hostname or "").strip().rstrip(".")
    if not host or host == "localhost" or "." not in host:
        return None
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass

    now = time.monotonic()
    with _DNS_FALLBACK_LOCK:
        cached = _DNS_FALLBACK_CACHE.get(host)
        if cached and (now - cached[0]) < 60.0:
            return cached[1]

    try:
        qname = b"".join(bytes([len(lbl)]) + lbl.encode("ascii") for lbl in host.split(".") if lbl) + b"\x00"
    except UnicodeEncodeError:
        return None

    txid = int.from_bytes(os.urandom(2), "big")
    pkt = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", 1, 1)

    for srv in servers:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        try:
            sock.sendto(pkt, (srv, 53))
            resp, _ = sock.recvfrom(512)
            if len(resp) < 12 or struct.unpack("!H", resp[:2])[0] != txid:
                continue
            qdcount, ancount = struct.unpack("!HH", resp[4:8])
            pos = 12
            for _ in range(qdcount):
                pos = _skip_dns_name(resp, pos) + 4
            for _ in range(ancount):
                pos = _skip_dns_name(resp, pos)
                if pos + 10 > len(resp):
                    break
                rtype, rclass, _ttl, rdlen = struct.unpack("!HHIH", resp[pos : pos + 10])
                pos += 10
                if rtype == 1 and rclass == 1 and rdlen == 4 and pos + 4 <= len(resp):
                    resolved_ip = socket.inet_ntoa(resp[pos : pos + 4])
                    with _DNS_FALLBACK_LOCK:
                        _DNS_FALLBACK_CACHE[host] = (now, resolved_ip)
                    return resolved_ip
                pos += rdlen
        except Exception:
            continue
        finally:
            sock.close()
    return None


def force_ipv4_globally() -> None:
    """Force AF_INET (IPv4) on socket.getaddrinfo globally to avoid MO2033, with DNS A-record fallback."""
    global _IPV4_FORCED
    if _IPV4_FORCED:
        return

    def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        try:
            return _ORIG_GETADDRINFO(host, port, socket.AF_INET, type, proto, flags)
        except socket.gaierror:
            if isinstance(host, (bytes, bytearray)):
                host_str = host.decode("ascii", errors="ignore")
            else:
                host_str = str(host or "")
            fallback_ip = _resolve_ipv4_dns_fallback(host_str)
            if fallback_ip and fallback_ip != host_str:
                return _ORIG_GETADDRINFO(fallback_ip, port, socket.AF_INET, type, proto, flags)
            raise

    socket.getaddrinfo = _ipv4_getaddrinfo  # type: ignore[assignment]
    _IPV4_FORCED = True


force_ipv4_globally()


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1].strip()
    return s


def _load_env_file() -> None:
    """Populate environment variables from project .env without overwriting active env vars."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return
    try:
        with open(env_file, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), _strip_quotes(v))
    except Exception:
        pass


_load_env_file()


def _parse_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _parse_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def generate_totp(secret: str, interval: int = 30, digits: int = 6, for_time: int | None = None) -> str:
    """Return a 6-digit RFC 6238 TOTP from a Base32 secret, or pass through a 6-digit code."""
    clean = "".join(str(secret or "").split()).replace("-", "")
    if not clean:
        return ""
    if clean.isdigit() and len(clean) == digits:
        return clean
    clean = clean.upper()
    pad_len = (-len(clean)) % 8
    if pad_len:
        clean += "=" * pad_len
    key = base64.b32decode(clean, casefold=True)
    ts = int(time.time() if for_time is None else for_time)
    counter = ts // interval
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code_int:0{digits}d}"


def normalize_expiry_date(raw_exp: str | None) -> str | None:
    """
    Normalize Motilal / NSE expiry values to DD-Mon-YYYY (e.g. 08-Dec-2026).
    Handles NSE 1980-epoch integer timestamps (1980-01-01 + timedelta(seconds=int(expirydate)))
    and string dates (2026-12-08, 08DEC2026, 08-Dec-2026).
    """
    if not raw_exp:
        return None
    s = str(raw_exp).strip()
    if s.isdigit():
        sec = int(s)
        if sec > 0:
            return (dt.datetime(1980, 1, 1, tzinfo=IST_TZ) + dt.timedelta(seconds=sec)).strftime("%d-%b-%Y")
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d%b%Y", "%d %b %Y"):
        try:
            return dt.datetime.strptime(s, fmt).strftime("%d-%b-%Y")
        except ValueError:
            continue
    return s


def normalize_mofsl_price(raw_val: Any, is_index_spot: bool = False) -> float:
    """
    Convert Motilal Oswal price field to Rupees.
    NSEFO option prices from `/rest/report/v3/getltpdata` are returned in paise and divided by 100.0.
    Index spot handles both rupee floats and paise integers (>= 200,000).
    Respects `MOFSL_PRICE_DIVISOR` ('auto', '1', '100').
    """
    val = _parse_float(raw_val, 0.0)
    if val <= 0.0:
        return 0.0

    mode = _strip_quotes(os.getenv("MOFSL_PRICE_DIVISOR", "auto")).lower()
    if mode in ("1", "rupee", "rupees"):
        return round(val, 2)
    if mode in ("100", "paisa", "paise"):
        return round(val / 100.0, 2)

    if is_index_spot:
        return round(val / 100.0, 2) if val >= 200000.0 else round(val, 2)
    return round(val / 100.0, 2)


def _paise_to_rupees(raw_val: Any) -> float:
    """Divide NSEFO paise price by 100.0 (used for open, high, low, close, ltp, bid, ask)."""
    val = _parse_float(raw_val, 0.0)
    if val <= 0.0:
        return 0.0
    mode = _strip_quotes(os.getenv("MOFSL_PRICE_DIVISOR", "auto")).lower()
    if mode in ("1", "rupee", "rupees"):
        return round(val, 2)
    return round(val / 100.0, 2)


def compute_token_expiry_ist(created_at_ist: dt.datetime | None = None) -> dt.datetime:
    """Compute the daily 06:00:00 IST expiry timestamp strictly after `created_at_ist`."""
    now_ist = (created_at_ist or dt.datetime.now(IST_TZ)).astimezone(IST_TZ)
    six_am = now_ist.replace(hour=6, minute=0, second=0, microsecond=0)
    if now_ist < six_am:
        return six_am
    return six_am + dt.timedelta(days=1)


def fetch_public_ipv4(fallback: str = "127.0.0.1") -> str:
    """Fetch public IPv4 address from api4.ipify.org / ipv4.icanhazip.com (cached per process)."""
    global _PUBLIC_IP_CACHE
    env_ip = _strip_quotes(os.getenv("MOFSL_PUBLIC_IP", "") or os.getenv("MOFSL_CLIENT_PUBLIC_IP", ""))
    if env_ip:
        return env_ip
    with _PUBLIC_IP_LOCK:
        if _PUBLIC_IP_CACHE:
            return _PUBLIC_IP_CACHE
        force_ipv4_globally()
        for url in ("https://api4.ipify.org", "https://ipv4.icanhazip.com"):
            try:
                resp = requests.get(url, timeout=3.0)
                if resp.status_code == 200:
                    ip = resp.text.strip()
                    ipaddress.IPv4Address(ip)
                    _PUBLIC_IP_CACHE = ip
                    return ip
            except Exception as exc:
                logger.debug(f"{url} lookup fallback: {exc}")
        return fallback


class MofslDataAdapter:
    """
    Read-only Motilal Oswal OpenAPI v7/v3 market data adapter for NIFTY 50 spot & option chains.
    Uses headless `authdirectapi` login + daily 6:00 AM IST `token.json` caching.
    """

    def __init__(
        self,
        client_code: str | None = None,
        api_key: str | None = None,
        api_secret: str | None = None,
        access_token: str | None = None,
        password: str | None = None,
        two_fa: str | None = None,
        totp_secret: str | None = None,
        env: str | None = None,
        scrip_csv_path: str | Path | None = None,
        token_cache_path: str | Path | None = None,
    ):
        _load_env_file()
        force_ipv4_globally()

        self.client_code = _strip_quotes(client_code or os.getenv("MOFSL_CLIENT_CODE", "")).upper()
        self.api_key = _strip_quotes(api_key or os.getenv("MOFSL_API_KEY", ""))
        self.api_secret = _strip_quotes(api_secret or os.getenv("MOFSL_API_SECRET", ""))
        self.password = _strip_quotes(password or os.getenv("MOFSL_PASSWORD", ""))
        self.two_fa = _strip_quotes(two_fa or os.getenv("MOFSL_2FA", "") or os.getenv("MOFSL_DOB", ""))
        self.totp_secret = _strip_quotes(totp_secret or os.getenv("MOFSL_TOTP_SECRET", ""))
        self.source_id = _strip_quotes(os.getenv("MOFSL_SOURCE_ID", "WEB")) or "WEB"
        self.source_name = _strip_quotes(os.getenv("MOFSL_SOURCE_NAME", "WEB")) or "WEB"

        resolved_env = _strip_quotes(env or os.getenv("MOFSL_ENV", "PROD")).upper()
        self.env_name = "UAT" if resolved_env == "UAT" else "PROD"
        default_base = MOFSL_UAT_BASE_URL if self.env_name == "UAT" else MOFSL_PROD_BASE_URL
        self.base_url = _strip_quotes(os.getenv("MOFSL_BASE_URL", default_base)).rstrip("/")

        raw_tok = _strip_quotes(access_token or os.getenv("MOFSL_AUTH_TOKEN", "") or os.getenv("MOFSL_ACCESS_TOKEN", ""))
        self.auth_token: str = "" if raw_tok.startswith(("PASTE_", "YOUR_")) else raw_tok

        custom_csv = _strip_quotes(str(scrip_csv_path or os.getenv("MOFSL_SCRIP_MASTER_CSV", "")))
        self.scrip_csv_path = Path(custom_csv) if custom_csv else DEFAULT_FO_SCRIP_CSV

        custom_tok_json = _strip_quotes(str(token_cache_path or os.getenv("MOFSL_TOKEN_CACHE_PATH", "")))
        self.token_cache_path = Path(custom_tok_json) if custom_tok_json else DEFAULT_TOKEN_JSON

        self._session = requests.Session()
        self._session.mount("https://", HTTPAdapter(pool_connections=16, pool_maxsize=16))
        self._lock = threading.RLock()
        self._ws_lock = threading.Lock()

        # Indexed NSEFO NIFTY contracts: expiry_DD-Mon-YYYY -> { strike_float: { "call": meta, "put": meta } }
        self._contracts_by_expiry: dict[str, dict[float, dict[str, dict]]] = {}
        self._sorted_expiries: list[str] = []
        self._scrip_loaded_date: dt.date | None = None

        self._nifty_spot_token: str = _strip_quotes(os.getenv("MOFSL_NIFTY_SPOT_TOKEN", "26000")) or "26000"
        self._nifty_spot_exchange: str = _strip_quotes(os.getenv("MOFSL_NIFTY_SPOT_EXCHANGE", "NSE")) or "NSE"

        self._rest_timeout_sec: float = float(os.getenv("MOFSL_HTTP_TIMEOUT_SEC", "5.0"))
        self._rest_workers: int = max(1, min(8, int(os.getenv("MOFSL_REST_WORKERS", "4"))))
        self._rest_retries: int = max(1, int(os.getenv("MOFSL_REST_RETRIES", "3")))

        self._local_ip: str = _strip_quotes(os.getenv("MOFSL_CLIENT_LOCAL_IP", "")) or self._detect_local_ip()
        self._public_ip: str = fetch_public_ipv4(fallback=self._local_ip)
        self._mac_addr: str = _strip_quotes(os.getenv("MOFSL_MAC_ADDRESS", "")) or self._detect_mac()
        self._vendor_info: str = _strip_quotes(os.getenv("MOFSL_VENDOR_INFO", "")) or self.client_code

        sys_name = platform.system() or "MacOS"
        self._os_name: str = sys_name
        self._os_version: str = platform.release() or "1.0"
        self._device_model: str = platform.machine() or "Unknown"
        self._manufacturer: str = "Apple" if sys_name == "Darwin" else "Generic"
        self._installed_app_id: str = self.api_key or str(uuid.uuid5(uuid.NAMESPACE_DNS, f"quantlens.{self.client_code or 'mofsl'}"))

        # Live quote cache (populated by continuous rolling REST streamer or WS ticks)
        self._ws_ticks: dict[str, dict[str, Any]] = {}
        self._ws_spot: tuple[float, float] | None = None
        self._ws_max_age_sec: float = float(os.getenv("MOFSL_WS_MAX_AGE_SEC", "20.0"))
        self._ws_spot_max_age_sec: float = float(os.getenv("MOFSL_SPOT_MAX_AGE_SEC", "1.2"))
        self._ws_tick_event = threading.Event()
        self._stream_running: bool = False
        self._stream_thread: threading.Thread | None = None
        self._ws_connected: bool = False
        self._ws_subscribed_tokens: set[int] = set()
        self._ws_pending_tokens: set[int] = set()
        self._ws_feed_url: str = _strip_quotes(
            os.getenv("MOFSL_WS_FEED_URL", MOFSL_UAT_WS_FEED_URL if self.env_name == "UAT" else MOFSL_PROD_WS_FEED_URL)
        )
        self._rest_backfill_last: dict[str, float] = {}
        self._rest_backfill_running: bool = False
        self._spot_refresh_running: bool = False
        self._trace_quotes: bool = os.getenv("MOFSL_TRACE_QUOTES", "0") == "1"
        self._token_expires_at: dt.datetime | None = None

        if not self.auth_token:
            self._load_cached_token()

    @staticmethod
    def _detect_local_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    @staticmethod
    def _detect_mac() -> str:
        node = uuid.getnode()
        return ":".join(f"{(node >> ele) & 0xFF:02x}" for ele in range(40, -1, -8))

    def set_access_token(self, token: str) -> None:
        """Update the active session AuthToken at runtime."""
        with self._lock:
            self.auth_token = _strip_quotes(str(token or ""))

    def is_configured(self) -> bool:
        """Return True if a valid cached token or headless login credentials are present."""
        if self.auth_token and not self.auth_token.startswith(("PASTE_", "YOUR_")):
            return True
        if self._load_cached_token():
            return True
        return bool(
            self.client_code
            and self.api_key
            and self.api_secret
            and self.password
            and (self.two_fa or self.totp_secret)
        )

    def _headers(self, include_auth: bool = True) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "MOSL/V.1.1.0",
            "apikey": self.api_key,
            "apisecretkey": self.api_secret,
            "SourceId": self.source_id,
            "SourceName": self.source_name,
            "macaddress": self._mac_addr,
            "clientlocalip": self._local_ip,
            "clientpublicip": self._public_ip,
            "vendorinfo": self._vendor_info or self.client_code,
            "osname": self._os_name,
            "osversion": self._os_version,
            "devicemodel": self._device_model,
            "manufacturer": self._manufacturer,
            "productname": "MOFSLOPENAPI",
            "productversion": "1.0.0",
            "installedappid": self.api_key or self._installed_app_id,
            "browsername": "Chrome",
            "browserversion": "120.0",
        }
        if include_auth and self.auth_token:
            headers["Authorization"] = self.auth_token
        return headers

    def _traced_request(
        self,
        method: str,
        url: str,
        *,
        operation: str,
        headers: dict[str, str],
        json_body: Any = None,
        timeout: float = 5.0,
        is_auth: bool = False,
        summarize_text: bool = False,
    ) -> requests.Response:
        """Execute HTTP call and append sanitized request/headers/response JSONL trace."""
        t0 = time.perf_counter()
        status_code: int | None = None
        parsed_resp: Any = None
        err_msg: str | None = None
        try:
            if method.upper() == "GET":
                resp = self._session.get(url, headers=headers, timeout=timeout)
            else:
                resp = self._session.post(url, json=json_body, headers=headers, timeout=timeout)
            status_code = resp.status_code
            if summarize_text:
                parsed_resp = {"text_bytes": len(resp.text or "")}
            else:
                try:
                    parsed_resp = resp.json()
                except Exception:
                    parsed_resp = (resp.text or "")[:500]
            return resp
        except Exception as exc:
            err_msg = str(exc)
            raise
        finally:
            is_routine_ok = (
                operation in ("getltpdata_v3", "getindexltpdata_v3")
                and status_code == 200
                and err_msg is None
                and not (isinstance(parsed_resp, dict) and str(parsed_resp.get("status", "")).upper() == "ERROR")
            )
            if self._trace_quotes or not is_routine_ok:
                log_api_trace(
                    provider="mofsl",
                    operation=operation,
                    method=method,
                    url=url,
                    request_headers=headers,
                    request_body=json_body,
                    status_code=status_code,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    response_body=parsed_resp,
                    error=err_msg,
                    is_auth=is_auth,
                )

    # ------------------------------------------------------------------
    # Headless Login (authdirectapi) & token.json Caching
    # ------------------------------------------------------------------

    def _load_cached_token(self) -> bool:
        """Load cached AuthToken from `token.json` if valid before its 6:00 AM IST expiry."""
        with self._lock:
            if not self.token_cache_path.exists():
                return False
            try:
                payload = json.loads(self.token_cache_path.read_text(encoding="utf-8"))
                tok = _strip_quotes(str(payload.get("authtoken") or payload.get("AuthToken") or ""))
                if not tok:
                    return False
                cached_env = str(payload.get("env") or "").upper()
                cached_cc = str(payload.get("client_code") or "").upper()
                if cached_env and cached_env != self.env_name:
                    return False
                if cached_cc and self.client_code and cached_cc != self.client_code:
                    return False
                exp_raw = str(payload.get("expires_at") or payload.get("expires_at_ist") or "")
                if not exp_raw:
                    return False
                exp_dt = dt.datetime.fromisoformat(exp_raw)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=IST_TZ)
                if dt.datetime.now(IST_TZ) >= exp_dt:
                    return False
                self.auth_token = tok
                self._token_expires_at = exp_dt
                return True
            except Exception as exc:
                logger.debug(f"Ignoring invalid token.json cache: {exc}")
                return False

    def _save_cached_token(self, authtoken: str) -> Path:
        now_ist = dt.datetime.now(IST_TZ)
        expires_at = compute_token_expiry_ist(now_ist)
        record = {
            "authtoken": authtoken,
            "env": self.env_name,
            "saved_at": now_ist.isoformat(timespec="seconds"),
            "expires_at": expires_at.isoformat(timespec="seconds"),
            "client_code": self.client_code,
        }
        self.token_cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_cache_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        self._token_expires_at = expires_at
        return self.token_cache_path

    def ensure_authenticated(self, force_refresh: bool = False) -> bool:
        """Ensure a valid `AuthToken` is active, using `token.json` or headless `authdirectapi`."""
        with self._lock:
            if not force_refresh:
                if self.auth_token:
                    if self._token_expires_at is None or dt.datetime.now(IST_TZ) < self._token_expires_at:
                        return True
                    self.auth_token = ""
                    self._token_expires_at = None
                if self._load_cached_token():
                    return True
            return self.login(force_refresh=force_refresh)

    def login(self, force_refresh: bool = True, totp_override: str | None = None) -> bool:
        """
        Headless login against Motilal Oswal OpenAPI v7 (`/rest/login/v7/authdirectapi`).
        Saves returned `AuthToken` into `token.json` with a 6:00 AM IST daily expiry.
        """
        with self._lock:
            if not force_refresh and self._load_cached_token():
                return True

            totp_source = (totp_override or self.totp_secret).strip()
            missing = [
                name
                for name, val in (
                    ("MOFSL_CLIENT_CODE", self.client_code),
                    ("MOFSL_API_KEY", self.api_key),
                    ("MOFSL_API_SECRET", self.api_secret),
                    ("MOFSL_PASSWORD", self.password),
                )
                if not val
            ]
            if missing:
                raise RuntimeError(f"Missing MOFSL credentials in .env: {', '.join(missing)}")
            if not (self.two_fa or totp_source):
                raise RuntimeError("Missing MOFSL_2FA (DOB DD/MM/YYYY or PAN) or MOFSL_TOTP_SECRET in .env.")

            if not self._public_ip or self._public_ip == self._local_ip:
                self._public_ip = fetch_public_ipv4(fallback=self._local_ip)
            totp_code = generate_totp(totp_source) if totp_source else ""
            hashed_password = hashlib.sha256(f"{self.password}{self.api_key}".encode("utf-8")).hexdigest()

            url = f"{self.base_url}/rest/login/v7/authdirectapi"
            payload: dict[str, Any] = {
                "userid": self.client_code,
                "password": hashed_password,
                "2FA": self.two_fa or totp_code,
                "totp": totp_code,
            }

            resp = self._traced_request(
                "POST",
                url,
                operation="authdirectapi",
                headers=self._headers(include_auth=False),
                json_body=payload,
                timeout=8.0,
                is_auth=True,
            )
            try:
                data = resp.json()
            except Exception as exc:
                raise RuntimeError(f"MOFSL headless login HTTP {resp.status_code}: {resp.text[:300]}") from exc
            if not isinstance(data, dict):
                raise RuntimeError(f"MOFSL headless login unexpected response ({resp.status_code}): {data}")
            inner = data.get("data") if isinstance(data.get("data"), dict) else data
            tok = (
                (
                    inner.get("AuthToken")
                    or inner.get("authtoken")
                    or data.get("AuthToken")
                    or data.get("authtoken")
                    or ""
                ).strip()
                if isinstance(inner, dict)
                else ""
            )
            if not tok or str(data.get("status", "")).upper() == "ERROR":
                raise RuntimeError(f"MOFSL headless login failed: {data}")

            self.auth_token = tok
            self._save_cached_token(tok)
            logger.info(f"Authenticated MOFSL ({self.env_name}) via authdirectapi; cached token to {self.token_cache_path}")
            return True

    # ------------------------------------------------------------------
    # Scrip Master Download & Indexing (Read-Only Token Resolution)
    # ------------------------------------------------------------------

    def load_scrip_master(self, force_refresh: bool = False, underlying: str = "NIFTY") -> int:
        """
        Download & cache daily NSEFO Scrip Master CSV from `/getscripmastercsv?name=NSEFO`,
        filtering `scripshortname == "NIFTY"`, `instrumentname == "OPTIDX"`, `issuspended != "Y"`.
        """
        today = dt.date.today()
        with self._lock:
            if not force_refresh and self._contracts_by_expiry and self._scrip_loaded_date == today:
                return sum(len(strikes) for strikes in self._contracts_by_expiry.values())

            need_download = force_refresh or (not self.scrip_csv_path.exists())
            if not need_download and self.scrip_csv_path.exists():
                mtime_date = dt.date.fromtimestamp(self.scrip_csv_path.stat().st_mtime)
                if mtime_date < today and not os.getenv("MOFSL_SCRIP_MASTER_CSV"):
                    need_download = True

            if need_download:
                urls_to_try = [f"{self.base_url}/getscripmastercsv?name=NSEFO"]
                if self.base_url != MOFSL_PROD_BASE_URL:
                    urls_to_try.append(f"{MOFSL_PROD_BASE_URL}/getscripmastercsv?name=NSEFO")
                csv_text = ""
                last_exc: Exception | None = None
                for url in urls_to_try:
                    try:
                        resp = self._traced_request(
                            "GET",
                            url,
                            operation="getscripmastercsv",
                            headers=self._headers(include_auth=bool(self.auth_token)),
                            timeout=15.0,
                            summarize_text=True,
                        )
                        resp.raise_for_status()
                        if resp.text and "scripcode" in resp.text[:500].lower():
                            csv_text = resp.text
                            break
                    except Exception as exc:
                        last_exc = exc
                if csv_text:
                    self.scrip_csv_path.parent.mkdir(parents=True, exist_ok=True)
                    self.scrip_csv_path.write_text(csv_text, encoding="utf-8")
                    logger.info(f"Downloaded MOFSL NSEFO Scrip Master ({len(csv_text):,} bytes)")
                elif self.scrip_csv_path.exists():
                    logger.warning(f"Scrip master refresh failed ({last_exc}); using cached {self.scrip_csv_path}")
                    csv_text = self.scrip_csv_path.read_text(encoding="utf-8", errors="replace")
                else:
                    raise RuntimeError(f"Failed to download NSEFO Scrip Master: {last_exc}")
            else:
                csv_text = self.scrip_csv_path.read_text(encoding="utf-8", errors="replace")

            return self._parse_scrip_master_csv(csv_text, underlying=underlying)

    def _parse_scrip_master_csv(self, csv_text: str, underlying: str = "NIFTY") -> int:
        """Parse NSEFO Scrip Master CSV filtering scripshortname, instrumentname, and issuspended."""
        reader = csv.DictReader(io.StringIO(csv_text))
        if not reader.fieldnames:
            return 0

        target_sym = underlying.upper().strip()
        by_exp: dict[str, dict[float, dict[str, dict]]] = {}
        count = 0

        for raw_row in reader:
            row = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}

            short_name = str(row.get("scripshortname") or "").upper().strip()
            inst_type = str(row.get("instrumentname") or row.get("instrumenttype") or "").upper().strip()
            suspended = str(row.get("issuspended") or "").upper().strip()
            opt_raw = str(row.get("optiontype") or row.get("opttype") or "").upper().strip()
            sym_name = str(row.get("scripname") or row.get("symbolname") or row.get("symbol") or "").upper().strip()

            if suspended == "Y":
                continue
            if short_name:
                if short_name != target_sym:
                    continue
            else:
                base_sym = sym_name.split()[0].split("-")[0] if sym_name else ""
                if base_sym != target_sym:
                    continue

            if inst_type != "OPTIDX":
                continue
            if opt_raw not in ("CE", "PE", "CALL", "PUT"):
                continue

            token = str(
                row.get("scripcode")
                or row.get("symboltoken")
                or row.get("token")
                or ""
            ).strip()
            if not token:
                continue

            exp_raw = row.get("expirydate") or row.get("expiry") or row.get("expdate")
            exp_norm = normalize_expiry_date(exp_raw)
            if not exp_norm:
                continue

            raw_strike = _parse_float(row.get("strikeprice") or row.get("strike"), 0.0)
            if raw_strike <= 0.0:
                continue
            strike = round(raw_strike / 100.0, 2) if raw_strike >= 200000.0 else round(raw_strike, 2)

            opt_key = "call" if opt_raw in ("CE", "CALL") else "put"
            lot = _parse_int(row.get("marketlot") or row.get("lotsize") or row.get("lot"), 65)

            exp_bucket = by_exp.setdefault(exp_norm, {})
            strike_bucket = exp_bucket.setdefault(strike, {"strike": strike, "call": None, "put": None})
            strike_bucket[opt_key] = {
                "symboltoken": token,
                "scripcode": int(token) if token.isdigit() else token,
                "scripname": sym_name,
                "strike": strike,
                "expiry": exp_norm,
                "option_type": opt_key,
                "lot_size": lot,
                "exchange": "NSEFO",
            }
            count += 1

        def _exp_sort_key(exp_s: str) -> dt.date:
            try:
                return dt.datetime.strptime(exp_s, "%d-%b-%Y").date()
            except ValueError:
                return dt.date.max

        today = dt.date.today()
        valid_expiries = sorted(
            [e for e in by_exp.keys() if _exp_sort_key(e) >= today],
            key=_exp_sort_key,
        )
        if not valid_expiries:
            valid_expiries = sorted(by_exp.keys(), key=_exp_sort_key)

        with self._lock:
            self._contracts_by_expiry = by_exp
            self._sorted_expiries = valid_expiries
            self._scrip_loaded_date = today

        return count

    def get_available_expiries(self, underlying: str = "NIFTY") -> list[str]:
        """Return chronologically sorted available NIFTY NFO expiry dates (DD-Mon-YYYY)."""
        if not self._sorted_expiries:
            self.load_scrip_master(underlying=underlying)
        return list(self._sorted_expiries)

    # ------------------------------------------------------------------
    # Optional In-Memory Tick Cache (Preserved for Low-Latency / Test Hooks)
    # ------------------------------------------------------------------

    def ingest_ws_tick(self, packet: dict[str, Any]) -> None:
        """Ingest a tick packet into the in-memory quote cache."""
        if not isinstance(packet, dict):
            return
        norm = {str(k).strip().lower(): v for k, v in packet.items()}
        token = str(norm.get("symboltoken") or norm.get("scripcode") or norm.get("token") or "").strip()
        exch = str(norm.get("exchange") or norm.get("exchangename") or "").upper()
        now_ep = time.time()

        if token == self._nifty_spot_token or exch in ("NSE_INDEX", "INDEX") or "nifty" in str(norm.get("indexname", "")).lower():
            spot_raw = norm.get("ltp") or norm.get("lasttradedprice") or norm.get("indexvalue") or norm.get("value")
            spot_px = normalize_mofsl_price(spot_raw, is_index_spot=True)
            if spot_px > 0:
                with self._ws_lock:
                    self._ws_spot = (spot_px, now_ep)
            if token != self._nifty_spot_token:
                return

        if not token:
            return

        ltp = normalize_mofsl_price(norm.get("ltp") or norm.get("lastpricetraded") or norm.get("lasttradedprice"))
        bid = normalize_mofsl_price(norm.get("bid") or norm.get("bidprice") or norm.get("bestbidprice") or norm.get("buyprice1"))
        ask = normalize_mofsl_price(norm.get("ask") or norm.get("askprice") or norm.get("bestaskprice") or norm.get("sellprice1"))
        vol = _parse_int(norm.get("volume") or norm.get("tradedvolume") or norm.get("totaltradedvolume"))
        oi_raw = norm.get("oi") or norm.get("openinterest")
        oi = _parse_int(oi_raw) if oi_raw not in (None, "") else None

        with self._ws_lock:
            prev = self._ws_ticks.get(token, {})
            self._ws_ticks[token] = {
                "ltp": ltp if ltp > 0 else prev.get("ltp", 0.0),
                "bid": bid if bid > 0 else prev.get("bid", 0.0),
                "ask": ask if ask > 0 else prev.get("ask", 0.0),
                "volume": vol if vol > 0 else prev.get("volume", 0),
                "oi": oi if oi is not None else prev.get("oi"),
                "ts": now_ep,
            }
        self._ws_tick_event.set()

    # ------------------------------------------------------------------
    # REST Report Polling (v3 getindexltpdata + v3 getltpdata)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_token_error(resp: requests.Response, body: Any) -> bool:
        if resp.status_code in (401, 403):
            return True
        if isinstance(body, dict):
            msg = str(body.get("message") or body.get("Message") or "").lower()
            code = str(body.get("errorcode") or body.get("ErrorCode") or "").upper()
            if "token" in msg and ("invalid" in msg or "expire" in msg or "unauth" in msg):
                return True
            if code in ("MO2001", "MO2002", "MO1003", "401"):
                return True
        return False

    def _trigger_async_spot_refresh(self, symbol: str = "NIFTY") -> None:
        if self._spot_refresh_running:
            return
        self._spot_refresh_running = True

        def _bg() -> None:
            try:
                self.get_spot_price(symbol=symbol, bypass_cache=True)
            except Exception:
                pass
            finally:
                self._spot_refresh_running = False

        threading.Thread(target=_bg, name="MofslSpotBg", daemon=True).start()

    def _enqueue_missing_rest_tokens(self, tokens: list[str]) -> None:
        if not tokens or self._rest_backfill_running:
            return
        now_ep = time.time()
        due = [tok for tok in tokens if (now_ep - self._rest_backfill_last.get(tok, 0.0)) >= 15.0][:8]
        if not due:
            return
        for tok in due:
            self._rest_backfill_last[tok] = now_ep
        self._rest_backfill_running = True

        def _bg() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._rest_workers, thread_name_prefix="MofslBackfill") as pool:
                    futs = [pool.submit(self._fetch_token_quote, tok, True) for tok in due]
                    for fut in futs:
                        try:
                            fut.result(timeout=self._rest_timeout_sec + 1.0)
                        except Exception:
                            pass
            finally:
                self._rest_backfill_running = False

        threading.Thread(target=_bg, name="MofslQuoteBackfill", daemon=True).start()

    def get_spot_price(self, symbol: str = "NIFTY", bypass_cache: bool = False) -> float:
        """Fetch live NIFTY 50 spot via `POST /rest/report/v3/getindexltpdata`."""
        now_ep = time.time()
        if not bypass_cache:
            with self._ws_lock:
                ws_spot = self._ws_spot
            if ws_spot and ws_spot[0] > 0:
                age = now_ep - ws_spot[1]
                if self._ws_connected:
                    if age > 3.0:
                        self._trigger_async_spot_refresh(symbol)
                    return ws_spot[0]
                if age <= self._ws_spot_max_age_sec:
                    return ws_spot[0]

        if not self.ensure_authenticated():
            raise RuntimeError("Motilal Oswal adapter is not authenticated.")

        idx_url = f"{self.base_url}/rest/report/v3/getindexltpdata"
        payload = {
            "clientcode": "",
            "exchangename": self._nifty_spot_exchange,
            "scripcode": str(self._nifty_spot_token),
        }

        last_err: Exception | None = None
        for attempt in range(self._rest_retries):
            try:
                resp = self._traced_request(
                    "POST",
                    idx_url,
                    operation="getindexltpdata_v3",
                    headers=self._headers(),
                    json_body=payload,
                    timeout=self._rest_timeout_sec,
                )
                body = resp.json() if resp.content else {}
                if self._is_token_error(resp, body) and attempt == 0:
                    self.ensure_authenticated(force_refresh=True)
                    continue
                if resp.status_code == 200:
                    spot = self._extract_spot_from_response(body)
                    if spot > 0:
                        with self._ws_lock:
                            self._ws_spot = (spot, time.time())
                        return spot
                last_err = RuntimeError(f"HTTP {resp.status_code}: {body}")
            except Exception as exc:
                last_err = exc
            time.sleep(0.15 * (attempt + 1))

        raise RuntimeError(f"Unable to fetch NIFTY spot from /rest/report/v3/getindexltpdata: {last_err}")

    @staticmethod
    def _extract_spot_from_response(body: Any) -> float:
        if not isinstance(body, dict):
            return 0.0
        data = body.get("data", body)
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                low = {str(k).lower(): v for k, v in item.items()}
                name = str(low.get("indexname") or low.get("scripname") or low.get("symbol") or "").upper()
                if not name or "NIFTY 50" in name or name in ("NIFTY", "NIFTY50"):
                    px = normalize_mofsl_price(
                        low.get("ltp") or low.get("indexvalue") or low.get("lasttradedprice") or low.get("lastpricetraded"),
                        is_index_spot=True,
                    )
                    if px > 0:
                        return px
            return 0.0
        if isinstance(data, dict):
            low = {str(k).lower(): v for k, v in data.items()}
            return normalize_mofsl_price(
                low.get("ltp") or low.get("indexvalue") or low.get("lasttradedprice") or low.get("lastpricetraded"),
                is_index_spot=True,
            )
        return 0.0

    def _fetch_token_quote(self, scripcode: str | int, bypass_cache: bool = False) -> dict[str, Any] | None:
        """
        Fetch live CE/PE quote via `POST /rest/report/v3/getltpdata` with retry.
        Divides `open`, `high`, `low`, `close`, `ltp`, `bid`, `ask` by 100.0 (paise -> rupees).
        """
        tok_str = str(scripcode)
        now_ep = time.time()
        if not bypass_cache:
            max_age = 120.0 if self._ws_connected else (max(self._ws_max_age_sec, 60.0) if self._stream_running else self._ws_max_age_sec)
            with self._ws_lock:
                ws_hit = self._ws_ticks.get(tok_str)
                if ws_hit and (now_ep - ws_hit.get("ts", 0.0)) <= max_age and ws_hit.get("ltp", 0.0) > 0:
                    return ws_hit

        url = f"{self.base_url}/rest/report/v3/getltpdata"
        payload = {
            "clientcode": "",
            "exchange": "NSEFO",
            "scripcode": int(tok_str) if tok_str.isdigit() else tok_str,
        }

        for attempt in range(self._rest_retries):
            try:
                resp = self._traced_request(
                    "POST",
                    url,
                    operation="getltpdata_v3",
                    headers=self._headers(),
                    json_body=payload,
                    timeout=self._rest_timeout_sec,
                )
                body = resp.json() if resp.content else {}
                if self._is_token_error(resp, body) and attempt == 0:
                    self.ensure_authenticated(force_refresh=True)
                    continue
                if resp.status_code == 200:
                    parsed = self._parse_option_quote_response(body)
                    if parsed and (parsed.get("ltp", 0.0) > 0 or parsed.get("close", 0.0) > 0):
                        parsed["ts"] = time.time()
                        with self._ws_lock:
                            self._ws_ticks[tok_str] = parsed
                        return parsed
            except Exception as exc:
                logger.debug(f"getltpdata attempt {attempt + 1} failed for {tok_str}: {exc}")
            if attempt < self._rest_retries - 1:
                time.sleep(0.12 * (attempt + 1))
        return None

    @staticmethod
    def _build_ws_login_packet(client_code: str, version: str = "1.0.0") -> bytes:
        cc = (client_code or "").strip().upper()
        return struct.pack(
            "=cHB15sB30sBBBB10sBBBBB45s",
            b"Q",
            111,
            len(cc),
            cc.ljust(15, " ").encode("utf-8"),
            len(cc),
            cc.ljust(30, " ").encode("utf-8"),
            1,
            1,
            1,
            len(version),
            version.ljust(10, " ").encode("utf-8"),
            0,
            0,
            0,
            0,
            1,
            (" " * 45).encode("utf-8"),
        )

    @staticmethod
    def _build_ws_register_packet(scrip_code: int, add: bool = True) -> bytes:
        return struct.pack("=cHcciB", b"D", 7, b"N", b"D", int(scrip_code), 1 if add else 0)

    def ingest_binary_ws_frame(self, frame: bytes) -> int:
        """
        Parse Motilal binary market-data WebSocket frames (30-byte records) into
        the atomic in-memory quote & spot cache (`_ws_ticks`, `_ws_spot`).
        Packet prices are already in Rupees (float32).
        """
        if not isinstance(frame, (bytes, bytearray)) or len(frame) < 30:
            return 0
        now_ep = time.time()
        spot_tok_int = int(self._nifty_spot_token) if self._nifty_spot_token.isdigit() else -1
        count = 0
        num_pkts = len(frame) // 30
        for i in range(num_pkts):
            pkt = frame[i * 30 : (i + 1) * 30]
            ex = pkt[0:1].decode("utf-8", errors="ignore")
            scrip = int.from_bytes(pkt[1:5], "little", signed=True)
            msgtype = pkt[9:10].decode("utf-8", errors="ignore")
            body = pkt[10:30]

            if msgtype == "H" and ex == "N" and scrip == spot_tok_int:
                spot_val = round(float(struct.unpack("<f", body[0:4])[0]), 2)
                if spot_val > 0 and math.isfinite(spot_val):
                    with self._ws_lock:
                        self._ws_spot = (spot_val, now_ep)
                count += 1
                continue

            tok_str = str(scrip)
            if msgtype == "A":
                ltp = round(float(struct.unpack("<f", body[0:4])[0]), 2)
                vol = int.from_bytes(body[8:12], "little", signed=True)
                oi = int.from_bytes(body[16:20], "little", signed=True)
                with self._ws_lock:
                    prev = dict(self._ws_ticks.get(tok_str, {}))
                    prev["ltp"] = ltp if (ltp > 0 and math.isfinite(ltp)) else prev.get("ltp", 0.0)
                    if vol > 0:
                        prev["volume"] = vol
                    if oi > 0:
                        prev["oi"] = oi
                    prev["ts"] = now_ep
                    self._ws_ticks[tok_str] = prev
                count += 1
            elif msgtype == "B":
                bid = round(float(struct.unpack("<f", body[0:4])[0]), 2)
                ask = round(float(struct.unpack("<f", body[10:14])[0]), 2)
                with self._ws_lock:
                    prev = dict(self._ws_ticks.get(tok_str, {}))
                    if bid > 0 and math.isfinite(bid):
                        prev["bid"] = bid
                    if ask > 0 and math.isfinite(ask):
                        prev["ask"] = ask
                    prev["ts"] = now_ep
                    self._ws_ticks[tok_str] = prev
                count += 1
            elif msgtype == "G":
                open_px, high_px, low_px, close_px = (round(float(x), 2) for x in struct.unpack("<ffff", body[0:16]))
                with self._ws_lock:
                    prev = dict(self._ws_ticks.get(tok_str, {}))
                    if open_px > 0 and math.isfinite(open_px):
                        prev["open"] = open_px
                    if high_px > 0 and math.isfinite(high_px):
                        prev["high"] = high_px
                    if low_px > 0 and math.isfinite(low_px):
                        prev["low"] = low_px
                    if close_px > 0 and math.isfinite(close_px):
                        prev["close"] = close_px
                    prev["ts"] = now_ep
                    self._ws_ticks[tok_str] = prev
                count += 1
            elif msgtype == "m":
                oi = int.from_bytes(body[0:4], "little", signed=True)
                if oi > 0:
                    with self._ws_lock:
                        prev = dict(self._ws_ticks.get(tok_str, {}))
                        prev["oi"] = oi
                        prev["ts"] = now_ep
                        self._ws_ticks[tok_str] = prev
                count += 1
        if count > 0:
            self._ws_tick_event.set()
        return count

    def wait_for_tick(self, timeout: float = 0.5) -> bool:
        """Block until the next WebSocket tick arrives (or timeout), then clear the event."""
        triggered = self._ws_tick_event.wait(timeout=timeout)
        if triggered:
            self._ws_tick_event.clear()
        return triggered

    def _collect_window_tokens(self, symbol: str, num_expiries: int, depth: int, spot: float) -> list[int]:
        tokens: list[int] = []
        if spot <= 0 or not self._sorted_expiries:
            return tokens
        for exp in self._sorted_expiries[: max(1, num_expiries)]:
            exp_map = self._contracts_by_expiry.get(exp, {})
            all_k = sorted(exp_map.keys())
            if not all_k:
                continue
            atm_k = min(all_k, key=lambda k: abs(k - spot))
            pos = all_k.index(atm_k)
            win = all_k[max(0, pos - depth) : min(len(all_k), pos + depth + 1)]
            for k in win:
                pair = exp_map[k]
                for ot in ("call", "put"):
                    meta = pair.get(ot)
                    if meta and meta.get("symboltoken") and str(meta["symboltoken"]).isdigit():
                        tokens.append(int(meta["symboltoken"]))
        return tokens

    def start_rest_stream(self, symbol: str = "NIFTY", num_expiries: int = 2, depth: int = 8) -> bool:
        """
        Start true real-time Motilal binary WebSocket broadcast stream (`ws1feed`),
        with automatic reconnect and REST fallback for quiet/unseen tokens.
        """
        if self._stream_running and self._stream_thread and self._stream_thread.is_alive():
            return True
        if not self.ensure_authenticated():
            return False
        self.load_scrip_master(underlying=symbol)
        if not self._sorted_expiries:
            return False

        self._stream_running = True
        ready_evt = threading.Event()

        def _ws_runner() -> None:
            try:
                import websockets  # type: ignore
            except ImportError:
                logger.warning("websockets package not available; using REST streamer fallback.")
                self._rest_stream_loop(symbol=symbol, num_expiries=num_expiries, depth=depth)
                return

            async def _ws_main() -> None:
                ssl_ctx = ssl.create_default_context()
                ssl_ctx.check_hostname = False
                ssl_ctx.verify_mode = ssl.CERT_NONE
                backoff = 1.0
                while self._stream_running:
                    try:
                        async with websockets.connect(
                            self._ws_feed_url,
                            ssl=ssl_ctx,
                            open_timeout=6,
                            ping_interval=20,
                            ping_timeout=10,
                            max_size=None,
                        ) as ws:
                            await ws.send(self._build_ws_login_packet(self.client_code))
                            first_msg = await asyncio.wait_for(ws.recv(), timeout=6.0)
                            if isinstance(first_msg, (bytes, bytearray)):
                                self.ingest_binary_ws_frame(first_msg)
                            self._ws_connected = True
                            self._ws_subscribed_tokens.clear()
                            backoff = 1.0

                            spot = self._ws_spot[0] if self._ws_spot else self.get_spot_price(symbol)
                            init_tokens = self._collect_window_tokens(symbol, num_expiries, depth + 4, spot)
                            for tok in init_tokens:
                                await ws.send(self._build_ws_register_packet(tok, add=True))
                                self._ws_subscribed_tokens.add(tok)
                            ready_evt.set()
                            logger.info(
                                f"Connected to Motilal binary WebSocket ({self._ws_feed_url}); "
                                f"subscribed {len(init_tokens)} live NIFTY option tokens."
                            )

                            last_sub_check = time.time()
                            while self._stream_running:
                                try:
                                    msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                                    if isinstance(msg, (bytes, bytearray)):
                                        self.ingest_binary_ws_frame(msg)
                                except asyncio.TimeoutError:
                                    pass

                                now_t = time.time()
                                if now_t - last_sub_check >= 3.0:
                                    last_sub_check = now_t
                                    cur_spot = self._ws_spot[0] if self._ws_spot else spot
                                    desired = self._collect_window_tokens(symbol, num_expiries, depth + 4, cur_spot)
                                    for tok in desired:
                                        if tok not in self._ws_subscribed_tokens:
                                            await ws.send(self._build_ws_register_packet(tok, add=True))
                                            self._ws_subscribed_tokens.add(tok)
                    except Exception as ws_exc:
                        self._ws_connected = False
                        if not self._stream_running:
                            break
                        logger.warning(f"Motilal WS reconnect notice ({ws_exc}); retrying in {backoff:.1f}s")
                        await asyncio.sleep(backoff)
                        backoff = min(15.0, backoff * 2.0)
                self._ws_connected = False

            asyncio.run(_ws_main())

        self._stream_thread = threading.Thread(target=_ws_runner, name="MofslWsStream", daemon=True)
        self._stream_thread.start()
        ready_evt.wait(timeout=4.0)
        return True

    def _rest_stream_loop(self, symbol: str = "NIFTY", num_expiries: int = 2, depth: int = 8) -> None:
        """Fallback rolling REST quote loop if `websockets` package is unavailable."""
        core_idx = 0
        wing_idx = 0
        t2_idx = 0
        batch_no = 0
        with ThreadPoolExecutor(max_workers=self._rest_workers, thread_name_prefix="MofslQuote") as pool:
            while self._stream_running:
                try:
                    spot = self.get_spot_price(symbol, bypass_cache=True)
                except Exception:
                    spot = self._ws_spot[0] if self._ws_spot else 0.0
                if spot <= 0 or not self._sorted_expiries:
                    time.sleep(0.5)
                    continue
                exp1 = self._sorted_expiries[0]
                exp1_map = self._contracts_by_expiry.get(exp1, {})
                all_k1 = sorted(exp1_map.keys())
                if not all_k1:
                    time.sleep(0.5)
                    continue
                atm_k1 = min(all_k1, key=lambda k: abs(k - spot))
                atm_pos = all_k1.index(atm_k1)
                window_k1 = all_k1[max(0, atm_pos - depth) : min(len(all_k1), atm_pos + depth + 1)]
                core_tokens: list[str] = []
                wing_tokens: list[str] = []
                for k in window_k1:
                    pair = exp1_map[k]
                    is_core = abs(k - atm_k1) <= 100.0
                    for ot in ("call", "put"):
                        meta = pair.get(ot)
                        if meta and meta.get("symboltoken"):
                            tok = str(meta["symboltoken"])
                            (core_tokens if is_core else wing_tokens).append(tok)
                t2_tokens: list[str] = []
                if num_expiries > 1 and len(self._sorted_expiries) > 1:
                    exp2 = self._sorted_expiries[1]
                    exp2_map = self._contracts_by_expiry.get(exp2, {})
                    all_k2 = sorted(exp2_map.keys())
                    if all_k2:
                        atm_k2 = min(all_k2, key=lambda k: abs(k - spot))
                        pos2 = all_k2.index(atm_k2)
                        w2 = all_k2[max(0, pos2 - (depth)) : min(len(all_k2), pos2 + (depth) + 1)]
                        for k in w2:
                            pair = exp2_map[k]
                            for ot in ("call", "put"):
                                meta = pair.get(ot)
                                if meta and meta.get("symboltoken"):
                                    t2_tokens.append(str(meta["symboltoken"]))
                batch: list[str] = []
                for _ in range(2):
                    if core_tokens:
                        batch.append(core_tokens[core_idx % len(core_tokens)])
                        core_idx += 1
                if t2_tokens and (batch_no % 3 == 2):
                    batch.append(t2_tokens[t2_idx % len(t2_tokens)])
                    t2_idx += 1
                while len(batch) < self._rest_workers and wing_tokens:
                    batch.append(wing_tokens[wing_idx % len(wing_tokens)])
                    wing_idx += 1
                if batch:
                    futs = [pool.submit(self._fetch_token_quote, tok, True) for tok in batch]
                    for fut in futs:
                        try:
                            fut.result(timeout=self._rest_timeout_sec + 1.0)
                        except Exception:
                            pass
                batch_no += 1

    def stop_rest_stream(self) -> None:
        """Stop background WS/REST quote streamer."""
        self._stream_running = False
        self._ws_connected = False

    @staticmethod
    def _parse_option_quote_response(body: Any) -> dict[str, Any] | None:
        if not isinstance(body, dict):
            return None
        if str(body.get("status", "")).upper() == "ERROR":
            return None
        data = body.get("data", body)
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            return None

        low = {str(k).lower(): v for k, v in data.items()}
        open_px = _paise_to_rupees(low.get("open") or low.get("openprice"))
        high_px = _paise_to_rupees(low.get("high") or low.get("highprice"))
        low_px = _paise_to_rupees(low.get("low") or low.get("lowprice"))
        close_px = _paise_to_rupees(low.get("close") or low.get("closeprice") or low.get("prevclose"))
        ltp = _paise_to_rupees(low.get("ltp") or low.get("lastpricetraded") or low.get("lasttradedprice"))
        bid = _paise_to_rupees(low.get("bid") or low.get("bidprice") or low.get("bestbidprice") or low.get("buyprice1"))
        ask = _paise_to_rupees(low.get("ask") or low.get("askprice") or low.get("bestaskprice") or low.get("sellprice1"))

        if ltp <= 0 and bid > 0 and ask > 0:
            ltp = round((bid + ask) / 2.0, 2)
        if ltp <= 0 and close_px > 0:
            ltp = close_px

        return {
            "ltp": ltp,
            "bid": bid if bid > 0 else round(ltp * 0.995, 2),
            "ask": ask if ask > 0 else round(ltp * 1.005, 2),
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": close_px,
            "volume": _parse_int(low.get("volume") or low.get("totaltradedvolume") or low.get("tradedvolume")),
            "oi": None,  # /rest/report/v3/getltpdata does not return OI
        }

    # ------------------------------------------------------------------
    # Full Option Chain Assembly (Drop-In Interface for option_chain_service)
    # ------------------------------------------------------------------

    def fetch_option_chain(
        self,
        symbol: str = "NIFTY",
        expiry_date: str | None = None,
        depth: int = 15,
    ) -> dict[str, Any] | None:
        """
        Fetch and enrich a complete live NIFTY option chain from Motilal Oswal OpenAPI v3.
        Preserves the exact schema expected by option_chain_service, FastAPI, and LiveQuantPaperTrader.
        """
        if not self.ensure_authenticated():
            logger.warning("MOFSL adapter could not authenticate.")
            return None

        self.load_scrip_master(underlying=symbol)
        if not self._sorted_expiries:
            logger.warning("MOFSL Scrip Master has no active NIFTY expiries.")
            return None

        selected_exp = normalize_expiry_date(expiry_date) if expiry_date else self._sorted_expiries[0]
        if selected_exp not in self._contracts_by_expiry:
            selected_exp = self._sorted_expiries[0]

        spot = self.get_spot_price(symbol)
        exp_strikes_map = self._contracts_by_expiry.get(selected_exp, {})
        all_strikes = sorted(exp_strikes_map.keys())
        if not all_strikes:
            return None

        atm_est = min(all_strikes, key=lambda k: abs(k - spot))
        if depth > 0:
            atm_idx = all_strikes.index(atm_est)
            target_strikes = all_strikes[max(0, atm_idx - depth) : min(len(all_strikes), atm_idx + depth + 1)]
        else:
            target_strikes = all_strikes

        tasks: list[tuple[float, str, str]] = []
        for k in target_strikes:
            pair = exp_strikes_map[k]
            for opt_type in ("call", "put"):
                meta = pair.get(opt_type)
                if meta and meta.get("symboltoken"):
                    tasks.append((k, opt_type, str(meta["symboltoken"])))

        quotes_by_key: dict[tuple[float, str], dict[str, Any]] = {}
        missing_tasks: list[tuple[float, str, str]] = []
        now_ep = time.time()
        max_age = 120.0 if self._ws_connected else (max(self._ws_max_age_sec, 60.0) if self._stream_running else self._ws_max_age_sec)

        with self._ws_lock:
            for k, ot, tok in tasks:
                ws_hit = self._ws_ticks.get(tok)
                if ws_hit and (now_ep - ws_hit.get("ts", 0.0)) <= max_age and ws_hit.get("ltp", 0.0) > 0:
                    quotes_by_key[(k, ot)] = ws_hit
                else:
                    missing_tasks.append((k, ot, tok))

        if missing_tasks:
            missing_tasks.sort(key=lambda item: abs(item[0] - spot))
            if self._ws_connected and len(quotes_by_key) >= 10:
                # Non-blocking async backfill keeps live WebSocket hot path at 0ms REST latency
                self._enqueue_missing_rest_tokens([tok for _, _, tok in missing_tasks])
            else:
                rest_tasks = missing_tasks[:8] if self._ws_connected else missing_tasks
                with ThreadPoolExecutor(max_workers=self._rest_workers) as pool:
                    futures = [(k, ot, pool.submit(self._fetch_token_quote, tok)) for k, ot, tok in rest_tasks]
                    for k, ot, fut in futures:
                        try:
                            q_res = fut.result(timeout=self._rest_timeout_sec * self._rest_retries + 2.0)
                            if q_res and q_res.get("ltp", 0.0) > 0:
                                quotes_by_key[(k, ot)] = q_res
                        except Exception:
                            pass

        if not quotes_by_key:
            logger.warning("MOFSL returned zero live option quotes for NIFTY.")
            return None

        raw_rows: list[dict[str, Any]] = []
        for k in target_strikes:
            c_q = quotes_by_key.get((k, "call")) or {}
            p_q = quotes_by_key.get((k, "put")) or {}
            raw_rows.append(
                {
                    "strike": k,
                    "c_ltp": _parse_float(c_q.get("ltp")),
                    "c_bid": _parse_float(c_q.get("bid")),
                    "c_ask": _parse_float(c_q.get("ask")),
                    "c_open": _parse_float(c_q.get("open")),
                    "c_high": _parse_float(c_q.get("high")),
                    "c_low": _parse_float(c_q.get("low")),
                    "c_close": _parse_float(c_q.get("close")),
                    "c_oi": c_q.get("oi"),
                    "c_vol": _parse_int(c_q.get("volume")),
                    "c_pub_iv": 0.15,
                    "p_ltp": _parse_float(p_q.get("ltp")),
                    "p_bid": _parse_float(p_q.get("bid")),
                    "p_ask": _parse_float(p_q.get("ask")),
                    "p_open": _parse_float(p_q.get("open")),
                    "p_high": _parse_float(p_q.get("high")),
                    "p_low": _parse_float(p_q.get("low")),
                    "p_close": _parse_float(p_q.get("close")),
                    "p_oi": p_q.get("oi"),
                    "p_vol": _parse_int(p_q.get("volume")),
                    "p_pub_iv": 0.15,
                }
            )

        from backend.services.option_chain_service import build_enriched_chain_response

        return build_enriched_chain_response(
            spot=spot,
            selected_exp=selected_exp,
            available_expiries=list(self._sorted_expiries),
            raw_rows=raw_rows,
            depth=depth,
            expiry_source="mofsl_live",
        )


_DEFAULT_MOFSL_ADAPTER: MofslDataAdapter | None = None
_ADAPTER_LOCK = threading.Lock()


def get_mofsl_adapter() -> MofslDataAdapter:
    """Return process-wide singleton Motilal Oswal read-only market data adapter."""
    global _DEFAULT_MOFSL_ADAPTER
    with _ADAPTER_LOCK:
        if _DEFAULT_MOFSL_ADAPTER is None:
            _DEFAULT_MOFSL_ADAPTER = MofslDataAdapter()
        return _DEFAULT_MOFSL_ADAPTER


def fetch_mofsl_chain(
    symbol: str = "NIFTY",
    expiry_date: str | None = None,
    depth: int = 15,
) -> dict[str, Any] | None:
    """Convenience entry point to pull an enriched live option chain via Motilal Oswal."""
    return get_mofsl_adapter().fetch_option_chain(symbol=symbol, expiry_date=expiry_date, depth=depth)
