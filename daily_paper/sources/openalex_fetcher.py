"""OpenAlex source: Chinese core journal priority passes + global keyword search."""

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from requests import RequestException

from daily_paper.classify import FRONTIER_ROOT_TAG, is_intelligent_cfd_paper, is_relevant_paper
from daily_paper.dates import validate_date
from daily_paper.http import (
    OpenAlexRateLimitError,
    PartialSourceError,
    SourceSkipped,
    get_openalex_rate_limit_summary,
    is_openalex_rate_limited,
    request_json,
    trip_openalex_circuit_breaker,
)
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.queries import flatten_queries

logger = logging.getLogger(__name__)

_LAST_OPENALEX_REPORT: Dict[str, Any] = {
    "passes": [],
    "total_papers": 0,
    "degraded": False,
}


def reset_last_openalex_report() -> None:
    """Clear the cached per-channel execution report for OpenAlex."""
    global _LAST_OPENALEX_REPORT
    _LAST_OPENALEX_REPORT = {
        "passes": [],
        "total_papers": 0,
        "degraded": False,
    }


def get_last_openalex_report() -> Dict[str, Any]:
    """Return a copy of the latest per-channel OpenAlex execution report."""
    return {
        "passes": [dict(item) for item in _LAST_OPENALEX_REPORT.get("passes", [])],
        "total_papers": int(_LAST_OPENALEX_REPORT.get("total_papers", 0)),
        "degraded": bool(_LAST_OPENALEX_REPORT.get("degraded", False)),
    }


def record_and_strip_openalex_channels(
    relevant_papers: List[Dict],
    all_papers: Optional[List[Dict]] = None,
) -> Dict[str, int]:
    """Tally post-filter retained papers per OpenAlex channel and strip transient markers."""
    counts: Dict[str, int] = {}
    for paper in relevant_papers:
        ch = paper.get("_openalex_channel")
        if ch:
            counts[ch] = counts.get(ch, 0) + 1
    for ch_report in _LAST_OPENALEX_REPORT.get("passes", []):
        name = ch_report.get("channel", "")
        if name:
            ch_report["retained"] = counts.get(name, 0)
    for pool in (relevant_papers, all_papers or []):
        for paper in pool:
            if isinstance(paper, dict):
                paper.pop("_openalex_channel", None)
    return counts


def _passes_cn_issn_intelligent_gate(paper: Dict) -> bool:
    """Secondary gate for full-journal CN-ISSN filter pass to keep DailyPaper's intelligent-CFD scope."""
    if is_intelligent_cfd_paper(paper):
        return True
    tags = paper.get("tags") or []
    return any(
        t == "流体力学 / 智能CFD"
        or str(t).startswith("流体力学 / 智能CFD /")
        or t == FRONTIER_ROOT_TAG
        or str(t).startswith(f"{FRONTIER_ROOT_TAG} /")
        for t in tags
    )


def _is_auth_failure_exception(exc: BaseException) -> bool:
    reason = str(getattr(exc, "reason", "") or "")
    if reason.startswith("auth_failed"):
        return True
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    return status_code in (401, 403)


def _is_rate_limit_exception(exc: BaseException) -> bool:
    if _is_auth_failure_exception(exc):
        return False
    if isinstance(exc, OpenAlexRateLimitError):
        return True
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code == 429:
        return True
    return "429" in str(exc)


def _openalex_abstract(inverted_index: Optional[Dict]) -> str:
    """Rebuild OpenAlex abstract text from an inverted index."""
    if not inverted_index:
        return ""
    words = []
    for word, positions in inverted_index.items():
        for pos in positions:
            words.append((pos, word))
    return " ".join(word for _, word in sorted(words))


def _parse_openalex_item(item: Dict, config: Dict, seen_ids: set) -> Optional[Dict]:
    """Parse one OpenAlex work record into the normalized DailyPaper schema."""
    raw_doi = (item.get("doi") or "").replace("https://doi.org/", "")
    openalex_id = (item.get("id") or "").rsplit("/", 1)[-1] if item.get("id") else ""
    dedup_id = raw_doi or openalex_id
    if not dedup_id or dedup_id in seen_ids:
        return None
    seen_ids.add(dedup_id)

    title = (item.get("title") or "").strip()
    if not title:
        return None

    authorships = item.get("authorships") or []
    authors = ", ".join(
        (a.get("author") or {}).get("display_name", "")
        for a in authorships
        if (a.get("author") or {}).get("display_name")
    )
    primary_location = item.get("primary_location") or {}
    source_info = primary_location.get("source") or {}
    venue = source_info.get("display_name") or ""
    oa = item.get("open_access") or {}
    pdf_url = oa.get("oa_url") or ""
    work_type = item.get("type") or ""
    arxiv_id = ""
    if raw_doi and "arxiv" in raw_doi.lower():
        match = re.search(r"arxiv\.(\d{4}\.\d{4,5})", raw_doi, re.IGNORECASE)
        if match:
            arxiv_id = match.group(1)
    if not arxiv_id:
        for loc in item.get("locations") or []:
            loc_url = str((loc or {}).get("landing_page_url") or (loc or {}).get("pdf_url") or "")
            m_ax = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", loc_url, re.IGNORECASE)
            if m_ax:
                arxiv_id = m_ax.group(1)
                break

    paper = {
        "id": raw_doi or f"oa-{openalex_id}",
        "title": title,
        "authors": authors,
        "abstract": _openalex_abstract(item.get("abstract_inverted_index")),
        "published": item.get("publication_date") or "",
        "paper_url": f"https://doi.org/{raw_doi}" if raw_doi else (primary_location.get("landing_page_url") or item.get("id") or ""),
        "arxiv_id": arxiv_id,
        "arxiv_url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "",
        "pdf_url": pdf_url,
        "preprint_pdf_url": f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else "",
        "categories": [],
        "venue": venue,
        "conference": venue,
        "publication_types": [work_type] if work_type else [],
        "publication_type": "",
        "doi": raw_doi,
        "external_ids": {"OpenAlex": openalex_id} if openalex_id else {},
        "semantic_scholar_id": "",
        "code_link": "",
        "tags": [],
        "keywords": [],
        "citation_count": item.get("cited_by_count"),
        "impact_factor": get_impact_factor({"conference": venue}, IMPACT_FACTOR_TABLE),
        "source": "openalex",
    }
    return finalize_paper(paper, config)


def _run_openalex_filter_pass(
    *,
    base_filter: str,
    per_page: int,
    max_pages: int,
    stop_after_empty_pages: int,
    sort: Optional[str],
    require_intelligent_cfd: bool,
    deadline: Optional[float] = None,
    label: str,
    config: Dict,
    all_papers: List[Dict],
    seen_ids: set,
) -> Dict[str, Any]:
    """Execute a pure filter-only OpenAlex pass (no search= param; 10x lower credit cost)."""
    if deadline is not None and time.monotonic() > deadline:
        logger.warning("OpenAlex %s SKIPPED: wall-clock deadline exceeded", label)
        return {
            "channel": label,
            "mode": "filter",
            "status": "skipped",
            "raw_fetched": 0,
            "added": 0,
            "retained": 0,
            "queries_total": 1,
            "queries_ran": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "queries_skipped": 1,
            "pages_fetched": 0,
            "error": "skipped due to wall-clock deadline",
        }
    if is_openalex_rate_limited():
        snap = get_openalex_rate_limit_summary()
        skip_reason = f"skipped due to earlier {snap['trip_reason'] or 'HTTP 429'}"
        logger.warning("OpenAlex %s SKIPPED: circuit breaker active (%s)", label, snap["trip_reason"])
        return {
            "channel": label,
            "mode": "filter",
            "status": "skipped",
            "raw_fetched": 0,
            "added": 0,
            "retained": 0,
            "queries_total": 1,
            "queries_ran": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "queries_skipped": 1,
            "pages_fetched": 0,
            "error": skip_reason,
        }

    logger.info(
        "OpenAlex %s (filter-only, per_page=%d, max_pages=%d, intelligent_gate=%s)",
        label,
        per_page,
        max_pages,
        require_intelligent_cfd,
    )
    raw_fetched = 0
    pass_added = 0
    pass_retained = 0
    pages_fetched = 0
    empty_pages = 0
    error_msg = ""

    for page in range(1, max_pages + 1):
        if page > 1 and deadline is not None and time.monotonic() > deadline:
            error_msg = error_msg or "stopped paging due to wall-clock deadline"
            break
        if page > 1 and is_openalex_rate_limited():
            error_msg = error_msg or "stopped paging due to OpenAlex circuit breaker"
            break
        params: Dict[str, Any] = {
            "filter": base_filter,
            "per_page": per_page,
            "page": page,
        }
        if sort:
            params["sort"] = sort
        try:
            data = request_json("https://api.openalex.org/works", params=params)
            if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                raise ValueError("Invalid OpenAlex filter response")
        except (RequestException, ValueError) as exc:
            if _is_auth_failure_exception(exc):
                trip_openalex_circuit_breaker("auth_failed", auth_failed=True, singleton_blocked=True)
                logger.warning("OpenAlex %s authentication failed on page %d/%d: %s", label, page, max_pages, exc)
            elif _is_rate_limit_exception(exc):
                trip_openalex_circuit_breaker("http_429")
                logger.warning("OpenAlex %s rate-limited on page %d/%d: %s", label, page, max_pages, exc)
            else:
                logger.warning(
                    "OpenAlex %s error on page %d/%d (continuing remaining passes): %s",
                    label,
                    page,
                    max_pages,
                    exc,
                )
            error_msg = f"{exc} (page={page})"
            break

        pages_fetched += 1
        results = data.get("results") or []
        if not results:
            break

        page_raw_unique = 0
        page_new = 0
        for item in results:
            paper = _parse_openalex_item(item, config, seen_ids)
            if paper is None:
                continue
            raw_fetched += 1
            page_raw_unique += 1
            if require_intelligent_cfd and not _passes_cn_issn_intelligent_gate(paper):
                continue
            paper["_openalex_channel"] = label
            all_papers.append(paper)
            pass_added += 1
            page_new += 1
            if is_relevant_paper(paper):
                pass_retained += 1

        logger.info(
            "  -> OpenAlex %s page %d/%d: fetched %d, unique %d, accepted %d, total %d",
            label,
            page,
            max_pages,
            len(results),
            page_raw_unique,
            page_new,
            len(all_papers),
        )
        empty_pages = empty_pages + 1 if page_raw_unique == 0 else 0
        if empty_pages >= stop_after_empty_pages or len(results) < per_page:
            break
        if page < max_pages:
            time.sleep(1)

    if error_msg:
        status = "partial" if (pages_fetched > 0 or pass_added > 0) else "error"
    else:
        status = "ok" if pass_added > 0 else "empty"

    logger.info(
        "  -> OpenAlex %s finished: status=%s, raw_unique=%d, accepted=%d, retained=%d",
        label,
        status,
        raw_fetched,
        pass_added,
        pass_retained,
    )
    return {
        "channel": label,
        "mode": "filter",
        "status": status,
        "raw_fetched": raw_fetched,
        "added": pass_added,
        "retained": pass_retained,
        "queries_total": 1,
        "queries_ran": 1,
        "queries_succeeded": 1 if pages_fetched > 0 else 0,
        "queries_failed": 0 if pages_fetched > 0 else (1 if error_msg else 0),
        "queries_skipped": 0,
        "pages_fetched": pages_fetched,
        "error": error_msg,
    }


def _run_openalex_query_pass(
    *,
    queries: List[str],
    base_filter: str,
    max_per_query: int,
    max_pages: int,
    stop_after_empty_pages: int,
    sort: Optional[str],
    deadline: Optional[float] = None,
    label: str,
    config: Dict,
    all_papers: List[Dict],
    seen_ids: set,
) -> Dict[str, Any]:
    """Execute an OpenAlex search pass with structured error isolation and 429 circuit breaking."""
    total_queries = len(queries)
    if total_queries == 0:
        return {
            "channel": label,
            "mode": "search",
            "status": "empty",
            "raw_fetched": 0,
            "added": 0,
            "retained": 0,
            "queries_total": 0,
            "queries_ran": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "queries_skipped": 0,
            "pages_fetched": 0,
            "error": "",
        }

    if deadline is not None and time.monotonic() > deadline:
        logger.warning("OpenAlex %s SKIPPED (%d queries): wall-clock deadline exceeded", label, total_queries)
        return {
            "channel": label,
            "mode": "search",
            "status": "skipped",
            "raw_fetched": 0,
            "added": 0,
            "retained": 0,
            "queries_total": total_queries,
            "queries_ran": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "queries_skipped": total_queries,
            "pages_fetched": 0,
            "error": "skipped due to wall-clock deadline",
        }

    if is_openalex_rate_limited():
        snap = get_openalex_rate_limit_summary()
        skip_reason = f"skipped due to earlier {snap['trip_reason'] or 'HTTP 429'}"
        logger.warning(
            "OpenAlex %s SKIPPED (%d queries): circuit breaker active (%s)",
            label,
            total_queries,
            snap["trip_reason"],
        )
        return {
            "channel": label,
            "mode": "search",
            "status": "skipped",
            "raw_fetched": 0,
            "added": 0,
            "retained": 0,
            "queries_total": total_queries,
            "queries_ran": 0,
            "queries_succeeded": 0,
            "queries_failed": 0,
            "queries_skipped": total_queries,
            "pages_fetched": 0,
            "error": skip_reason,
        }

    pass_added = 0
    pass_retained = 0
    queries_ran = 0
    queries_succeeded = 0
    queries_failed = 0
    queries_skipped = 0
    pages_fetched = 0
    had_partial_page_error = False
    first_error = ""

    for idx, query in enumerate(queries):
        if deadline is not None and time.monotonic() > deadline:
            remaining = total_queries - idx
            queries_skipped += remaining
            first_error = first_error or "wall-clock deadline exceeded"
            logger.warning(
                "OpenAlex %s skipping remaining %d/%d queries: wall-clock deadline exceeded",
                label,
                remaining,
                total_queries,
            )
            break
        if is_openalex_rate_limited():
            remaining = total_queries - idx
            queries_skipped += remaining
            logger.warning(
                "OpenAlex %s skipping remaining %d/%d queries: rate-limit circuit breaker active",
                label,
                remaining,
                total_queries,
            )
            break

        logger.info("OpenAlex %s (%d/%d): %s", label, idx + 1, total_queries, query)
        queries_ran += 1
        query_count = 0
        query_pages_ok = 0
        query_aborted = False
        empty_pages = 0

        for page in range(1, max_pages + 1):
            params: Dict[str, Any] = {
                "search": query,
                "per_page": max_per_query,
                "page": page,
                "filter": base_filter,
            }
            if sort:
                params["sort"] = sort
            try:
                data = request_json("https://api.openalex.org/works", params=params)
                if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                    raise ValueError("Invalid OpenAlex search response")
            except (RequestException, ValueError) as exc:
                query_aborted = True
                if _is_auth_failure_exception(exc):
                    trip_openalex_circuit_breaker("auth_failed", auth_failed=True, singleton_blocked=True)
                    logger.warning(
                        "OpenAlex %s authentication failed on query=%r page=%d: %s",
                        label,
                        query,
                        page,
                        exc,
                    )
                elif _is_rate_limit_exception(exc):
                    trip_openalex_circuit_breaker("http_429")
                    logger.warning(
                        "OpenAlex %s rate-limited on query=%r page=%d: %s",
                        label,
                        query,
                        page,
                        exc,
                    )
                else:
                    logger.warning(
                        "OpenAlex %s query failed (continuing remaining queries): query=%r page=%d err=%s",
                        label,
                        query,
                        page,
                        exc,
                    )
                if not first_error:
                    first_error = f"{exc} (query={query!r}, page={page})"
                if query_pages_ok > 0:
                    queries_succeeded += 1
                    had_partial_page_error = True
                else:
                    queries_failed += 1
                break

            query_pages_ok += 1
            pages_fetched += 1
            results = data.get("results") or []
            if not results:
                break

            page_new = 0
            for item in results:
                paper = _parse_openalex_item(item, config, seen_ids)
                if paper is None:
                    continue
                paper["_openalex_channel"] = label
                all_papers.append(paper)
                pass_added += 1
                query_count += 1
                page_new += 1
                if is_relevant_paper(paper):
                    pass_retained += 1

            logger.info(
                "  -> OpenAlex %s page %s/%s: new %s, total %s",
                label,
                page,
                max_pages,
                page_new,
                len(all_papers),
            )
            empty_pages = empty_pages + 1 if page_new == 0 else 0
            if empty_pages >= stop_after_empty_pages or len(results) < max_per_query:
                break
            if page < max_pages:
                time.sleep(1)

        if not query_aborted:
            queries_succeeded += 1

        logger.info("  -> OpenAlex %s query added %s, total %s", label, query_count, len(all_papers))
        if idx + 1 < total_queries and not is_openalex_rate_limited():
            time.sleep(1)

    if queries_ran == 0 and queries_skipped > 0:
        status = "skipped"
    elif queries_failed == 0 and queries_skipped == 0 and not had_partial_page_error:
        status = "ok" if pass_added > 0 else "empty"
    elif queries_succeeded > 0 or pass_added > 0:
        status = "partial"
    else:
        status = "error"

    return {
        "channel": label,
        "mode": "search",
        "status": status,
        "raw_fetched": pass_added,
        "added": pass_added,
        "retained": pass_retained,
        "queries_total": total_queries,
        "queries_ran": queries_ran,
        "queries_succeeded": queries_succeeded,
        "queries_failed": queries_failed,
        "queries_skipped": queries_skipped,
        "pages_fetched": pages_fetched,
        "error": first_error,
    }


def fetch_openalex_papers(config: Dict, ss_api_key: str = "", arxiv_client=None) -> List[Dict]:
    """Fetch OpenAlex papers in priority order: Flagship-ISSN -> CN-ISSN -> CN-journal -> ZH-journal -> global-search."""
    global _LAST_OPENALEX_REPORT
    reset_last_openalex_report()

    source_config = config.get("sources", {}).get("openalex", {})
    if not source_config.get("enabled", False):
        logger.info("OpenAlex source disabled")
        return []

    issn_only_mode = bool(source_config.get("issn_only_mode", False))
    queries = [] if issn_only_mode else flatten_queries(source_config)
    max_per_query = min(200, max(1, int(source_config.get("max_results_per_query", 100))))
    max_pages = max(1, int(source_config.get("max_pages_per_query", 1)))
    stop_after_empty_pages = max(1, int(source_config.get("stop_after_empty_pages", 1)))
    days_back = source_config.get("days_back", 180)
    wall_clock_limit = max(10.0, float(source_config.get("wall_clock_limit_seconds", 300)))
    deadline = time.monotonic() + wall_clock_limit
    from_date = validate_date(source_config.get("start_date", "")) or (
        datetime.now(timezone.utc) - timedelta(days=days_back)
    ).strftime("%Y-%m-%d")
    until_date = validate_date(source_config.get("end_date", ""))

    date_filter = f"from_publication_date:{from_date}"
    if until_date:
        date_filter += f",to_publication_date:{until_date}"

    all_papers: List[Dict] = []
    seen_ids: set = set()
    pass_reports: List[Dict[str, Any]] = []

    # 优先级 0：国际顶级 CFD / 科学机器学习旗舰期刊 ISSN 纯过滤保底通道（零关键词排名漏检，单页 200 篇仅耗 1 credit）
    flagship_issns = [
        str(issn).strip()
        for issn in (source_config.get("flagship_journal_issns") or [])
        if str(issn).strip()
    ]
    if flagship_issns:
        flagship_filter = f"{date_filter},type:article,primary_location.source.issn:{'|'.join(flagship_issns)}"
        flagship_require_icfd = bool(source_config.get("flagship_issn_require_intelligent_cfd", True))
        pass_reports.append(
            _run_openalex_filter_pass(
                base_filter=flagship_filter,
                per_page=min(200, max(1, int(source_config.get("flagship_issn_per_page", 200)))),
                max_pages=max(1, int(source_config.get("flagship_issn_max_pages", 10))),
                stop_after_empty_pages=stop_after_empty_pages,
                sort="publication_date:desc",
                require_intelligent_cfd=flagship_require_icfd,
                deadline=deadline,
                label="Flagship-ISSN",
                config=config,
                all_papers=all_papers,
                seen_ids=seen_ids,
            )
        )

    # 优先级 1：核心中文/中国流体力学期刊 ISSN 纯过滤通道（无 search=，成本仅 $0.0001/次，全量拉取后交本地分类器筛选）
    journal_issns = [
        str(issn).strip()
        for issn in (source_config.get("chinese_journal_issns") or [])
        if str(issn).strip()
    ]
    if journal_issns:
        issn_filter = f"{date_filter},type:article,primary_location.source.issn:{'|'.join(journal_issns)}"
        require_icfd = bool(source_config.get("chinese_issn_require_intelligent_cfd", True))
        pass_reports.append(
            _run_openalex_filter_pass(
                base_filter=issn_filter,
                per_page=min(200, max(1, int(source_config.get("chinese_issn_per_page", 200)))),
                max_pages=max(1, int(source_config.get("chinese_issn_max_pages", 3))),
                stop_after_empty_pages=stop_after_empty_pages,
                sort="publication_date:desc",
                require_intelligent_cfd=require_icfd,
                deadline=deadline,
                label="CN-ISSN",
                config=config,
                all_papers=all_papers,
                seen_ids=seen_ids,
            )
        )

    # 日常增量模式（未指定固定 end_date 历史回填窗口）统一按发表日降序拉取，
    # 防止 30 天窗口内刚发表（0 引用）的新论文在单页 100 条上限下被旧高引论文挤出第 1 页；
    # 历史按月回填（有 until_date）保留原排序策略以兼顾整月高引代表作。
    is_historical_backfill = bool(until_date)
    cn_query_sort = None if is_historical_backfill else "publication_date:desc"
    global_query_sort = "cited_by_count:desc" if is_historical_backfill else "publication_date:desc"

    # 优先级 2：中国出版期刊（country_code:CN）智能 CFD 专项检索
    cn_per_query = min(200, max(1, int(source_config.get("chinese_max_results_per_query", 100))))
    cn_max_pages = max(1, int(source_config.get("chinese_max_pages_per_query", 1)))
    cn_queries = [] if issn_only_mode else flatten_queries(source_config.get("chinese_country_queries") or [])
    if cn_queries:
        cn_filter = f"{date_filter},type:article,primary_location.source.type:journal,primary_location.source.country_code:CN"
        pass_reports.append(
            _run_openalex_query_pass(
                queries=cn_queries,
                base_filter=cn_filter,
                max_per_query=cn_per_query,
                max_pages=cn_max_pages,
                stop_after_empty_pages=stop_after_empty_pages,
                sort=cn_query_sort,
                deadline=deadline,
                label="CN-journal",
                config=config,
                all_papers=all_papers,
                seen_ids=seen_ids,
            )
        )

    # 优先级 3：中文期刊论文（language:zh）智能 CFD 专项检索
    zh_queries = [] if issn_only_mode else flatten_queries(source_config.get("chinese_language_queries") or [])
    if zh_queries:
        zh_filter = f"{date_filter},language:zh,type:article,primary_location.source.type:journal"
        pass_reports.append(
            _run_openalex_query_pass(
                queries=zh_queries,
                base_filter=zh_filter,
                max_per_query=cn_per_query,
                max_pages=cn_max_pages,
                stop_after_empty_pages=stop_after_empty_pages,
                sort=cn_query_sort,
                deadline=deadline,
                label="ZH-journal",
                config=config,
                all_papers=all_papers,
                seen_ids=seen_ids,
            )
        )

    # 优先级 4：全球常规关键词检索（日常增量按发表日降序优先捕获当日新文献，历史回填按高引降序）
    if queries:
        pass_reports.append(
            _run_openalex_query_pass(
                queries=queries,
                base_filter=date_filter,
                max_per_query=max_per_query,
                max_pages=max_pages,
                stop_after_empty_pages=stop_after_empty_pages,
                sort=global_query_sort,
                deadline=deadline,
                label="global-search",
                config=config,
                all_papers=all_papers,
                seen_ids=seen_ids,
            )
        )

    degraded = [r for r in pass_reports if r["status"] in ("partial", "skipped", "error")]
    _LAST_OPENALEX_REPORT = {
        "passes": pass_reports,
        "total_papers": len(all_papers),
        "degraded": bool(degraded),
    }

    rl = get_openalex_rate_limit_summary()
    for r in pass_reports:
        logger.info(
            "OpenAlex channel %-14s status=%-7s added=%-3d ran=%d/%d skipped=%d%s",
            r["channel"],
            r["status"],
            r["added"],
            r["queries_ran"],
            r["queries_total"],
            r["queries_skipped"],
            f" error={r['error']}" if r["error"] else "",
        )
    if rl["requests_made"] or rl["skipped_calls"]:
        logger.info(
            "OpenAlex rate-limit summary: auth=%s requests=%d skipped=%d remaining=%s->%s/%s credits_used=%d tripped=%s",
            rl["auth_mode"],
            rl["requests_made"],
            rl["skipped_calls"],
            rl["start_remaining"],
            rl["end_remaining"],
            rl["limit"],
            rl["credits_used"],
            rl["tripped"],
        )

    if not flagship_issns and not journal_issns and not cn_queries and not zh_queries and not queries:
        logger.warning("OpenAlex enabled with 0 planned queries (skipping)")
        return SourceSkipped()

    logger.info("OpenAlex returned %s deduplicated papers", len(all_papers))

    if degraded:
        detail = "; ".join(
            f"{r['channel']}={r['status']}"
            + (f" (skipped {r['queries_skipped']}/{r['queries_total']})" if r["queries_skipped"] else "")
            + (f" [{r['error']}]" if r["error"] and r["status"] != "skipped" else "")
            for r in degraded
        )
        total_succeeded = sum(int(r["queries_succeeded"]) for r in pass_reports)
        if total_succeeded == 0 and not all_papers:
            raise RuntimeError(f"OpenAlex failed across all passes: {detail}")
        raise PartialSourceError(detail, all_papers)

    return all_papers
