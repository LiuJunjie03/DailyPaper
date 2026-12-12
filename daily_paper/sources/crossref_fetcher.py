"""Crossref source: keyword search for formally published papers."""

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from requests import RequestException

from daily_paper.classify import is_non_paper_artifact
from daily_paper.dates import in_date_window, validate_date
from daily_paper.http import PartialSourceError, SourceSkipped, get_user_agent, request_json
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.queries import flatten_queries
from daily_paper.text import clean_scientific_text, normalize_doi

logger = logging.getLogger(__name__)

_LAST_CROSSREF_REPORT = {
    "queries_planned": 0,
    "queries_executed": 0,
    "queries_succeeded": 0,
    "queries_failed": 0,
}


def reset_last_crossref_report() -> None:
    global _LAST_CROSSREF_REPORT
    _LAST_CROSSREF_REPORT = {
        "queries_planned": 0,
        "queries_executed": 0,
        "queries_succeeded": 0,
        "queries_failed": 0,
    }


def get_last_crossref_report() -> Dict[str, int]:
    return dict(_LAST_CROSSREF_REPORT)


def _date_from_crossref_parts_detailed(value) -> Tuple[str, str, str, str]:
    """Extract (normalized_date, precision, raw_date, date_status) from Crossref date-parts.

    Prioritizes genuine publication fields (published-online > published-print > published)
    and strictly validates proleptic Gregorian calendar dates before falling back to
    metadata timestamps (created > deposited).
    """
    if not isinstance(value, dict):
        return "", "unknown", "", ""

    def _parse_field(field: str) -> Tuple[str, str, str]:
        node = value.get(field)
        if not isinstance(node, dict):
            return "", "", ""
        parts = node.get("date-parts") or []
        if not parts or not parts[0]:
            return "", "", ""
        dp = parts[0]
        try:
            y = int(dp[0]) if len(dp) > 0 and dp[0] is not None else None
            m = int(dp[1]) if len(dp) > 1 and dp[1] is not None else None
            d = int(dp[2]) if len(dp) > 2 and dp[2] is not None else None
        except (TypeError, ValueError):
            return "", "", ""
        if not y or not (1900 <= y <= 2100):
            return "", "", ""
        if m is not None and d is not None:
            full = validate_date(f"{y:04d}-{m:02d}-{d:02d}")
            if not full:
                return "", "", ""
            return full, "day", full
        if m is not None:
            month_iso = validate_date(f"{y:04d}-{m:02d}-01")
            if not month_iso:
                return "", "", ""
            return month_iso, "month", f"{y:04d}-{m:02d}"
        raw_year = f"{y:04d}"
        return raw_year, "year", raw_year

    for field in ("published-online", "published-print", "published"):
        norm_date, prec, raw = _parse_field(field)
        if norm_date:
            if prec == "day":
                return norm_date, "day", raw, "reliable"
            if prec == "month":
                return norm_date, "month", raw, "approximate"
            return norm_date, "year", raw, "year_only"

    for field, meta_status in (("created", "metadata_created"), ("deposited", "metadata_deposited")):
        norm_date, prec, raw = _parse_field(field)
        if norm_date:
            if prec == "day":
                return norm_date, "metadata", raw, meta_status
            if prec == "month":
                return norm_date, "month", raw, meta_status
            return norm_date, "year", raw, "year_only"

    return "", "unknown", "", ""


def _date_from_crossref_parts_with_precision(value) -> Tuple[str, str, str]:
    """Extract (normalized_date, precision, raw_date) from Crossref date-parts."""
    norm_date, prec, raw, _status = _date_from_crossref_parts_detailed(value)
    return norm_date, prec, raw


def _date_from_crossref_parts(value) -> str:
    """Extract date from Crossref date-parts, preferring online/print/published then created."""
    published, _, _, _ = _date_from_crossref_parts_detailed(value)
    return published


def _clean_abstract(text: str) -> str:
    """Clean Crossref JATS/XML abstracts."""
    if not text:
        return ""
    return clean_scientific_text(text)


def _parse_crossref_item(item: Dict, from_date: str, until_date: str, config: Dict, seen_dois: set):
    """Parse one Crossref work record into the normalized DailyPaper schema."""
    if not isinstance(item, dict) or not isinstance(item.get("DOI"), str):
        return None
    doi = normalize_doi(item["DOI"])
    if not doi or doi in seen_dois:
        return None
    titles = item.get("title")
    if not isinstance(titles, list):
        return None
    title = " ".join(t for t in titles if isinstance(t, str)).strip()
    if not title:
        return None

    author_list = []
    for a in item.get("author") or []:
        if not isinstance(a, dict):
            continue
        full_name = f"{a.get('given', '')} {a.get('family', '')}".strip() or str(a.get("name") or "").strip()
        if full_name:
            author_list.append(full_name)
    authors = ", ".join(author_list)
    published, date_precision, published_raw, date_status = _date_from_crossref_parts_detailed(item)
    if not published or not in_date_window(published, from_date, until_date):
        return None

    item_type = item.get("type", "")
    skip_types = {
        "editorial", "correction", "withdrawn",
        "book-review", "dissertation", "reference-entry",
    }
    if item_type in skip_types or item_type == "peer-review":
        return None
    if is_non_paper_artifact({"doi": doi, "title": title, "publication_types": [item_type] if item_type else []}):
        return None

    container = item.get("container-title") or []
    venue = container[0].strip() if container else ""
    paper = {
        "id": doi,
        "title": title,
        "authors": authors,
        "abstract": _clean_abstract(item.get("abstract", "")),
        "published": published,
        "paper_url": f"https://doi.org/{doi}",
        "arxiv_id": "",
        "arxiv_url": "",
        "pdf_url": "",
        "preprint_pdf_url": "",
        "categories": [],
        "venue": venue,
        "conference": venue,
        "publication_types": [item_type] if item_type else [],
        "publication_type": "",
        "doi": doi,
        "external_ids": {},
        "semantic_scholar_id": "",
        "code_link": "",
        "tags": [],
        "keywords": [],
        "citation_count": item.get("is-referenced-by-count"),
        "impact_factor": get_impact_factor({"conference": venue}, IMPACT_FACTOR_TABLE),
        "source": "crossref",
        "date_precision": date_precision,
    }
    if date_status:
        paper["date_status"] = date_status
    if date_status == "metadata_created":
        paper["date_source"] = "crossref_created"
    elif date_status == "metadata_deposited":
        paper["date_source"] = "crossref_deposited"
    if date_precision in ("month", "year") and published_raw:
        paper["published_raw"] = published_raw
    result = finalize_paper(paper, config)
    if result is not None:
        seen_dois.add(doi)
    return result


def _run_crossref_query_pass(
    *,
    queries: List[str],
    filter_expr: str,
    from_date: str,
    until_date: str,
    max_per_query: int,
    max_pages: int,
    stop_after_empty_pages: int,
    mailto: str,
    deadline: Optional[float],
    label: str,
    config: Dict,
    all_papers: List[Dict],
    seen_dois: set,
) -> Tuple[int, int, str]:
    """Execute a paginated Crossref search pass with cooperative deadline and per-query error isolation.

    Returns (succeeded_queries, skipped_or_failed_queries, first_error).
    """
    req_headers = {"User-Agent": get_user_agent(mailto)} if mailto else None
    succeeded = 0
    failed_or_skipped = 0
    first_error = ""

    for idx, query in enumerate(queries):
        if deadline is not None and time.monotonic() > deadline:
            remaining = len(queries) - idx
            failed_or_skipped += remaining
            first_error = first_error or "Crossref wall-clock deadline exceeded"
            logger.warning("Crossref %s 达到单源墙钟上限，跳过剩余 %d/%d 条查询", label, remaining, len(queries))
            break

        logger.info("Crossref %s: %s", label, query)
        query_count = 0
        empty_pages = 0
        query_ok = False
        query_partial = False
        for page in range(max_pages):
            if page > 0 and deadline is not None and time.monotonic() > deadline:
                first_error = first_error or f"Crossref wall-clock deadline exceeded (query={query!r}, page={page + 1})"
                query_partial = True
                failed_or_skipped += 1
                break
            params = {
                "query": query,
                "filter": filter_expr,
                "rows": max_per_query,
                "offset": page * max_per_query,
            }
            try:
                if req_headers:
                    data = request_json("https://api.crossref.org/works", params=params, headers=req_headers)
                else:
                    data = request_json("https://api.crossref.org/works", params=params)
                if not isinstance(data, dict) or not isinstance(data.get("message"), dict) or not isinstance(data["message"].get("items"), list):
                    raise ValueError("Invalid crossref search response")
            except (RequestException, ValueError) as exc:
                first_error = first_error or f"{exc} (query={query!r}, page={page + 1})"
                logger.warning("Crossref %s query failed (continuing): query=%r page=%d err=%s", label, query, page + 1, exc)
                if query_ok:
                    query_partial = True
                failed_or_skipped += 1
                break

            query_ok = True
            items = (data.get("message") or {}).get("items") or []
            if not items:
                break

            page_new = 0
            for item in items:
                paper = _parse_crossref_item(item, from_date, until_date, config, seen_dois)
                if paper is None:
                    continue
                all_papers.append(paper)
                query_count += 1
                page_new += 1

            logger.info(
                "  -> Crossref %s page %s/%s: new %s, total %s",
                label,
                page + 1,
                max_pages,
                page_new,
                len(all_papers),
            )
            empty_pages = empty_pages + 1 if page_new == 0 else 0
            if empty_pages >= stop_after_empty_pages or len(items) < max_per_query:
                break
            if page + 1 < max_pages:
                time.sleep(0.5)

        if query_ok and not query_partial:
            succeeded += 1
        logger.info("  -> Crossref %s added %s, total %s", label, query_count, len(all_papers))
        if idx + 1 < len(queries):
            time.sleep(0.4)

    return succeeded, failed_or_skipped, first_error


def fetch_crossref_papers(config: Dict, ss_api_key: str = "", arxiv_client=None) -> List[Dict]:
    """Search Crossref by query, plus optional Chinese core journal ISSN pass."""
    global _LAST_CROSSREF_REPORT
    reset_last_crossref_report()

    source_config = config.get("sources", {}).get("crossref", {})
    if not source_config.get("enabled", False):
        logger.info("Crossref source disabled")
        return []

    queries = flatten_queries(source_config)
    journal_issns = [str(issn).strip() for issn in (source_config.get("chinese_journal_issns") or []) if str(issn).strip()]
    journal_queries = flatten_queries(source_config.get("chinese_journal_queries") or [])
    max_per_query = min(1000, max(1, int(source_config.get("max_results_per_query", 100))))
    max_pages = max(1, int(source_config.get("max_pages_per_query", 1)))
    stop_after_empty_pages = max(1, int(source_config.get("stop_after_empty_pages", 1)))
    days_back = source_config.get("days_back", 180)
    mailto = str(source_config.get("mailto", "") or "").strip()
    wall_clock_limit = max(10.0, float(source_config.get("wall_clock_limit_seconds", 300)))
    deadline = time.monotonic() + wall_clock_limit
    explicit_start = validate_date(source_config.get("start_date", ""))
    now_utc = datetime.now(timezone.utc)
    from_date = explicit_start or (now_utc - timedelta(days=days_back)).strftime("%Y-%m-%d")
    until_date = validate_date(source_config.get("end_date", ""))

    run_recent_pass = bool(not explicit_start and not until_date and int(days_back) > 5 and queries)
    run_cn_issn_pass = bool(journal_issns and journal_queries)
    queries_planned = (len(queries) if run_recent_pass else 0) + len(queries) + (len(journal_queries) if run_cn_issn_pass else 0)
    if queries_planned == 0:
        logger.warning("Crossref enabled with 0 planned queries (skipping)")
        return SourceSkipped()

    date_filter = f"from-pub-date:{from_date}"
    if until_date:
        date_filter += f",until-pub-date:{until_date}"

    all_papers: List[Dict] = []
    seen_dois: set = set()
    total_ok = 0
    total_bad = 0
    errors: List[str] = []

    # 日常增量模式下（无固定历史月份区间且窗口 > 5 天），先跑一轮近 4 天窄窗口高相关优先扫描，
    # 避免当天/近两日新上线论文在 30 天大池子的单页 BM25 排名中被整月存量候选稀释漏检。
    if run_recent_pass:
        recent_from = (now_utc - timedelta(days=4)).strftime("%Y-%m-%d")
        ok_rec, bad_rec, err_rec = _run_crossref_query_pass(
            queries=queries,
            filter_expr=f"from-pub-date:{recent_from}",
            from_date=recent_from,
            until_date="",
            max_per_query=min(max_per_query, 50),
            max_pages=1,
            stop_after_empty_pages=1,
            mailto=mailto,
            deadline=deadline,
            label="search-recent-4d",
            config=config,
            all_papers=all_papers,
            seen_dois=seen_dois,
        )
        total_ok += ok_rec
        total_bad += bad_rec
        if err_rec:
            errors.append(err_rec)

    if queries:
        ok1, bad1, err1 = _run_crossref_query_pass(
            queries=queries,
            filter_expr=date_filter,
            from_date=from_date,
            until_date=until_date,
            max_per_query=max_per_query,
            max_pages=max_pages,
            stop_after_empty_pages=stop_after_empty_pages,
            mailto=mailto,
            deadline=deadline,
            label="search",
            config=config,
            all_papers=all_papers,
            seen_dois=seen_dois,
        )
        total_ok += ok1
        total_bad += bad1
        if err1:
            errors.append(err1)

    if run_cn_issn_pass:
        issn_parts = ",".join(f"issn:{issn}" for issn in journal_issns)
        issn_filter = f"{date_filter},{issn_parts}"
        ok2, bad2, err2 = _run_crossref_query_pass(
            queries=journal_queries,
            filter_expr=issn_filter,
            from_date=from_date,
            until_date=until_date,
            max_per_query=min(1000, max(1, int(source_config.get("chinese_max_results_per_query", 100)))),
            max_pages=max(1, int(source_config.get("chinese_max_pages_per_query", 1))),
            stop_after_empty_pages=stop_after_empty_pages,
            mailto=mailto,
            deadline=deadline,
            label="CN-ISSN search",
            config=config,
            all_papers=all_papers,
            seen_dois=seen_dois,
        )
        total_ok += ok2
        total_bad += bad2
        if err2:
            errors.append(err2)

    _LAST_CROSSREF_REPORT = {
        "queries_planned": queries_planned,
        "queries_executed": total_ok + total_bad,
        "queries_succeeded": total_ok,
        "queries_failed": total_bad,
    }

    logger.info("Crossref returned %s deduplicated papers", len(all_papers))
    if total_bad > 0:
        detail = "; ".join(errors) or f"{total_bad} Crossref queries failed/skipped"
        if total_ok == 0 and not all_papers:
            raise RuntimeError(f"Crossref failed across all queries: {detail}")
        raise PartialSourceError(f"Crossref partial ({len(all_papers)} papers retained): {detail}", all_papers)
    return all_papers
