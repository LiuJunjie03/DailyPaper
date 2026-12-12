"""Semantic Scholar source: /paper/search/bulk Boolean retrieval + unified rate-limit breaker."""

import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from daily_paper.dates import validate_date
from daily_paper.http import (
    PartialSourceError,
    SemanticScholarRateLimitError,
    clear_s2_transient_breaker_for_retry,
    get_s2_rate_limit_summary,
    is_s2_rate_limited,
    s2_request,
    s2_request_json,
)
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.queries import flatten_queries
from daily_paper.sources._citation_batch import batch_get_citation_counts  # noqa: F401
from daily_paper.text import normalize_doi

logger = logging.getLogger(__name__)

S2_FIELDS = (
    "paperId,url,title,abstract,authors,year,citationCount,"
    "venue,publicationVenue,publicationDate,publicationTypes,"
    "externalIds,openAccessPdf,fieldsOfStudy,journal"
)

_LAST_S2_REPORT: Dict[str, Any] = {
    "mode": "bulk",
    "rotation_start_index": 0,
    "queries_total": 0,
    "queries_ran": 0,
    "queries_succeeded": 0,
    "queries_skipped": 0,
    "pending_queries": [],
    "zero_hit_queries": [],
    "query_totals": [],
    "degraded": False,
    "error": "",
    "deferred_retry_attempted": False,
    "deferred_retry_succeeded": 0,
    "deferred_retry_papers": 0,
}

_LAST_S2_RETRY_CTX: Dict[str, Any] = {}


def reset_last_s2_report() -> None:
    global _LAST_S2_REPORT, _LAST_S2_RETRY_CTX
    _LAST_S2_REPORT = {
        "mode": "bulk",
        "rotation_start_index": 0,
        "queries_total": 0,
        "queries_ran": 0,
        "queries_succeeded": 0,
        "queries_skipped": 0,
        "pending_queries": [],
        "zero_hit_queries": [],
        "query_totals": [],
        "degraded": False,
        "error": "",
        "deferred_retry_attempted": False,
        "deferred_retry_succeeded": 0,
        "deferred_retry_papers": 0,
    }
    _LAST_S2_RETRY_CTX = {}


def get_last_s2_report() -> Dict[str, Any]:
    return {
        "mode": str(_LAST_S2_REPORT.get("mode", "bulk")),
        "rotation_start_index": int(_LAST_S2_REPORT.get("rotation_start_index", 0)),
        "queries_total": int(_LAST_S2_REPORT.get("queries_total", 0)),
        "queries_ran": int(_LAST_S2_REPORT.get("queries_ran", 0)),
        "queries_succeeded": int(_LAST_S2_REPORT.get("queries_succeeded", 0)),
        "queries_skipped": int(_LAST_S2_REPORT.get("queries_skipped", 0)),
        "pending_queries": list(_LAST_S2_REPORT.get("pending_queries") or []),
        "zero_hit_queries": list(_LAST_S2_REPORT.get("zero_hit_queries") or []),
        "query_totals": list(_LAST_S2_REPORT.get("query_totals") or []),
        "degraded": bool(_LAST_S2_REPORT.get("degraded", False)),
        "error": str(_LAST_S2_REPORT.get("error", "")),
        "deferred_retry_attempted": bool(_LAST_S2_REPORT.get("deferred_retry_attempted", False)),
        "deferred_retry_succeeded": int(_LAST_S2_REPORT.get("deferred_retry_succeeded", 0)),
        "deferred_retry_papers": int(_LAST_S2_REPORT.get("deferred_retry_papers", 0)),
    }


def compute_s2_rotation_offset(num_queries: int, *, today_date: Optional[date] = None) -> int:
    """Compute daily deterministic query start offset: (today_beijing - 2026-01-01).days % num_queries."""
    if num_queries <= 1:
        return 0
    if today_date is None:
        beijing_tz = timezone(timedelta(hours=8))
        today_date = datetime.now(beijing_tz).date()
    anchor = date(2026, 1, 1)
    return (today_date - anchor).days % num_queries


def get_citation_count(title, authors=None, year=None):
    """Fetch citation count for one title through unified Semantic Scholar client."""
    url = "https://api.semanticscholar.org/graph/v1/paper/search"
    params = {
        "query": title,
        "fields": "title,authors,year,citationCount",
        "limit": 1,
    }
    data = s2_request_json(url, params=params, timeout=10)
    if isinstance(data, dict) and data.get("data"):
        return data["data"][0].get("citationCount", 0)
    return None


def _build_ss_request_params(
    ss_config: Dict,
) -> Tuple[datetime, Optional[datetime], str, str, str, List[str], int, int, int, float]:
    """Build request controls for Semantic Scholar bulk or classic search."""
    bulk_queries = flatten_queries(ss_config.get("bulk_queries") or [])
    legacy_queries = flatten_queries(ss_config)
    mode = str(ss_config.get("mode") or ("bulk" if bulk_queries else "search")).strip().lower()
    if mode == "bulk" and bulk_queries:
        active_queries = bulk_queries
    elif mode == "bulk" and legacy_queries and not bulk_queries:
        # Fallback if a custom config explicitly omitted bulk_queries
        active_queries = legacy_queries
    else:
        mode = "search"
        active_queries = legacy_queries

    max_per_query = min(100, max(1, int(ss_config.get("max_results_per_query", 100))))
    max_pages = max(1, int(ss_config.get("max_pages_per_query", 2 if mode == "bulk" else 1)))
    stop_after_empty_pages = max(1, int(ss_config.get("stop_after_empty_pages", 1)))
    days_back = ss_config.get("days_back", 180)
    wall_clock_limit = max(10.0, float(ss_config.get("wall_clock_limit_seconds", 300)))

    configured_start = validate_date(ss_config.get("start_date", ""))
    configured_end = validate_date(ss_config.get("end_date", ""))
    start_date = (
        datetime.strptime(configured_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if configured_start
        else datetime.now(timezone.utc) - timedelta(days=days_back)
    )
    end_date = (
        datetime.strptime(configured_end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if configured_end
        else None
    )
    year_from = start_date.year
    year_filter = f"{year_from}-{end_date.year}" if end_date else f"{year_from}-"
    pub_date_range = (
        f"{start_date:%Y-%m-%d}:{end_date:%Y-%m-%d}"
        if end_date
        else f"{start_date:%Y-%m-%d}:"
    )
    return (
        start_date,
        end_date,
        year_filter,
        pub_date_range,
        mode,
        active_queries,
        max_per_query,
        max_pages,
        stop_after_empty_pages,
        wall_clock_limit,
    )


def _ss_request_with_retry(url: str, params: Dict, api_key: str = "") -> Optional[requests.Response]:
    """Semantic Scholar request via unified http.s2_request (1 RPS pacing + 403/429 circuit breaker)."""
    return s2_request(
        "GET",
        url,
        params=params,
        api_key=api_key,
        timeout=25,
        max_retries=1,
        retry_base_wait=15.0,
        get_fn=requests.get,
        sleep_fn=time.sleep,
    )


def _ss_item_to_paper(item: Dict, config: Dict, start_date: datetime, end_date: Optional[datetime]) -> Optional[Dict]:
    """Convert one Semantic Scholar result into a normalized paper dict."""
    ext_ids = item.get("externalIds") or {}
    paper_id = ext_ids.get("DOI") or ext_ids.get("ArXiv") or item.get("paperId", "")

    pub_date = item.get("publicationDate")
    if pub_date:
        try:
            dt = datetime.strptime(pub_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if dt < start_date or (end_date and dt > end_date):
                return None
            published = pub_date
        except ValueError:
            year = item.get("year")
            published = str(year) if year else "unknown"
    else:
        year = item.get("year")
        published = str(year) if year else "unknown"

    title = item.get("title") or ""
    if not title:
        return None

    arxiv_id = ext_ids.get("ArXiv")
    doi = ext_ids.get("DOI") or ""
    arxiv_url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else ""
    preprint_pdf_url = f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else ""
    oa_pdf = item.get("openAccessPdf") or {}
    pdf_url = oa_pdf["url"] if oa_pdf and oa_pdf.get("url") else ""

    authors = ", ".join(a.get("name", "") for a in item.get("authors", []) if a.get("name"))
    journal = item.get("journal") or {}
    venue = (
        item.get("venue")
        or (item.get("publicationVenue") or {}).get("name")
        or journal.get("name")
        or ""
    )
    venue = re.sub(r"[….]{2,}", "", venue).strip(" ,;-")
    if venue and re.search(r"arXiv\s*(preprint)?", venue, re.IGNORECASE):
        venue = ""
    paper_url = (
        item.get("url")
        or (f"https://doi.org/{normalize_doi(doi)}" if doi else "")
        or arxiv_url
        or f"https://www.semanticscholar.org/paper/{item.get('paperId', '')}"
    )

    paper = {
        "id": paper_id,
        "title": title,
        "authors": authors,
        "abstract": item.get("abstract") or "",
        "published": published,
        "paper_url": paper_url,
        "arxiv_id": arxiv_id or "",
        "arxiv_url": arxiv_url,
        "pdf_url": pdf_url,
        "preprint_pdf_url": preprint_pdf_url,
        "categories": item.get("fieldsOfStudy") or [],
        "venue": venue,
        "conference": venue,
        "publication_types": item.get("publicationTypes") or [],
        "publication_type": "",
        "doi": doi,
        "external_ids": ext_ids,
        "semantic_scholar_id": item.get("paperId", ""),
        "code_link": "",
        "tags": [],
        "keywords": [],
        "citation_count": item.get("citationCount"),
        "impact_factor": get_impact_factor({"conference": venue}, IMPACT_FACTOR_TABLE),
        "source": "semantic_scholar",
    }
    return finalize_paper(paper, config)


def _read_search_page(response, config, start_date, end_date, seen_ids):
    """Validate an entire page before committing IDs so a bad page remains retryable."""
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Expected a Semantic Scholar search result list")
    results = payload["data"]
    total_hits = int(payload.get("total", len(results)) or 0)
    added = {}
    for item in results:
        if not isinstance(item, dict):
            raise ValueError("Expected a Semantic Scholar paper object")
        ext_ids = item.get("externalIds") or {}
        paper_id = ext_ids.get("DOI") or ext_ids.get("ArXiv") or item.get("paperId", "")
        if not paper_id or paper_id in seen_ids or paper_id in added:
            continue
        paper = _ss_item_to_paper(item, config, start_date, end_date)
        if paper:
            added[paper_id] = paper
    seen_ids.update(added)
    return payload, total_hits, list(added.values())


def fetch_semantic_scholar_papers(config: Dict, ss_api_key: str = "", arxiv_client=None) -> List[Dict]:
    """Fetch Semantic Scholar papers via /paper/search/bulk (or /paper/search fallback) with deadline & breaker."""
    global _LAST_S2_REPORT
    reset_last_s2_report()

    ss_config = config.get("sources", {}).get("semantic_scholar", {})
    if not ss_config.get("enabled", False):
        logger.info("Semantic Scholar source disabled")
        return []

    (
        start_date,
        end_date,
        year_filter,
        pub_date_range,
        mode,
        queries,
        max_per_query,
        max_pages,
        stop_after_empty_pages,
        wall_clock_limit,
    ) = _build_ss_request_params(ss_config)

    deadline = time.monotonic() + wall_clock_limit
    all_papers: List[Dict] = []
    seen_ids: set = set()
    total_queries = len(queries)
    if total_queries == 0:
        logger.warning("Semantic Scholar enabled with 0 planned queries (skipping)")
        from daily_paper.http import SourceSkipped
        return SourceSkipped()
    rotation_start_index = 0
    if total_queries > 1 and bool(ss_config.get("rotate_queries_daily", True)):
        explicit_offset = ss_config.get("rotation_offset")
        if explicit_offset is not None:
            rotation_start_index = int(explicit_offset) % total_queries
        else:
            rotation_start_index = compute_s2_rotation_offset(total_queries)
        if rotation_start_index:
            queries = queries[rotation_start_index:] + queries[:rotation_start_index]
        logger.info(
            "Semantic Scholar query rotation: start_index=%d/%d",
            rotation_start_index,
            total_queries,
        )

    queries_ran = 0
    successful_queries = 0
    queries_skipped = 0
    pending_queries: List[str] = []
    resume_pages = {}
    zero_hit_queries: List[str] = []
    query_totals: List[Tuple[str, int]] = []
    degraded_reason = ""

    endpoint = (
        "https://api.semanticscholar.org/graph/v1/paper/search/bulk"
        if mode == "bulk"
        else "https://api.semanticscholar.org/graph/v1/paper/search"
    )

    for idx, query in enumerate(queries):
        if time.monotonic() > deadline:
            queries_skipped += total_queries - idx
            pending_queries.extend(queries[idx:])
            degraded_reason = degraded_reason or f"wall_clock_timeout_{int(wall_clock_limit)}s"
            logger.warning(
                "Semantic Scholar 达到单源墙钟上限 (%.0fs)，跳过剩余 %d/%d 条查询",
                wall_clock_limit,
                total_queries - idx,
                total_queries,
            )
            break

        if is_s2_rate_limited():
            queries_skipped += total_queries - idx
            pending_queries.extend(queries[idx:])
            degraded_reason = degraded_reason or "s2_circuit_breaker_active"
            logger.warning(
                "Semantic Scholar 熔断器已触发，跳过剩余 %d/%d 条查询",
                total_queries - idx,
                total_queries,
            )
            break

        queries_ran += 1
        query_count = 0
        empty_pages = 0
        next_token: Optional[str] = None
        query_ok = False

        for page in range(max_pages):
            # A successful earlier page cannot certify this page. Keep its cursor
            # to resume without replaying already-deduplicated results.
            query_ok = False
            if page > 0 and time.monotonic() > deadline:
                degraded_reason = degraded_reason or f"wall_clock_timeout_{int(wall_clock_limit)}s"
                break

            if mode == "bulk":
                params: Dict[str, Any] = {
                    "query": query,
                    "fields": S2_FIELDS,
                    "publicationDateOrYear": pub_date_range,
                    "sort": "publicationDate:desc",
                }
                if next_token:
                    params["token"] = next_token
            else:
                params = {
                    "query": query,
                    "fields": S2_FIELDS,
                    "limit": max_per_query,
                    "offset": page * max_per_query,
                    "year": year_filter,
                    "publicationDateOrYear": pub_date_range,
                }

            try:
                resp = _ss_request_with_retry(endpoint, params, api_key=ss_api_key)
                if resp is None or resp.status_code != 200:
                    code = resp.status_code if resp is not None else "none"
                    degraded_reason = degraded_reason or f"http_{code}"
                    logger.warning("Semantic Scholar (%s) query %d/%d failed (status=%s): %s", mode, idx + 1, total_queries, code, query)
                    break

                payload, total_hits, additions = _read_search_page(resp, config, start_date, end_date, seen_ids)
                results = payload["data"]
                query_ok = True

                if page == 0:
                    query_totals.append((query, total_hits))
                    logger.info(
                        "Semantic Scholar %s (%d/%d): total=%d returned=%d window=%s query=%s",
                        mode,
                        idx + 1,
                        total_queries,
                        total_hits,
                        len(results),
                        pub_date_range,
                        query,
                    )
                    if mode == "bulk" and total_hits == 0:
                        zero_hit_queries.append(query)
                        logger.warning(
                            "Semantic Scholar bulk query returned total=0 in window %s: %s",
                            pub_date_range,
                            query,
                        )

                if not results:
                    break

                page_new = len(additions)
                all_papers.extend(additions)
                query_count += page_new

                logger.info(
                    "  -> Semantic Scholar page %s/%s: new %s, total %s",
                    page + 1,
                    max_pages,
                    page_new,
                    len(all_papers),
                )
                empty_pages = empty_pages + 1 if page_new == 0 else 0
                if mode == "bulk":
                    next_token = payload.get("token")
                    if not next_token or empty_pages >= stop_after_empty_pages:
                        break
                else:
                    if empty_pages >= stop_after_empty_pages or len(results) < max_per_query:
                        break

            except SemanticScholarRateLimitError as exc:
                degraded_reason = degraded_reason or (exc.reason or "s2_rate_limited")
                logger.warning("Semantic Scholar circuit breaker tripped on query %d/%d: %s", idx + 1, total_queries, exc)
                break
            except Exception as e:
                degraded_reason = degraded_reason or str(e)[:80]
                logger.warning("Semantic Scholar query failed (%s): %s", query, e)
                break

        if query_ok:
            successful_queries += 1
        else:
            pending_queries.append(query)
            resume_pages[query] = (page, next_token, empty_pages)
        logger.info("  -> Semantic Scholar query added %s, total %s", query_count, len(all_papers))

    global _LAST_S2_RETRY_CTX
    _LAST_S2_RETRY_CTX = {
        "active": bool(pending_queries),
        "resume_pages": resume_pages,
        "seen_ids": set(seen_ids),
        "start_date": start_date,
        "end_date": end_date,
        "year_filter": year_filter,
        "pub_date_range": pub_date_range,
        "mode": mode,
        "max_per_query": max_per_query,
        "max_pages": max_pages,
        "stop_after_empty_pages": stop_after_empty_pages,
        "wall_clock_limit": wall_clock_limit,
        "endpoint": endpoint,
    }

    degraded = bool(degraded_reason) or queries_skipped > 0 or successful_queries < total_queries
    _LAST_S2_REPORT = {
        "mode": mode,
        "rotation_start_index": rotation_start_index,
        "queries_total": total_queries,
        "queries_ran": queries_ran,
        "queries_succeeded": successful_queries,
        "queries_skipped": queries_skipped,
        "pending_queries": pending_queries,
        "zero_hit_queries": zero_hit_queries,
        "query_totals": query_totals,
        "degraded": degraded and total_queries > 0,
        "error": degraded_reason,
        "deferred_retry_attempted": False,
        "deferred_retry_succeeded": 0,
        "deferred_retry_papers": 0,
    }

    logger.info("Semantic Scholar returned %s deduplicated papers", len(all_papers))
    if queries and not successful_queries and not all_papers:
        raise RuntimeError(f"All Semantic Scholar requests failed ({degraded_reason or 'no_200'})")
    if total_queries > 0 and (queries_skipped > 0 or successful_queries < total_queries):
        msg = (
            f"Semantic Scholar partial ({successful_queries}/{total_queries} queries succeeded, "
            f"skipped={queries_skipped}, reason={degraded_reason or 'partial_failure'})"
        )
        raise PartialSourceError(msg, all_papers)
    return all_papers


def retry_failed_semantic_scholar_queries(
    config: Dict,
    ss_api_key: str = "",
    *,
    min_cooldown_seconds: Optional[float] = None,
) -> List[Dict]:
    """Cheap end-of-run deferred retry for S2 queries missed due to 429 rate limits.

    Ensures at least min_cooldown_seconds (default 90s) have elapsed since the S2 circuit breaker
    tripped so per-minute quotas can recover, then probes with max_retries=0 and
    consecutive_429_trip_threshold=1 so persistent 429s fail immediately without further sleep.
    """
    global _LAST_S2_REPORT, _LAST_S2_RETRY_CTX
    pending = list(_LAST_S2_REPORT.get("pending_queries") or [])
    if not pending or not _LAST_S2_RETRY_CTX.get("active"):
        return []
    rl = get_s2_rate_limit_summary()
    if rl.get("auth_failed"):
        return []

    ss_cfg = ((config or {}).get("sources") or {}).get("semantic_scholar") or {}
    cooldown_s = float(
        min_cooldown_seconds
        if min_cooldown_seconds is not None
        else ss_cfg.get("deferred_retry_cooldown_seconds", 90.0)
    )
    tripped_at = rl.get("tripped_at_monotonic")
    last_429_at = rl.get("last_429_monotonic")
    last_req_at = rl.get("last_request_monotonic")
    if cooldown_s > 0:
        now_mono = time.monotonic()
        rem_wait = 0.0
        wait_reason = ""
        recent_429_ts = max(
            (float(ts) for ts in (tripped_at, last_429_at) if ts is not None),
            default=None,
        )
        if recent_429_ts is not None:
            elapsed_429 = max(0.0, now_mono - recent_429_ts)
            if elapsed_429 < cooldown_s:
                rem_wait = cooldown_s - elapsed_429
                wait_reason = f"距最近 429/熔断已过 {elapsed_429:.1f}s (目标 >= {cooldown_s:.0f}s)"
        if last_req_at is not None:
            activity_cooldown_s = min(cooldown_s, 30.0)
            elapsed_req = max(0.0, now_mono - float(last_req_at))
            if elapsed_req < activity_cooldown_s and (activity_cooldown_s - elapsed_req) > rem_wait:
                rem_wait = activity_cooldown_s - elapsed_req
                wait_reason = f"距最后一次 S2 请求已过 {elapsed_req:.1f}s (目标 >= {activity_cooldown_s:.0f}s)"
        if rem_wait > 0:
            logger.info(
                "Semantic Scholar 延后重试冷却等待: %s，补足等待 %.1fs...",
                wait_reason,
                rem_wait,
            )
            time.sleep(rem_wait)

    if not clear_s2_transient_breaker_for_retry():
        return []

    ctx = _LAST_S2_RETRY_CTX
    seen_ids: set = ctx["seen_ids"]
    start_date: datetime = ctx["start_date"]
    end_date: Optional[datetime] = ctx["end_date"]
    year_filter: str = ctx["year_filter"]
    pub_date_range: str = ctx["pub_date_range"]
    mode: str = ctx["mode"]
    max_per_query: int = ctx["max_per_query"]
    max_pages: int = ctx["max_pages"]
    stop_after_empty_pages: int = ctx["stop_after_empty_pages"]
    endpoint: str = ctx["endpoint"]
    retry_budget_s = min(120.0, float(ctx.get("wall_clock_limit", 120.0)))
    deadline = time.monotonic() + retry_budget_s

    logger.info("Semantic Scholar 延后重试启动: 尝试补跑 %d 条未完成检索式...", len(pending))
    recovered_papers: List[Dict] = []
    recovered_ok = 0
    still_pending: List[str] = []

    for idx, query in enumerate(pending):
        if time.monotonic() > deadline or is_s2_rate_limited():
            still_pending.extend(pending[idx:])
            break

        start_page, next_token, empty_pages = ctx.get("resume_pages", {}).get(query, (0, None, 0))
        query_ok = False

        for page in range(start_page, max_pages):
            query_ok = False
            if page > 0 and (time.monotonic() > deadline or is_s2_rate_limited()):
                break
            if mode == "bulk":
                params: Dict[str, Any] = {
                    "query": query,
                    "fields": S2_FIELDS,
                    "publicationDateOrYear": pub_date_range,
                    "sort": "publicationDate:desc",
                }
                if next_token:
                    params["token"] = next_token
            else:
                params = {
                    "query": query,
                    "fields": S2_FIELDS,
                    "limit": max_per_query,
                    "offset": page * max_per_query,
                    "year": year_filter,
                    "publicationDateOrYear": pub_date_range,
                }

            try:
                resp = s2_request(
                    "GET",
                    endpoint,
                    params=params,
                    api_key=ss_api_key,
                    timeout=25,
                    max_retries=0,
                    consecutive_429_trip_threshold=1,
                    get_fn=requests.get,
                    sleep_fn=time.sleep,
                )
            except SemanticScholarRateLimitError as exc:
                logger.warning("Semantic Scholar 延后重试触发熔断，放弃剩余查询: %s", exc)
                break
            except Exception as exc:
                logger.warning("Semantic Scholar 延后重试异常 (%s): %s", query, exc)
                break

            if resp is None or resp.status_code != 200:
                code = resp.status_code if resp is not None else "none"
                logger.warning(
                    "Semantic Scholar 延后重试仍未恢复 (status=%s)，放弃剩余 %d 条查询",
                    code,
                    len(pending) - idx,
                )
                break

            try:
                payload, total_hits, additions = _read_search_page(resp, config, start_date, end_date, seen_ids)
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
                logger.warning("Semantic Scholar 延后重试返回无效数据 (%s): %s", query, exc)
                break
            results = payload["data"]
            query_ok = True
            if page == 0:
                _LAST_S2_REPORT["query_totals"].append((query, total_hits))
                if mode == "bulk" and total_hits == 0:
                    _LAST_S2_REPORT["zero_hit_queries"].append(query)

            if not results:
                break

            page_new = len(additions)
            recovered_papers.extend(additions)

            empty_pages = empty_pages + 1 if page_new == 0 else 0
            if mode == "bulk":
                next_token = payload.get("token")
                if not next_token or empty_pages >= stop_after_empty_pages:
                    break
            else:
                if empty_pages >= stop_after_empty_pages or len(results) < max_per_query:
                    break

        if query_ok:
            recovered_ok += 1
        else:
            still_pending.extend(pending[idx:])
            break

    _LAST_S2_RETRY_CTX["active"] = False
    _LAST_S2_REPORT["deferred_retry_attempted"] = True
    _LAST_S2_REPORT["deferred_retry_succeeded"] = recovered_ok
    _LAST_S2_REPORT["deferred_retry_papers"] = len(recovered_papers)
    _LAST_S2_REPORT["queries_succeeded"] = int(_LAST_S2_REPORT["queries_succeeded"]) + recovered_ok
    _LAST_S2_REPORT["pending_queries"] = still_pending
    _LAST_S2_REPORT["queries_skipped"] = len(still_pending)
    total_q = int(_LAST_S2_REPORT["queries_total"])
    _LAST_S2_REPORT["degraded"] = bool(still_pending) or int(_LAST_S2_REPORT["queries_succeeded"]) < total_q
    if not _LAST_S2_REPORT["degraded"]:
        _LAST_S2_REPORT["error"] = ""

    logger.info(
        "Semantic Scholar 延后重试完成: 恢复成功 %d/%d 条查询，补抓 %d 篇去重论文",
        recovered_ok,
        len(pending),
        len(recovered_papers),
    )
    return recovered_papers
