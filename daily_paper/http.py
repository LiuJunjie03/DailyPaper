"""HTTP 请求工具：统一重试、超时、User-Agent 与 OpenAlex 智能限流熔断"""

import email.utils
import inspect
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import requests

# 统一 User-Agent（Crossref polite pool 可通过 CROSSREF_MAILTO 设置邮箱；
# OpenAlex 已废弃 mailto polite pool，改由 OPENALEX_API_KEY 走 Authorization 请求头）
_MAILTO = os.environ.get("CROSSREF_MAILTO", "")
USER_AGENT = f"DailyPaperBot/1.0 (mailto:{_MAILTO})" if _MAILTO else "DailyPaperBot/1.0"


def get_user_agent(explicit_mailto: str = "") -> str:
    """Build User-Agent dynamically so runtime CROSSREF_MAILTO or config mailto is honored."""
    mailto = (explicit_mailto or os.environ.get("CROSSREF_MAILTO", "")).strip()
    return f"DailyPaperBot/1.0 (mailto:{mailto})" if mailto else "DailyPaperBot/1.0"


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


class SemanticScholarRateLimitError(requests.RequestException):
    """Raised when Semantic Scholar hits auth failure (401/403) or its circuit breaker is open."""

    def __init__(
        self,
        message: str,
        *,
        is_auth_failure: bool = False,
        reason: str = "",
        response=None,
    ):
        super().__init__(message, response=response)
        self.is_auth_failure = is_auth_failure
        self.reason = reason


_DEFAULT_DOMAIN_INTERVALS: Dict[str, float] = {
    "api.semanticscholar.org": 2.5,
    "export.arxiv.org": 3.0,
    "api.crossref.org": 0.25,
}
_DOMAIN_INTERVALS: Dict[str, float] = dict(_DEFAULT_DOMAIN_INTERVALS)
_DOMAIN_META_LOCK = threading.Lock()
_DOMAIN_LOCKS: Dict[str, threading.Lock] = {}
_DOMAIN_LAST_TS: Dict[str, float] = {}
_OUTBOUND_TLS = threading.local()

_CROSSREF_LOCK = threading.Lock()


def _new_crossref_rate_state() -> Dict[str, Any]:
    return {
        "limit": None,
        "interval_s": None,
        "effective_spacing_s": _DEFAULT_DOMAIN_INTERVALS["api.crossref.org"],
        "recommended_concurrency": 2,
        "headers_seen": False,
        "status_429": 0,
    }


_CROSSREF_STATE: Dict[str, Any] = _new_crossref_rate_state()


def reset_thread_outbound_requests() -> None:
    """Reset per-thread outbound HTTP call counter (used to distinguish real calls from breaker skips)."""
    _OUTBOUND_TLS.count = 0


def note_thread_outbound_request(count: int = 1) -> None:
    """Record actual outbound HTTP call(s) on the current thread."""
    if count > 0:
        _OUTBOUND_TLS.count = int(getattr(_OUTBOUND_TLS, "count", 0)) + int(count)


def get_thread_outbound_requests() -> int:
    """Return number of actual outbound HTTP calls made on the current thread since last reset."""
    return int(getattr(_OUTBOUND_TLS, "count", 0))


def _extract_known_domain(url_or_domain: str) -> str:
    low = (url_or_domain or "").lower()
    for dom in _DOMAIN_INTERVALS:
        if dom in low:
            return dom
    return low.strip()


def reset_domain_rate_limiters() -> None:
    """Clear per-domain pacing timestamps and restore default intervals (used at run start and in tests)."""
    global _CROSSREF_STATE
    with _DOMAIN_META_LOCK:
        _DOMAIN_LAST_TS.clear()
        _DOMAIN_INTERVALS.clear()
        _DOMAIN_INTERVALS.update(_DEFAULT_DOMAIN_INTERVALS)
    with _CROSSREF_LOCK:
        _CROSSREF_STATE = _new_crossref_rate_state()


def is_crossref_url(url: str) -> bool:
    """Return True if the request targets the Crossref REST API."""
    return "api.crossref.org" in (url or "").lower()


def _parse_crossref_interval_seconds(value: Any) -> Optional[float]:
    if value is None:
        return None
    raw = str(value).strip().lower()
    if not raw:
        return None
    try:
        if raw.endswith("ms"):
            val = float(raw[:-2].strip()) / 1000.0
        elif raw.endswith("m"):
            val = float(raw[:-1].strip()) * 60.0
        elif raw.endswith("s"):
            val = float(raw[:-1].strip())
        else:
            val = float(raw)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def update_crossref_rate_limit_from_headers(
    headers: Optional[Dict[str, Any]],
    *,
    status_code: int = 200,
) -> Dict[str, Any]:
    """Adapt Crossref pacing interval and worker concurrency from X-Rate-Limit-Limit / X-Rate-Limit-Interval."""
    lower_headers = _safe_headers_dict(headers) if headers else {}
    lim = _parse_int(
        lower_headers.get("x-rate-limit-limit")
        if lower_headers.get("x-rate-limit-limit") is not None
        else lower_headers.get("x-ratelimit-limit")
    )
    interval_s = _parse_crossref_interval_seconds(
        lower_headers.get("x-rate-limit-interval")
        if lower_headers.get("x-rate-limit-interval") is not None
        else lower_headers.get("x-ratelimit-interval")
    )

    with _CROSSREF_LOCK:
        if status_code == 429:
            _CROSSREF_STATE["status_429"] += 1
            cur_spacing = float(_CROSSREF_STATE["effective_spacing_s"] or 0.25)
            new_spacing = round(min(5.0, max(1.0, cur_spacing * 2.0)), 4)
            _CROSSREF_STATE["effective_spacing_s"] = new_spacing
            _CROSSREF_STATE["recommended_concurrency"] = 1
            with _DOMAIN_META_LOCK:
                _DOMAIN_INTERVALS["api.crossref.org"] = new_spacing
            return dict(_CROSSREF_STATE)

        if lim is not None and lim > 0 and interval_s is not None and interval_s > 0:
            rps = float(lim) / float(interval_s)
            # Keep a 1.5x safety margin and a 0.05s floor (max 20 RPS)
            new_spacing = round(min(5.0, max(0.05, (float(interval_s) / float(lim)) * 1.5)), 4)
            if rps < 3.0:
                workers = 1
            elif rps < 15.0:
                workers = 2
            elif rps < 40.0:
                workers = 3
            else:
                workers = 4
            _CROSSREF_STATE["limit"] = lim
            _CROSSREF_STATE["interval_s"] = interval_s
            _CROSSREF_STATE["effective_spacing_s"] = new_spacing
            _CROSSREF_STATE["recommended_concurrency"] = workers
            _CROSSREF_STATE["headers_seen"] = True
            with _DOMAIN_META_LOCK:
                _DOMAIN_INTERVALS["api.crossref.org"] = new_spacing
        return dict(_CROSSREF_STATE)


def get_crossref_rate_limit_summary() -> Dict[str, Any]:
    """Return current adaptive Crossref rate-limit state."""
    with _CROSSREF_LOCK:
        return dict(_CROSSREF_STATE)


def wait_for_domain_slot(
    url_or_domain: str,
    min_interval_s: Optional[float] = None,
    *,
    sleep_fn=None,
) -> None:
    """Serialize and pace requests per domain across the entire Python process."""
    domain = _extract_known_domain(url_or_domain)
    interval = _DOMAIN_INTERVALS.get(domain, 0.0) if min_interval_s is None else float(min_interval_s)
    if interval <= 0:
        return
    with _DOMAIN_META_LOCK:
        dom_lock = _DOMAIN_LOCKS.setdefault(domain, threading.Lock())
    _sleep = sleep_fn or time.sleep
    with dom_lock:
        now = time.monotonic()
        with _DOMAIN_META_LOCK:
            last_ts = _DOMAIN_LAST_TS.get(domain)
        if last_ts is not None:
            elapsed = now - last_ts
            if elapsed < interval:
                _sleep(interval - elapsed)
        with _DOMAIN_META_LOCK:
            _DOMAIN_LAST_TS[domain] = time.monotonic()


def is_s2_url(url: str) -> bool:
    """Return True iff the request strictly targets the HTTPS Semantic Scholar API host."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return (
        parts.scheme.lower() == "https"
        and (parts.hostname or "").strip().lower() == "api.semanticscholar.org"
        and parts.port in (None, 443)
    )


def get_s2_api_key(explicit_key: str = "") -> str:
    """Resolve SEMANTIC_SCHOLAR_API_KEY from explicit value or environment, stripped of whitespace."""
    return (explicit_key or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "")).strip()


def is_openalex_url(url: str) -> bool:
    """Return True iff the request strictly targets the HTTPS OpenAlex API host."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    return (
        parts.scheme.lower() == "https"
        and (parts.hostname or "").strip().lower() == "api.openalex.org"
        and parts.port in (None, 443)
    )


def is_openalex_singleton_url(url: str, params: Optional[Dict] = None) -> bool:
    """Return True if the request is a free singleton OpenAlex work lookup (/works/<id>)."""
    if not is_openalex_url(url):
        return False
    if params and (params.get("search") or params.get("filter")):
        return False
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    path_low = (parts.path or "").rstrip("/").lower()
    if not path_low.startswith("/works/"):
        return False
    work_id = path_low.removeprefix("/works/").strip("/")
    return bool(work_id)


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


def _supports_kwarg(fn, kw_name: str) -> bool:
    target = getattr(fn, "side_effect", None)
    check_fn = target if callable(target) else fn
    try:
        sig = inspect.signature(check_fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kw_name:
            return True
    return False


def _send_with_scoped_auth(
    method_up: str,
    url: str,
    *,
    params: Optional[Dict],
    json_body: Any,
    headers: Dict[str, str],
    timeout: int,
    send_fn,
    allowed_url_fn,
    sensitive_headers: Tuple[str, ...],
    max_redirects: int = 3,
):
    """Execute HTTP request with allow_redirects=False when supported, never forwarding API keys off-host or on HTTP downgrade."""
    current_url = url
    cur_params = params
    supports_no_redir = _supports_kwarg(send_fn, "allow_redirects")
    sensitive_low = {h.lower() for h in sensitive_headers}

    for _hop in range(max_redirects + 1):
        is_allowed = bool(allowed_url_fn(current_url))
        hop_headers = {
            k: v
            for k, v in headers.items()
            if is_allowed or k.lower() not in sensitive_low
        }
        kwargs: Dict[str, Any] = {"timeout": timeout, "headers": hop_headers}
        if cur_params is not None:
            kwargs["params"] = cur_params
        if method_up == "POST":
            kwargs["json"] = json_body
        if supports_no_redir:
            kwargs["allow_redirects"] = False

        try:
            resp = send_fn(current_url, **kwargs)
        except TypeError as exc:
            if supports_no_redir and "allow_redirects" in str(exc):
                kwargs.pop("allow_redirects", None)
                supports_no_redir = False
                resp = send_fn(current_url, **kwargs)
            else:
                raise
        code = int(getattr(resp, "status_code", 0) or 0)
        if code in (301, 302, 303, 307, 308):
            hdrs = _safe_headers_dict(getattr(resp, "headers", None))
            loc = str(hdrs.get("location") or "").strip()
            if not loc:
                return resp
            next_url = urljoin(current_url, loc)
            if not allowed_url_fn(next_url):
                # Never follow redirects off the trusted HTTPS API origin or downgrade protocol.
                return resp
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
            current_url = next_url
            cur_params = None
            continue
        return resp
    return resp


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
    crossref = is_crossref_url(url)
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

    req_headers: Dict[str, str] = {"User-Agent": get_user_agent()}
    if headers:
        req_headers.update(headers)
    if openalex and oa_key and "Authorization" not in req_headers:
        req_headers["Authorization"] = f"Bearer {oa_key}"

    for attempt in range(3):
        try:
            if crossref:
                wait_for_domain_slot("api.crossref.org")
            note_thread_outbound_request(1)
            if openalex:
                resp = _send_with_scoped_auth(
                    "GET",
                    url,
                    params=clean_params,
                    json_body=None,
                    headers=req_headers,
                    timeout=timeout,
                    send_fn=requests.get,
                    allowed_url_fn=is_openalex_url,
                    sensitive_headers=("Authorization",),
                )
            else:
                resp = requests.get(url, params=clean_params, timeout=timeout, headers=req_headers)
            if openalex:
                _record_openalex_response(resp.headers, auth_mode=auth_mode)
            elif crossref:
                update_crossref_rate_limit_from_headers(
                    getattr(resp, "headers", None),
                    status_code=int(resp.status_code),
                )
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


# ═══════════════════════════════════════════════════════════
#  统一 Semantic Scholar 客户端（限速 + Header 鉴权 + 403/429 熔断）
# ═══════════════════════════════════════════════════════════

_S2_LOCK = threading.Lock()


def _new_s2_state() -> Dict[str, Any]:
    return {
        "tripped": False,
        "trip_reason": "",
        "tripped_at_monotonic": None,
        "last_request_monotonic": None,
        "last_429_monotonic": None,
        "auth_failed": False,
        "auth_mode": "api_key" if bool(get_s2_api_key()) else "keyless",
        "requests_made": 0,
        "status_200": 0,
        "status_429": 0,
        "status_403": 0,
        "status_other": 0,
        "skipped_calls": 0,
        "consecutive_429_failures": 0,
    }


_S2_STATE: Dict[str, Any] = _new_s2_state()


def reset_s2_rate_limit_state() -> None:
    """Reset process-wide Semantic Scholar circuit breaker, telemetry, and pacing slot."""
    global _S2_STATE
    with _S2_LOCK:
        _S2_STATE = _new_s2_state()
    with _DOMAIN_META_LOCK:
        _DOMAIN_LAST_TS.pop("api.semanticscholar.org", None)


def is_s2_rate_limited() -> bool:
    """Return True if the shared Semantic Scholar circuit breaker has tripped."""
    with _S2_LOCK:
        return bool(_S2_STATE["tripped"])


def trip_s2_circuit_breaker(reason: str = "rate_limited_429", *, auth_failed: bool = False) -> None:
    """Trip the shared Semantic Scholar circuit breaker across fetch, batch citations, and enrich."""
    with _S2_LOCK:
        if not _S2_STATE["tripped"] or _S2_STATE.get("tripped_at_monotonic") is None:
            _S2_STATE["tripped_at_monotonic"] = time.monotonic()
        _S2_STATE["tripped"] = True
        if auth_failed:
            _S2_STATE["auth_failed"] = True
            _S2_STATE["trip_reason"] = reason or "auth_failed"
        elif not _S2_STATE["trip_reason"]:
            _S2_STATE["trip_reason"] = reason or "rate_limited_429"


def clear_s2_transient_breaker_for_retry() -> bool:
    """Re-open the S2 429 circuit breaker once for end-of-run deferred retry (refuses if auth_failed)."""
    with _S2_LOCK:
        if _S2_STATE["auth_failed"]:
            return False
        _S2_STATE["tripped"] = False
        _S2_STATE["trip_reason"] = ""
        _S2_STATE["tripped_at_monotonic"] = None
        _S2_STATE["last_429_monotonic"] = None
        _S2_STATE["consecutive_429_failures"] = 0
    with _DOMAIN_META_LOCK:
        _DOMAIN_LAST_TS.pop("api.semanticscholar.org", None)
    return True


def record_s2_skipped_call(count: int = 1) -> None:
    if count <= 0:
        return
    with _S2_LOCK:
        _S2_STATE["skipped_calls"] += int(count)


def get_s2_rate_limit_summary() -> Dict[str, Any]:
    with _S2_LOCK:
        return dict(_S2_STATE)


def _safe_headers_dict(headers_obj: Any) -> Dict[str, Any]:
    if isinstance(headers_obj, (dict, requests.structures.CaseInsensitiveDict)):
        return {str(k).lower(): v for k, v in headers_obj.items()}
    return {}


def s2_request(
    method: str,
    url: str,
    *,
    params: Optional[Dict] = None,
    json_body: Any = None,
    api_key: str = "",
    timeout: int = 25,
    max_retries: int = 1,
    retry_base_wait: float = 15.0,
    max_retries_5xx: int = 1,
    consecutive_429_trip_threshold: int = 3,
    pace: bool = True,
    get_fn=None,
    post_fn=None,
    sleep_fn=None,
) -> Optional[requests.Response]:
    """Unified Semantic Scholar HTTP client with 1 RPS pacing, Retry-After, 403 fast-fail, and 429 breaker."""
    key = get_s2_api_key(api_key)
    auth_mode = "api_key" if key else "keyless"
    with _S2_LOCK:
        _S2_STATE["auth_mode"] = auth_mode

    if is_s2_rate_limited():
        record_s2_skipped_call(1)
        snap = get_s2_rate_limit_summary()
        reason = snap["trip_reason"] or "rate_limited_429"
        raise SemanticScholarRateLimitError(
            f"Semantic Scholar circuit breaker active ({reason})",
            is_auth_failure=bool(snap["auth_failed"]),
            reason=reason,
        )

    req_headers: Dict[str, str] = {"User-Agent": get_user_agent()}
    if key:
        req_headers["x-api-key"] = key

    _get = get_fn or requests.get
    _post = post_fn or requests.post
    _sleep = sleep_fn or time.sleep
    method_up = (method or "GET").upper()

    if pace:
        wait_for_domain_slot("api.semanticscholar.org", sleep_fn=_sleep)

    max_total_attempts = max(max_retries, max_retries_5xx) + 1
    last_resp: Optional[requests.Response] = None

    for attempt in range(max_total_attempts):
        try:
            note_thread_outbound_request(1)
            if method_up == "POST":
                resp = _send_with_scoped_auth(
                    "POST",
                    url,
                    params=params,
                    json_body=json_body,
                    headers=req_headers,
                    timeout=timeout,
                    send_fn=_post,
                    allowed_url_fn=is_s2_url,
                    sensitive_headers=("x-api-key",),
                )
            else:
                resp = _send_with_scoped_auth(
                    "GET",
                    url,
                    params=params,
                    json_body=None,
                    headers=req_headers,
                    timeout=timeout,
                    send_fn=_get,
                    allowed_url_fn=is_s2_url,
                    sensitive_headers=("x-api-key",),
                )
            last_resp = resp
            now_mono = time.monotonic()
            with _S2_LOCK:
                _S2_STATE["requests_made"] += 1
                _S2_STATE["last_request_monotonic"] = now_mono

            code = int(resp.status_code)
            if code == 200:
                with _S2_LOCK:
                    _S2_STATE["status_200"] += 1
                    _S2_STATE["consecutive_429_failures"] = 0
                return resp

            if code in (401, 403):
                reason = f"auth_failed_http_{code}"
                with _S2_LOCK:
                    _S2_STATE["status_403"] += 1
                trip_s2_circuit_breaker(reason, auth_failed=True)
                raise SemanticScholarRateLimitError(
                    f"Semantic Scholar HTTP {code} authentication failed (SEMANTIC_SCHOLAR_API_KEY invalid or forbidden)",
                    is_auth_failure=True,
                    reason=reason,
                    response=resp,
                )

            if code == 429:
                with _S2_LOCK:
                    _S2_STATE["status_429"] += 1
                    _S2_STATE["last_429_monotonic"] = time.monotonic()
                hdrs = _safe_headers_dict(getattr(resp, "headers", None))
                retry_after = _parse_retry_after(hdrs.get("retry-after"))
                if retry_after is not None and retry_after > 90:
                    reason = f"retry_after_{int(retry_after)}s"
                    trip_s2_circuit_breaker(reason)
                    raise SemanticScholarRateLimitError(
                        f"Semantic Scholar HTTP 429 long Retry-After ({int(retry_after)}s)",
                        reason=reason,
                        response=resp,
                    )
                if attempt < max_retries:
                    wait_s = (
                        retry_after
                        if (retry_after is not None and 0 < retry_after <= 90)
                        else retry_base_wait * (attempt + 1)
                    )
                    _sleep(wait_s)
                    continue
                with _S2_LOCK:
                    _S2_STATE["consecutive_429_failures"] += 1
                    consec = _S2_STATE["consecutive_429_failures"]
                if consecutive_429_trip_threshold > 0 and consec >= consecutive_429_trip_threshold:
                    trip_s2_circuit_breaker(f"consecutive_429_x{consec}")
                return resp

            with _S2_LOCK:
                _S2_STATE["status_other"] += 1

            # Non-retryable 4xx (e.g. 400 / 404) returns immediately
            if 400 <= code < 500 and code != 408:
                return resp

            # 5xx / 408 server error
            if attempt < max_retries_5xx:
                _sleep(3)
                continue
            return resp

        except SemanticScholarRateLimitError:
            raise
        except requests.RequestException:
            if attempt >= max_retries:
                return None
            _sleep(5 * (attempt + 1))

    return last_resp


def s2_request_json(
    url: str,
    *,
    params: Optional[Dict] = None,
    json_body: Any = None,
    method: str = "GET",
    api_key: str = "",
    timeout: int = 20,
    max_retries: int = 1,
    retry_base_wait: float = 8.0,
    consecutive_429_trip_threshold: int = 3,
    pace: bool = True,
) -> Optional[Any]:
    """Convenience JSON wrapper around s2_request (returns None on non-200 or open breaker)."""
    try:
        resp = s2_request(
            method,
            url,
            params=params,
            json_body=json_body,
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
            retry_base_wait=retry_base_wait,
            consecutive_429_trip_threshold=consecutive_429_trip_threshold,
            pace=pace,
        )
    except SemanticScholarRateLimitError:
        return None
    if resp is not None and resp.status_code == 200:
        try:
            return resp.json()
        except ValueError:
            return None
    return None
