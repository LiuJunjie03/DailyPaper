"""OpenAlex source: keyword search over the open scholarly graph."""

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from daily_paper.dates import validate_date
from requests import RequestException

from daily_paper.http import PartialSourceError, request_json
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.queries import flatten_queries

logger = logging.getLogger(__name__)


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


def _run_openalex_query_pass(
    *,
    queries: List[str],
    base_filter: str,
    max_per_query: int,
    max_pages: int,
    stop_after_empty_pages: int,
    mailto: str,
    sort: Optional[str],
    label: str,
    config: Dict,
    all_papers: List[Dict],
    seen_ids: set,
) -> None:
    """Execute a paginated OpenAlex search pass and append deduplicated papers."""
    for query in queries:
        logger.info("OpenAlex %s: %s", label, query)
        query_count = 0
        empty_pages = 0
        for page in range(1, max_pages + 1):
            params = {
                "search": query,
                "per_page": max_per_query,
                "page": page,
                "filter": base_filter,
            }
            if sort:
                params["sort"] = sort
            if mailto:
                params["mailto"] = mailto
            try:
                data = request_json("https://api.openalex.org/works", params=params)
                if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                    raise ValueError("Invalid OpenAlex search response")
            except (RequestException, ValueError) as exc:
                if not all_papers:
                    raise
                message = f"{exc} (query={query!r}, page={page}, retained={len(all_papers)})"
                raise PartialSourceError(message, all_papers) from exc

            results = data.get("results") or []
            if not results:
                break

            page_new = 0
            for item in results:
                paper = _parse_openalex_item(item, config, seen_ids)
                if paper is None:
                    continue
                all_papers.append(paper)
                query_count += 1
                page_new += 1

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
            time.sleep(1)

        logger.info("  -> OpenAlex %s added %s, total %s", label, query_count, len(all_papers))
        time.sleep(1)


def fetch_openalex_papers(config: Dict, ss_api_key: str = "", arxiv_client=None) -> List[Dict]:
    """Search OpenAlex by query, plus optional Chinese core journal ISSN/CN passes."""
    source_config = config.get("sources", {}).get("openalex", {})
    if not source_config.get("enabled", False):
        logger.info("OpenAlex source disabled")
        return []

    queries = flatten_queries(source_config)
    max_per_query = int(source_config.get("max_results_per_query", 20))
    max_pages = max(1, int(source_config.get("max_pages_per_query", 1)))
    stop_after_empty_pages = max(1, int(source_config.get("stop_after_empty_pages", 1)))
    days_back = source_config.get("days_back", 180)
    mailto = source_config.get("mailto", "")
    from_date = validate_date(source_config.get("start_date", "")) or (
        datetime.now(timezone.utc) - timedelta(days=days_back)
    ).strftime("%Y-%m-%d")
    until_date = validate_date(source_config.get("end_date", ""))

    date_filter = f"from_publication_date:{from_date}"
    if until_date:
        date_filter += f",to_publication_date:{until_date}"

    all_papers: List[Dict] = []
    seen_ids: set = set()

    _run_openalex_query_pass(
        queries=queries,
        base_filter=date_filter,
        max_per_query=max_per_query,
        max_pages=max_pages,
        stop_after_empty_pages=stop_after_empty_pages,
        mailto=mailto,
        sort="cited_by_count:desc",
        label="search",
        config=config,
        all_papers=all_papers,
        seen_ids=seen_ids,
    )

    # 定向通道 1：按已验证的中文/中国核心流体期刊 ISSN 检索（不按全球高引排序，避免新论文被淹没）
    journal_issns = [str(issn).strip() for issn in (source_config.get("chinese_journal_issns") or []) if str(issn).strip()]
    journal_queries = flatten_queries(source_config.get("chinese_journal_queries") or [])
    if journal_issns and journal_queries:
        issn_filter = f"{date_filter},type:article,primary_location.source.issn:{'|'.join(journal_issns)}"
        _run_openalex_query_pass(
            queries=journal_queries,
            base_filter=issn_filter,
            max_per_query=int(source_config.get("chinese_max_results_per_query", 25)),
            max_pages=max(1, int(source_config.get("chinese_max_pages_per_query", 2))),
            stop_after_empty_pages=stop_after_empty_pages,
            mailto=mailto,
            sort=None,
            label="CN-ISSN search",
            config=config,
            all_papers=all_papers,
            seen_ids=seen_ids,
        )

    # 定向通道 2：中国出版期刊 + 中文期刊论文广覆盖检索（按相关性排序）
    cn_queries = flatten_queries(source_config.get("chinese_country_queries") or [])
    if cn_queries:
        cn_filter = f"{date_filter},type:article,primary_location.source.type:journal,primary_location.source.country_code:CN"
        _run_openalex_query_pass(
            queries=cn_queries,
            base_filter=cn_filter,
            max_per_query=int(source_config.get("chinese_max_results_per_query", 25)),
            max_pages=max(1, int(source_config.get("chinese_max_pages_per_query", 2))),
            stop_after_empty_pages=stop_after_empty_pages,
            mailto=mailto,
            sort=None,
            label="CN-journal search",
            config=config,
            all_papers=all_papers,
            seen_ids=seen_ids,
        )

    zh_queries = flatten_queries(source_config.get("chinese_language_queries") or [])
    if zh_queries:
        zh_filter = f"{date_filter},language:zh,type:article,primary_location.source.type:journal"
        _run_openalex_query_pass(
            queries=zh_queries,
            base_filter=zh_filter,
            max_per_query=int(source_config.get("chinese_max_results_per_query", 25)),
            max_pages=max(1, int(source_config.get("chinese_max_pages_per_query", 2))),
            stop_after_empty_pages=stop_after_empty_pages,
            mailto=mailto,
            sort=None,
            label="ZH-journal search",
            config=config,
            all_papers=all_papers,
            seen_ids=seen_ids,
        )

    logger.info("OpenAlex returned %s deduplicated papers", len(all_papers))
    return all_papers
