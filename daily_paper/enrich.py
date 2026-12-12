"""
级联元数据补全模块。

从 fetch_papers.py 提取的独立 enrichment 逻辑，
按 Crossref -> OpenAlex -> Semantic Scholar -> publisher 顺序补全论文元数据。
"""

import concurrent.futures
import json
import logging
import re
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from daily_paper.http import (
    _strip_api_key_param,
    get_crossref_rate_limit_summary,
    get_thread_outbound_requests,
    get_user_agent,
    is_crossref_url,
    is_openalex_breaker_blocking,
    is_openalex_rate_limited,
    is_openalex_url,
    is_s2_rate_limited,
    is_s2_url,
    note_thread_outbound_request,
    record_openalex_skipped_call,
    record_s2_skipped_call,
    request_json as _http_request_json,
    reset_thread_outbound_requests,
    s2_request_json as _s2_request_json,
    wait_for_domain_slot,
)
from daily_paper.outbound import (
    _is_clash_fake_ip,
    safe_fetch_outbound_response,
    validate_and_resolve_public_url,
)
from daily_paper.sources.crossref_fetcher import (
    _date_from_crossref_parts_detailed,
    _date_from_crossref_parts_with_precision,
)
from daily_paper.merge import effective_arxiv_id, extract_valid_author_signatures, is_preprint_or_repo_doi
from daily_paper.text import clean_scientific_text, normalize_arxiv_id, normalize_doi, normalize_title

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
            note_thread_outbound_request(1)
            return _CASCADE_JSON_CACHE[cache_key]
    if openalex or is_crossref_url(url):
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
            note_thread_outbound_request(1)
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


def _cascade_s2_batch_post(ids: List[str], fields: str, timeout: int = 30) -> Optional[List[Optional[Dict]]]:
    """Semantic Scholar POST /graph/v1/paper/batch 请求（单批最多 500 个 DOI/ArXiv ID）。"""
    if not ids:
        return []
    data = _s2_request_json(
        "https://api.semanticscholar.org/graph/v1/paper/batch",
        method="POST",
        params={"fields": fields},
        json_body={"ids": ids},
        timeout=timeout,
        max_retries=1,
        retry_base_wait=8.0,
    )
    return data if isinstance(data, list) else None


def _norm_doi(doi: Any) -> str:
    """归一化 DOI：小写并剥离 https://doi.org/ 或 http://dx.doi.org/ 前缀。"""
    raw = str(doi or "").strip().lower()
    raw = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw)
    return raw.strip()


def _is_batchable_openalex_doi(norm_doi: str) -> bool:
    """判断归一化 DOI 是否可安全拼入 OpenAlex filter=doi:a|b|... 管道过滤表达式。"""
    return bool(norm_doi) and not any(ch in norm_doi for ch in ("|", ",", " ", "\t", "\r", "\n"))


def _norm_arxiv(arxiv_id: Any) -> str:
    """归一化 ArXiv ID：剥离 URL 前缀与 vN 版本号并转小写。"""
    return normalize_arxiv_id(arxiv_id).lower()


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
    """从 Crossref 工作记录提取日期（published-online > published-print > created）。"""
    published, _, _ = _date_from_crossref_parts_with_precision(item)
    return published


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
    text = clean_scientific_text(text)
    text = re.sub(r"^(?:(?:abstract|summary)\s*[:.\-—]\s*|:\s+)", "", text, flags=re.I).strip()
    return text


_BOILERPLATE_ABSTRACT_RE = re.compile(
    r"(?:"
    r"中国科技期刊国际传播和知识服务平台|"
    r"国际化数字出版传播和知识服务平台|"
    r"explore millions of resources from scholarly journals|"
    r"on the proquest platform|"
    r"worldwide independent organisation of engineers|"
    r"official website of the journal|"
    r"all rights reserved\.?\s*$|"
    r"^this book introduces\b|"
    r"^introduces the two most common numerical methods for heat transfer|"
    r"^dispersed multiphase flows are at the heart of many geophysical|"
    r"^computational fluid dynamics:\s+numerical methods and applications offers a comprehensive"
    r")",
    re.I,
)

_PARATEXT_CHAPTER_TITLES = {
    "preface",
    "preliminaries",
    "references",
    "index",
    "contents",
    "table of contents",
    "foreword",
    "acknowledgements",
    "acknowledgments",
    "editorial board",
    "copyright",
}


def _is_reliable_abstract(text: str) -> bool:
    """判断摘要是否可靠 — 兼容英文短摘要、数字/符号开头摘要与中文摘要，拦截搜索残片与平台通用简介"""
    text = _clean_abstract_markup(text)
    if not text:
        return False
    if text.startswith(("...", "…")) or text.endswith(("...", "…")):
        return False
    bad_prefixes = (
        "cookies", "enable javascript", "we use cookies",
        "this site", "this page", "access denied",
        "javascript is disabled", "please enable javascript",
    )
    if any(text.lower().startswith(p) for p in bad_prefixes):
        return False
    if _BOILERPLATE_ABSTRACT_RE.search(text):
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
    left = extract_valid_author_signatures({"authors": paper_authors})
    right = extract_valid_author_signatures({"authors": candidate_authors})
    if left and right:
        return any(a == b and (not i or not j or i == j) for a, i in left for b, j in right)
    sa = _author_surnames(paper_authors)
    sb = _author_surnames(candidate_authors)
    return not sa or not sb or bool(sa & sb)


def _compatible_enrichment(paper: Dict, *, doi="", arxiv_id="", authors=None, allow_twin=False) -> bool:
    """Reject contradictory identifiers before borrowing fields from a title match."""
    target_doi, found_doi = _norm_doi(paper.get("doi")), _norm_doi(doi)
    target_ax = effective_arxiv_id(paper) or _norm_arxiv(paper.get("arxiv_id"))
    found_ax = _norm_arxiv(arxiv_id) or effective_arxiv_id({"doi": found_doi})
    if target_ax and found_ax and target_ax != found_ax:
        return False
    same_ax = bool(target_ax and target_ax == found_ax)
    if target_doi and found_doi:
        if target_doi == found_doi:
            return True
        # Distinct publisher DOIs must remain independent. OpenAlex/DataCite
        # may provide the preprint twin of a journal work under a separate DOI.
        if is_preprint_or_repo_doi(target_doi) == is_preprint_or_repo_doi(found_doi):
            return False
        if not same_ax and not allow_twin:
            return False
    return same_ax or _authors_compatible_enrich(paper.get("authors"), authors)


def _has_reliable_abstract(paper: Dict) -> bool:
    raw = (paper.get("abstract") or "").strip()
    if not raw or paper.get("abstract_status") == "unreliable_google_scholar_snippet":
        return False
    if _BOILERPLATE_ABSTRACT_RE.search(raw):
        return False
    return True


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
    if paper.get("doi") and paper.get("citation_count") is None:
        return True
    return not _metadata_complete(paper) and (
        not _has_authors(paper)
        or not _has_reliable_abstract(paper)
        or not _has_complete_date(paper)
        or not paper.get("doi")
        or paper.get("citation_count") is None
        or not paper.get("venue")
    )


def _needs_semantic_scholar_enrichment(paper: Dict) -> bool:
    if (paper.get("doi") or paper.get("arxiv_id")) and paper.get("citation_count") is None:
        return True
    return not _metadata_complete(paper) and (
        not _has_authors(paper)
        or not _has_reliable_abstract(paper)
        or not paper.get("semantic_scholar_id")
        or paper.get("citation_count") is None
        or (not paper.get("doi") and not paper.get("arxiv_id"))
    )


def _needs_publisher_enrichment(paper: Dict) -> bool:
    return not _has_reliable_abstract(paper)


ENRICH_BACKOFF_SCHEDULE_DAYS = (1, 3, 7, 30)
MAX_ENRICH_ATTEMPTS = 5


def paper_needs_enrichment_work(paper: Dict) -> bool:
    """Return True if at least one enrichment task would actually inspect this paper."""
    if paper.get("identity_status") == "conflict" or not str(paper.get("title") or "").strip():
        return False
    return (
        _needs_crossref_enrichment(paper)
        or _needs_openalex_enrichment(paper)
        or _needs_semantic_scholar_enrichment(paper)
        or _needs_publisher_enrichment(paper)
        or not _has_reliable_abstract(paper)
        or not _has_authors(paper)
    )


def is_enrichment_due(paper: Dict, today_str: str, *, newly_gained_doi: bool = False) -> bool:
    """Evaluate 1 -> 3 -> 7 -> 30 day backoff (max 5 attempts) for incomplete historical records."""
    if not paper_needs_enrichment_work(paper):
        return False
    if newly_gained_doi:
        return True
    attempts = int(paper.get("enrich_attempts") or 0)
    if attempts <= 0:
        return True
    if attempts >= MAX_ENRICH_ATTEMPTS:
        return False
    last_str = str(paper.get("enrich_last_attempt") or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_str):
        return True
    try:
        today_dt = datetime.strptime(today_str, "%Y-%m-%d").date()
        last_dt = datetime.strptime(last_str, "%Y-%m-%d").date()
    except ValueError:
        return True
    wait_days = ENRICH_BACKOFF_SCHEDULE_DAYS[min(attempts - 1, len(ENRICH_BACKOFF_SCHEDULE_DAYS) - 1)]
    return (today_dt - last_dt).days >= wait_days


def inherit_missing_from_historical(candidate: Dict, historical: Dict) -> bool:
    """Fill ONLY missing fields on candidate from historical record without overwriting new non-empty data.

    Returns True if candidate newly gained a formal DOI absent on historical.
    """
    cand_doi = str(candidate.get("doi") or "").strip()
    hist_doi = str(historical.get("doi") or "").strip()
    newly_gained_doi = bool(cand_doi and not hist_doi)

    if historical.get("pending_identifiers"):
        candidate["pending_identifiers"] = sorted(set(candidate.get("pending_identifiers") or ())
                                                  | set(historical["pending_identifiers"]))
    if historical.get("identity_status") == "conflict":
        candidate["identity_status"] = "conflict"
        return newly_gained_doi

    if not _has_authors(candidate) and _has_authors(historical):
        candidate["authors"] = historical["authors"]
        for field in ("authors_source", "creator_role"):
            if historical.get(field):
                candidate[field] = historical[field]

    if not _has_reliable_abstract(candidate) and _has_reliable_abstract(historical):
        candidate["abstract"] = historical["abstract"]
        for k in ("abstract_status", "abstract_source"):
            if historical.get(k):
                candidate[k] = historical[k]

    for field in (
        "doi", "arxiv_id", "arxiv_url", "pdf_url", "preprint_pdf_url",
        "paper_url", "code_link", "semantic_scholar_id",
    ):
        if not str(candidate.get(field) or "").strip() and str(historical.get(field) or "").strip():
            candidate[field] = historical[field]

    if not str(candidate.get("venue") or "").strip() and str(historical.get("venue") or "").strip():
        candidate["venue"] = historical["venue"]
        candidate["conference"] = candidate.get("conference") or historical.get("conference") or historical["venue"]
        if historical.get("publication_type"):
            candidate["publication_type"] = historical["publication_type"]
        if historical.get("is_preprint") is False:
            candidate["is_preprint"] = False

    if _date_rank(historical) > _date_rank(candidate):
        candidate["published"] = historical["published"]
        candidate["date_source"] = historical.get("date_source") or "historical"
        candidate["date_status"] = historical.get("date_status") or (
            "reliable" if _has_complete_date(historical) else "approximate"
        )
        if historical.get("date_precision"):
            candidate["date_precision"] = historical["date_precision"]
        elif _has_complete_date(historical):
            candidate["date_precision"] = "day"
        if candidate.get("date_precision") == "day":
            candidate.pop("published_raw", None)
            candidate.pop("_date_precision", None)
        elif historical.get("published_raw"):
            candidate["published_raw"] = historical["published_raw"]

    c_cit = candidate.get("citation_count")
    h_cit = historical.get("citation_count")
    nums = [n for n in (c_cit, h_cit) if type(n) in (int, float) and n >= 0]
    if nums:
        if max(nums) != c_cit:
            candidate.pop("citation_source", None)
            if historical.get("citation_source"):
                candidate["citation_source"] = historical["citation_source"]
        candidate["citation_count"] = max(nums)

    h_seen = historical.get("first_seen")
    c_seen = candidate.get("first_seen")
    if isinstance(h_seen, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", h_seen):
        if isinstance(c_seen, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", c_seen):
            candidate["first_seen"] = min(h_seen, c_seen)
        else:
            candidate["first_seen"] = h_seen
    elif not (isinstance(c_seen, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", c_seen)):
        candidate.pop("first_seen", None)

    if int(historical.get("enrich_attempts") or 0) > int(candidate.get("enrich_attempts") or 0):
        candidate["enrich_attempts"] = int(historical["enrich_attempts"])
    if not candidate.get("enrich_last_attempt") and historical.get("enrich_last_attempt"):
        candidate["enrich_last_attempt"] = historical["enrich_last_attempt"]

    prev_ids = set(candidate.get("previous_ids") or []) | set(historical.get("previous_ids") or [])
    h_id = str(historical.get("id") or "").strip()
    c_id = str(candidate.get("id") or "").strip()
    if h_id and c_id and h_id != c_id:
        prev_ids.add(h_id)
    if prev_ids:
        candidate["previous_ids"] = sorted(prev_ids)

    return newly_gained_doi


# ═══════════════════════════════════════════════════════════
#  各数据源补全实现（单篇与批量共用同一套 patch 提取逻辑）
# ═══════════════════════════════════════════════════════════

S2_ENRICH_FIELDS = "paperId,title,authors,abstract,externalIds,publicationDate,citationCount,venue"


def _crossref_item_to_patch(paper: Dict, item: Dict) -> Dict:
    """将单条 Crossref work 记录转换为与 _merge_patch 兼容的 patch 字典。"""
    patch: Dict[str, Any] = {}
    if not isinstance(item, dict) or not item:
        return patch
    cr_authors = []
    for a in item.get("author") or []:
        if not isinstance(a, dict):
            continue
        nm = f"{a.get('given', '')} {a.get('family', '')}".strip() or str(a.get("name") or "").strip()
        if nm:
            cr_authors.append(nm)
    if not _compatible_enrichment(paper, doi=item.get("DOI"), authors=cr_authors):
        return {}
    if not _has_authors(paper) and cr_authors:
        patch["authors"] = ", ".join(cr_authors)
    if not paper.get("doi") and item.get("DOI"):
        patch["doi"] = _norm_doi(item["DOI"])
    date_val, date_prec, date_raw, date_status = _date_from_crossref_parts_detailed(item)
    if date_val:
        cand_date_meta = {
            "published": date_val,
            "date_precision": date_prec,
            "date_source": date_status.replace("metadata_", "crossref_") if date_status.startswith("metadata_") else "crossref",
            "date_status": date_status,
        }
        if date_prec in ("month", "year") and date_raw:
            cand_date_meta["published_raw"] = date_raw
        if _date_rank(cand_date_meta) > _date_rank(paper) or paper.get("published") in (None, "", "unknown"):
            patch.update(cand_date_meta)
    if not _has_reliable_abstract(paper):
        abstract = _clean_abstract_markup(item.get("abstract", ""))
        if _is_reliable_abstract(abstract):
            patch["abstract"] = abstract
            patch["abstract_status"] = "enriched"
            patch["abstract_source"] = "crossref"
    if not paper.get("venue"):
        container = item.get("container-title") or []
        if container:
            patch["venue"] = container[0].strip()
            patch["conference"] = paper.get("conference") or patch["venue"]
    if paper.get("citation_count") is None:
        count = item.get("is-referenced-by-count")
        if type(count) is int and count >= 0:
            patch["citation_count"] = count
    return patch


def _enrich_crossref_title_search(paper: Dict) -> Dict:
    """Crossref 仅标题检索回退（Stage 1 DOI 未命中或无 DOI 时使用）。"""
    if not re.search(r"[A-Za-z]", paper.get("title") or ""):
        return {}
    data = _cascade_request_json(
        "https://api.crossref.org/works",
        params={"query.title": paper.get("title", ""), "rows": 3},
    )
    if data:
        for item in ((data.get("message") or {}).get("items") or []):
            item_title = " ".join(item.get("title") or [])
            if _cascade_title_matches(paper.get("title", ""), item_title):
                patch = _crossref_item_to_patch(paper, item)
                if patch:
                    return patch
    return {}


def _enrich_from_crossref(paper: Dict) -> Dict:
    """从 Crossref 补全单篇论文的元数据，返回 patch dict 而不原地修改"""
    doi = _norm_doi(paper.get("doi"))
    if doi:
        data = _cascade_request_json(f"https://api.crossref.org/works/{quote(doi, safe='')}")
        if data and isinstance(data.get("message"), dict) and _norm_doi(data["message"].get("DOI")) == doi:
            return _crossref_item_to_patch(paper, data["message"])
    return _enrich_crossref_title_search(paper)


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


def _openalex_candidates_to_patch(paper: Dict, candidates: List[Dict], exact_doi: str = "") -> Dict:
    """从 OpenAlex 候选记录列表（精确 DOI 记录在前、同标题预印本孪生在后）提取补全 patch。"""
    patch: Dict[str, Any] = {}
    norm_exact_doi = _norm_doi(exact_doi)
    for idx, item in enumerate(candidates):
        if not isinstance(item, dict):
            continue
        is_exact_doi = (
            idx == 0
            and bool(norm_exact_doi)
            and _norm_doi(item.get("doi")) == norm_exact_doi
        )
        oa_authors = [
            (a.get("author") or {}).get("display_name", "")
            for a in (item.get("authorships") or [])
            if (a.get("author") or {}).get("display_name")
        ]
        ax_id = _extract_openalex_arxiv_id(item)
        if not is_exact_doi and not _cascade_title_matches(paper.get("title", ""), item.get("title", ""), threshold=0.90):
            continue
        if not _compatible_enrichment(
            {**paper, **patch}, doi=item.get("doi"), arxiv_id=ax_id, authors=oa_authors, allow_twin=True,
        ):
            continue
        if not _has_authors(paper) and not patch.get("authors") and oa_authors:
            patch["authors"] = ", ".join(oa_authors)

        if not paper.get("doi") and not patch.get("doi"):
            raw_doi = _norm_doi(item.get("doi"))
            if raw_doi and not raw_doi.startswith("10.48550/arxiv."):
                patch["doi"] = raw_doi

        if ax_id and not paper.get("arxiv_id") and not patch.get("arxiv_id"):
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
            if type(count) is int and count >= 0:
                patch["citation_count"] = count

    return patch


def _fetch_openalex_twin_candidates(paper: Dict, existing_authors: Any = None) -> List[Dict]:
    """OpenAlex 同标题预印本孪生检索（消耗 search 额度，仅在精确 DOI 未补齐摘要/作者或无 DOI 时调用）。"""
    if not re.search(r"[A-Za-z]", paper.get("title") or ""):
        return []
    if is_openalex_rate_limited():
        record_openalex_skipped_call(1)
        return []
    clean_q = re.sub(r"[:\"'()\[\]{}/\\]+", " ", paper.get("title") or "")
    clean_q = re.sub(r"\s+", " ", clean_q).strip()
    data = _cascade_request_json(
        "https://api.openalex.org/works",
        params={"search": clean_q, "per_page": 6},
    )
    matched: List[Dict] = []
    if isinstance(data, dict):
        ref_authors = paper.get("authors") or existing_authors
        for item in (data.get("results") or []):
            if _cascade_title_matches(paper.get("title", ""), item.get("title", ""), threshold=0.90):
                cand_authors = [
                    (a.get("author") or {}).get("display_name", "")
                    for a in (item.get("authorships") or [])
                    if (a.get("author") or {}).get("display_name")
                ]
                if _authors_compatible_enrich(ref_authors, cand_authors):
                    matched.append(item)
    return matched


def _enrich_openalex_title_search(paper: Dict) -> Dict:
    """OpenAlex 仅标题孪生检索（Stage 1 批量 DOI 已查过但仍缺摘要/作者时回退）。"""
    twins = _fetch_openalex_twin_candidates(paper)
    return _openalex_candidates_to_patch(paper, twins, exact_doi="")


def _enrich_from_openalex(paper: Dict) -> Dict:
    """从 OpenAlex 补全单篇论文的元数据（先精确查免费 DOI 单条接口，再同标题检索预印本孪生记录）"""
    doi = _norm_doi(paper.get("doi"))
    candidates: List[Dict] = []

    if doi:
        direct_url = f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='')}"
        if is_openalex_breaker_blocking(direct_url):
            record_openalex_skipped_call(1)
            return {}
        direct = _cascade_request_json(direct_url)
        if isinstance(direct, dict) and direct.get("id") and _norm_doi(direct.get("doi")) == doi:
            candidates.append(direct)
    elif is_openalex_rate_limited():
        record_openalex_skipped_call(1)
        return {}

    need_twin_search = (
        not candidates
        or (not _has_reliable_abstract(paper) and not candidates[0].get("abstract_inverted_index"))
        or (not _has_authors(paper) and not (candidates[0].get("authorships") or []))
    )
    if need_twin_search:
        first_authors = [
            (a.get("author") or {}).get("display_name", "")
            for a in ((candidates[0].get("authorships") or []) if candidates else [])
            if (a.get("author") or {}).get("display_name")
        ]
        candidates.extend(_fetch_openalex_twin_candidates(paper, existing_authors=", ".join(first_authors)))

    return _openalex_candidates_to_patch(paper, candidates, exact_doi=doi)


def _s2_batch_by_identifier(items: List[Dict]) -> Dict[str, Dict]:
    """Keep unambiguous external IDs only. Neither order nor batch size proves identity."""
    resolved = {}
    conflicts = set()
    for item in items:
        if not isinstance(item, dict) or not item.get("paperId"):
            continue
        ext = item.get("externalIds")
        if not isinstance(ext, dict):
            continue
        for field, normalize in (("DOI", _norm_doi), ("ArXiv", _norm_arxiv)):
            raw = ext.get(field)
            value = normalize(raw) if isinstance(raw, str) else ""
            if not value:
                continue
            qid = f"{field}:{value}"
            if qid in resolved and resolved[qid] != item:
                conflicts.add(qid)
            else:
                resolved[qid] = item
    return {qid: item for qid, item in resolved.items() if qid not in conflicts}


def _s2_items_to_patch(paper: Dict, items: List[Dict]) -> Tuple[Dict, bool]:
    """将 Semantic Scholar 候选列表转换为 (patch, matched_title)。"""
    patch: Dict[str, Any] = {}
    matched = False
    for item in items:
        if not isinstance(item, dict) or not item:
            continue
        if not _cascade_title_matches(paper.get("title", ""), item.get("title", ""), threshold=0.90):
            continue
        ss_authors = [a["name"].strip() for a in (item.get("authors") or [])
                      if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()]
        ext = item.get("externalIds", {})
        if not isinstance(ext, dict) or not _compatible_enrichment(
            paper, doi=ext.get("DOI"), arxiv_id=ext.get("ArXiv"), authors=ss_authors,
        ):
            continue
        # A title alone is not evidence that an S2 ID or count belongs to this DOI.
        target_doi = _norm_doi(paper.get("doi"))
        target_ax = effective_arxiv_id(paper)
        if (target_doi or target_ax) and not (
            (target_doi and target_doi == _norm_doi(ext.get("DOI")))
            or (target_ax and target_ax == _norm_arxiv(ext.get("ArXiv")))
        ):
            continue
        matched = True
        if not _has_authors(paper) and ss_authors:
            patch["authors"] = ", ".join(ss_authors)
        if not paper.get("doi") and ext.get("DOI"):
            patch["doi"] = _norm_doi(ext["DOI"])
        if not paper.get("arxiv_id") and ext.get("ArXiv"):
            ax = _norm_arxiv(ext["ArXiv"])
            patch["arxiv_id"] = ax
            patch["arxiv_url"] = f"https://arxiv.org/abs/{ax}"
            patch["preprint_pdf_url"] = f"https://arxiv.org/pdf/{ax}"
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
            if type(count) is int and count >= 0:
                patch["citation_count"] = count
        if not paper.get("semantic_scholar_id") and item.get("paperId"):
            patch["semantic_scholar_id"] = item["paperId"]
        break
    return patch, matched


def _enrich_s2_title_search(paper: Dict) -> Dict:
    """Semantic Scholar 仅标题检索回退。"""
    if not re.search(r"[A-Za-z]", paper.get("title") or ""):
        return {}
    if is_s2_rate_limited():
        record_s2_skipped_call(1)
        return {}
    data = _cascade_request_json(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params={"query": paper.get("title", ""), "fields": S2_ENRICH_FIELDS, "limit": 3},
    )
    items = (data.get("data") or []) if isinstance(data, dict) else []
    patch, _ = _s2_items_to_patch(paper, items)
    return patch


def _enrich_from_semantic_scholar(paper: Dict) -> Dict:
    """从 Semantic Scholar 补全单篇论文的元数据，优先使用 DOI/ArXiv 直查"""
    if is_s2_rate_limited():
        record_s2_skipped_call(1)
        return {}
    items: List[Dict] = []
    doi = _norm_doi(paper.get("doi"))
    arxiv_id = _norm_arxiv(paper.get("arxiv_id"))
    if doi:
        direct = _cascade_request_json(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='')}",
            params={"fields": S2_ENRICH_FIELDS},
        )
        if isinstance(direct, dict) and direct.get("paperId"):
            items.append(direct)
    elif arxiv_id:
        direct = _cascade_request_json(
            f"https://api.semanticscholar.org/graph/v1/paper/ArXiv:{quote(arxiv_id, safe='')}",
            params={"fields": S2_ENRICH_FIELDS},
        )
        if isinstance(direct, dict) and direct.get("paperId"):
            items.append(direct)

    if not items and re.search(r"[A-Za-z]", paper.get("title") or ""):
        if is_s2_rate_limited():
            record_s2_skipped_call(1)
            return {}
        data = _cascade_request_json(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={"query": paper.get("title", ""), "fields": S2_ENRICH_FIELDS, "limit": 3},
        )
        if isinstance(data, dict):
            items.extend(data.get("data") or [])

    patch, _ = _s2_items_to_patch(paper, items)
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
        dc_doi = _norm_doi(attrs.get("doi") or item.get("id"))
        if not _compatible_enrichment(paper, doi=dc_doi, authors=creators, allow_twin=True):
            continue
        patch = {}
        if not _has_authors(paper) and creators:
            patch["authors"] = ", ".join(creators)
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
    arxiv_id = effective_arxiv_id(paper) or _norm_arxiv(paper.get("arxiv_id"))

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
        note_thread_outbound_request(1)
        resp = requests.get("https://export.arxiv.org/api/query", params=params, timeout=20, headers={"User-Agent": get_user_agent()})
        if resp.status_code != 200:
            return {}
        soup = BeautifulSoup(resp.text, "xml")
        for entry in soup.find_all("entry"):
            id_text = entry.find("id").get_text(strip=True) if entry.find("id") else ""
            match = re.fullmatch(r"https?://(?:www\.)?arxiv\.org/abs/(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?", id_text, re.I)
            if not match:
                continue
            found_ax = match.group(1).lower()
            if arxiv_id and found_ax != arxiv_id:
                continue
            e_title = re.sub(r"\s+", " ", (entry.find("title").get_text(" ") if entry.find("title") else "")).strip()
            if not arxiv_id and not _cascade_title_matches(paper.get("title", ""), e_title, threshold=0.90):
                continue
            e_authors = [
                re.sub(r"\s+", " ", n.get_text(" ")).strip()
                for n in entry.find_all("name")
                if n.get_text(strip=True)
            ]
            found_doi = entry.find("doi").get_text(strip=True) if entry.find("doi") else ""
            if not _compatible_enrichment(paper, doi=found_doi, arxiv_id=found_ax, authors=e_authors):
                continue
            patch = {}
            if not _has_authors(paper) and e_authors:
                patch["authors"] = ", ".join(e_authors)
            e_abs = _clean_abstract_markup(entry.find("summary").get_text(" ") if entry.find("summary") else "")
            if not _has_reliable_abstract(paper) and _is_reliable_abstract(e_abs):
                patch["abstract"] = e_abs
                patch["abstract_status"] = "enriched"
                patch["abstract_source"] = "arxiv"
            if found_ax and not paper.get("arxiv_id"):
                patch["arxiv_id"] = found_ax
                patch["arxiv_url"] = f"https://arxiv.org/abs/{found_ax}"
                patch["preprint_pdf_url"] = f"https://arxiv.org/pdf/{found_ax}"
            if patch:
                return patch
    except Exception:
        pass
    return {}


_MAX_PUBLISHER_HTML_BYTES = 2 * 1024 * 1024
_MAX_PUBLISHER_REDIRECTS = 5
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa", ".corp")


def _validate_outbound_public_url(url: str) -> str:
    """校验自动补全出站 URL（复用统一受控出站校验器并兼容单测覆盖 socket.getaddrinfo）。"""
    raw, _, _, _ = validate_and_resolve_public_url(url, getaddrinfo_fn=socket.getaddrinfo)
    return raw


def _safe_fetch_publisher_html(
    url: str,
    timeout: float = 15.0,
    max_redirects: int = _MAX_PUBLISHER_REDIRECTS,
    max_bytes: int = _MAX_PUBLISHER_HTML_BYTES,
) -> Optional[str]:
    """逐跳校验重定向目的地、钉住 DNS 解析 IP 并限制响应类型与最大字节数的安全 HTML 读取器。"""
    fetched = safe_fetch_outbound_response(
        url,
        max_bytes=max_bytes,
        timeout=timeout,
        max_redirects=max_redirects,
        allowed_content_types=("text/html", "application/xhtml+xml", "text/xml", "application/xml"),
        require_pdf_magic=False,
        headers={"User-Agent": get_user_agent()},
        http_get=requests.get,
        getaddrinfo_fn=socket.getaddrinfo,
        before_request=lambda: note_thread_outbound_request(1),
    )
    if fetched is None:
        return None
    raw_bytes, enc, _ = fetched
    try:
        return raw_bytes.decode(enc or "utf-8", errors="replace")
    except LookupError:
        return raw_bytes.decode("utf-8", errors="replace")


def _page_matches_paper_identity(soup: BeautifulSoup, paper: Dict) -> Tuple[bool, bool]:
    """核对 HTML 页面元数据是否真实对应目标论文，返回 (has_doi_conflict, verified_article_match)。"""
    from difflib import SequenceMatcher

    target_doi = normalize_doi(paper.get("doi") or "")
    target_title = normalize_title(paper.get("title") or "")

    page_dois = set()
    for m in soup.find_all("meta", attrs={"name": re.compile(r"^(?:citation_doi|prism\.doi|dc\.identifier|bepress_citation_doi)$", re.I)}):
        val = normalize_doi(m.get("content") or "")
        if val.startswith("10."):
            page_dois.add(val)

    has_doi_conflict = bool(target_doi and page_dois and target_doi not in page_dois)
    if has_doi_conflict:
        return True, False

    page_titles = []
    for m in soup.find_all("meta", attrs={"name": re.compile(r"^(?:citation_title|dc\.title)$", re.I)}):
        nt = normalize_title(m.get("content") or "")
        if nt:
            page_titles.append(nt)
    for m in soup.find_all("meta", attrs={"property": re.compile(r"^og:title$", re.I)}):
        nt = normalize_title(m.get("content") or "")
        if nt:
            page_titles.append(nt)
    h1 = soup.find("h1")
    if h1:
        nt = normalize_title(h1.get_text(" ", strip=True))
        if nt:
            page_titles.append(nt)

    title_matched = False
    if target_title and len(target_title) >= 8:
        for pt in page_titles:
            if pt == target_title:
                title_matched = True
                break
            if len(target_title) >= 18 and (target_title in pt or (len(pt) >= 18 and pt in target_title)):
                title_matched = True
                break
            if SequenceMatcher(None, target_title, pt).ratio() >= 0.80:
                title_matched = True
                break

    # 对丛书/章节类 DOI（如 10.1017/978...001），即使 DOI 命中也要求页面标题与章节名吻合，防止整书简介灌入各章
    is_book_chapter_doi = bool(re.search(r"978[-0-9]{8,}", target_doi) or re.search(r"\.(?:ch\d+|\d{3})$", target_doi))
    if is_book_chapter_doi:
        return False, title_matched

    doi_matched = bool(target_doi and target_doi in page_dois)
    return False, (doi_matched or title_matched)


def _enrich_from_publisher(paper: Dict) -> Dict:
    """从出版商网页 meta 标签补全摘要与作者，带出站安全边界与目标论文身份强校验"""
    if _has_reliable_abstract(paper) and _has_authors(paper):
        return {}
    url = paper.get("paper_url") or paper.get("arxiv_url") or ""
    if not url:
        return {}
    patch = {}
    try:
        html_text = _safe_fetch_publisher_html(url)
        if not html_text:
            return {}
        soup = BeautifulSoup(html_text, "lxml")
        has_doi_conflict, verified_article_match = _page_matches_paper_identity(soup, paper)
        if has_doi_conflict:
            return {}

        if not _has_authors(paper):
            meta_authors = [
                re.sub(r"\s+", " ", m.get("content", "")).strip()
                for m in soup.find_all("meta", attrs={"name": re.compile(r"^(?:citation_author|dc\.creator)$", re.I)})
                if m.get("content") and m.get("content").strip()
            ]
            if meta_authors and (verified_article_match or not paper.get("title")):
                patch["authors"] = ", ".join(meta_authors)

        if not _has_reliable_abstract(paper):
            norm_t = normalize_title(paper.get("title") or "")
            is_paratext = norm_t in _PARATEXT_CHAPTER_TITLES
            # 第一优先级：学术文章专用摘要标签
            for tag_name in ("citation_abstract", "dcterms.abstract"):
                tag = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(tag_name)}$", re.I)}) or soup.find(
                    "meta", attrs={"property": re.compile(f"^{re.escape(tag_name)}$", re.I)}
                )
                if tag and tag.get("content") and not is_paratext:
                    abstract = _clean_abstract_markup(tag["content"])
                    if _is_reliable_abstract(abstract):
                        patch["abstract"] = abstract
                        patch["abstract_status"] = "enriched"
                        patch["abstract_source"] = "publisher_meta"
                        break
            # 第二优先级：通用网页描述（仅当页面通过了目标论文 DOI/标题身份强核验且非前言/索引章节时才允许采纳）
            if "abstract" not in patch and verified_article_match and not is_paratext:
                for tag_name in ("dc.description", "description", "og:description"):
                    tag = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(tag_name)}$", re.I)}) or soup.find(
                        "meta", attrs={"property": re.compile(f"^{re.escape(tag_name)}$", re.I)}
                    )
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


def _safe_enrich_with_calls(func, paper: Dict) -> Tuple[Dict, int]:
    """Run one enrichment function under semaphore and return (patch, outbound_http_calls)."""
    with _API_SEMAPHORE:
        reset_thread_outbound_requests()
        try:
            patch = func(paper)
            return patch, get_thread_outbound_requests()
        except Exception:
            logger.warning(
                "级联补全子任务异常: func=%s paper=%s",
                getattr(func, "__name__", func),
                paper.get("title", "")[:80],
                exc_info=True,
            )
            return {}, get_thread_outbound_requests()


def _safe_enrich_from(func, paper: Dict) -> Dict:
    """在信号量保护下执行单个补全函数，异常时记录日志不传播，返回 patch dict"""
    patch, _ = _safe_enrich_with_calls(func, paper)
    return patch


# date_status / date_precision 复合优先级
_DATE_PREC_PRIORITY = {"day": 3, "month": 2, "year": 1, "unknown": 0}
_DATE_STATUS_PRIORITY = {"reliable": 3, "approximate": 2, "year_only": 1, "unreliable": 0}
_DATE_FIELDS = {"published", "date_source", "date_status", "date_precision", "published_raw"}
_EMPTY = (None, "", [], {})


def _date_rank(rec: Dict) -> Tuple[int, int]:
    prec = str(rec.get("date_precision") or rec.get("_date_precision") or "").strip().lower()
    st = str(rec.get("date_status") or "").strip().lower()
    pub = str(rec.get("published") or "").strip()
    if st in ("metadata_created", "metadata_deposited"):
        return 0, 0
    if not prec:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub) and st != "year_only":
            prec = "day"
        elif re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", pub):
            prec = "month"
        elif re.fullmatch(r"\d{4}", pub) or st == "year_only":
            prec = "year"
        else:
            prec = "unknown"
    return _DATE_PREC_PRIORITY.get(prec, 0), _DATE_STATUS_PRIORITY.get(st, 0)


def _merge_patch(paper: Dict, patch: Dict) -> None:
    """将单个 patch 合并到 paper，保证已有字段不被低优先级数据覆盖。

    规则：
    - paper 中已空的字段：直接从 patch 填充
    - paper 中已有值的非日期字段：不覆盖
    - 日期组字段（published/date_source/date_status/date_precision/published_raw）：
      成组比较 (date_precision, date_status)，仅高优先级允许原子替换整组日期字段。
    """
    # Text and provenance must move together. A stale snippet flag would hide
    # a successfully recovered abstract on the website and in exports.
    if _has_reliable_abstract(patch) and not _has_reliable_abstract(paper):
        paper["abstract"] = patch["abstract"]
        for key in ("abstract_status", "abstract_source"):
            if patch.get(key):
                paper[key] = patch[key]
            else:
                paper.pop(key, None)

    date_upgrade = False
    if patch.get("published"):
        date_upgrade = (
            _date_rank(patch) > _date_rank(paper)
            or paper.get("published") in (None, "", "unknown")
        )

    for k, v in patch.items():
        if k in _DATE_FIELDS or k in ("abstract", "abstract_source", "abstract_status"):
            continue
        if v in _EMPTY:
            continue
        existing = paper.get(k)
        if existing not in _EMPTY:
            continue
        paper[k] = v

    if date_upgrade:
        for df in ("published", "date_source", "date_status", "date_precision"):
            if patch.get(df) not in _EMPTY:
                paper[df] = patch[df]
        if patch.get("date_precision") == "day":
            paper.pop("published_raw", None)
            paper.pop("_date_precision", None)
        elif patch.get("published_raw") not in _EMPTY:
            paper["published_raw"] = patch["published_raw"]


ENRICH_PROVIDER_ORDER = (
    "Crossref-DOI",
    "Crossref-Search",
    "OpenAlex-Batch",
    "OpenAlex-Search",
    "S2-Batch",
    "S2-Search",
    "Publisher",
    "DataCite",
    "ArXiv",
)


def _paper_enrich_snapshot(paper: Dict) -> str:
    return json.dumps(
        {
            "authors": _has_authors(paper),
            "doi": paper.get("doi"),
            "arxiv_id": paper.get("arxiv_id"),
            "abstract": _has_reliable_abstract(paper),
            "date_status": paper.get("date_status"),
            "venue": paper.get("venue"),
            "citation_count": paper.get("citation_count"),
            "semantic_scholar_id": paper.get("semantic_scholar_id"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def cascade_enrich_papers(
    papers: List[Dict],
    config: Dict,
    delay: float = 0.15,
    max_workers: int = 4,
    *,
    today_str: Optional[str] = None,
    wall_clock_limit_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """按源批量 + 按需单篇兜底的级联元数据补全（含总墙钟上限与分项统计）。

    流程：
    1. Stage 1（批量 / DOI 直查）：
       - Crossref-DOI：先探测 1 条读取 X-Rate-Limit-Limit / Interval 响应头，再按自适应并发度查询；
       - OpenAlex-Batch：使用 filter=doi:d1|d2|...（默认 50 条/批，单批 1 credit）批量查询；
       - S2-Batch：使用 POST /graph/v1/paper/batch（最多 500 条/批）批量查询 DOI / ArXiv ID；
       - 按 Crossref -> OpenAlex -> Semantic Scholar 固定优先级调用 _merge_patch 合并。
    2. Stage 2（逐篇回退，受总墙钟上限保护，默认 300s）：
       - 仅对 Stage 1 后仍缺失关键字段的论文执行标题检索、出版商 meta 页面、DataCite 与 arXiv API；
       - 达到总墙钟上限后停止处理剩余论文，且超时未完成处理的论文**不累加 enrich_attempts**，留待下一轮。
    """
    t_start = time.monotonic()
    beijing_tz = timezone(timedelta(hours=8))
    today_bj = today_str or datetime.now(beijing_tz).strftime("%Y-%m-%d")

    cfg = config if isinstance(config, dict) else {}
    enr_cfg = cfg.get("enrich") if isinstance(cfg.get("enrich"), dict) else {}
    raw_wall_limit = (
        wall_clock_limit_seconds
        if wall_clock_limit_seconds is not None
        else enr_cfg.get("wall_clock_limit_seconds", 300.0)
    )
    wall_limit = max(0.001, float(raw_wall_limit))
    deadline = t_start + wall_limit

    oa_src_cfg = (cfg.get("sources") or {}).get("openalex") or {}
    oa_batch_size = max(1, min(100, int(oa_src_cfg.get("enrich_doi_batch_size", 50))))
    s2_src_cfg = (cfg.get("sources") or {}).get("semantic_scholar") or {}
    s2_batch_size = max(1, min(500, int(s2_src_cfg.get("enrich_batch_size", 500))))

    provider_stats: Dict[str, Dict[str, Any]] = {
        name: {"candidates": 0, "requests": 0, "hits": 0, "elapsed_s": 0.0}
        for name in ENRICH_PROVIDER_ORDER
    }

    enriched_count = 0
    attempted_count = 0
    breaker_skipped_count = 0
    pre_skipped_count = 0
    total = len(papers)

    active_indices: List[int] = []
    before_snapshots: Dict[int, str] = {}
    outbound_by_idx: Dict[int, int] = {}

    for i, paper in enumerate(papers):
        if paper.get("_skip_enrichment") or not paper_needs_enrichment_work(paper):
            pre_skipped_count += 1
            continue
        active_indices.append(i)
        before_snapshots[i] = _paper_enrich_snapshot(paper)
        outbound_by_idx[i] = 0

    if not active_indices:
        return {
            "total": total,
            "pre_skipped": pre_skipped_count,
            "attempted": 0,
            "breaker_skipped": 0,
            "deadline_skipped": 0,
            "enriched_updated": 0,
            "wall_clock_limit_s": wall_limit,
            "elapsed_s": round(time.monotonic() - t_start, 2),
            "crossref_rate_limit": get_crossref_rate_limit_summary(),
            "providers": provider_stats,
        }

    deadline_skipped_idxs: set = set()

    cr_patches: Dict[int, Dict] = {}
    cr_queried_idxs: set = set()
    cr_found_idxs: set = set()

    oa_patches: Dict[int, Dict] = {}
    oa_queried_idxs: set = set()
    oa_direct_item_by_idx: Dict[int, Optional[Dict]] = {}

    s2_patches: Dict[int, Dict] = {}
    s2_queried_idxs: set = set()
    s2_matched_idxs: set = set()

    # ── Stage 1A: Crossref-DOI（响应头自适应并发与间隔） ──
    cr_doi_map: Dict[str, List[int]] = {}
    for idx in active_indices:
        ndoi = _norm_doi(papers[idx].get("doi"))
        if ndoi and _needs_crossref_enrichment(papers[idx]):
            cr_doi_map.setdefault(ndoi, []).append(idx)

    if cr_doi_map:
        t_cr0 = time.monotonic()
        unique_cr_dois = list(cr_doi_map.keys())

        def _fetch_cr_doi(ndoi: str) -> Tuple[str, Optional[Dict], int]:
            if time.monotonic() > deadline:
                return ndoi, None, -1
            with _API_SEMAPHORE:
                reset_thread_outbound_requests()
                try:
                    data = _cascade_request_json(f"https://api.crossref.org/works/{quote(ndoi, safe='')}")
                except Exception:
                    logger.warning("Crossref DOI 查询异常: doi=%s", ndoi, exc_info=True)
                    return ndoi, None, get_thread_outbound_requests()
                calls = get_thread_outbound_requests()
                msg = data.get("message") if isinstance(data, dict) and isinstance(data.get("message"), dict) else None
                return ndoi, msg, calls

        cr_results: List[Tuple[str, Optional[Dict], int]] = [_fetch_cr_doi(unique_cr_dois[0])]
        if len(unique_cr_dois) > 1:
            if time.monotonic() > deadline:
                for rem_doi in unique_cr_dois[1:]:
                    cr_results.append((rem_doi, None, -1))
            else:
                rec_workers = int(get_crossref_rate_limit_summary().get("recommended_concurrency", 2))
                cr_workers = max(1, min(rec_workers, max(1, max_workers), len(unique_cr_dois) - 1))
                with concurrent.futures.ThreadPoolExecutor(max_workers=cr_workers) as executor:
                    futures = [executor.submit(_fetch_cr_doi, nd) for nd in unique_cr_dois[1:]]
                    for fut in futures:
                        cr_results.append(fut.result())

        for ndoi, msg, calls in cr_results:
            if calls < 0:
                deadline_skipped_idxs.update(cr_doi_map[ndoi])
                continue
            provider_stats["Crossref-DOI"]["requests"] += calls
            for idx in cr_doi_map[ndoi]:
                provider_stats["Crossref-DOI"]["candidates"] += 1
                cr_queried_idxs.add(idx)
                outbound_by_idx[idx] += calls
                if msg and _norm_doi(msg.get("DOI")) == ndoi:
                    cr_found_idxs.add(idx)
                    p_dict = _crossref_item_to_patch(papers[idx], msg)
                    if p_dict:
                        cr_patches[idx] = p_dict
                        provider_stats["Crossref-DOI"]["hits"] += 1
        provider_stats["Crossref-DOI"]["elapsed_s"] = round(time.monotonic() - t_cr0, 2)

    # ── Stage 1B: OpenAlex-Batch（filter=doi:d1|d2|...，单次默认 50 条） ──
    oa_doi_map: Dict[str, List[int]] = {}
    for idx in active_indices:
        ndoi = _norm_doi(papers[idx].get("doi"))
        if _is_batchable_openalex_doi(ndoi) and _needs_openalex_enrichment(papers[idx]):
            oa_doi_map.setdefault(ndoi, []).append(idx)

    if oa_doi_map:
        t_oa0 = time.monotonic()
        unique_oa_dois = list(oa_doi_map.keys())
        for start in range(0, len(unique_oa_dois), oa_batch_size):
            chunk = unique_oa_dois[start : start + oa_batch_size]
            if time.monotonic() > deadline:
                for ndoi in chunk:
                    deadline_skipped_idxs.update(oa_doi_map[ndoi])
                continue
            if is_openalex_rate_limited():
                record_openalex_skipped_call(1)
                break
            reset_thread_outbound_requests()
            data = _cascade_request_json(
                "https://api.openalex.org/works",
                params={
                    "filter": "doi:" + "|".join(chunk),
                    "per_page": min(200, max(len(chunk) * 2, 50)),
                },
            )
            calls = get_thread_outbound_requests()
            provider_stats["OpenAlex-Batch"]["requests"] += calls
            if isinstance(data, dict) and isinstance(data.get("results"), list):
                oa_by_doi: Dict[str, Dict] = {}
                for item in data["results"]:
                    if not isinstance(item, dict):
                        continue
                    item_doi = _norm_doi(item.get("doi"))
                    if not item_doi:
                        continue
                    prev = oa_by_doi.get(item_doi)
                    if prev is None or (
                        not prev.get("abstract_inverted_index") and item.get("abstract_inverted_index")
                    ):
                        oa_by_doi[item_doi] = item
                for ndoi in chunk:
                    matched_item = oa_by_doi.get(ndoi)
                    for idx in oa_doi_map[ndoi]:
                        provider_stats["OpenAlex-Batch"]["candidates"] += 1
                        oa_queried_idxs.add(idx)
                        oa_direct_item_by_idx[idx] = matched_item
                        outbound_by_idx[idx] += max(calls, 1)
                        if matched_item is not None:
                            p_dict = _openalex_candidates_to_patch(papers[idx], [matched_item], exact_doi=ndoi)
                            if p_dict:
                                oa_patches[idx] = p_dict
                                provider_stats["OpenAlex-Batch"]["hits"] += 1
            elif calls > 0:
                for ndoi in chunk:
                    for idx in oa_doi_map[ndoi]:
                        provider_stats["OpenAlex-Batch"]["candidates"] += 1
                        outbound_by_idx[idx] += calls
        provider_stats["OpenAlex-Batch"]["elapsed_s"] = round(time.monotonic() - t_oa0, 2)

    # ── Stage 1C: S2-Batch（POST /graph/v1/paper/batch，单次最多 500 条） ──
    s2_qid_map: Dict[str, List[int]] = {}
    for idx in active_indices:
        if not _needs_semantic_scholar_enrichment(papers[idx]):
            continue
        ndoi = _norm_doi(papers[idx].get("doi"))
        narx = _norm_arxiv(papers[idx].get("arxiv_id"))
        if ndoi:
            s2_qid_map.setdefault(f"DOI:{ndoi}", []).append(idx)
        elif narx:
            s2_qid_map.setdefault(f"ArXiv:{narx}", []).append(idx)

    if s2_qid_map:
        t_s20 = time.monotonic()
        unique_qids = list(s2_qid_map.keys())
        for start in range(0, len(unique_qids), s2_batch_size):
            chunk = unique_qids[start : start + s2_batch_size]
            if time.monotonic() > deadline:
                for qid in chunk:
                    deadline_skipped_idxs.update(s2_qid_map[qid])
                continue
            if is_s2_rate_limited():
                record_s2_skipped_call(1)
                break
            reset_thread_outbound_requests()
            batch_items = _cascade_s2_batch_post(chunk, S2_ENRICH_FIELDS)
            calls = get_thread_outbound_requests()
            provider_stats["S2-Batch"]["requests"] += calls
            if isinstance(batch_items, list):
                item_by_qid = _s2_batch_by_identifier(batch_items)
                for qid in chunk:
                    matched_item = item_by_qid.get(qid)
                    for idx in s2_qid_map[qid]:
                        provider_stats["S2-Batch"]["candidates"] += 1
                        s2_queried_idxs.add(idx)
                        outbound_by_idx[idx] += max(calls, 1)
                        if matched_item is not None:
                            p_dict, matched_title = _s2_items_to_patch(papers[idx], [matched_item])
                            if matched_title:
                                s2_matched_idxs.add(idx)
                            if p_dict:
                                s2_patches[idx] = p_dict
                                provider_stats["S2-Batch"]["hits"] += 1
            elif calls > 0:
                for qid in chunk:
                    for idx in s2_qid_map[qid]:
                        provider_stats["S2-Batch"]["candidates"] += 1
                        outbound_by_idx[idx] += calls
        provider_stats["S2-Batch"]["elapsed_s"] = round(time.monotonic() - t_s20, 2)

    # ── Stage 1D: 按固定优先级合并批量补丁（Crossref -> OpenAlex -> Semantic Scholar） ──
    for idx in active_indices:
        paper = papers[idx]
        if idx in cr_patches:
            _merge_patch(paper, cr_patches[idx])
        if idx in oa_patches:
            _merge_patch(paper, oa_patches[idx])
        if idx in s2_patches:
            _merge_patch(paper, s2_patches[idx])

    # ── Stage 2: 逐篇兜底（仅处理仍缺关键字段的论文，受总墙钟上限保护） ──
    stage2_processed = 0
    for idx in active_indices:
        paper = papers[idx]
        has_latin_title = bool(re.search(r"[A-Za-z]", paper.get("title") or ""))

        cr_fn = None
        if idx not in cr_found_idxs and _needs_crossref_enrichment(paper):
            if idx not in cr_queried_idxs:
                cr_fn = _enrich_from_crossref
            elif has_latin_title:
                cr_fn = _enrich_crossref_title_search

        oa_fn = None
        if _needs_openalex_enrichment(paper):
            if idx not in oa_queried_idxs:
                oa_fn = _enrich_from_openalex
            else:
                oa_direct = oa_direct_item_by_idx.get(idx)
                need_twin = (
                    oa_direct is None
                    or not _has_reliable_abstract(paper)
                    or not _has_authors(paper)
                )
                if need_twin and has_latin_title:
                    oa_fn = _enrich_openalex_title_search

        s2_fn = None
        if _needs_semantic_scholar_enrichment(paper):
            if idx not in s2_queried_idxs:
                s2_fn = _enrich_from_semantic_scholar
            elif idx not in s2_matched_idxs and has_latin_title:
                s2_fn = _enrich_s2_title_search

        pub_fn = _enrich_from_publisher if _needs_publisher_enrichment(paper) else None
        need_dc_or_ax = not _has_reliable_abstract(paper) or not _has_authors(paper)

        if not (cr_fn or oa_fn or s2_fn or pub_fn or need_dc_or_ax):
            continue

        if time.monotonic() > deadline:
            deadline_skipped_idxs.add(idx)
            continue

        stage2_calls_for_paper = 0
        fallback_tasks: List[Tuple[str, Any]] = []
        if cr_fn is not None:
            fallback_tasks.append(("Crossref-Search", cr_fn))
        if oa_fn is not None:
            fallback_tasks.append(("OpenAlex-Search", oa_fn))
        if s2_fn is not None:
            fallback_tasks.append(("S2-Search", s2_fn))
        if pub_fn is not None:
            fallback_tasks.append(("Publisher", pub_fn))

        for pname, func in fallback_tasks:
            if time.monotonic() > deadline:
                deadline_skipped_idxs.add(idx)
                break
            t_p0 = time.monotonic()
            p_dict, n_calls = _safe_enrich_with_calls(func, paper)
            provider_stats[pname]["elapsed_s"] = round(
                provider_stats[pname]["elapsed_s"] + (time.monotonic() - t_p0), 2
            )
            provider_stats[pname]["candidates"] += 1
            provider_stats[pname]["requests"] += n_calls
            outbound_by_idx[idx] += n_calls
            stage2_calls_for_paper += n_calls
            if p_dict:
                provider_stats[pname]["hits"] += 1
                _merge_patch(paper, p_dict)

        if idx in deadline_skipped_idxs:
            continue

        if not _has_reliable_abstract(paper) or not _has_authors(paper):
            if time.monotonic() > deadline:
                deadline_skipped_idxs.add(idx)
                continue
            t_dc0 = time.monotonic()
            dc_patch, dc_calls = _safe_enrich_with_calls(_enrich_from_datacite, paper)
            provider_stats["DataCite"]["elapsed_s"] = round(
                provider_stats["DataCite"]["elapsed_s"] + (time.monotonic() - t_dc0), 2
            )
            provider_stats["DataCite"]["candidates"] += 1
            provider_stats["DataCite"]["requests"] += dc_calls
            outbound_by_idx[idx] += dc_calls
            stage2_calls_for_paper += dc_calls
            if dc_patch:
                provider_stats["DataCite"]["hits"] += 1
                _merge_patch(paper, dc_patch)

        if not _has_reliable_abstract(paper) or not _has_authors(paper):
            if time.monotonic() > deadline:
                deadline_skipped_idxs.add(idx)
                continue
            t_ax0 = time.monotonic()
            ax_patch, ax_calls = _safe_enrich_with_calls(_enrich_from_arxiv, paper)
            provider_stats["ArXiv"]["elapsed_s"] = round(
                provider_stats["ArXiv"]["elapsed_s"] + (time.monotonic() - t_ax0), 2
            )
            provider_stats["ArXiv"]["candidates"] += 1
            provider_stats["ArXiv"]["requests"] += ax_calls
            outbound_by_idx[idx] += ax_calls
            stage2_calls_for_paper += ax_calls
            if ax_patch:
                provider_stats["ArXiv"]["hits"] += 1
                _merge_patch(paper, ax_patch)

        if stage2_calls_for_paper > 0:
            stage2_processed += 1
            if delay > 0:
                time.sleep(delay)
            if stage2_processed % 20 == 0:
                logger.info("级联补全 Stage 2 进度: 已完成逐篇兜底 %d 篇", stage2_processed)

    if deadline_skipped_idxs:
        logger.warning(
            "级联补全达到总墙钟上限 (%.0fs)，%d 篇未完成兜底的论文未累加 enrich_attempts，留待下一轮",
            wall_limit,
            len(deadline_skipped_idxs),
        )

    for idx in active_indices:
        paper = papers[idx]
        if _paper_enrich_snapshot(paper) != before_snapshots[idx]:
            enriched_count += 1
        if idx in deadline_skipped_idxs:
            if outbound_by_idx[idx] > 0:
                attempted_count += 1
            continue
        if outbound_by_idx[idx] > 0:
            attempted_count += 1
            if paper_needs_enrichment_work(paper):
                paper["enrich_attempts"] = int(paper.get("enrich_attempts") or 0) + 1
                paper["enrich_last_attempt"] = today_bj
        else:
            breaker_skipped_count += 1

    elapsed_total = round(time.monotonic() - t_start, 2)
    logger.info(
        "级联补全完成: 补全更新 %d 篇 / 实际请求 %d 篇 / 熔断零请求 %d 篇 / 超时留待下轮 %d 篇 / 预跳过 %d 篇 (总计 %d, %.1fs)",
        enriched_count,
        attempted_count,
        breaker_skipped_count,
        len(deadline_skipped_idxs),
        pre_skipped_count,
        total,
        elapsed_total,
    )
    return {
        "total": total,
        "pre_skipped": pre_skipped_count,
        "attempted": attempted_count,
        "breaker_skipped": breaker_skipped_count,
        "deadline_skipped": len(deadline_skipped_idxs),
        "enriched_updated": enriched_count,
        "wall_clock_limit_s": wall_limit,
        "elapsed_s": elapsed_total,
        "crossref_rate_limit": get_crossref_rate_limit_summary(),
        "providers": provider_stats,
    }


# ═══════════════════════════════════════════════════════════
#  公共接口 — 供独立补全脚本复用的共享工具函数
# ═══════════════════════════════════════════════════════════

request_json = _cascade_request_json
normalize_title = _cascade_normalize_title
title_matches = _cascade_title_matches
openalex_abstract = _cascade_openalex_abstract
is_reliable_abstract = _is_reliable_abstract
