"""
论文定稿逻辑：影响因子、发表类型、字段归一化、分类与关键词。

从 PaperFetcher 类中提取的纯函数版本：
- IMPACT_FACTOR_TABLE: 常见期刊/会议影响因子静态表
- get_impact_factor: 根据会议/期刊名获取影响因子
- publication_type: 判断论文发表类型
- finalize_paper: 论文定稿（字段归一化 + 分类 + 关键词提取）
"""

import ast
import re
from functools import lru_cache
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from daily_paper.classify import classify_paper, extract_paper_keywords, normalize_keywords
from daily_paper.text import clean_scientific_text, normalize_arxiv_id, normalize_doi

# 常见期刊/会议影响因子静态表（可自行扩充）
IMPACT_FACTOR_TABLE = {
    # 期刊
    'Nature': 64.8,
    'Science': 63.8,
    'PAMI': 24.3,
    'JMLR': 6.8,
    'TPAMI': 24.3,
    'IJCV': 19.5,
    'Journal of Computational Physics': 5.6,
    'Computers & Fluids': 3.7,
    'Journal of Fluid Mechanics': 4.0,
    'AIAA Journal': 2.2,
    'International Journal for Numerical Methods in Fluids': 2.1,
    'Physics of Fluids': 3.5,
    'Computational Mechanics': 3.2,
    'Journal of Machine Learning for Science and Technology': 2.5,
    'Neural Networks': 8.0,
    # 会议（无官方IF，给排序参考分值）
    'NeurIPS': 14.0,
    'ICML': 12.0,
    'ICLR': 10.0,
    'CVPR': 11.2,
    'ICCV': 10.5,
    'ECCV': 8.5,
    'ACL': 7.1,
    'EMNLP': 6.2,
    'NAACL': 5.5,
    'AAAI': 7.7,
    'IJCAI': 5.6,
    'KDD': 6.9,
    'IROS': 4.7,
    'ICRA': 4.3,
    'AIAA SciTech Forum': 3.0,
    'ASME Fluids Engineering Division Meeting': 2.5,
    'International Conference on Computational Fluid Dynamics': 3.5,
    'International Conference on Numerical Methods in Fluid Dynamics': 3.0,
    'International Symposium on Turbulence and Shear Flow Phenomena': 3.0,
    'Conference on Machine Learning for Fluid Dynamics': 4.0,
    'International Conference on Computational Mechanics': 3.0,
    'European Conference on Computational Fluid Dynamics': 3.0,
}


# 期刊出版方公开参考值；SIAM J. Sci. Comput. 为 Clarivate JCR 2024。
CFD_REFERENCE_VALUES = {
    "Computer Methods in Applied Mechanics and Engineering": 7.6,
    "International Journal of Multiphase Flow": 3.9,
    "Physical Review Fluids": 3.0,
    "Aerospace Science and Technology": 6.4,
    "Experiments in Fluids": 2.7,
    "SIAM Journal on Scientific Computing": 2.6,
    "Flow, Turbulence and Combustion": 2.2,
    "International Journal of Heat and Mass Transfer": 6.6,
    "Ocean Engineering": 6.3,
    "Engineering Applications of Computational Fluid Mechanics": 6.2,
}
# Static ranking references, not a live or year-matched JCR lookup.
IMPACT_FACTOR_TABLE.update(CFD_REFERENCE_VALUES)
# 中国学术期刊影响因子年报，自然科学 2024 年版，复合类影响因子。
CHINESE_REFERENCE_VALUES = {
    "力学学报": 1.962, "空气动力学学报": 1.566, "航空学报": 3.045,
    "计算力学学报": 1.164, "计算物理": 1.169, "推进技术": 1.165, "实验流体力学": 1.058,
}
IMPACT_FACTOR_TABLE.update(CHINESE_REFERENCE_VALUES)
CHINESE_CORE = tuple(CHINESE_REFERENCE_VALUES)
CFD_CORE = (*CFD_REFERENCE_VALUES, "Journal of Computational Physics", "Journal of Fluid Mechanics",
            "Physics of Fluids", "Computers & Fluids", "Computers and Fluids", "AIAA Journal",
            "International Journal for Numerical Methods in Fluids")
AI_TOP = ("NeurIPS", "ICML", "ICLR", "AAAI", "Advances in Neural Information Processing Systems",
          "International Conference on Machine Learning", "International Conference on Learning Representations")


VENUE_ALIASES = {
    "jcp": "journal of computational physics", "jfm": "journal of fluid mechanics",
    "pof": "physics of fluids", "c&f": "computers & fluids",
    "ijmf": "international journal of multiphase flow",
    "cmame": "computer methods in applied mechanics and engineering",
    "prfluids": "physical review fluids", "aiaa j": "aiaa journal",
    "aiaa j.": "aiaa journal", "ijnmf": "international journal for numerical methods in fluids",
    "siam j. sci. comput.": "siam journal on scientific computing",
    "computers and fluids": "computers & fluids",
    "kongqi donglixue xuebao": "空气动力学学报",
    "acta aerodynamica sinica": "空气动力学学报",
}


@lru_cache(maxsize=4096)
def venue_key(name):
    text = (name or "").strip().casefold()
    text = re.sub(r"^\([\w.&-]+\)\s*", "", text)
    text = re.sub(r"^the\s+", "", text)
    text = re.sub(r"\s+(19|20)\d{2}$", "", text)
    text = re.sub(r"\s*\([\w.&-]+\)$", "", text)
    text = " ".join(text.split())
    return VENUE_ALIASES.get(text, text)


VENUE_TIERS = {venue_key(name): tier for tier, names in
               (("cfd", CFD_CORE), ("ai", AI_TOP), ("zh", CHINESE_CORE)) for name in names}


def get_impact_factor(paper: Dict, table: Dict) -> Optional[float]:
    lookup = {venue_key(name): value for name, value in table.items()}
    venues = [paper.get("venue"), paper.get("conference")]
    for name in venues:
        if name and venue_key(name) in lookup:
            return lookup[venue_key(name)]
    if not any(venues):
        return next((lookup[venue_key(name)] for name in (paper.get("categories") or [])
                     if venue_key(name) in lookup), None)
    return None


def extract_code_link(paper):
    for field in ("abstract", "comment"):
        text = paper.get(field) or ""
        for match in re.finditer(r"""https?://[^\s<>"']+""", text, re.I):
            url = match.group().rstrip(".,;:!?)】）。，")
            try:
                parts = urlsplit(url)
            except ValueError:
                continue
            segments = parts.path.strip("/").split("/")
            if parts.netloc.lower() in {"github.com", "gitlab.com"} and len(segments) >= 2:
                if segments[0] not in {"topics", "orgs", "users", "search", "explore"} and all(
                    re.fullmatch(r"[\w.-]+", segment) for segment in segments[:2]
                ):
                    return url
            if parts.netloc.lower() in {"codeocean.com", "www.codeocean.com"} and re.match(r"/capsule/\d+", parts.path):
                return url
            if parts.netloc.lower() in {"zenodo.org", "www.zenodo.org"} and re.match(r"/records?/\d+", parts.path):
                if re.search(r"\b(code|software|source code|repository)\b|代码", text[max(0, match.start()-100):match.start()], re.I):
                    return url
    return ""


def _extract_dict_author_name(item: Any) -> str:
    if isinstance(item, dict):
        for k in ("fullname", "name", "display_name", "fullName"):
            val = str(item.get(k) or "").strip()
            if val:
                return val
        uname = str(item.get("username") or "").strip()
        if uname and not uname.startswith(("http://", "https://", "~")):
            return uname
        return ""
    if isinstance(item, str):
        s = item.strip()
        if s.startswith("{") and ("fullname" in s or "username" in s or "name" in s):
            try:
                parsed = ast.literal_eval(s)
            except (ValueError, SyntaxError):
                parsed = None
            if isinstance(parsed, dict):
                return _extract_dict_author_name(parsed)
        return s
    return str(item or "").strip()


def sanitize_authors_string(raw_authors: Any) -> str:
    """将误序列化为 Python dict 文本的作者字段恢复为规范分号分隔的人名列表。"""
    if raw_authors is None:
        return ""
    if isinstance(raw_authors, list):
        names = [_extract_dict_author_name(x) for x in raw_authors]
        return "; ".join(n for n in names if n)
    if isinstance(raw_authors, dict):
        return _extract_dict_author_name(raw_authors)
    text = str(raw_authors)
    if "{" not in text or ("fullname" not in text and "username" not in text):
        return text
    parts = [p.strip() for p in text.split(";")]
    names = [_extract_dict_author_name(p) for p in parts if p]
    cleaned = "; ".join(n for n in names if n)
    return cleaned or text


def refresh_site_metadata(paper):
    for text_field in ("title", "abstract", "venue", "conference"):
        if isinstance(paper.get(text_field), str) and paper[text_field]:
            paper[text_field] = clean_scientific_text(paper[text_field])
    if paper.get("authors"):
        paper["authors"] = sanitize_authors_string(paper["authors"])
    demote_non_pdf_urls(paper)
    normalize_publication_status(paper)
    paper["impact_factor"] = get_impact_factor(paper, IMPACT_FACTOR_TABLE)
    paper["venue_tier"] = VENUE_TIERS.get(venue_key(paper.get("venue") or paper.get("conference")), "")
    if not paper.get("code_link"):
        paper["code_link"] = extract_code_link(paper)


def publication_view(paper: Dict) -> Dict:
    """Hide disputed cross-links from readers and exports without altering their archived values."""
    pending = paper.get("pending_identifiers") or ()
    if not pending:
        return paper
    view = dict(paper)
    if "semantic_scholar_id" in pending:
        view.pop("semantic_scholar_id", None)
    if "arxiv_id" in pending:
        for key in ("arxiv_id", "arxiv_url", "preprint_pdf_url"):
            view.pop(key, None)
    return view


def preprint_repository(doi: str) -> str:
    normalized = normalize_doi(doi or "")
    for prefix, repository in (
        ("10.2139/ssrn.", "SSRN"),
        ("10.21203/rs.3.rs-", "Research Square"),
        ("10.20944/preprints", "Preprints.org"),
        ("10.36227/techrxiv.", "TechRxiv"),
    ):
        if normalized.startswith(prefix):
            return repository
    return ""


def book_publication_type(paper: Dict) -> str:
    """Only promote unambiguous book metadata, not mixed S2 article/book tags."""
    kinds = {str(t).strip().lower().replace("_", "-") for t in paper.get("publication_types") or []}
    if kinds and kinds <= {"book-chapter", "book-part", "booksection"}:
        return "book-chapter"
    if kinds and kinds <= {"book", "edited-book", "monograph"}:
        return "book"
    if not kinds and paper.get("publication_type") in ("book", "book-chapter"):
        return paper["publication_type"]
    return ""


def publication_type(paper: Dict) -> str:
    """判断预印本、期刊论文、会议论文、书籍和章节等类型。"""
    from daily_paper.merge import has_formal_doi

    if preprint_repository(paper.get("doi")):
        return "preprint"
    book_type = book_publication_type(paper)
    if book_type:
        return book_type

    # 规范化：去掉 -/_/空格，统一为小写，以兼容 "journal-article"、"proceedings-article" 等变体
    raw_types = [str(t).lower() for t in paper.get("publication_types", []) or []]
    normalized = {t.replace("-", "").replace("_", "").replace(" ", "") for t in raw_types}
    venue = paper.get("venue") or paper.get("conference") or ""
    formal_doi = has_formal_doi(paper)

    # 显式类型标记优先
    if normalized & {"journalarticle", "article"}:
        return "journal"
    if normalized & {"conferencepaper", "conference", "proceedingsarticle", "proceedings"}:
        return "conference"
    if "preprint" in normalized and not formal_doi and not venue and not str(paper.get("journal_ref") or "").strip():
        return "preprint"

    # 无显式类型时，按 venue 关键词推断
    venue_lower = venue.lower()
    conf_keywords = ["conference", "proceedings", "symposium", "workshop", "summit"]
    if any(kw in venue_lower for kw in conf_keywords):
        return "conference"

    # 仅正式出版商 DOI 才默认推断为 journal（arXiv DOI 10.48550/arxiv.* 保持 preprint）
    if formal_doi:
        return "journal"
    if normalize_doi(paper.get("doi") or "").startswith("10.48550/arxiv."):
        return "preprint" if not venue else "conference"

    if paper.get("arxiv_id"):
        return "preprint" if not venue else "conference"
    return "unknown"


_NON_PDF_ASSET_EXT_RE = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|bmp|html?|xml|json|zip|tar|gz)$", re.I)
_IMAGE_ASSET_EXT_RE = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|bmp)$", re.I)
_PDF_PATH_SEGMENT_RE = re.compile(
    r"(?:/pdf(?:/|$)|/_pdf(?:/|$)|/pdfdirect/|/articlepdf/|/article-pdf/|/pdfft(?:/|$)|/epdf/|/citation-pdf-url/)",
    re.I,
)
_OA_STREAM_PATH_RE = re.compile(
    r"(?:/article/download/|/download/article-file/|/bitstreams/[^/]+/download(?:/|$)|/manuscript/[^/]+/v\d+/download(?:/|$)|/preprint/download/)",
    re.I,
)


def is_direct_pdf_url(raw_url: str) -> bool:
    """Return True only when URL points to a direct PDF endpoint rather than a DOI/HTML landing page."""
    raw = (raw_url or "").strip() if isinstance(raw_url, str) else ""
    if not raw:
        return False
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.lower().removeprefix("www.")
    if host in {"doi.org", "dx.doi.org", "hdl.handle.net"}:
        return False
    path = parts.path or ""
    path_clean = path.rstrip("/")
    if _NON_PDF_ASSET_EXT_RE.search(path_clean):
        return False
    query_low = (parts.query or "").lower()
    if "needaccess=true" in query_low:
        return False
    if path_clean.lower().endswith(".pdf"):
        return True
    if host in {"arxiv.org", "export.arxiv.org"} and path_clean.lower().startswith("/pdf/"):
        return True
    if host in {"hal.science", "theses.hal.science", "hal.archives-ouvertes.fr", "theses.fr"} and path_clean.lower().endswith("/document"):
        return True
    if host == "osti.gov" and path_clean.lower().startswith("/servlets/purl/"):
        return True
    if _PDF_PATH_SEGMENT_RE.search(path):
        return True
    if _OA_STREAM_PATH_RE.search(path):
        return True
    return False


def demote_non_pdf_urls(paper: Dict) -> None:
    """Demote landing-page URLs (e.g. doi.org, osti/biblio, bare HAL) out of pdf_url/preprint_pdf_url."""
    clean_doi = normalize_doi(paper.get("doi", ""))
    doi_urls = {f"https://doi.org/{clean_doi}", f"http://doi.org/{clean_doi}", f"https://dx.doi.org/{clean_doi}", f"http://dx.doi.org/{clean_doi}"} if clean_doi else set()

    for field in ("pdf_url", "preprint_pdf_url"):
        raw = (paper.get(field) or "").strip() if isinstance(paper.get(field), str) else ""
        if not raw or is_direct_pdf_url(raw):
            continue
        paper[field] = ""
        try:
            path_clean = (urlsplit(raw).path or "").rstrip("/")
        except ValueError:
            continue
        if _IMAGE_ASSET_EXT_RE.search(path_clean):
            continue
        if not paper.get("paper_url"):
            paper["paper_url"] = raw
        elif not paper.get("access_url") and raw.lower() not in {u.lower() for u in doi_urls} and raw != paper.get("paper_url"):
            paper["access_url"] = raw


def normalize_urls(paper):
    """Keep absolute HTTP(S) links in top-level paper URL fields."""
    for field in paper:
        if not (field == "url" or field.endswith(("_url", "_link"))):
            continue
        value = paper[field]
        raw = value.strip() if isinstance(value, str) else ""
        try:
            parts = urlsplit(raw)
            valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            valid = False
        paper[field] = raw if valid else ""
    demote_non_pdf_urls(paper)


def normalize_publication_status(paper):
    """Reconcile explicit publication evidence with the venue shown on the site."""
    from daily_paper.merge import has_formal_doi

    venue = paper.get("venue") or paper.get("conference") or ""
    kind = paper.get("publication_type") or publication_type(paper)
    doi = (paper.get("doi") or "").casefold()
    archive = "arxiv" in venue.casefold()
    repository = venue_key(venue) in {"research square", "ssrn", "techrxiv", "preprints.org", "authorea"}
    platform = preprint_repository(doi)
    if platform:
        if venue and venue_key(venue) not in {venue_key(platform), "ssrn electronic journal", "social science research network"}:
            paper["venue_candidate"] = venue
        paper["venue"] = paper["conference"] = platform
        if paper.get("impact_factor"):
            paper["impact_factor"] = None
        if paper.get("venue_tier"):
            paper["venue_tier"] = ""
        kind = "preprint"
    elif archive or repository or normalize_doi(doi).startswith("10.21203/") or (not venue and doi.startswith("10.48550/arxiv")):
        kind = "preprint"
    elif (book_type := book_publication_type(paper)) and kind != "preprint":
        kind = book_type
    elif kind == "preprint" and paper.get("is_preprint") is False and has_formal_doi(paper):
        # 补全正式期刊 DOI 后，淘汰早期遗留的 publication_type="preprint" 脏标记
        kind = publication_type(paper)
    elif kind == "preprint" and venue:
        # Legacy arXiv comment matching also matched incidental journal names.
        # Preserve that evidence without asserting formal publication.
        paper["venue_candidate"] = venue
        paper["venue"] = paper["conference"] = ""
    paper["publication_type"] = kind
    paper["is_preprint"] = kind == "preprint"


def finalize_paper(paper: Dict, config: Dict, classifier_module=None) -> Dict:
    """论文定稿：字段归一化 + 分类 + 关键词提取

    Args:
        paper: 原始论文字典
        config: 项目配置字典（用于分类和关键词提取）
        classifier_module: 可选的分类器模块，需提供 classify_paper /
            extract_paper_keywords / normalize_keywords 三个函数。
            如果不提供，则回退到 PaperFetcher 实例方法。
    """
    # 获取分类/关键词函数
    if classifier_module is not None:
        _classify = classifier_module.classify_paper
        _extract_keywords = classifier_module.extract_paper_keywords
        _normalize_kw = classifier_module.normalize_keywords
    else:
        _classify = lambda p: classify_paper(p, config)
        _extract_keywords = lambda p: extract_paper_keywords(p, config)
        _normalize_kw = normalize_keywords

    normalize_urls(paper)
    if paper.get("authors"):
        paper["authors"] = sanitize_authors_string(paper["authors"])
    for text_field in ("title", "abstract", "venue", "conference"):
        if isinstance(paper.get(text_field), str) and paper[text_field]:
            paper[text_field] = clean_scientific_text(paper[text_field])
    paper["venue"] = paper.get("venue") or paper.get("conference") or ""
    paper["conference"] = paper.get("conference") or paper.get("venue") or ""
    paper["doi"] = normalize_doi(paper.get("doi", ""))
    raw_arxiv_id = paper.get("arxiv_id") or ""
    if not raw_arxiv_id and re.match(r"^\d{4}\.\d{4,5}", str(paper.get("id", ""))):
        raw_arxiv_id = paper.get("id", "")
    paper["arxiv_id"] = normalize_arxiv_id(raw_arxiv_id)
    if paper.get("arxiv_id") and not paper.get("arxiv_url"):
        paper["arxiv_url"] = f"https://arxiv.org/abs/{paper['arxiv_id']}"
    if paper.get("arxiv_id") and not paper.get("preprint_pdf_url"):
        paper["preprint_pdf_url"] = f"https://arxiv.org/pdf/{paper['arxiv_id']}"
    paper["paper_url"] = (
        paper.get("paper_url")
        or (f"https://doi.org/{paper['doi']}" if paper.get("doi") else "")
        or paper.get("arxiv_url")
        or ""
    )
    refresh_site_metadata(paper)
    # 预出版检测：published 在未来且有 DOI/venue（已被接收但未正式见刊）
    _pub = str(paper.get("published") or "").strip()
    if len(_pub) == 4 and _pub.isdigit():
        paper.setdefault("date_precision", "year")
        paper.setdefault("published_raw", _pub)
        paper["date_status"] = paper.get("date_status") or "year_only"
    elif re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", _pub):
        paper.setdefault("date_precision", "month")
        paper.setdefault("published_raw", _pub)
        paper["date_status"] = paper.get("date_status") or "approximate"
    _today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    paper["is_early_access"] = (
        len(_pub) >= 10 and _pub > _today
        and bool(paper.get("doi") or paper.get("venue") or paper.get("conference"))
    )
    if not paper["is_preprint"] and "arxiv.org" in str(paper.get("pdf_url", "")):
        paper["preprint_pdf_url"] = paper.get("preprint_pdf_url") or paper["pdf_url"]
        paper["pdf_url"] = ""
    if not paper.get("source"):
        if paper.get("semantic_scholar_id") or paper.get("doi"):
            paper["source"] = "semantic_scholar"
        elif paper.get("arxiv_url") or paper.get("arxiv_id"):
            paper["source"] = "arxiv"
        else:
            paper["source"] = "unknown"
    # 日期来源追踪
    if "date_source" not in paper:
        src = paper.get("source", "")
        if src in ("arxiv", "crossref", "openalex", "semantic_scholar", "cnki", "google_scholar"):
            paper["date_source"] = src
        else:
            paper["date_source"] = ""
    if "date_status" not in paper:
        src = paper.get("source", "")
        paper["date_status"] = "reliable" if src in ("arxiv", "crossref", "semantic_scholar") else "approximate"
    paper["tags"] = _classify(paper)
    paper["primary_domain"] = paper["tags"][-1] if paper.get("tags") else ""
    official_keywords = paper.get("official_keywords") or []
    paper["custom_keywords"] = _extract_keywords(paper)
    paper["keywords"] = _normalize_kw(official_keywords + paper["custom_keywords"])
    return paper


def normalize_dates(papers: list) -> None:
    """补全不完整的日期字段（只有年份 YYYY → 标记 year_only，只有合法年月 YYYY-MM → YYYY-MM-01 并保留 month 精度，保留 unknown）。原地修改。"""
    for paper in papers:
        pub = str(paper.get("published") or "").strip()
        if len(pub) == 4 and pub.isdigit():
            paper["published_raw"] = paper.get("published_raw") or pub
            paper["date_precision"] = "year"
            paper["_date_precision"] = "year"
            paper["date_status"] = paper.get("date_status") or "year_only"
        elif re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", pub):
            paper["published_raw"] = paper.get("published_raw") or pub
            paper["published"] = f"{pub}-01"
            paper["date_precision"] = paper.get("date_precision") or "month"
            paper["_date_precision"] = paper["date_precision"]
            if paper.get("date_status") in (None, "", "reliable"):
                paper["date_status"] = "approximate"
        elif pub in ("", "unknown"):
            paper["date_precision"] = paper.get("date_precision") or "unknown"
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub):
            if paper.get("_date_precision") and not paper.get("date_precision"):
                paper["date_precision"] = paper["_date_precision"]


def ensure_early_access(papers: list) -> None:
    """为缺少 is_early_access 的历史记录计算该字段。原地修改。"""
    _today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for paper in papers:
        _pub = paper.get("published") or ""
        paper["is_early_access"] = (
            len(_pub) >= 10 and _pub > _today
            and bool(paper.get("doi") or paper.get("venue") or paper.get("conference"))
        )
