"""Generic HTML search support for Chinese literature portals."""

import hashlib
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional
from urllib.parse import quote_plus, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from daily_paper.dates import in_date_window
from daily_paper.dates import parse_date as complete_date
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.outbound import safe_fetch_outbound_response, sanitize_public_url
from daily_paper.queries import flatten_queries
from daily_paper.sources.browser import evaluate_in_chrome
from daily_paper.text import clean_text, normalize_doi, normalize_title

logger = logging.getLogger(__name__)
_MAX_HTML_BYTES = 5 * 1024 * 1024


def request_html_with_final_url(url: str, params: Optional[Dict] = None, timeout: int = 25) -> tuple[Optional[str], str]:
    target_url = url
    if params:
        try:
            target_url = requests.Request("GET", url, params=params).prepare().url
        except Exception as exc:
            logger.info("Chinese source request rejected invalid url/params: %s (%s)", url, exc)
            return None, ""
    try:
        fetched = safe_fetch_outbound_response(
            target_url,
            max_bytes=_MAX_HTML_BYTES,
            timeout=float(timeout),
            max_redirects=5,
            allowed_content_types=("text/html", "application/xhtml", "application/xml", "text/xml", "text/plain"),
            headers={
                "User-Agent": "DailyPaperBot/1.0",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            http_get=requests.get,
        )
        if fetched is None:
            logger.info("Chinese source request returned empty/blocked response: %s", url)
            return None, ""
        raw_bytes, enc, final_url = fetched
        return raw_bytes.decode(enc or "utf-8", errors="replace"), final_url or ""
    except (requests.RequestException, ValueError, TimeoutError, OSError) as exc:
        logger.info("Chinese source request failed: %s (%s)", url, exc)
    return None, ""


def request_html(url: str, params: Optional[Dict] = None, timeout: int = 25) -> Optional[str]:
    html, _final_url = request_html_with_final_url(url, params=params, timeout=timeout)
    return html


def rendered_html(url: str, params: Dict, top_config: Dict, config: Dict, source_label: str) -> Optional[str]:
    if not config.get("use_browser", False):
        return None
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return None
    if config.get("_browser_unavailable"):
        return None
    full_url = requests.Request("GET", url, params=params).prepare().url
    script = r"""
async () => {
  for (let i = 0; i < 30; i++) {
    const text = document.body ? document.body.innerText : '';
    if (document.querySelector('.result-item, .list-item, .doc-item, li, tr') && text.length > 200) break;
    await new Promise(r => setTimeout(r, 500));
  }
  return { html: document.documentElement.outerHTML };
}
"""
    data = evaluate_in_chrome(full_url, script, source_label, top_config, config)
    if data is None:
        config["_browser_unavailable"] = True
        return None
    return data.get("html") or ""


def search_url_and_params(config: Dict, query: str, default_url: str) -> tuple[str, Dict]:
    template = config.get("search_url_template")
    if template:
        return template.format(query=quote_plus(query), raw_query=query), {}
    url = config.get("search_url") or default_url
    query_param = config.get("query_param", "q")
    return url, {query_param: query}


def select_first_text(container, selectors: Iterable[str]) -> str:
    for selector in selectors:
        found = container.select_one(selector)
        if found:
            text = clean_text(found.get_text(" "))
            if text:
                return text
    return ""


def select_link(container, selectors: Iterable[str]):
    for selector in selectors:
        for link in container.select(selector):
            text = clean_text(link.get_text(" "))
            href = link.get("href", "")
            if text and href:
                return link
    return None


def meta_content(soup: BeautifulSoup, *names: str) -> str:
    for name in names:
        tag = soup.find("meta", attrs={"name": name}) or soup.find("meta", attrs={"property": name})
        value = clean_text(tag.get("content", "") if tag else "")
        if value:
            return value
    return ""


_WAF_CHALLENGE_TITLE_MARKERS = (
    "安全验证",
    "访问验证",
    "人机验证",
    "滑动验证",
    "行为验证",
    "just a moment",
    "attention required",
    "403 forbidden",
    "access denied",
)


def _is_waf_challenge_title(title: str) -> bool:
    low = clean_text(title or "").lower()
    if not low:
        return False
    return any(low == m or low.startswith(f"{m} ") or low.endswith(f" {m}") or (len(low) <= 24 and m in low) for m in _WAF_CHALLENGE_TITLE_MARKERS)


def parse_detail_page(url: str, *, timeout: int = 12) -> Dict:
    html = request_html(url, timeout=timeout)
    if not html:
        return {}
    soup = BeautifulSoup(html, "lxml")
    page_title = clean_text(soup.title.get_text(" ") if soup.title else "")
    meta_title = meta_content(soup, "citation_title", "dc.title")
    if _is_waf_challenge_title(meta_title) or (not meta_title and _is_waf_challenge_title(page_title)):
        return {"_waf_blocked": True}
    authors = [
        clean_text(tag.get("content", ""))
        for tag in soup.find_all("meta", attrs={"name": "citation_author"})
        if clean_text(tag.get("content", ""))
    ]
    keywords = meta_content(soup, "citation_keywords", "keywords")
    abstract = meta_content(soup, "citation_abstract", "dc.description", "description")
    pdf_url = meta_content(soup, "citation_pdf_url")
    if pdf_url and not pdf_url.startswith(("http://", "https://")):
        pdf_url = urljoin(url, pdf_url)
    if url.startswith("https://") and pdf_url.startswith("http://"):
        pdf_url = "https://" + pdf_url.removeprefix("http://")
    pdf_url = sanitize_public_url(pdf_url, is_pdf=True)
    return {
        "title": meta_title or (page_title if not _is_waf_challenge_title(page_title) else ""),
        "authors": "; ".join(authors),
        "abstract": abstract,
        "published": complete_date(meta_content(soup, "citation_publication_date", "dc.date")),
        "venue": meta_content(soup, "citation_journal_title", "citation_conference_title"),
        "doi": meta_content(soup, "citation_doi", "dc.identifier"),
        "keywords": [kw.strip() for kw in re.split(r"[;,；，]", keywords) if kw.strip()],
        "pdf_url": pdf_url,
    }


def parse_search_results(html: str, base_url: str, config: Dict) -> List[Dict]:
    soup = BeautifulSoup(html or "", "lxml")
    result_selectors = config.get("result_selectors") or [
        ".result-list .item",
        ".result-item",
        ".list-item",
        ".doc-list .doc-item",
        "li",
        "tr",
    ]
    title_selectors = config.get("title_selectors") or [
        "a[title]",
        ".title a",
        ".name a",
        "h3 a",
        "h4 a",
        "a",
    ]
    author_selectors = config.get("author_selectors") or [".author", ".authors", "[class*=author]"]
    venue_selectors = config.get("venue_selectors") or [".source", ".journal", ".periodical", "[class*=source]"]
    date_selectors = config.get("date_selectors") or [".date", ".year", "[class*=date]", "[class*=year]"]
    snippet_selectors = config.get("snippet_selectors") or [".abstract", ".summary", ".snippet", "[class*=abstract]", "[class*=summary]"]

    records = []
    seen_links = set()
    for container in soup.select(",".join(result_selectors)):
        link = select_link(container, title_selectors)
        if not link:
            continue
        title = clean_text(link.get("title") or link.get_text(" "))
        href = urljoin(base_url, link.get("href", ""))
        if not title or len(title) < 4 or href in seen_links:
            continue
        seen_links.add(href)
        container_text = clean_text(container.get_text(" "))
        if title not in container_text:
            continue
        snippet = select_first_text(container, snippet_selectors)
        records.append({
            "title": title,
            "paper_url": href,
            "authors": select_first_text(container, author_selectors),
            "venue": select_first_text(container, venue_selectors),
            "published": complete_date(select_first_text(container, date_selectors) or container_text),
            "source_snippet": snippet,
        })
    return records


def build_paper(top_config: Dict, source_key: str, source_label: str, prefix: str, record: Dict, config: Dict) -> Optional[Dict]:
    title = record.get("title", "")
    title_norm = normalize_title(title)
    if not title_norm:
        return None

    detail = {}
    if config.get("enrich_details", True) and record.get("paper_url"):
        detail = parse_detail_page(record["paper_url"], timeout=int(config.get("detail_timeout", 12)))
        if detail.get("_waf_blocked"):
            return {"_waf_blocked": True}
        time.sleep(float(config.get("detail_delay", 0.2)))

    abstract = clean_text(detail.get("abstract") or "")
    source_snippet = clean_text(record.get("source_snippet") or "")
    abstract_status = "enriched" if abstract else ("search_snippet_only" if source_snippet else "")

    authors = detail.get("authors") or record.get("authors") or ""
    venue = detail.get("venue") or record.get("venue") or ""
    published = detail.get("published") or record.get("published") or "unknown"
    doi = clean_text(detail.get("doi") or "")
    norm_doi = normalize_doi(doi)
    paper_url = sanitize_public_url(clean_text(record.get("paper_url", "")), is_pdf=False)
    pdf_url = sanitize_public_url(clean_text(detail.get("pdf_url") or ""), is_pdf=True)

    def _canonical_id_url(raw_url: str) -> str:
        try:
            parts = urlsplit(raw_url)
            if parts.scheme and parts.netloc:
                return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))
        except ValueError:
            pass
        return raw_url

    if norm_doi:
        id_basis = f"doi:{norm_doi}"
    else:
        parts = [f"title:{title_norm}"]
        if clean_text(authors):
            parts.append(f"authors:{clean_text(authors).lower()}")
        if clean_text(venue):
            parts.append(f"venue:{clean_text(venue).lower()}")
        ym = re.match(r"^(\d{4})", str(published or "").strip())
        if ym:
            parts.append(f"year:{ym.group(1)}")
        id_url = _canonical_id_url(paper_url)
        if id_url:
            parts.append(f"url:{id_url}")
        id_basis = "|".join(parts)

    paper = {
        "id": f"{prefix}-{hashlib.md5(id_basis.encode()).hexdigest()[:12]}",
        "title": detail.get("title") or title,
        "authors": authors,
        "abstract": abstract,
        "abstract_status": abstract_status,
        "abstract_source": source_key if abstract else "",
        "source_snippet": source_snippet,
        "published": published,
        "paper_url": paper_url,
        "arxiv_id": "",
        "arxiv_url": "",
        "pdf_url": pdf_url,
        "preprint_pdf_url": "",
        "categories": [source_label],
        "venue": venue,
        "conference": venue,
        "publication_types": ["journal-article"],
        "publication_type": "",
        "doi": doi,
        "external_ids": {},
        "semantic_scholar_id": "",
        "code_link": "",
        "tags": [],
        "keywords": detail.get("keywords") or [],
        "citation_count": None,
        "impact_factor": get_impact_factor({"conference": venue}, IMPACT_FACTOR_TABLE),
        "source": source_key,
    }
    return finalize_paper(paper, top_config)


def fetch_chinese_html_source(top_config: Dict, source_key: str, source_label: str, default_url: str, prefix: str) -> List[Dict]:
    config = top_config.get("sources", {}).get(source_key, {})
    if not config.get("enabled", False):
        logger.info("%s 数据源已禁用", source_label)
        from daily_paper.http import SourceSkipped
        return SourceSkipped()
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("ENABLE_CHINESE_PORTALS", "").lower() != "true":
        logger.info("%s skipped on GitHub Actions; run it locally with institution access.", source_label)
        from daily_paper.http import SourceSkipped
        return SourceSkipped()

    queries = flatten_queries(config)
    max_per_query = int(config.get("max_results_per_query", 10))
    days_back = int(config.get("days_back", 180))
    from_date = config.get("start_date") or (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%d")
    until_date = config.get("end_date", "")
    delay = float(config.get("delay", 1.0))

    papers = []
    seen_titles = set()
    responses = 0
    for query in queries:
        logger.info("%s 搜索: %s", source_label, query)
        url, params = search_url_and_params(config, query, default_url)
        html = request_html(url, params=params)
        if not html:
            continue
        responses += 1
        records = parse_search_results(html, url, config)[:max_per_query]
        if not records:
            dynamic_html = rendered_html(url, params, top_config, config, source_label)
            if dynamic_html:
                records = parse_search_results(dynamic_html, url, config)[:max_per_query]
        query_count = 0
        for record in records:
            title_norm = normalize_title(record.get("title", ""))
            if not title_norm or title_norm in seen_titles:
                continue
            if not in_date_window(record.get("published", ""), from_date, until_date):
                continue
            paper = build_paper(top_config, source_key, source_label, prefix, record, config)
            if not paper:
                continue
            seen_titles.add(title_norm)
            papers.append(paper)
            query_count += 1
        logger.info("  -> %s 获取 %s 篇，累计 %s 篇", source_label, query_count, len(papers))
        time.sleep(delay)

    if queries and not responses:
        raise RuntimeError(f"{source_label}: all search requests failed")
    logger.info("%s 共获取 %s 篇论文", source_label, len(papers))
    return papers
