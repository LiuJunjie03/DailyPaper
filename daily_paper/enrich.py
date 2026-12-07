"""
级联元数据补全模块。

从 fetch_papers.py 提取的独立 enrichment 逻辑，
按 Crossref -> OpenAlex -> Semantic Scholar -> publisher 顺序补全论文元数据。
"""

import concurrent.futures
import json
import logging
import re
import threading
import time
from difflib import SequenceMatcher
from typing import Dict, List, Optional
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from daily_paper.http import (
    _strip_api_key_param,
    get_user_agent,
    is_openalex_breaker_blocking,
    is_openalex_rate_limited,
    is_openalex_url,
    is_s2_rate_limited,
    is_s2_url,
    record_openalex_skipped_call,
    record_s2_skipped_call,
    request_json as _http_request_json,
    s2_request_json as _s2_request_json,
    wait_for_domain_slot,
)

logger = logging.getLogger(__name__)

_CASCADE_JSON_CACHE = {}
_CACHE_LOCK = threading.Lock()


# ═══════════════════════════════════════════════════════════
#  级联补全工具函数
# ═══════════════════════════════════════════════════════════

def _cascade_request_json(url: str, params: Optional[Dict] = None, timeout: int = 20) -> Optional[Dict]:
    """级联补全专用 JSON 请求；OpenAlex 复用全局 Header 鉴权与 429 熔断器"""
    openalex = is_openalex_url(url)
    clean_params, _ = _strip_api_key_param(params) if openalex else (params, "")
    cache_key = (url, tuple(sorted((clean_params or {}).items())))
    with _CACHE_LOCK:
        if cache_key in _CASCADE_JSON_CACHE:
            return _CASCADE_JSON_CACHE[cache_key]
    if openalex:
        try:
            data = _http_request_json(url, params=clean_params, timeout=timeout)
        except (requests.RequestException, ValueError):
            return None
        if data is not None:
            with _CACHE_LOCK:
                _CASCADE_JSON_CACHE[cache_key] = data
        return data
    if is_s2_url(url):
        data = _s2_request_json(url, params=clean_params, timeout=timeout, max_retries=1, retry_base_wait=8.0)
        if data is not None:
            with _CACHE_LOCK:
                _CASCADE_JSON_CACHE[cache_key] = data
        return data
    for attempt in range(3):
        try:
            resp = requests.get(url, params=clean_params, timeout=timeout,
                                headers={"User-Agent": get_user_agent()})
            if resp.status_code == 200:
                data = resp.json()
                with _CACHE_LOCK:
                    _CASCADE_JSON_CACHE[cache_key] = data
                return data
            if resp.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            return None
        except requests.RequestException:
            if attempt == 2:
                return None
            time.sleep(2)
    return None


def _cascade_normalize_title(title: str) -> str:
    """标题归一化（用于比较）"""
    title = (title or "").lower()
    title = re.sub(r"[^a-z0-9]+", " ", title)
    return re.sub(r"\s+", " ", title).strip()


def _cascade_title_matches(expected: str, candidate: str, threshold: float = 0.94) -> bool:
    """判断两个标题是否匹配"""
    left = _cascade_normalize_title(expected)
    right = _cascade_normalize_title(candidate)
    if min(len(left), len(right)) < 10:
        return False
    if left == right:
        return True
    return SequenceMatcher(None, left, right).ratio() >= threshold


def _cascade_crossref_date(item: Dict) -> str:
    """从 Crossref 工作记录提取日期（published-online > published-print > created）"""
    for field in ("published-online", "published-print", "created"):
        parts = (item.get(field) or {}).get("date-parts") or []
        if not parts or not parts[0]:
            continue
        dp = parts[0]
        y = dp[0] if len(dp) > 0 else None
        m = dp[1] if len(dp) > 1 else None
        d = dp[2] if len(dp) > 2 else None
        if not y:
            continue
        if not m:
            return str(y)
        if not d:
            d = 1
        return f"{y:04d}-{m:02d}-{d:02d}"
    return ""


def _cascade_openalex_abstract(inverted_index: Optional[Dict]) -> str:
    """从 OpenAlex 的 inverted index 重建摘要文本"""
    if not inverted_index:
        return ""
    words = []
    for word, positions in inverted_index.items():
        for pos in positions:
            words.append((pos, word))
    return " ".join(word for _, word in sorted(words))


def _clean_abstract_markup(text: str) -> str:
    """清理 JATS/HTML 标签与冗余 'Abstract' 标题前缀"""
    text = re.sub(r"<(?:jats:)?title[^>]*>\s*(?:abstract|summary)\s*</(?:jats:)?title>", " ", text or "", flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:abstract|summary)\s*[:.\-—]\s*", "", text, flags=re.I).strip()
    return text


def _is_reliable_abstract(text: str) -> bool:
    """判断摘要是否可靠 — 兼容英文短摘要、数字/符号开头摘要与中文摘要，拦截搜索残片"""
    text = _clean_abstract_markup(text)
    if not text:
        return False
    if text.startswith(("...", "…")) or text.endswith(("...", "…")):
        return False
    bad_prefixes = (
        "cookies", "enable javascript", "we use cookies",
        "this site", "this page", "access denied",
    )
    if any(text.lower().startswith(p) for p in bad_prefixes):
        return False
    if re.search(r"[\u3400-\u9fff]", text):
        return len(text) >= 45
    if len(text) < 90:
        return False
    if len(text.split()) < 10:
        return False
    if text[-1] not in ".!?。！？)]\"'":
        return False
    return True


# ═══════════════════════════════════════════════════════════
#  元数据完整性判断
# ═══════════════════════════════════════════════════════════

def _has_authors(paper: Dict) -> bool:
    authors = paper.get("authors")
    if isinstance(authors, list):
        return any(str(a).strip() for a in authors)
    return bool(str(authors or "").strip())


def _author_surnames(authors_val) -> set:
    raw = ", ".join(str(x) for x in authors_val) if isinstance(authors_val, list) else str(authors_val or "")
    return {
        tok for tok in re.findall(r"[a-z]{3,}|[\u3400-\u9fff]{2,}", raw.lower())
        if tok not in {"and", "the", "with", "for", "et", "al"}
    }


def _authors_compatible_enrich(paper_authors, candidate_authors) -> bool:
    sa = _author_surnames(paper_authors)
    sb = _author_surnames(candidate_authors)
    return not sa or not sb or bool(sa & sb)


def _has_reliable_abstract(paper: Dict) -> bool:
    return bool((paper.get("abstract") or "").strip()) and paper.get("abstract_status") != "unreliable_google_scholar_snippet"


def _has_complete_date(paper: Dict) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(paper.get("published", ""))))


def _metadata_complete(paper: Dict) -> bool:
    return (
        _has_authors(paper)
        and bool(paper.get("doi") or paper.get("arxiv_id"))
        and _has_reliable_abstract(paper)
        and _has_complete_date(paper)
        and bool(paper.get("venue") or paper.get("conference") or paper.get("is_preprint"))
    )


# ═══════════════════════════════════════════════════════════
#  是否需要各数据源补全
# ═══════════════════════════════════════════════════════════

def _needs_crossref_enrichment(paper: Dict) -> bool:
    if paper.get("source") == "arxiv" and not paper.get("doi"):
        return False
    if _metadata_complete(paper):
        return False
    return (
        not _has_authors(paper)
        or not paper.get("doi")
        or not _has_complete_date(paper)
        or not paper.get("venue")
        or not _has_reliable_abstract(paper)
    )


def _needs_openalex_enrichment(paper: Dict) -> bool:
    return not _metadata_complete(paper) and (
        not _has_authors(paper)
        or not _has_reliable_abstract(paper)
        or not _has_complete_date(paper)
        or not paper.get("doi")
        or paper.get("citation_count") is None
        or not paper.get("venue")
    )


def _needs_semantic_scholar_enrichment(paper: Dict) -> bool:
    return not _metadata_complete(paper) and (
        not _has_authors(paper)
        or not _has_reliable_abstract(paper)
        or not paper.get("semantic_scholar_id")
        or paper.get("citation_count") is None
        or (not paper.get("doi") and not paper.get("arxiv_id"))
    )


def _needs_publisher_enrichment(paper: Dict) -> bool:
    return not _has_reliable_abstract(paper)


# ═══════════════════════════════════════════════════════════
#  各数据源补全实现
# ═══════════════════════════════════════════════════════════

def _enrich_from_crossref(paper: Dict) -> Dict:
    """从 Crossref 补全单篇论文的元数据，返回 patch dict 而不原地修改"""
    patch = {}
    doi = (paper.get("doi") or "").strip()
    results = []

    # DOI 直查
    if doi:
        data = _cascade_request_json(f"https://api.crossref.org/works/{quote(doi, safe='')}")
        if data and data.get("message"):
            results.append(data["message"])

    # 标题搜索
    if not results and re.search(r"[A-Za-z]", paper.get("title") or ""):
        data = _cascade_request_json(
            "https://api.crossref.org/works",
            params={"query.title": paper.get("title", ""), "rows": 3},
        )
        if data:
            for item in ((data.get("message") or {}).get("items") or []):
                item_title = " ".join(item.get("title") or [])
                if _cascade_title_matches(paper.get("title", ""), item_title):
                    results.append(item)
                    break

    for item in results[:1]:
        # 补全作者
        if not _has_authors(paper):
            cr_authors = []
            for a in item.get("author") or []:
                if not isinstance(a, dict):
                    continue
                nm = f"{a.get('given', '')} {a.get('family', '')}".strip() or str(a.get("name") or "").strip()
                if nm:
                    cr_authors.append(nm)
            if cr_authors:
                patch["authors"] = ", ".join(cr_authors)
        # 补全 DOI
        if not paper.get("doi") and item.get("DOI"):
            patch["doi"] = item["DOI"].strip().lower()
        # 补全日期
        if paper.get("date_status") != "reliable":
            date = _cascade_crossref_date(item)
            if date:
                patch["published"] = date
                patch["date_source"] = "crossref"
                patch["date_status"] = "reliable"
        # 补全摘要
        if not _has_reliable_abstract(paper):
            abstract = _clean_abstract_markup(item.get("abstract", ""))
            if _is_reliable_abstract(abstract):
                patch["abstract"] = abstract
                patch["abstract_status"] = "enriched"
                patch["abstract_source"] = "crossref"
        # 补全 venue
        if not paper.get("venue"):
            container = item.get("container-title") or []
            if container:
                patch["venue"] = container[0].strip()
                patch["conference"] = paper.get("conference") or patch["venue"]
        # 补全引用数
        if paper.get("citation_count") is None:
            count = item.get("is-referenced-by-count")
            if count is not None:
                patch["citation_count"] = count
    return patch


def _extract_openalex_arxiv_id(item: Dict) -> str:
    raw_doi = str(item.get("doi") or "")
    m_doi = re.search(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", raw_doi, re.I)
    if m_doi:
        return m_doi.group(1)
    ids_obj = item.get("ids") or {}
    for val in ids_obj.values():
        m_id = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", str(val or ""), re.I)
        if m_id:
            return m_id.group(1)
    for loc in item.get("locations") or []:
        for k in ("landing_page_url", "pdf_url"):
            m_loc = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", str((loc or {}).get(k) or ""), re.I)
            if m_loc:
                return m_loc.group(1)
    return ""


def _enrich_from_openalex(paper: Dict) -> Dict:
    """从 OpenAlex 补全单篇论文的元数据（先精确查免费 DOI 单条接口，再同标题检索预印本孪生记录）"""
    patch = {}
    doi = (paper.get("doi") or "").strip()
    candidates = []

    if doi:
        direct_url = f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='')}"
        if is_openalex_breaker_blocking(direct_url):
            record_openalex_skipped_call(1)
            return {}
        direct = _cascade_request_json(direct_url)
        if isinstance(direct, dict) and direct.get("id"):
            candidates.append(direct)
    elif is_openalex_rate_limited():
        record_openalex_skipped_call(1)
        return {}

    need_twin_search = (
        not candidates
        or (not _has_reliable_abstract(paper) and not candidates[0].get("abstract_inverted_index"))
        or (not _has_authors(paper) and not (candidates[0].get("authorships") or []))
    )
    if need_twin_search and re.search(r"[A-Za-z]", paper.get("title") or ""):
        if is_openalex_rate_limited():
            record_openalex_skipped_call(1)
        else:
            clean_q = re.sub(r"[:\"'()\[\]{}/\\]+", " ", paper.get("title") or "")
            clean_q = re.sub(r"\s+", " ", clean_q).strip()
            data = _cascade_request_json(
                "https://api.openalex.org/works",
                params={"search": clean_q, "per_page": 6},
            )
            if isinstance(data, dict):
                for item in (data.get("results") or []):
                    if _cascade_title_matches(paper.get("title", ""), item.get("title", ""), threshold=0.90):
                        cand_authors = [
                            (a.get("author") or {}).get("display_name", "")
                            for a in (item.get("authorships") or [])
                            if (a.get("author") or {}).get("display_name")
                        ]
                        if _authors_compatible_enrich(paper.get("authors") or patch.get("authors"), cand_authors):
                            candidates.append(item)

    for idx, item in enumerate(candidates):
        is_exact_doi = (
            idx == 0
            and doi
            and str(item.get("doi") or "").lower().replace("https://doi.org/", "") == doi.lower()
        )
        oa_authors = [
            (a.get("author") or {}).get("display_name", "")
            for a in (item.get("authorships") or [])
            if (a.get("author") or {}).get("display_name")
        ]
        if not _has_authors(paper) and not patch.get("authors") and oa_authors:
            patch["authors"] = ", ".join(oa_authors)

        if not paper.get("doi") and not patch.get("doi"):
            raw_doi = (item.get("doi") or "").replace("https://doi.org/", "")
            if raw_doi and not raw_doi.lower().startswith("10.48550/arxiv."):
                patch["doi"] = raw_doi

        if not paper.get("arxiv_id") and not patch.get("arxiv_id"):
            ax_id = _extract_openalex_arxiv_id(item)
            if ax_id:
                patch["arxiv_id"] = ax_id
                patch["arxiv_url"] = f"https://arxiv.org/abs/{ax_id}"
                patch["preprint_pdf_url"] = f"https://arxiv.org/pdf/{ax_id}"

        if is_exact_doi and paper.get("date_status") != "reliable" and not patch.get("published"):
            pub_date = item.get("publication_date") or ""
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub_date):
                patch["published"] = pub_date
                patch["date_source"] = "openalex"
                patch["date_status"] = "approximate"

        if not _has_reliable_abstract(paper) and not patch.get("abstract"):
            abstract = _clean_abstract_markup(_cascade_openalex_abstract(item.get("abstract_inverted_index")))
            if _is_reliable_abstract(abstract):
                patch["abstract"] = abstract
                patch["abstract_status"] = "enriched"
                patch["abstract_source"] = "openalex"

        if is_exact_doi and not paper.get("venue") and not patch.get("venue"):
            loc = item.get("primary_location") or {}
            src = loc.get("source") or {}
            venue = src.get("display_name") or ""
            if venue and "arxiv" not in venue.lower():
                patch["venue"] = venue
                patch["conference"] = paper.get("conference") or venue

        if is_exact_doi and paper.get("citation_count") is None and "citation_count" not in patch:
            count = item.get("cited_by_count")
            if count is not None:
                patch["citation_count"] = count

    return patch


def _enrich_from_semantic_scholar(paper: Dict) -> Dict:
    """从 Semantic Scholar 补全单篇论文的元数据，优先使用 DOI/ArXiv 直查"""
    if is_s2_rate_limited():
        record_s2_skipped_call(1)
        return {}
    fields = "paperId,title,authors,abstract,externalIds,publicationDate,citationCount,venue"
    items = []
    doi = (paper.get("doi") or "").strip()
    arxiv_id = (paper.get("arxiv_id") or "").strip()
    if doi:
        direct = _cascade_request_json(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='')}",
            params={"fields": fields},
        )
        if isinstance(direct, dict) and direct.get("paperId"):
            items.append(direct)
    elif arxiv_id:
        direct = _cascade_request_json(
            f"https://api.semanticscholar.org/graph/v1/paper/ArXiv:{quote(arxiv_id, safe='')}",
            params={"fields": fields},
        )
        if isinstance(direct, dict) and direct.get("paperId"):
            items.append(direct)

    if not items and re.search(r"[A-Za-z]", paper.get("title") or ""):
        if is_s2_rate_limited():
            record_s2_skipped_call(1)
            return {}
        data = _cascade_request_json(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={"query": paper.get("title", ""), "fields": fields, "limit": 3},
        )
        if isinstance(data, dict):
            items.extend(data.get("data") or [])

    patch = {}
    for item in items:
        if not _cascade_title_matches(paper.get("title", ""), item.get("title", ""), threshold=0.90):
            continue
        ss_authors = [a.get("name", "").strip() for a in (item.get("authors") or []) if a.get("name")]
        if not _has_authors(paper) and ss_authors:
            patch["authors"] = ", ".join(ss_authors)
        ext = item.get("externalIds") or {}
        if not paper.get("doi") and ext.get("DOI"):
            patch["doi"] = ext["DOI"]
        if not paper.get("arxiv_id") and ext.get("ArXiv"):
            patch["arxiv_id"] = ext["ArXiv"]
            patch["arxiv_url"] = f"https://arxiv.org/abs/{ext['ArXiv']}"
            patch["preprint_pdf_url"] = f"https://arxiv.org/pdf/{ext['ArXiv']}"
        if paper.get("date_status") != "reliable":
            pub_date = item.get("publicationDate") or ""
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub_date):
                patch["published"] = pub_date
                patch["date_source"] = "semantic_scholar"
                patch["date_status"] = "approximate"
        if not _has_reliable_abstract(paper):
            abstract = _clean_abstract_markup(item.get("abstract") or "")
            if _is_reliable_abstract(abstract):
                patch["abstract"] = abstract
                patch["abstract_status"] = "enriched"
                patch["abstract_source"] = "semantic_scholar"
        if not paper.get("venue"):
            venue = item.get("venue") or ""
            if venue and "arxiv" not in venue.lower():
                patch["venue"] = venue
                patch["conference"] = paper.get("conference") or venue
        if paper.get("citation_count") is None:
            count = item.get("citationCount")
            if count is not None:
                patch["citation_count"] = count
        if not paper.get("semantic_scholar_id") and item.get("paperId"):
            patch["semantic_scholar_id"] = item["paperId"]
        break
    return patch


def _datacite_title_clause(raw_title: str) -> str:
    stop = {
        "with", "from", "into", "toward", "towards", "using", "based", "through", "under", "over",
        "between", "within", "without", "study", "analysis", "model", "models", "modeling", "modelling",
        "method", "methods", "simulation", "simulations", "approach", "application", "applications",
    }
    tokens = []
    seen = set()
    for tok in re.findall(r"[A-Za-z0-9]{3,}", raw_title):
        low = tok.lower()
        if low in stop or low in seen or len(low) < 3:
            continue
        if len(low) == 3 and low not in {"cfd", "les", "dns", "vof", "sph", "lbm", "rom", "hpc", "pde", "fno", "gnn", "cnn", "rnn", "rl"}:
            continue
        seen.add(low)
        tokens.append(tok)
    if len(tokens) >= 3:
        chosen = sorted(tokens, key=lambda x: (-len(x), tokens.index(x)))[:6]
        return "titles.title:(" + " AND ".join(chosen) + ")"
    clean_q = re.sub(r'["\\()\[\]{}:/+*?~^|&!]+', " ", raw_title)
    clean_q = re.sub(r"\s+", " ", clean_q).strip()
    return f'titles.title:"{clean_q}"' if len(clean_q) >= 12 else ""


def _enrich_from_datacite(paper: Dict) -> Dict:
    """从 DataCite 开放接口检索同标题预印本/仓储记录（覆盖 10.48550/arxiv.*、Zenodo、高校仓储），补全作者、摘要与 arXiv ID"""
    if _has_reliable_abstract(paper) and _has_authors(paper):
        return {}
    raw_title = str(paper.get("title") or "").strip()
    if not re.search(r"[A-Za-z]", raw_title):
        return {}
    clause = _datacite_title_clause(raw_title)
    if not clause:
        return {}
    data = _cascade_request_json(
        "https://api.datacite.org/dois",
        params={"query": clause, "page[size]": 8},
    )
    if not isinstance(data, dict):
        return {}
    for item in (data.get("data") or []):
        attrs = item.get("attributes") or {}
        titles = attrs.get("titles") or []
        cand_title = (titles[0].get("title") if titles and isinstance(titles[0], dict) else "") or ""
        if not _cascade_title_matches(raw_title, cand_title, threshold=0.89):
            continue
        creators = []
        for c in attrs.get("creators") or []:
            if not isinstance(c, dict):
                continue
            nm = f"{c.get('givenName', '')} {c.get('familyName', '')}".strip() or str(c.get("name") or "").strip()
            if nm:
                creators.append(nm)
        if not _authors_compatible_enrich(paper.get("authors"), creators):
            continue
        patch = {}
        if not _has_authors(paper) and creators:
            patch["authors"] = ", ".join(creators)
        dc_doi = str(attrs.get("doi") or "").strip()
        m_ax = re.search(r"^10\.48550/arxiv\.(\d{4}\.\d{4,5})$", dc_doi, re.I)
        if m_ax and not paper.get("arxiv_id"):
            ax_id = m_ax.group(1)
            patch["arxiv_id"] = ax_id
            patch["arxiv_url"] = f"https://arxiv.org/abs/{ax_id}"
            patch["preprint_pdf_url"] = f"https://arxiv.org/pdf/{ax_id}"
        if not _has_reliable_abstract(paper):
            for desc in attrs.get("descriptions") or []:
                if not isinstance(desc, dict):
                    continue
                d_txt = _clean_abstract_markup(desc.get("description") or "")
                if _is_reliable_abstract(d_txt):
                    patch["abstract"] = d_txt
                    patch["abstract_status"] = "enriched"
                    patch["abstract_source"] = "arxiv" if m_ax else "datacite"
                    break
        if patch:
            return patch
    return {}


def _enrich_from_arxiv(paper: Dict) -> Dict:
    """从 arXiv 官方 API 补全摘要与作者（支持已知 arxiv_id 或精确标题检索）"""
    if _has_reliable_abstract(paper) and _has_authors(paper):
        return {}
    arxiv_id = (paper.get("arxiv_id") or "").strip()
    if not arxiv_id:
        m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", str(paper.get("arxiv_url") or paper.get("paper_url") or ""), re.I)
        if m:
            arxiv_id = m.group(1)

    params = None
    if arxiv_id:
        params = {"id_list": re.sub(r"v\d+$", "", arxiv_id, flags=re.I)}
    elif re.search(r"[A-Za-z]", paper.get("title") or ""):
        clean_t = re.sub(r'["\\]+', " ", paper.get("title") or "")
        clean_t = re.sub(r"\s+", " ", clean_t).strip()
        if len(clean_t) >= 12:
            params = {"search_query": f'ti:"{clean_t}"', "max_results": 5}
    if not params:
        return {}

    try:
        wait_for_domain_slot("export.arxiv.org")
        resp = requests.get("https://export.arxiv.org/api/query", params=params, timeout=20, headers={"User-Agent": get_user_agent()})
        if resp.status_code != 200:
            return {}
        soup = BeautifulSoup(resp.text, "xml")
        for entry in soup.find_all("entry"):
            e_title = re.sub(r"\s+", " ", (entry.find("title").get_text(" ") if entry.find("title") else "")).strip()
            if not arxiv_id and not _cascade_title_matches(paper.get("title", ""), e_title, threshold=0.90):
                continue
            e_authors = [
                re.sub(r"\s+", " ", n.get_text(" ")).strip()
                for n in entry.find_all("name")
                if n.get_text(strip=True)
            ]
            if not arxiv_id and not _authors_compatible_enrich(paper.get("authors"), e_authors):
                continue
            patch = {}
            if not _has_authors(paper) and e_authors:
                patch["authors"] = ", ".join(e_authors)
            e_abs = _clean_abstract_markup(entry.find("summary").get_text(" ") if entry.find("summary") else "")
            if not _has_reliable_abstract(paper) and _is_reliable_abstract(e_abs):
                patch["abstract"] = e_abs
                patch["abstract_status"] = "enriched"
                patch["abstract_source"] = "arxiv"
            id_text = entry.find("id").get_text(strip=True) if entry.find("id") else ""
            m_entry = re.search(r"arxiv\.org/abs/(\d{4}\.\d{4,5})", id_text, re.I)
            found_ax = m_entry.group(1) if m_entry else re.sub(r"v\d+$", "", arxiv_id, flags=re.I)
            if found_ax and not paper.get("arxiv_id"):
                patch["arxiv_id"] = found_ax
                patch["arxiv_url"] = f"https://arxiv.org/abs/{found_ax}"
                patch["preprint_pdf_url"] = f"https://arxiv.org/pdf/{found_ax}"
            if patch:
                return patch
    except Exception:
        pass
    return {}


def _enrich_from_publisher(paper: Dict) -> Dict:
    """从出版商网页 meta 标签补全摘要与作者，返回 patch dict 而不原地修改"""
    if _has_reliable_abstract(paper) and _has_authors(paper):
        return {}
    url = paper.get("paper_url") or paper.get("arxiv_url") or ""
    if not url:
        return {}
    patch = {}
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "DailyPaperBot/1.0"})
        if resp.status_code != 200:
            return {}
        soup = BeautifulSoup(resp.text, "lxml")
        if not _has_authors(paper):
            meta_authors = [
                re.sub(r"\s+", " ", m.get("content", "")).strip()
                for m in soup.find_all("meta", attrs={"name": re.compile(r"^(?:citation_author|dc\.creator)$", re.I)})
                if m.get("content") and m.get("content").strip()
            ]
            if meta_authors:
                patch["authors"] = ", ".join(meta_authors)
        if not _has_reliable_abstract(paper):
            for tag_name in ("citation_abstract", "dc.description", "description", "og:description"):
                tag = soup.find("meta", attrs={"name": tag_name}) or soup.find("meta", attrs={"property": tag_name})
                if tag and tag.get("content"):
                    abstract = _clean_abstract_markup(tag["content"])
                    if _is_reliable_abstract(abstract):
                        patch["abstract"] = abstract
                        patch["abstract_status"] = "enriched"
                        patch["abstract_source"] = "publisher_meta"
                        break
    except Exception:
        pass
    return patch


# ═══════════════════════════════════════════════════════════
#  主入口：级联补全
# ═══════════════════════════════════════════════════════════

# 全局限流信号量（限制同时进行的 API 请求总数）
_API_SEMAPHORE = threading.Semaphore(8)


def _safe_enrich_from(func, paper: Dict) -> Dict:
    """在信号量保护下执行单个补全函数，异常时记录日志不传播，返回 patch dict"""
    with _API_SEMAPHORE:
        try:
            return func(paper)
        except Exception:
            logger.warning(
                "级联补全子任务异常: func=%s paper=%s",
                getattr(func, "__name__", func),
                paper.get("title", "")[:80],
                exc_info=True,
            )
            return {}


# date_status 优先级：reliable > approximate
_DATE_STATUS_PRIORITY = {"reliable": 2, "approximate": 1}
_DATE_FIELDS = {"published", "date_source", "date_status"}
_EMPTY = (None, "", [], {})


def _merge_patch(paper: Dict, patch: Dict) -> None:
    """将单个 patch 合并到 paper，保证已有字段不被低优先级数据覆盖。

    规则：
    - paper 中已空的字段：直接从 patch 填充
    - paper 中已有值的非日期字段：不覆盖
    - 日期组字段（published/date_source/date_status）：允许高优先级覆盖低优先级
      （如 Crossref 的 reliable 可覆盖 OpenAlex 的 approximate，反之不行）
    """
    patch_prio = _DATE_STATUS_PRIORITY.get(patch.get("date_status", ""), 0)
    paper_prio = _DATE_STATUS_PRIORITY.get(paper.get("date_status", ""), 0)
    date_upgrade = patch_prio > paper_prio

    for k, v in patch.items():
        if v in _EMPTY:
            continue
        existing = paper.get(k)
        if existing not in _EMPTY:
            # 已有值：只允许日期组优先级升级覆盖
            if date_upgrade and k in _DATE_FIELDS:
                paper[k] = v
            continue
        paper[k] = v


def cascade_enrich_papers(papers: List[Dict], config: Dict, delay: float = 0.15, max_workers: int = 4) -> None:
    """对论文列表进行并发级联元数据补全。

    每篇论文的 4 个数据源补全（Crossref/OpenAlex/Semantic Scholar/publisher）
    在线程池内并发执行，因为各源之间无数据依赖。
    原地修改论文字典，不返回新列表。

    Args:
        papers: 论文列表
        config: 全局配置字典（暂未使用，保留兼容）
        delay: 每篇论文处理后的延迟（秒），默认 0.15
        max_workers: 每篇论文最大并发数，默认 4
    """
    enriched_count = 0
    total = len(papers)

    for i, paper in enumerate(papers):
        needs_enrichment = (
            not _has_authors(paper)
            or not paper.get("doi")
            or not _has_reliable_abstract(paper)
            or paper.get("date_status") not in ("reliable",)
            or not paper.get("venue")
        )
        if not needs_enrichment:
            continue

        title = paper.get("title", "")
        if not title:
            continue

        before = json.dumps({
            "authors": _has_authors(paper),
            "doi": paper.get("doi"),
            "abstract": _has_reliable_abstract(paper),
            "date_status": paper.get("date_status"),
            "venue": paper.get("venue"),
            "citation_count": paper.get("citation_count"),
        }, ensure_ascii=False, sort_keys=True)

        # 收集本论文需要执行的补全任务
        tasks = []
        if _needs_crossref_enrichment(paper):
            tasks.append((_enrich_from_crossref, paper))
        if _needs_openalex_enrichment(paper):
            tasks.append((_enrich_from_openalex, paper))
        if _needs_semantic_scholar_enrichment(paper):
            tasks.append((_enrich_from_semantic_scholar, paper))
        if _needs_publisher_enrichment(paper):
            tasks.append((_enrich_from_publisher, paper))

        # 并发执行本论文的所有补全任务。
        # 每个任务返回 patch dict（不原地修改 paper），主线程收集后顺序合并，
        # 消除并发写同一 paper dict 的竞态风险。
        if tasks:
            patches = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(tasks), max_workers)) as executor:
                futures = [
                    executor.submit(_safe_enrich_from, func, p)
                    for func, p in tasks
                ]
                for f in futures:
                    try:
                        patches.append(f.result())
                    except Exception:
                        logger.warning(
                            "级联补全线程池异常，降级为串行: paper=%s",
                            paper.get("title", "")[:80],
                            exc_info=True,
                        )
                        # 串行降级逐个重试
                        for func, p in tasks:
                            try:
                                patches.append(func(p))
                            except Exception:
                                logger.warning(
                                    "串行降级仍失败: func=%s paper=%s",
                                    getattr(func, "__name__", func),
                                    paper.get("title", "")[:80],
                                    exc_info=True,
                                )

            # 主线程按优先级合并所有 patch 到 paper（可靠数据不被低优先级覆盖）
            for patch in patches:
                _merge_patch(paper, patch)

        if not _has_reliable_abstract(paper) or not _has_authors(paper):
            dc_patch = _safe_enrich_from(_enrich_from_datacite, paper)
            if dc_patch:
                _merge_patch(paper, dc_patch)

        if not _has_reliable_abstract(paper) or not _has_authors(paper):
            ax_patch = _safe_enrich_from(_enrich_from_arxiv, paper)
            if ax_patch:
                _merge_patch(paper, ax_patch)

        time.sleep(delay)

        after = json.dumps({
            "authors": _has_authors(paper),
            "doi": paper.get("doi"),
            "abstract": _has_reliable_abstract(paper),
            "date_status": paper.get("date_status"),
            "venue": paper.get("venue"),
            "citation_count": paper.get("citation_count"),
        }, ensure_ascii=False, sort_keys=True)
        if after != before:
            enriched_count += 1
        if (i + 1) % 20 == 0:
            logger.info(f"级联补全进度: {i+1}/{total}")

    logger.info(f"级联补全完成: {enriched_count}/{total} 篇需要补全")


# ═══════════════════════════════════════════════════════════
#  公共接口 — 供独立补全脚本复用的共享工具函数
# ═══════════════════════════════════════════════════════════

request_json = _cascade_request_json
normalize_title = _cascade_normalize_title
title_matches = _cascade_title_matches
openalex_abstract = _cascade_openalex_abstract
is_reliable_abstract = _is_reliable_abstract
