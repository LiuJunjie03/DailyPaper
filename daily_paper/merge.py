"""
论文合并与去重逻辑。

从 PaperFetcher 类中提取的纯函数版本：
- identity_keys: 计算论文的唯一标识键
- source_rank: 数据源优先级排序
- merge_two_papers: 合并两篇论文
- merge_paper_list: 对论文列表执行去重合并
"""

import collections
import re
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from daily_paper.normalizer import is_direct_pdf_url
from daily_paper.text import normalize_arxiv_id, normalize_doi, normalize_title

PREPRINT_OR_REPO_DOI_PREFIXES = (
    "10.48550/arxiv.",
    "10.2139/ssrn.",
    "10.20944/preprints",
    "10.36227/techrxiv.",
    "10.21203/rs.",
    "10.1101/",
    "10.64898/",
    "10.22541/",
    "10.26434/chemrxiv.",
    "10.31223/",
    "10.5281/zenodo.",
    "10.60893/figshare.",
)

_COMMENT_OR_REPLY_PREFIXES = (
    "comment on ",
    "comments on ",
    "reply to ",
    "response to ",
    "discussion of ",
    "closure to ",
    "erratum",
    "corrigendum",
    "retraction",
)

_IGNORED_AUTHOR_SURNAMES = {
    "anonymous",
    "unknown",
    "et",
    "al",
    "and",
    "the",
    "staff",
    "editor",
    "editors",
    "none",
}


def is_preprint_or_repo_doi(doi: str) -> bool:
    """Return True if DOI belongs to a preprint server or supplementary repository rather than a formal journal."""
    nd = normalize_doi(doi or "")
    return bool(nd) and nd.startswith(PREPRINT_OR_REPO_DOI_PREFIXES)


def has_formal_doi(paper: Dict) -> bool:
    """Return True if paper carries a formal publisher DOI (excluding arXiv/SSRN/Preprints.org/etc.)."""
    nd = normalize_doi(paper.get("doi", ""))
    return bool(nd) and not is_preprint_or_repo_doi(nd)


def effective_arxiv_id(paper: Dict) -> str:
    """Extract canonical normalized arXiv ID from arxiv_id, 10.48550/arxiv.* DOI, URLs, or id."""
    if "arxiv_id" in (paper.get("pending_identifiers") or ()):
        return ""
    ax = normalize_arxiv_id(paper.get("arxiv_id") or "")
    if ax and re.match(r"^\d{4}\.\d{4,5}$", ax):
        return ax
    for field in ("doi", "id", "arxiv_url", "paper_url"):
        raw = str(paper.get(field) or "")
        m = re.search(r"(?:10\.48550/arxiv\.|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5})", raw, re.I)
        if m:
            return m.group(1).lower()
    raw_id = normalize_arxiv_id(paper.get("id") or "")
    if raw_id and re.match(r"^\d{4}\.\d{4,5}$", raw_id):
        return raw_id
    return ""


def is_comment_or_reply_title(title: str) -> bool:
    low = re.sub(r"\s+", " ", str(title or "").strip().lower())
    return low.startswith(_COMMENT_OR_REPLY_PREFIXES)


def _author_tokens(paper: Dict) -> set[str]:
    """Return conservative, non-initial author tokens for version matching."""
    return {
        token
        for token in re.findall(r"[a-z]{3,}|[\u3400-\u9fff]+", str(paper.get("authors", "")).lower())
        if token not in {"and", "the"}
    }


def _authors_compatible(paper_a: Dict, paper_b: Dict) -> bool:
    """Do not title-merge records with known, disjoint author metadata."""
    authors_a = _author_tokens(paper_a)
    authors_b = _author_tokens(paper_b)
    return not authors_a or not authors_b or bool(authors_a & authors_b)


def _split_authors(authors: str) -> list[str]:
    """Split canonical ``;``-separated names, with a safe legacy fallback."""
    text = str(authors or "").strip()
    if not text:
        return []
    if ";" in text:
        return [part.strip() for part in text.split(";") if part.strip()]
    # Legacy WOS strings were emitted as ``Surname, Given, Surname, Given``.
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if len(parts) >= 4 and len(parts) % 2 == 0 and all(" " not in part for part in parts[::2]):
        return [f"{parts[index]}, {parts[index + 1]}" for index in range(0, len(parts), 2)]
    return parts or [text]


def _author_signature(author: str) -> tuple[str, str]:
    """Return ``(surname, given-first-initial)`` for common WOS/arXiv forms."""
    text = str(author or "").strip()
    if "," in text:
        surname_part, given_part = text.split(",", 1)
    else:
        tokens = re.findall(r"[a-z]+", text.lower())
        if not tokens:
            return "", ""
        surname_part, given_part = tokens[-1], " ".join(tokens[:-1])
    surname_tokens = re.findall(r"[a-z]+", surname_part.lower())
    given_tokens = re.findall(r"[a-z]+", given_part.lower())
    surname = surname_tokens[-1] if surname_tokens else ""
    initial = given_tokens[0][0] if given_tokens else ""
    return surname, initial


def _wos_preprint_author_evidence(preprint: Dict, formal: Dict) -> bool:
    """Require first-author surname plus a second independent author signal."""
    preprint_authors = [_author_signature(author) for author in _split_authors(preprint.get("authors", ""))]
    formal_authors = [_author_signature(author) for author in _split_authors(formal.get("authors", ""))]
    preprint_authors = [author for author in preprint_authors if author[0]]
    formal_authors = [author for author in formal_authors if author[0]]
    if not preprint_authors or not formal_authors:
        return False

    preprint_first, formal_first = preprint_authors[0], formal_authors[0]
    if preprint_first[0] != formal_first[0]:
        return False
    if preprint_first[1] and formal_first[1] and preprint_first[1] == formal_first[1]:
        return True

    preprint_coauthors = {surname for surname, _ in preprint_authors[1:]}
    formal_coauthors = {surname for surname, _ in formal_authors[1:]}
    return bool(preprint_coauthors & formal_coauthors)


def _publication_year(paper: Dict) -> int | None:
    match = re.match(r"(19|20)\d{2}", str(paper.get("published", "")))
    return int(match.group(0)) if match else None


def _is_arxiv_preprint(paper: Dict) -> bool:
    return paper.get("source") == "arxiv" and (
        bool(paper.get("arxiv_id")) or paper.get("publication_type") in {"", "preprint", None}
    )


def _is_formal_wos_record(paper: Dict) -> bool:
    if paper.get("source") != "webofscience" or paper.get("publication_type") == "preprint":
        return False
    return bool(paper.get("doi") or paper.get("venue") or paper.get("conference"))


def is_formal_published_record(paper: Dict) -> bool:
    """Return True if paper represents a formal journal/conference publication across any source."""
    if paper.get("is_preprint") or paper.get("publication_type") == "preprint":
        return False
    if paper.get("source") == "arxiv":
        return False
    if has_formal_doi(paper):
        return True
    if is_preprint_or_repo_doi(paper.get("doi", "")):
        return False
    if paper.get("source") in {"webofscience", "sciencedirect", "official_journal", "cnki", "wanfang", "cqvip"}:
        return bool(str(paper.get("venue") or paper.get("conference") or "").strip())
    return False


def is_preprint_candidate(paper: Dict) -> bool:
    """Return True if paper is an arXiv/repository/OpenReview preprint eligible to be upgraded by a formal publication."""
    if is_formal_published_record(paper):
        return False
    return (
        bool(paper.get("is_preprint"))
        or paper.get("publication_type") == "preprint"
        or paper.get("source") in ("arxiv", "openreview")
        or is_preprint_or_repo_doi(paper.get("doi", ""))
        or (bool(effective_arxiv_id(paper)) and not has_formal_doi(paper))
    )


def extract_valid_author_signatures(paper: Dict) -> List[Tuple[str, str]]:
    """Extract [(surname, first_initial), ...] filtering out placeholders like Anonymous."""
    raw = paper.get("authors") or ""
    if isinstance(raw, list):
        raw = "; ".join(str(x) for x in raw)
    sigs: List[Tuple[str, str]] = []
    for part in _split_authors(str(raw)):
        sn, init = _author_signature(part)
        if len(sn) >= 2 and sn not in _IGNORED_AUTHOR_SURNAMES:
            sigs.append((sn, init))
        for zh in re.findall(r"[\u3400-\u9fff]{2,}", part):
            if zh not in _IGNORED_AUTHOR_SURNAMES:
                sigs.append((zh, ""))
    return sigs


def _shared_author_surname_evidence(preprint: Dict, formal: Dict) -> bool:
    sigs_p = extract_valid_author_signatures(preprint)
    sigs_f = extract_valid_author_signatures(formal)
    if not sigs_p or not sigs_f:
        return False
    sn_p = {s for s, _ in sigs_p}
    sn_f = {s for s, _ in sigs_f}
    if not (sn_p & sn_f):
        return False
    if len(sigs_p) == 1 and len(sigs_f) == 1:
        (_, init_p), (_, init_f) = sigs_p[0], sigs_f[0]
        if init_p and init_f and init_p != init_f:
            return False
    return True


def _pending_identity(paper: Dict) -> bool:
    return paper.get("identity_status") == "conflict" or "arxiv_id" in (paper.get("pending_identifiers") or ())


def formal_preprint_replacement_reason(paper_a: Dict, paper_b: Dict) -> str:
    """Source-agnostic preprint -> formal publication match reason ('' if not a safe match).

    Priority:
      1. Exact WOS rules when one side is Web of Science (backward-compatible).
      2. Exact normalized `arxiv_id` match (when years do not conflict by >2y and authors are compatible).
      3. 3-Gate title+author match:
         - Not Comment / Reply / Discussion / Erratum;
         - Title similarity >= 0.94 (length >= 20);
         - At least one valid author surname overlaps (and single-author given initials don't conflict);
         - Both years known and `|year_formal - year_preprint| <= 2` (`year_preprint <= year_formal + 1`).
    """
    if _pending_identity(paper_a) or _pending_identity(paper_b):
        return ""
    if is_preprint_candidate(paper_a) and is_formal_published_record(paper_b):
        preprint, formal = paper_a, paper_b
    elif is_preprint_candidate(paper_b) and is_formal_published_record(paper_a):
        preprint, formal = paper_b, paper_a
    else:
        return ""

    # Never merge two distinct formal publisher DOIs
    if has_formal_doi(preprint) and has_formal_doi(formal):
        if normalize_doi(preprint.get("doi", "")) != normalize_doi(formal.get("doi", "")):
            return ""

    if _is_arxiv_preprint(preprint) and _is_formal_wos_record(formal):
        wos_r = wos_preprint_replacement_reason(preprint, formal)
        if wos_r:
            return wos_r
        # Keep strict first-author WOS policy when WOS explicitly rejected single-author initial mismatch
        return ""

    y_pre = _publication_year(preprint)
    y_for = _publication_year(formal)

    # 1. Match by arXiv ID first (OpenAlex locations / S2 externalIds / 10.48550/arxiv.* DOI)
    ax_pre = effective_arxiv_id(preprint)
    ax_for = effective_arxiv_id(formal)
    if ax_pre and ax_for and ax_pre != ax_for:
        return ""
    if ax_pre and ax_for and ax_pre == ax_for:
        if y_pre is not None and y_for is not None and abs(y_for - y_pre) > 2:
            return ""
        if not _authors_compatible(preprint, formal):
            return ""
        return "arxiv_id"

    # 2. Match by 3-gate rule (title >= 0.94 + shared author surname + |year_diff| <= 2)
    if y_pre is None or y_for is None:
        return ""
    if abs(y_for - y_pre) > 2 or y_pre > y_for + 1:
        return ""

    t_pre = normalize_title(preprint.get("title", ""))
    t_for = normalize_title(formal.get("title", ""))
    len_pre, len_for = len(t_pre), len(t_for)
    if min(len_pre, len_for) < 20:
        return ""
    if (2 * min(len_pre, len_for)) < 0.94 * (len_pre + len_for):
        return ""
    if is_comment_or_reply_title(t_pre) or is_comment_or_reply_title(t_for):
        return ""
    if not _shared_author_surname_evidence(preprint, formal):
        return ""
    if t_pre == t_for:
        return "normalized_title_and_author"
    matcher = SequenceMatcher(None, t_pre, t_for)
    if matcher.quick_ratio() >= 0.94 and matcher.ratio() >= 0.94:
        return "high_similarity_title_and_author"
    return ""


class PreprintMatchIndex:
    """Fast in-memory arXiv + title + author-surname index over ~25k archive papers."""

    def __init__(self, month_data: Dict[str, List[Dict]]):
        self.by_arxiv: Dict[str, List[Tuple[str, Dict]]] = collections.defaultdict(list)
        self.by_title: Dict[str, List[Tuple[str, Dict]]] = collections.defaultdict(list)
        self.by_surname: Dict[str, List[Tuple[str, Dict, str]]] = collections.defaultdict(list)

        for month, rows in (month_data or {}).items():
            for rec in rows or []:
                if not is_preprint_candidate(rec):
                    continue
                ax = effective_arxiv_id(rec)
                if ax:
                    self.by_arxiv[ax].append((month, rec))
                nt = normalize_title(rec.get("title", ""))
                if len(nt) >= 20:
                    self.by_title[nt].append((month, rec))
                    surnames = {s for s, _ in extract_valid_author_signatures(rec)}
                    for sn in surnames:
                        self.by_surname[sn].append((month, rec, nt))

    def find_matches(self, formal_paper: Dict) -> List[Tuple[str, Dict, str]]:
        """Return [(month, preprint_record, reason), ...] matching formal_paper."""
        if not is_formal_published_record(formal_paper):
            return []
        hits: List[Tuple[str, Dict, str]] = []
        seen_ids: Set[int] = set()

        # 1. Exact arXiv ID lookup first
        ax = effective_arxiv_id(formal_paper)
        if ax and ax in self.by_arxiv:
            for month, pre in self.by_arxiv[ax]:
                if id(pre) in seen_ids:
                    continue
                reason = formal_preprint_replacement_reason(pre, formal_paper)
                if reason:
                    seen_ids.add(id(pre))
                    hits.append((month, pre, reason))
        if hits:
            return hits

        # 2. Exact normalized title lookup
        nt_for = normalize_title(formal_paper.get("title", ""))
        if len(nt_for) < 20:
            return []
        for month, pre in self.by_title.get(nt_for, ()):
            if id(pre) in seen_ids:
                continue
            reason = formal_preprint_replacement_reason(pre, formal_paper)
            if reason:
                seen_ids.add(id(pre))
                hits.append((month, pre, reason))
        if hits:
            return hits

        # 3. Surname-bucketed fuzzy title (>= 0.94) lookup
        max_len_delta = max(8, int(len(nt_for) * 0.08) + 1)
        surnames = {s for s, _ in extract_valid_author_signatures(formal_paper)}
        for sn in surnames:
            for month, pre, nt_pre in self.by_surname.get(sn, ()):
                if id(pre) in seen_ids or abs(len(nt_pre) - len(nt_for)) > max_len_delta:
                    continue
                reason = formal_preprint_replacement_reason(pre, formal_paper)
                if reason:
                    seen_ids.add(id(pre))
                    hits.append((month, pre, reason))
        return hits


def wos_preprint_replacement_reason(paper_a: Dict, paper_b: Dict) -> str:
    """Return a high-confidence WOS-to-arXiv replacement reason, else ``""``.

    WOS Core Collection records normally have no arXiv ID.  DOI equality is
    authoritative.  For records without a DOI on the arXiv side, accept a
    title-only bridge only when the first-author surname and an independent
    first-initial or coauthor signal agree; the fuzzy branch also requires a
    very high token and sequence similarity threshold.
    """
    if _pending_identity(paper_a) or _pending_identity(paper_b):
        return ""
    if _is_arxiv_preprint(paper_a) and _is_formal_wos_record(paper_b):
        preprint, formal = paper_a, paper_b
    elif _is_arxiv_preprint(paper_b) and _is_formal_wos_record(paper_a):
        preprint, formal = paper_b, paper_a
    else:
        return ""

    preprint_doi = normalize_doi(preprint.get("doi", ""))
    formal_doi = normalize_doi(formal.get("doi", ""))
    if preprint_doi and formal_doi and preprint_doi == formal_doi:
        return "doi"
    ax_pre, ax_for = effective_arxiv_id(preprint), effective_arxiv_id(formal)
    if ax_pre and ax_for and ax_pre != ax_for:
        return ""

    preprint_title = normalize_title(preprint.get("title", ""))
    formal_title = normalize_title(formal.get("title", ""))
    if not preprint_title or not formal_title:
        return ""
    preprint_year = _publication_year(preprint)
    formal_year = _publication_year(formal)
    if preprint_year and formal_year and preprint_year > formal_year + 1:
        return ""
    if preprint_title != formal_title:
        len_p, len_f = len(preprint_title), len(formal_title)
        if (2 * min(len_p, len_f)) < 0.94 * (len_p + len_f):
            return ""
    if not _wos_preprint_author_evidence(preprint, formal):
        return ""
    if preprint_title == formal_title:
        return "normalized_title_and_author"

    matcher = SequenceMatcher(None, preprint_title, formal_title)
    if matcher.quick_ratio() < 0.94:
        return ""
    sequence_ratio = matcher.ratio()
    if sequence_ratio < 0.94:
        return ""
    preprint_tokens = set(re.findall(r"[a-z0-9]+", preprint_title))
    formal_tokens = set(re.findall(r"[a-z0-9]+", formal_title))
    union = preprint_tokens | formal_tokens
    token_jaccard = len(preprint_tokens & formal_tokens) / len(union) if union else 0.0
    if token_jaccard >= 0.85:
        return "high_similarity_title_and_author"
    return ""


def _conflicting_article_pages(paper_a: Dict, paper_b: Dict) -> bool:
    """A reused local ID can point at an unrelated article on the same site."""
    if _author_tokens(paper_a) and _author_tokens(paper_b):
        return False  # Known authors are checked separately.
    try:
        first, second = (urlsplit(str(p.get("paper_url") or "").strip()) for p in (paper_a, paper_b))
        if not first.hostname or first.hostname != second.hostname:
            return False
    except ValueError:
        return False
    # Ignore scheme changes, tracking parameters, anchors and trailing slashes.
    paths = [u.path.rstrip("/") for u in (first, second)]
    if not all(paths) or paths[0] == paths[1]:
        return False
    left, right = (normalize_title(p.get("title", "")) for p in (paper_a, paper_b))
    return bool(left and right and SequenceMatcher(None, left, right).ratio() < 0.5)


def _direct_identity_match(paper_a: Dict, paper_b: Dict, *, allow_primary_id: bool = False) -> bool:
    """Match IDs exactly; title matches require compatible authors when known."""
    doi_a, doi_b = normalize_doi(paper_a.get("doi", "")), normalize_doi(paper_b.get("doi", ""))
    if _pending_identity(paper_a) or _pending_identity(paper_b):
        return bool(doi_a and doi_a == doi_b)
    arxiv_a = effective_arxiv_id(paper_a)
    arxiv_b = effective_arxiv_id(paper_b)
    if doi_a and doi_b:
        if doi_a == doi_b:
            return True
        # Allow a preprint DOI (e.g. 10.48550/arxiv.*) and a formal DOI to fall through if they share the same arXiv ID
        if not (
            arxiv_a
            and arxiv_a == arxiv_b
            and (is_preprint_or_repo_doi(doi_a) != is_preprint_or_repo_doi(doi_b))
        ):
            return False
    if arxiv_a and arxiv_b and arxiv_a != arxiv_b:
        return False
    if arxiv_a and arxiv_a == arxiv_b:
        y_a, y_b = _publication_year(paper_a), _publication_year(paper_b)
        if y_a is not None and y_b is not None and abs(y_a - y_b) > 2 and bool(doi_a) != bool(doi_b):
            return False
        if bool(doi_a) != bool(doi_b) and not _authors_compatible(paper_a, paper_b):
            return False
        return True
    # Only an archived record may anchor a correction by primary ID. Raw source
    # batches can reuse local IDs for different papers, and still need evidence.
    pid_a, pid_b = (str(p.get("id") or "").strip() for p in (paper_a, paper_b))
    same_source = paper_a.get("source") == paper_b.get("source")
    if allow_primary_id and same_source and pid_a and pid_a == pid_b:
        return _authors_compatible(paper_a, paper_b) and not _conflicting_article_pages(paper_a, paper_b)
    if same_source and pid_a and pid_b and pid_a != pid_b:
        url_a, url_b = (str(p.get("paper_url") or "").strip() for p in (paper_a, paper_b))
        if url_a and url_b and url_a != url_b:
            return False
    title_a, title_b = normalize_title(paper_a.get("title", "")), normalize_title(paper_b.get("title", ""))
    return bool(title_a and title_a == title_b and _authors_compatible(paper_a, paper_b))


def _bridge_merge_compatible(rec_a: Dict, rec_b: Dict) -> bool:
    """Return True when two candidate slots can safely collapse through a shared bridging paper."""
    if _pending_identity(rec_a) or _pending_identity(rec_b):
        return False
    if has_formal_doi(rec_a) and has_formal_doi(rec_b):
        if normalize_doi(rec_a.get("doi", "")) != normalize_doi(rec_b.get("doi", "")):
            return False
    ax_a = effective_arxiv_id(rec_a)
    ax_b = effective_arxiv_id(rec_b)
    if ax_a and ax_b and ax_a != ax_b:
        return False
    if not _authors_compatible(rec_a, rec_b) or _conflicting_article_pages(rec_a, rec_b):
        return False
    return True


def should_merge_papers(paper_a: Dict, paper_b: Dict) -> bool:
    """采集层与归档守卫共享的唯一身份/版本合并判定谓词（含显式 previous_ids 归并）。"""
    id_a = str(paper_a.get("id") or "").strip().lower()
    id_b = str(paper_b.get("id") or "").strip().lower()
    if id_a and id_b and id_a == id_b:
        return True
    prev_a = {str(x).strip().lower() for x in (paper_a.get("previous_ids") or []) if str(x).strip()}
    prev_b = {str(x).strip().lower() for x in (paper_b.get("previous_ids") or []) if str(x).strip()}
    if (id_a and id_a in prev_b) or (id_b and id_b in prev_a):
        return True
    return bool(
        _direct_identity_match(paper_a, paper_b)
        or wos_preprint_replacement_reason(paper_a, paper_b)
        or formal_preprint_replacement_reason(paper_a, paper_b)
    )


def identity_keys(paper: Dict) -> List[str]:
    """计算候选检索键（DOI / ArXiv ID / 主 ID / 归一化标题），命中后仍须核对身份。"""
    keys = []
    doi = normalize_doi(paper.get("doi", ""))
    arxiv_id = effective_arxiv_id(paper)
    title = normalize_title(paper.get("title", ""))
    if doi:
        keys.append(f"doi:{doi}")
    if arxiv_id:
        keys.append(f"arxiv:{arxiv_id}")
    pid = str(paper.get("id") or "").strip()
    if pid:
        keys.append(f"id:{pid}")
    if title:
        keys.append(f"title:{title}")
    return keys


def source_rank(paper: Dict) -> int:
    """数据源优先级排序分数"""
    rank = 0
    source = paper.get("source", "")
    if source == "semantic_scholar":
        rank += 30
    elif source == "webofscience":
        rank += 35   # SCI/WoS 正式出版与引用元数据；优先替代 arXiv 预印本
    elif source == "crossref":
        rank += 25   # 正式出版元数据，质量高
    elif source == "sciencedirect":
        rank += 23   # 出版商页面，正式发表元数据
    elif source == "openalex":
        rank += 20   # 元数据较全，但可能含预印本
    elif source == "official_journal":
        rank += 24   # 期刊官网元数据与全文入口
    elif source == "cnki":
        rank += 22
    elif source in ("wanfang", "cqvip"):
        rank += 18
    elif source == "openreview":
        rank += 18   # AI 顶会/TMLR 公开审稿与录用平台（自带完整摘要与直链 PDF，高于裸 arXiv，低于正式 DOI 期刊源）
    elif source.startswith("manual_"):
        rank += 16
    if paper.get("doi"):
        rank += 20
    if paper.get("venue") or paper.get("conference"):
        rank += 10
    if paper.get("citation_count") is not None:
        rank += 5
    return rank


def merge_two_papers(paper_a: Dict, paper_b: Dict, finalize_fn: Optional[Callable] = None) -> Dict:
    """合并两篇论文，保留更丰富的元数据。

    Args:
        paper_a: 第一篇论文
        paper_b: 第二篇论文
        finalize_fn: 可选的论文定稿回调函数。如果提供，合并结果会经由此函数处理；
                     如果不提供，跳过定稿（由调用方处理）。
    """
    replacement_reason = (
        wos_preprint_replacement_reason(paper_a, paper_b)
        or formal_preprint_replacement_reason(paper_a, paper_b)
    )
    if replacement_reason:
        primary, secondary = (
            (paper_a, paper_b) if is_formal_published_record(paper_a) else (paper_b, paper_a)
        )
    else:
        # 高优先级作为 primary
        primary, secondary = (paper_b, paper_a) if source_rank(paper_b) >= source_rank(paper_a) else (paper_a, paper_b)

    # Surface arXiv ID embedded in 10.48550/arxiv.* DOIs on secondary before primary DOI overwrites it
    sec_ax = effective_arxiv_id(secondary)
    if sec_ax and not secondary.get("arxiv_id"):
        secondary = dict(secondary)
        secondary["arxiv_id"] = sec_ax
        secondary.setdefault("arxiv_url", f"https://arxiv.org/abs/{sec_ax}")
        secondary.setdefault("preprint_pdf_url", f"https://arxiv.org/pdf/{sec_ax}")

    merged = dict(secondary)
    # 注意：0 和 False 被视为有效值并保留（如 citation_count=0）。
    # 空字符串无法用于主动清空 secondary 字段，但当前数据流不需要此能力。
    merged.update({k: v for k, v in primary.items() if v not in (None, "", [], {})})
    pending = set(primary.get("pending_identifiers") or ()) | set(secondary.get("pending_identifiers") or ())
    if pending:
        merged["pending_identifiers"] = sorted(pending)

    # 成组对齐日期及精度字段，杜绝 secondary 的 month 精度或 published_raw 污染 primary 的精确日期（或反之）
    def _rec_date_rank(rec: Dict) -> tuple[int, int]:
        prec_map = {"day": 3, "month": 2, "year": 1, "unknown": 0}
        st_map = {"reliable": 3, "approximate": 2, "year_only": 1, "unreliable": 0}
        prec = str(rec.get("date_precision") or rec.get("_date_precision") or "").strip().lower()
        st = str(rec.get("date_status") or "").strip().lower()
        if st in ("metadata_created", "metadata_deposited"):
            return 0, 0
        pub = str(rec.get("published") or "").strip()
        if not prec:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub) and st != "year_only":
                prec = "day"
            elif re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", pub):
                prec = "month"
            elif re.fullmatch(r"\d{4}", pub) or st == "year_only":
                prec = "year"
            else:
                prec = "unknown"
        return prec_map.get(prec, 0), st_map.get(st, 0)

    if replacement_reason and str(primary.get("published") or "").strip():
        date_owner = primary
    else:
        p_rank = _rec_date_rank(primary)
        s_rank = _rec_date_rank(secondary)
        if p_rank > s_rank:
            date_owner = primary
        elif s_rank > p_rank:
            date_owner = secondary
        else:
            date_owner = primary if str(primary.get("published") or "").strip() else secondary

    for df in ("published", "date_status", "date_source", "date_precision", "published_raw", "_date_precision"):
        val = date_owner.get(df)
        if val not in (None, "", [], {}):
            merged[df] = val
        else:
            merged.pop(df, None)
    if merged.get("date_precision") == "day":
        merged.pop("published_raw", None)
        merged.pop("_date_precision", None)

    for field in ["authors", "arxiv_id", "arxiv_url", "pdf_url", "preprint_pdf_url", "paper_url", "doi", "venue", "conference"]:
        if not str(merged.get(field) or "").strip():
            merged[field] = str(paper_a.get(field) or "").strip() or str(paper_b.get(field) or "").strip() or ""

    seen_dates = sorted(
        d for d in (paper_a.get("first_seen"), paper_b.get("first_seen"))
        if isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)
    )
    if seen_dates:
        merged["first_seen"] = seen_dates[0]

    cn_seen_dates = sorted(
        d for d in (paper_a.get("chinese_first_seen"), paper_b.get("chinese_first_seen"))
        if isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)
    )
    if cn_seen_dates:
        merged["chinese_first_seen"] = cn_seen_dates[0]
    else:
        merged.pop("chinese_first_seen", None)

    att_vals = [int(p.get("enrich_attempts") or 0) for p in (paper_a, paper_b)]
    if max(att_vals) > 0:
        merged["enrich_attempts"] = max(att_vals)
    else:
        merged.pop("enrich_attempts", None)
    last_attempt_dates = sorted(
        d for d in (paper_a.get("enrich_last_attempt"), paper_b.get("enrich_last_attempt"))
        if isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)
    )
    if last_attempt_dates:
        merged["enrich_last_attempt"] = last_attempt_dates[-1]
    else:
        merged.pop("enrich_last_attempt", None)

    counts = [p.get("citation_count") for p in (paper_a, paper_b)]
    merged["citation_count"] = max((n for n in counts if type(n) in (int, float) and n >= 0), default=None)
    owner = primary if primary.get("citation_count") == merged["citation_count"] else secondary
    if owner.get("citation_source"):
        merged["citation_source"] = owner["citation_source"]
    else:
        merged.pop("citation_source", None)
    merged["keywords"] = list(sorted(set(
        (paper_a.get("keywords") or []) + (paper_b.get("keywords") or [])
    )))
    merged["categories"] = sorted(set((paper_a.get("categories") or []) + (paper_b.get("categories") or [])))
    merged["sources"] = sorted(set(
        (paper_a.get("sources") or [paper_a.get("source", "unknown")])
        + (paper_b.get("sources") or [paper_b.get("source", "unknown")])
    ))
    merged["source"] = primary.get("source") or merged.get("source") or "unknown"

    raw_doi = str(merged.get("doi") or "").strip()
    clean_doi = raw_doi.rstrip(".,; \t")
    if clean_doi and clean_doi != raw_doi:
        merged["doi"] = clean_doi
        raw_id = str(merged.get("id") or "").strip()
        if raw_id.lower() == raw_doi.lower():
            merged["id"] = clean_doi

    prev_ids = set(paper_a.get("previous_ids") or []) | set(paper_b.get("previous_ids") or [])
    final_id = str(merged.get("id") or "").strip()
    for cand_id in (paper_a.get("id"), paper_b.get("id")):
        cid = str(cand_id or "").strip()
        if cid and cid != final_id:
            prev_ids.add(cid)
    if prev_ids:
        merged["previous_ids"] = sorted(prev_ids)

    if replacement_reason:
        # 主记录改为正式出版版本，同时继承并保留预印本的永久 arXiv 链接与 PDF。
        merged["source"] = primary.get("source") or merged.get("source") or "unknown"
        if primary.get("doi") and has_formal_doi(primary):
            merged["doi"] = primary["doi"]
        if primary.get("id"):
            merged["id"] = primary["id"]
        merged["version_status"] = (
            "wos_formal_replaces_arxiv_preprint"
            if primary.get("source") == "webofscience"
            else "formal_replaces_preprint"
        )
        merged["replacement_match"] = replacement_reason
        merged["preprint_published"] = secondary.get("published", "")
        has_conference_type = any(
            "conference" in str(item).lower()
            for item in primary.get("publication_types", [])
        )
        merged["publication_type"] = (
            primary.get("publication_type")
            or ("conference" if has_conference_type else "journal")
        )
        merged["is_preprint"] = False

        # Recompute previous_ids after locking primary['id'] so absorbed preprint ID is guaranteed recorded
        final_id_after = str(merged.get("id") or "").strip()
        all_prev = set(merged.get("previous_ids") or []) | set(paper_a.get("previous_ids") or []) | set(paper_b.get("previous_ids") or [])
        for cand_id in (paper_a.get("id"), paper_b.get("id")):
            cid = str(cand_id or "").strip()
            if cid and cid != final_id_after:
                all_prev.add(cid)
        if all_prev:
            merged["previous_ids"] = sorted(all_prev)

    # Preserve direct PDF URL if primary lacked one and secondary had one (archive_guard non-regression)
    if not any(is_direct_pdf_url(str(merged.get(k) or "").strip()) for k in ("pdf_url", "preprint_pdf_url")):
        for cand in (primary, secondary):
            for k in ("pdf_url", "preprint_pdf_url"):
                v = str(cand.get(k) or "").strip()
                if v and is_direct_pdf_url(v):
                    target_k = "preprint_pdf_url" if "arxiv.org/pdf/" in v.lower() else k
                    if not str(merged.get(target_k) or "").strip():
                        merged[target_k] = v
                    elif not is_direct_pdf_url(str(merged.get("pdf_url") or "").strip()):
                        merged["pdf_url"] = v

    # 摘要及其来源和状态来自同一条记录，避免搜索片段的标记盖过正式摘要。
    for record in (primary, secondary):
        if (record.get("abstract") or "").strip() and record.get("abstract_status") != "unreliable_google_scholar_snippet":
            for field in ("abstract", "abstract_status", "abstract_source"):
                merged.pop(field, None)
                if field in record:
                    merged[field] = record[field]
            break

    # 非 google_scholar 主来源不应保留 unreliable_google_scholar_snippet
    if (
        merged.get("source") != "google_scholar"
        and merged.get("abstract_status") == "unreliable_google_scholar_snippet"
    ):
        merged["abstract_status"] = ""

    if finalize_fn is not None:
        merged = finalize_fn(merged)

    return merged


def merge_paper_list(
    papers: List[Dict],
    finalize_fn: Optional[Callable] = None,
    *,
    prefinalized_prefix: int = 0,
) -> List[Dict]:
    """对论文列表执行去重合并。

    Args:
        papers: 待合并的论文列表
        finalize_fn: 可选的论文定稿回调函数，会在新论文首次加入或与旧记录发生合并时调用。
        prefinalized_prefix: 列表前 N 条为已定稿且规则版本未变的历史记录，未发生合并时跳过重复 finalize_fn。

    Returns:
        去重合并后的论文列表
    """
    merged = []
    title_lens: List[int] = []
    by_key = {}
    preprints_by_surname: Dict[str, Set[int]] = collections.defaultdict(set)
    formal_by_surname: Dict[str, Set[int]] = collections.defaultdict(set)
    wos_preprints: Set[int] = set()
    wos_formals: Set[int] = set()

    def _register(idx: int, rec: Dict, *, cached_keys: Optional[List[str]] = None, cached_surnames: Optional[Set[str]] = None) -> None:
        title_lens[idx] = len(normalize_title(rec.get("title", "")))
        for key in (cached_keys if cached_keys is not None else identity_keys(rec)):
            by_key.setdefault(key, set()).add(idx)
        is_pre = is_preprint_candidate(rec)
        is_for = is_formal_published_record(rec)
        if is_pre or is_for:
            surnames = cached_surnames if cached_surnames is not None else {s for s, _ in extract_valid_author_signatures(rec)}
            if is_pre:
                for sn in surnames:
                    preprints_by_surname[sn].add(idx)
            if is_for:
                for sn in surnames:
                    formal_by_surname[sn].add(idx)
        if _is_arxiv_preprint(rec):
            wos_preprints.add(idx)
        if _is_formal_wos_record(rec):
            wos_formals.add(idx)

    def _unregister(idx: int, rec: Dict) -> None:
        for key in identity_keys(rec):
            if key in by_key:
                by_key[key].discard(idx)
        for sn in {s for s, _ in extract_valid_author_signatures(rec)}:
            preprints_by_surname.get(sn, set()).discard(idx)
            formal_by_surname.get(sn, set()).discard(idx)
        wos_preprints.discard(idx)
        wos_formals.discard(idx)

    archive_ids = {}
    for idx_in, paper in enumerate(papers):
        if idx_in == prefinalized_prefix:
            # A prefix of N input rows may have collapsed into fewer slots.
            # Freeze their IDs so later rekeys cannot lend a new ID this trust.
            archive_ids = {i: rec.get("id") for i, rec in enumerate(merged) if rec.get("id")}
        is_incoming = idx_in >= prefinalized_prefix
        if finalize_fn is not None and is_incoming:
            paper = finalize_fn(paper)
        p_keys = identity_keys(paper)
        candidates = set()
        for key in p_keys:
            candidates.update(by_key.get(key, ()))
        p_surnames: Optional[Set[str]] = None
        if is_incoming:
            len_p = len(normalize_title(paper.get("title", "")))
            fuzzy_pool: Set[int] = set()
            is_pre = is_preprint_candidate(paper)
            is_for = is_formal_published_record(paper)
            if is_pre or is_for:
                p_surnames = {s for s, _ in extract_valid_author_signatures(paper)}
                if is_pre:
                    for sn in p_surnames:
                        fuzzy_pool.update(formal_by_surname.get(sn, ()))
                if is_for:
                    for sn in p_surnames:
                        fuzzy_pool.update(preprints_by_surname.get(sn, ()))
            if _is_arxiv_preprint(paper):
                fuzzy_pool.update(wos_formals)
            if _is_formal_wos_record(paper):
                fuzzy_pool.update(wos_preprints)
            if len_p >= 20 and fuzzy_pool:
                for cand_idx in fuzzy_pool:
                    if cand_idx in candidates:
                        continue
                    len_c = title_lens[cand_idx]
                    if len_c >= 20 and (2 * min(len_p, len_c)) >= 0.94 * (len_p + len_c):
                        candidates.add(cand_idx)
        matched_indices = [
            i
            for i in sorted(candidates)
            if merged[i] is not None
            and (
                _direct_identity_match(
                    merged[i],
                    paper,
                    allow_primary_id=i in archive_ids and archive_ids[i] == paper.get("id"),
                )
                or wos_preprint_replacement_reason(merged[i], paper)
                or formal_preprint_replacement_reason(merged[i], paper)
            )
        ]
        if not matched_indices:
            index = len(merged)
            merged.append(paper)
            title_lens.append(0)
            _register(index, merged[index], cached_keys=p_keys, cached_surnames=p_surnames)
        else:
            keep_idx = matched_indices[0]
            previous = merged[keep_idx]
            _unregister(keep_idx, previous)
            combined = merge_two_papers(previous, paper, finalize_fn=finalize_fn)

            extra_indices = list(matched_indices[1:])
            comb_id = str(combined.get("id") or "").strip()
            if comb_id:
                for j in sorted(by_key.get(f"id:{comb_id}", ())):
                    if j != keep_idx and j not in extra_indices and merged[j] is not None:
                        extra_indices.append(j)

            for extra_idx in extra_indices:
                extra_rec = merged[extra_idx]
                if extra_rec is None:
                    continue
                if not (_bridge_merge_compatible(previous, extra_rec) and _bridge_merge_compatible(combined, extra_rec)):
                    continue
                if not (
                    _direct_identity_match(
                        combined,
                        extra_rec,
                        allow_primary_id=extra_idx in archive_ids and archive_ids[extra_idx] == combined.get("id"),
                    )
                    or wos_preprint_replacement_reason(combined, extra_rec)
                    or formal_preprint_replacement_reason(combined, extra_rec)
                ):
                    continue
                _unregister(extra_idx, extra_rec)
                merged[extra_idx] = None
                archive_ids.pop(extra_idx, None)
                combined = merge_two_papers(combined, extra_rec, finalize_fn=finalize_fn)

            merged[keep_idx] = combined
            _register(keep_idx, merged[keep_idx])
    return [rec for rec in merged if rec is not None]
