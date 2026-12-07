"""HTTP 请求工具：统一重试、超时、User-Agent 与 OpenAlex 智能限流熔断"""

import email.utils
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import requests

# 统一 User-Agent（Crossref polite pool 可通过 CROSSREF_MAILTO 设置邮箱；
# OpenAlex 已废弃 mailto polite pool，改由 OPENALEX_API_KEY 走 Authorization 请求头）
_MAILTO = os.environ.get("CROSSREF_MAILTO", "")
USER_AGENT = f"DailyPaperBot/1.0 (mailto:{_MAILTO})" if _MAILTO else "DailyPaperBot/1.0"


class SourceSkipped(list):
    """Source intentionally unavailable in this environment."""


class PartialSourceError(RuntimeError):
    """A source failed after collecting usable records or partially completing passes."""

    def __init__(self, message, papers):
        super().__init__(message)
        self.papers = papers


class OpenAlexRateLimitError(requests.RequestException):
    """Raised when OpenAlex hits HTTP 429 quota/rate limits or the circuit breaker is open."""

    def __init__(
        self,
        message: str,
        *,
        is_daily_quota: bool = False,
        reason: str = "",
        response=None,
    ):
        super().__init__(message, response=response)
        self.is_daily_quota = is_daily_quota
        self.reason = reason


def is_openalex_url(url: str) -> bool:
    """Return True if the request targets the OpenAlex API."""
    return "api.openalex.org" in (url or "").lower()


def is_openalex_singleton_url(url: str, params: Optional[Dict] = None) -> bool:
    """Return True if the request is a free singleton OpenAlex work lookup (/works/<id>)."""
    if not is_openalex_url(url):
        return False
    if params and (params.get("search") or params.get("filter")):
        return False
    low = (url or "").lower().split("?", 1)[0].rstrip("/")
    idx = low.find("api.openalex.org/works/")
    return idx != -1 and len(low) > idx + len("api.openalex.org/works/")


def get_openalex_api_key(explicit_key: str = "") -> str:
    """Resolve OPENALEX_API_KEY from explicit value or environment (never placed in URL)."""
    return (explicit_key or os.environ.get("OPENALEX_API_KEY", "")).strip()


def _parse_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_int(value: Any) -> Optional[int]:
    num = _parse_float(value)
    if num is None:
        return None
    return int(num)


def _parse_retry_after(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    numeric = _parse_float(value)
    if numeric is not None:
        return max(0.0, numeric)
    try:
        parsed_dt = email.utils.parsedate_to_datetime(str(value).strip())
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        return max(0.0, (parsed_dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


_OPENALEX_LOCK = threading.Lock()


def _new_openalex_state() -> Dict[str, Any]:
    return {
        "tripped": False,
        "trip_reason": "",
        "auth_failed": False,
        "singleton_blocked": False,
        "auth_mode": "api_key" if bool(get_openalex_api_key()) else "keyless",
        "requests_made": 0,
        "skipped_calls": 0,
        "credits_used": 0,
        "cost_usd": 0.0,
        "start_remaining": None,
        "end_remaining": None,
        "limit": None,
        "start_remaining_usd": None,
        "end_remaining_usd": None,
        "limit_usd": None,
        "reset_seconds": None,
    }


_OPENALEX_STATE: Dict[str, Any] = _new_openalex_state()


def reset_openalex_rate_limit_state() -> None:
    """Reset process-wide OpenAlex circuit breaker and credit telemetry."""
    global _OPENALEX_STATE
    with _OPENALEX_LOCK:
        _OPENALEX_STATE = _new_openalex_state()


def is_openalex_rate_limited() -> bool:
    """Return True if the process-wide OpenAlex circuit breaker has tripped."""
    with _OPENALEX_LOCK:
        return bool(_OPENALEX_STATE["tripped"])


def is_openalex_breaker_blocking(url: str = "", params: Optional[Dict] = None) -> bool:
    """Return True if the circuit breaker blocks this specific OpenAlex call.

    Free singleton lookups (/works/<id>) are allowed through after a daily-quota 429
    unless authentication failed (401/403) or OpenAlex also rate-limited a singleton call.
    """
    with _OPENALEX_LOCK:
        if not _OPENALEX_STATE["tripped"]:
            return False
        if _OPENALEX_STATE["auth_failed"]:
            return True
        if url and is_openalex_singleton_url(url, params):
            return bool(_OPENALEX_STATE["singleton_blocked"])
        return True


def trip_openalex_circuit_breaker(
    reason: str = "rate_limited_429",
    *,
    auth_failed: bool = False,
    singleton_blocked: bool = False,
) -> None:
    """Trip the shared OpenAlex circuit breaker so fetch and enrich skip further calls."""
    with _OPENALEX_LOCK:
        _OPENALEX_STATE["tripped"] = True
        if auth_failed:
            _OPENALEX_STATE["auth_failed"] = True
            _OPENALEX_STATE["trip_reason"] = reason or "auth_failed"
        elif not _OPENALEX_STATE["trip_reason"]:
            _OPENALEX_STATE["trip_reason"] = reason or "rate_limited_429"
        if singleton_blocked:
            _OPENALEX_STATE["singleton_blocked"] = True


def record_openalex_skipped_call(count: int = 1) -> None:
    """Increment the counter of OpenAlex calls skipped due to the circuit breaker."""
    if count <= 0:
        return
    with _OPENALEX_LOCK:
        _OPENALEX_STATE["skipped_calls"] += int(count)


def get_openalex_rate_limit_summary() -> Dict[str, Any]:
    """Return a snapshot of OpenAlex rate-limit headers, credits used, and breaker status."""
    with _OPENALEX_LOCK:
        snap = dict(_OPENALEX_STATE)
        snap["cost_usd"] = round(float(snap["cost_usd"]), 6)
        return snap


def _record_openalex_response(headers: Optional[Dict[str, Any]], *, auth_mode: str) -> None:
    lower_headers = {str(k).lower(): v for k, v in (headers or {}).items()}
    rem = _parse_int(lower_headers.get("x-ratelimit-remaining"))
    lim = _parse_int(lower_headers.get("x-ratelimit-limit"))
    rem_usd = _parse_float(lower_headers.get("x-ratelimit-remaining-usd"))
    lim_usd = _parse_float(lower_headers.get("x-ratelimit-limit-usd"))
    credits = _parse_int(lower_headers.get("x-ratelimit-credits-used"))
    cost_usd = _parse_float(lower_headers.get("x-ratelimit-cost-usd"))
    reset_s = _parse_int(lower_headers.get("x-ratelimit-reset"))

    with _OPENALEX_LOCK:
        _OPENALEX_STATE["auth_mode"] = auth_mode
        _OPENALEX_STATE["requests_made"] += 1
        if credits is not None and credits > 0:
            _OPENALEX_STATE["credits_used"] += credits
        if cost_usd is not None and cost_usd > 0:
            _OPENALEX_STATE["cost_usd"] += cost_usd
        if lim is not None:
            _OPENALEX_STATE["limit"] = lim
        if lim_usd is not None:
            _OPENALEX_STATE["limit_usd"] = lim_usd
        if rem is not None:
            if _OPENALEX_STATE["start_remaining"] is None:
                _OPENALEX_STATE["start_remaining"] = rem
            _OPENALEX_STATE["end_remaining"] = rem
        if rem_usd is not None:
            if _OPENALEX_STATE["start_remaining_usd"] is None:
                _OPENALEX_STATE["start_remaining_usd"] = rem_usd
            _OPENALEX_STATE["end_remaining_usd"] = rem_usd
        if reset_s is not None:
            _OPENALEX_STATE["reset_seconds"] = reset_s


def classify_openalex_429(headers: Optional[Dict[str, Any]]) -> Tuple[bool, str, Optional[float]]:
    """Classify an OpenAlex HTTP 429 response into daily-quota exhaustion vs transient burst.

    Returns:
        (is_daily_quota, reason, retry_wait_seconds)
    """
    lower_headers = {str(k).lower(): v for k, v in (headers or {}).items()}
    rem = _parse_float(lower_headers.get("x-ratelimit-remaining"))
    rem_usd = _parse_float(lower_headers.get("x-ratelimit-remaining-usd"))
    retry_after = _parse_retry_after(lower_headers.get("retry-after"))
    reset_s = _parse_float(lower_headers.get("x-ratelimit-reset"))

    if rem is not None and rem <= 0:
        return True, "x_ratelimit_remaining_0", None
    if rem_usd is not None and rem_usd <= 0:
        return True, "x_ratelimit_remaining_usd_0", None
    if retry_after is not None and retry_after > 60:
        return True, f"retry_after_{int(retry_after)}s", None
    if retry_after is None and rem is None and rem_usd is None and reset_s is not None and reset_s > 60:
        return True, f"ratelimit_reset_{int(reset_s)}s", None

    if retry_after is not None and 0 < retry_after <= 60:
        return False, f"transient_retry_after_{retry_after:g}s", retry_after
    if retry_after is None and reset_s is not None and 0 < reset_s <= 60:
        return False, f"transient_reset_{reset_s:g}s", reset_s
    return False, "transient_429", None


def _strip_api_key_param(params: Optional[Dict]) -> Tuple[Optional[Dict], str]:
    """Ensure api_key is never leaked in query parameters; extract if present."""
    if not params:
        return params, ""
    extracted = ""
    cleaned = {}
    for k, v in params.items():
        if str(k).lower() == "api_key":
            extracted = str(v or "").strip()
        else:
            cleaned[k] = v
    if not extracted and len(cleaned) == len(params):
        return params, ""
    return cleaned, extracted


def request_json(
    url: str,
    params: Optional[Dict] = None,
    timeout: int = 20,
    headers: Optional[Dict[str, str]] = None,
) -> Optional[Dict]:
    """通用 JSON GET 请求；对 OpenAlex 启用 Header 鉴权与智能 429 熔断。"""
    openalex = is_openalex_url(url)
    clean_params, popped_key = _strip_api_key_param(params) if openalex else (params, "")
    oa_key = get_openalex_api_key(popped_key) if openalex else ""
    auth_mode = "api_key" if oa_key else "keyless"
    is_singleton = is_openalex_singleton_url(url, clean_params) if openalex else False

    if openalex:
        with _OPENALEX_LOCK:
            _OPENALEX_STATE["auth_mode"] = auth_mode
        if is_openalex_breaker_blocking(url, clean_params):
            record_openalex_skipped_call(1)
            snap = get_openalex_rate_limit_summary()
            reason = snap["trip_reason"] or "rate_limited_429"
            raise OpenAlexRateLimitError(
                f"OpenAlex circuit breaker active ({reason})",
                is_daily_quota=not snap["auth_failed"],
                reason=reason,
            )

    req_headers: Dict[str, str] = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    if openalex and oa_key and "Authorization" not in req_headers:
        req_headers["Authorization"] = f"Bearer {oa_key}"

    for attempt in range(3):
        try:
            resp = requests.get(url, params=clean_params, timeout=timeout, headers=req_headers)
            if openalex:
                _record_openalex_response(resp.headers, auth_mode=auth_mode)
            if resp.status_code == 200:
                return resp.json()
            if openalex and resp.status_code in (401, 403):
                reason = f"auth_failed_http_{resp.status_code}"
                trip_openalex_circuit_breaker(reason, auth_failed=True, singleton_blocked=True)
                raise OpenAlexRateLimitError(
                    f"OpenAlex HTTP {resp.status_code} authentication failed (OPENALEX_API_KEY invalid or expired)",
                    is_daily_quota=False,
                    reason=reason,
                    response=resp,
                )
            if resp.status_code == 429:
                if openalex:
                    is_daily, reason, wait_s = classify_openalex_429(resp.headers)
                    if is_daily:
                        trip_openalex_circuit_breaker(reason, singleton_blocked=is_singleton)
                        raise OpenAlexRateLimitError(
                            f"OpenAlex HTTP 429 daily quota exhausted ({reason})",
                            is_daily_quota=True,
                            reason=reason,
                            response=resp,
                        )
                    if attempt == 2:
                        trip_openalex_circuit_breaker(
                            "persistent_429_after_3_attempts",
                            singleton_blocked=is_singleton,
                        )
                        raise OpenAlexRateLimitError(
                            "OpenAlex HTTP 429 rate limit persisted after 3 attempts",
                            is_daily_quota=False,
                            reason="persistent_429_after_3_attempts",
                            response=resp,
                        )
                    time.sleep(wait_s if wait_s is not None else 5 * (attempt + 1))
                    continue
                if attempt == 2:
                    resp.raise_for_status()
                time.sleep(5 * (attempt + 1))
                continue
            resp.raise_for_status()
            raise ValueError(f"Unexpected HTTP status {resp.status_code}")
        except OpenAlexRateLimitError:
            raise
        except requests.HTTPError as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            if status_code is not None and 400 <= status_code < 500 and status_code not in (408, 429):
                raise
            if attempt == 2:
                raise
            time.sleep(2)
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2)
    raise RuntimeError("HTTP retries exhausted")
