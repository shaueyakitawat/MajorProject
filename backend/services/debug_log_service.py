"""
backend/services/debug_log_service.py
================================================================================
Thread-safe structured JSON / JSONL debug logger for:
1. External API HTTP calls (`outputs/debug_logs/api_trace_YYYYMMDD.jsonl`)
   capturing URL, method, masked request headers, masked payload, HTTP status,
   latency_ms, and raw/JSON response body.
2. Live paper-trade lifecycle events (`outputs/debug_logs/trades_debug_YYYYMMDD.jsonl`)
   capturing TRADE_OPEN, TRADE_CLOSE, OMS_REJECT, OMS_ERROR, and periodic
   SCAN_SUMMARY diagnostics.
3. Most recent Motilal auth/token trace (`outputs/debug_logs/latest_mofsl_auth_debug.json`)
   for fast debugging of MO1001 / header / token issues without leaking raw secrets.
================================================================================
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEBUG_LOG_DIR = PROJECT_ROOT / "outputs" / "debug_logs"

_WRITE_LOCK = threading.Lock()
_SENSITIVE_KEYS = {
    "authorization",
    "apikey",
    "apisecretkey",
    "api_secret",
    "installedappid",
    "password",
    "totp",
    "2fa",
    "authtoken",
    "accesstoken",
}


def _mask_secret(value: Any) -> str:
    s = str(value or "")
    if not s:
        return ""
    if len(s) <= 8:
        return f"*** (len={len(s)})"
    return f"{s[:4]}...{s[-4:]} (len={len(s)})"


def sanitize_mapping(obj: Any) -> Any:
    """Recursively mask credential fields while preserving header/key presence & lengths."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in _SENSITIVE_KEYS:
                out[str(k)] = _mask_secret(v)
            else:
                out[str(k)] = sanitize_mapping(v)
        return out
    if isinstance(obj, list):
        return [sanitize_mapping(item) for item in obj]
    return obj


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    try:
        with _WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
    except Exception:
        pass


def log_api_trace(
    *,
    provider: str,
    operation: str,
    method: str,
    url: str,
    request_headers: dict[str, Any] | None = None,
    request_body: Any = None,
    status_code: int | None = None,
    latency_ms: float | None = None,
    response_body: Any = None,
    error: str | None = None,
    is_auth: bool = False,
) -> Path:
    """Append one API HTTP request/response trace to today's `api_trace_YYYYMMDD.jsonl`."""
    now = dt.datetime.now().astimezone()
    day_tag = now.strftime("%Y%m%d")
    trace_path = DEBUG_LOG_DIR / f"api_trace_{day_tag}.jsonl"

    record = {
        "timestamp": now.isoformat(timespec="milliseconds"),
        "provider": provider,
        "operation": operation,
        "method": method.upper(),
        "url": url,
        "request_headers": sanitize_mapping(request_headers or {}),
        "request_body": sanitize_mapping(request_body),
        "status_code": status_code,
        "latency_ms": round(latency_ms, 2) if latency_ms is not None else None,
        "response_body": response_body,
        "error": error,
    }
    _append_jsonl(trace_path, record)

    if is_auth:
        try:
            with _WRITE_LOCK:
                DEBUG_LOG_DIR.mkdir(parents=True, exist_ok=True)
                auth_path = DEBUG_LOG_DIR / "latest_mofsl_auth_debug.json"
                auth_path.write_text(
                    json.dumps(record, indent=2, default=str, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
        except Exception:
            pass
    return trace_path


def log_trade_event(event_type: str, payload: dict[str, Any]) -> Path:
    """Append one live trade/execution/scan debug event to today's `trades_debug_YYYYMMDD.jsonl`."""
    now = dt.datetime.now().astimezone()
    day_tag = now.strftime("%Y%m%d")
    trade_path = DEBUG_LOG_DIR / f"trades_debug_{day_tag}.jsonl"
    record = {
        "timestamp": now.isoformat(timespec="milliseconds"),
        "event": event_type,
        "data": payload,
    }
    _append_jsonl(trade_path, record)
    return trade_path
