#!/usr/bin/env python3
"""统一元数据补全脚本 — 按优先级补全日期和摘要。

优先级（日期 & 摘要）：
  arXiv → CrossRef DOI → CrossRef 标题 → OpenAlex → Semantic Scholar → 出版商网页

用法：
  python scripts/enrich_metadata.py                       # 补全所有
  python scripts/enrich_metadata.py --only dates          # 仅日期
  python scripts/enrich_metadata.py --only abstracts      # 仅摘要
  python scripts/enrich_metadata.py --month 2026-01       # 单月
  python scripts/enrich_metadata.py --dry-run             # 预览
  python scripts/enrich_metadata.py --limit 20            # 限制篇数

Legacy 独立 CLI 工具 — 仅作为命令行补全脚本使用。
主流程（fetch_papers.py）通过 daily_paper.enrich 执行补全。
"""

import argparse
import copy
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

from daily_paper.date_identity import (
    candidate_matches_paper,
    date_from_crossref_parts,
    extract_crossref_date_with_status,
    select_consistent_candidate_result,
)
from daily_paper.dates import validate_date
from daily_paper.enrich import request_json, title_matches, openalex_abstract, is_reliable_abstract
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    month_for_paper,
    read_stored_classifier_version,
    recover_pending_migration,
)
from daily_paper.text import clean_text, normalize_doi

# ── 路径常量 ──────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
USER_AGENT = "DailyPaperBot/1.0"
_TODAY_DATE = datetime.now(timezone.utc).date()
TODAY = _TODAY_DATE.strftime("%Y-%m-%d")


# ═══════════════════════════════════════════════════════════
#  共享工具函数
# ═══════════════════════════════════════════════════════════

def safe_print(text: str):
    """安全打印（处理编码问题）"""
    sys.stdout.buffer.write(str(text).encode("utf-8", errors="replace") + b"\n")
    sys.stdout.flush()


def complete_date(value: str) -> str:
    """返回完整且经公历校验的 YYYY-MM-DD 日期，不合法则返回空字符串"""
    value = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}", value):
        return validate_date(f"{value}-01")
    return validate_date(value)


# ═══════════════════════════════════════════════════════════
#  日期 Fetcher 函数（优先级从高到低）
# ═══════════════════════════════════════════════════════════

def _extract_arxiv_id(paper: Dict) -> str:
    """从论文记录中提取 arXiv ID"""
    aid = (paper.get("arxiv_id") or "").strip()
    if not aid:
        match = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})",
                          paper.get("arxiv_url") or paper.get("paper_url") or "")
        aid = match.group(1) if match else ""
    return aid.split("v")[0] if aid else ""


def fetch_arxiv_date(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 arXiv API 获取精确发布日期（权威来源）"""
    arxiv_id = _extract_arxiv_id(paper)
    if not arxiv_id:
        return None
    try:
        resp = requests.get(
            "https://export.arxiv.org/api/query",
            params={"id_list": arxiv_id},
            timeout=15, headers={"User-Agent": USER_AGENT},
        )
        if resp.status_code != 200:
            return None
        match = re.search(r"<published>(\d{4}-\d{2}-\d{2})T", resp.text)
        if match:
            date = match.group(1)
            return date, {"date_source": "arxiv", "arxiv_id": arxiv_id}
    except requests.RequestException:
        pass
    return None


def _date_from_crossref_parts(value: Dict) -> str:
    """从 CrossRef date-parts 提取经严格公历校验的 YYYY-MM-DD 日期。"""
    return date_from_crossref_parts(value)


def fetch_crossref_date(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 CrossRef 获取发布日期。优先 DOI 直查，其次经身份核验的标题搜索。"""
    doi = normalize_doi(paper.get("doi") or "")

    # DOI 直查（高优先级）
    if doi:
        data = request_json(f"https://api.crossref.org/works/{quote(doi, safe='')}")
        item = (data or {}).get("message") or {}
        if item:
            item_title = " ".join(item.get("title") or []).strip()
            item_doi = normalize_doi(item.get("DOI") or "") or doi
            item_authors = item.get("author") or []
            title_ok = (not item_title) or candidate_matches_paper(
                paper, item_title, cand_doi=item_doi, cand_authors=item_authors
            )
            if title_ok:
                date, dstatus, dsource = extract_crossref_date_with_status(item, "crossref_doi")
                if date:
                    dprec = "day" if dstatus == "reliable" else "metadata"
                    return date, {
                        "date_source": dsource,
                        "date_status": dstatus,
                        "date_precision": dprec,
                        "doi": item_doi,
                    }

    # 标题搜索（次优先级：严格校验 DOI / 标题 / 作者 + 多候选日期一致性）
    data = request_json(
        "https://api.crossref.org/works",
        params={"query.title": paper.get("title", ""), "rows": 5},
    )
    matched: List[Dict] = []
    for item in ((data or {}).get("message") or {}).get("items") or []:
        title = " ".join(item.get("title") or []).strip()
        cand_doi = item.get("DOI") or ""
        cand_authors = item.get("author") or []
        if not candidate_matches_paper(paper, title, cand_doi=cand_doi, cand_authors=cand_authors):
            continue
        date, dstatus, dsource = extract_crossref_date_with_status(item, "crossref_title")
        if date:
            matched.append({
                "published": date,
                "date_source": dsource,
                "date_status": dstatus,
                "date_precision": "day" if dstatus == "reliable" else "metadata",
                "doi": normalize_doi(cand_doi) or doi,
            })
    best = select_consistent_candidate_result(matched)
    if not best:
        return None
    pub = best["published"]
    meta = {k: v for k, v in best.items() if k != "published"}
    return pub, meta


def fetch_openalex_date(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 OpenAlex 获取发布日期（严格核验 DOI/标题/作者及多候选日期一致性）"""
    data = request_json(
        "https://api.openalex.org/works",
        params={"search": paper.get("title", ""), "per-page": 5,
                "mailto": os.environ.get("CROSSREF_MAILTO", "")},
    )
    orig_doi = normalize_doi(paper.get("doi") or "")
    matched: List[Dict] = []
    for item in (data or {}).get("results", []):
        cand_doi = (item.get("doi") or "").replace("https://doi.org/", "")
        cand_authors = [
            {"name": (a.get("author") or {}).get("display_name") or ""}
            for a in (item.get("authorships") or [])
            if isinstance(a, dict)
        ]
        if not candidate_matches_paper(paper, item.get("title", ""), cand_doi=cand_doi, cand_authors=cand_authors):
            continue
        date = validate_date(str(item.get("publication_date") or "").strip())
        if date:
            matched.append({
                "published": date,
                "date_source": "openalex",
                "date_status": "approximate",
                "date_precision": "day",
                "doi": normalize_doi(cand_doi) or orig_doi,
                "openalex_id": item.get("id", ""),
            })
    best = select_consistent_candidate_result(matched)
    if not best:
        return None
    pub = best["published"]
    meta = {k: v for k, v in best.items() if k != "published"}
    return pub, meta


def fetch_semantic_scholar_date(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 Semantic Scholar 获取发布日期（严格核验 DOI/标题/作者及多候选日期一致性）"""
    data = request_json(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params={"query": paper.get("title", ""), "limit": 5,
                "fields": "paperId,title,authors,publicationDate,externalIds"},
    )
    orig_doi = normalize_doi(paper.get("doi") or "")
    matched: List[Dict] = []
    for item in (data or {}).get("data", []):
        ext = item.get("externalIds") or {}
        cand_doi = ext.get("DOI") or ""
        cand_authors = item.get("authors") or []
        if not candidate_matches_paper(paper, item.get("title", ""), cand_doi=cand_doi, cand_authors=cand_authors):
            continue
        date = validate_date(str(item.get("publicationDate") or "").strip())
        if date:
            matched.append({
                "published": date,
                "date_source": "semantic_scholar",
                "date_status": "approximate",
                "date_precision": "day",
                "semantic_scholar_id": item.get("paperId", ""),
                "doi": normalize_doi(cand_doi) or orig_doi,
                "arxiv_id": ext.get("ArXiv") or paper.get("arxiv_id", ""),
            })
    best = select_consistent_candidate_result(matched)
    if not best:
        return None
    pub = best["published"]
    meta = {k: v for k, v in best.items() if k != "published"}
    return pub, meta


# 日期 fetcher 列表（按优先级）
DATE_FETCHERS = [
    fetch_arxiv_date,
    fetch_crossref_date,
    fetch_openalex_date,
    fetch_semantic_scholar_date,
]


# ═══════════════════════════════════════════════════════════
#  摘要 Fetcher 函数（优先级从高到低）
# ═══════════════════════════════════════════════════════════

def fetch_arxiv_abstract(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 arXiv API 获取摘要（权威来源）"""
    arxiv_id = _extract_arxiv_id(paper)
    if not arxiv_id:
        return None
    try:
        resp = requests.get(
            "https://export.arxiv.org/api/query",
            params={"id_list": arxiv_id},
            timeout=20, headers={"User-Agent": USER_AGENT},
        )
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "xml")
        entry = soup.find("entry")
        if not entry:
            return None
        title_tag = entry.find("title")
        summary_tag = entry.find("summary")
        title = clean_text(title_tag.get_text(" ") if title_tag else "")
        abstract = clean_text(summary_tag.get_text(" ") if summary_tag else "")
        if title_matches(paper.get("title", ""), title) and is_reliable_abstract(abstract):
            return abstract, {"abstract_source": "arxiv", "arxiv_id": arxiv_id}
    except requests.RequestException:
        pass
    return None


def fetch_semantic_scholar_abstract(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 Semantic Scholar 获取摘要"""
    data = request_json(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params={"query": paper.get("title", ""),
                "fields": "paperId,title,authors,abstract,externalIds,publicationDate",
                "limit": 5},
    )
    for item in (data or {}).get("data", []):
        ext = item.get("externalIds") or {}
        cand_doi = ext.get("DOI") or ""
        cand_authors = item.get("authors") or []
        abstract = clean_text(item.get("abstract") or "")
        if candidate_matches_paper(paper, item.get("title", ""), cand_doi=cand_doi, cand_authors=cand_authors) and is_reliable_abstract(abstract):
            return abstract, {
                "abstract_source": "semantic_scholar",
                "semantic_scholar_id": item.get("paperId", ""),
                "doi": normalize_doi(cand_doi) or paper.get("doi", ""),
                "arxiv_id": ext.get("ArXiv") or paper.get("arxiv_id", ""),
            }
    return None


def fetch_openalex_abstract(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 OpenAlex 获取摘要"""
    data = request_json(
        "https://api.openalex.org/works",
        params={"search": paper.get("title", ""), "per-page": 5,
                "mailto": os.environ.get("CROSSREF_MAILTO", "")},
    )
    for item in (data or {}).get("results", []):
        cand_doi = (item.get("doi") or "").replace("https://doi.org/", "")
        cand_authors = [
            {"name": (a.get("author") or {}).get("display_name") or ""}
            for a in (item.get("authorships") or [])
            if isinstance(a, dict)
        ]
        abstract = clean_text(openalex_abstract(item.get("abstract_inverted_index")))
        if candidate_matches_paper(paper, item.get("title", ""), cand_doi=cand_doi, cand_authors=cand_authors) and is_reliable_abstract(abstract):
            return abstract, {
                "abstract_source": "openalex",
                "doi": normalize_doi(cand_doi) or paper.get("doi", ""),
                "openalex_id": item.get("id", ""),
            }
    return None


def fetch_crossref_abstract(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从 CrossRef 获取摘要"""
    doi = (paper.get("doi") or "").strip()
    if doi:
        data = request_json(f"https://api.crossref.org/works/{quote(doi, safe='')}")
        items = [((data or {}).get("message") or {})]
    else:
        data = request_json(
            "https://api.crossref.org/works",
            params={"query.title": paper.get("title", ""), "rows": 5},
        )
        items = ((data or {}).get("message") or {}).get("items", [])

    for item in items:
        title = " ".join(item.get("title") or [])
        cand_doi = item.get("DOI") or ""
        cand_authors = item.get("author") or []
        abstract = clean_text(item.get("abstract") or "")
        if candidate_matches_paper(paper, title, cand_doi=cand_doi, cand_authors=cand_authors) and is_reliable_abstract(abstract):
            return abstract, {
                "abstract_source": "crossref",
                "doi": normalize_doi(cand_doi) or paper.get("doi", ""),
            }
    return None


def fetch_publisher_meta(paper: Dict) -> Optional[Tuple[str, Dict]]:
    """从出版商网页 meta 标签获取摘要（最低优先级）"""
    url = paper.get("paper_url") or ""
    if not url.startswith(("http://", "https://")):
        return None
    try:
        resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")
        for tag_name, attrs in [
            ("meta", {"name": "citation_abstract"}),
            ("meta", {"name": "dc.description"}),
            ("meta", {"name": "description"}),
            ("meta", {"property": "og:description"}),
        ]:
            tag = soup.find(tag_name, attrs=attrs)
            abstract = clean_text(tag.get("content", "") if tag else "")
            if is_reliable_abstract(abstract):
                return abstract, {"abstract_source": "publisher_meta"}
    except requests.RequestException:
        pass
    return None


# 摘要 fetcher 列表（按优先级）
ABSTRACT_FETCHERS = [
    fetch_arxiv_abstract,
    fetch_semantic_scholar_abstract,
    fetch_openalex_abstract,
    fetch_crossref_abstract,
    fetch_publisher_meta,
]


# ═══════════════════════════════════════════════════════════
#  MetadataEnricher 类
# ═══════════════════════════════════════════════════════════

class MetadataEnricher:
    """统一元数据补全器"""

    def __init__(self, data_dir: Path = DATA_DIR, delay: float = 0.8):
        self.data_dir = data_dir
        self.delay = delay
        self.stats = {
            "date_attempted": 0,
            "date_enriched": 0,
            "date_written": 0,
            "date_skipped_conflict": 0,
            "abstract_attempted": 0,
            "abstract_enriched": 0,
            "abstract_written": 0,
            "abstract_skipped_conflict": 0,
        }

    @staticmethod
    def _date_quality_rank(paper: Dict) -> Tuple[int, int]:
        st = str(paper.get("date_status") or "").strip().lower()
        st_rank = 2 if st == "reliable" else (1 if st == "approximate" else 0)
        prec = str(paper.get("date_precision") or paper.get("_date_precision") or "").strip().lower()
        if prec == "day":
            prec_rank = 3
        elif prec == "month":
            prec_rank = 2
        elif prec == "year":
            prec_rank = 1
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(paper.get("published") or "").strip()):
            prec_rank = 3
        else:
            prec_rank = 0
        return (st_rank, prec_rank)

    # ── 判断是否需要补全 ──

    def needs_date_enrichment(self, paper: Dict) -> bool:
        """判断论文是否需要日期补全"""
        # 已有可靠来源的跳过
        if paper.get("date_status") == "reliable":
            return False
        pub = str(paper.get("published", "") or "").strip()
        # 无日期
        if not pub or pub in ("unknown", "none"):
            return True
        # 只有年份（4位数字）
        if re.fullmatch(r"\d{4}", pub):
            return True
        prec = str(paper.get("date_precision") or paper.get("_date_precision") or "").strip().lower()
        if prec in ("year", "month", "unknown"):
            return True
        # YYYY-01-01 占位日期：仅放行 arXiv 或明确为 day 精度且来自可靠源的真实元旦日期
        if pub.endswith("-01-01"):
            src = str(paper.get("date_source") or "").strip().lower()
            if src == "arxiv":
                return False
            if prec == "day" and src in ("crossref", "crossref_doi", "semantic_scholar"):
                return False
            return True
        return False

    def needs_abstract_enrichment(self, paper: Dict) -> bool:
        """判断论文是否需要摘要补全"""
        status = paper.get("abstract_status", "")
        if status == "unreliable_google_scholar_snippet":
            return True
        # 摘要字段为空
        if not (paper.get("abstract") or "").strip():
            return True
        return False

    # ── 核心补全逻辑 ──

    def enrich_date(self, paper: Dict) -> bool:
        """尝试从多个来源补全日期，返回是否成功"""
        for fetcher in DATE_FETCHERS:
            try:
                result = fetcher(paper)
            except Exception as exc:
                safe_print(f"  [warn] {fetcher.__name__} 失败: {exc}")
                result = None
            if self.delay:
                time.sleep(self.delay)
            if not result:
                continue
            new_date, metadata = result
            new_date = validate_date(str(new_date or "").strip())
            if not new_date:
                continue
            # 校验：不允许未来日期
            if datetime.strptime(new_date, "%Y-%m-%d").date() > _TODAY_DATE:
                continue
            old_date = paper.get("published", "")
            paper["published"] = new_date
            # 日期可靠性与精度判定（严格保留 metadata_created / metadata_deposited 语义）
            source = str(metadata.get("date_source", "") or "")
            meta_status = str(metadata.get("date_status") or "").strip().lower()
            meta_prec = str(metadata.get("date_precision") or "").strip().lower()
            if meta_status in ("metadata_created", "metadata_deposited"):
                paper["date_status"] = meta_status
                paper["date_precision"] = meta_prec or "metadata"
                paper.pop("_date_precision", None)
                paper.pop("published_raw", None)
            elif meta_status == "reliable" or source in ("arxiv", "crossref_doi"):
                paper["date_status"] = "reliable"
                paper["date_precision"] = meta_prec or "day"
                paper.pop("_date_precision", None)
                paper.pop("published_raw", None)
            else:
                paper["date_status"] = meta_status or "approximate"
                paper["date_precision"] = meta_prec or "day"
            # 合并额外元数据
            for key, value in metadata.items():
                if value and key not in ("date_source", "date_status", "date_precision"):
                    if not paper.get(key):  # 不覆盖已有值
                        paper[key] = value
            paper["date_source"] = source
            paper["date_enriched_at"] = datetime.now(timezone.utc).isoformat()
            safe_print(f"  日期: {old_date} → {new_date} ({source})")
            return True
        return False

    def enrich_abstract(self, paper: Dict) -> bool:
        """尝试从多个来源补全摘要，返回是否成功"""
        for fetcher in ABSTRACT_FETCHERS:
            try:
                result = fetcher(paper)
            except Exception as exc:
                safe_print(f"  [warn] {fetcher.__name__} 失败: {exc}")
                result = None
            if self.delay:
                time.sleep(self.delay)
            if not result:
                continue
            abstract, metadata = result
            paper["abstract"] = abstract
            paper["abstract_status"] = "enriched"
            paper["abstract_enriched_at"] = datetime.now(timezone.utc).isoformat()
            # 合并额外元数据
            for key, value in metadata.items():
                if value and not paper.get(key):
                    paper[key] = value
            source = metadata.get("abstract_source", "unknown")
            safe_print(f"  摘要: ← {source} ({len(abstract)} 字符)")
            return True
        return False

    def enrich_paper(self, paper: Dict, only: str = "") -> bool:
        """对单篇论文执行补全。only 空字符串=全部, dates=仅日期, abstracts=仅摘要"""
        changed = False

        if only in ("", "dates") and self.needs_date_enrichment(paper):
            self.stats["date_attempted"] += 1
            if self.enrich_date(paper):
                self.stats["date_enriched"] += 1
                changed = True

        if only in ("", "abstracts") and self.needs_abstract_enrichment(paper):
            self.stats["abstract_attempted"] += 1
            if self.enrich_abstract(paper):
                self.stats["abstract_enriched"] += 1
                changed = True

        return changed

    # ── 批量执行 ──

    def run(self, months=None, dry_run=False, only="", limit=0):
        """批量处理月度数据文件（锁外网络查询，锁内跨桶定位并按字段质量冲突检测后事务写回）。"""
        pending_patches: List[Tuple[str, str, Dict, Dict, bool, bool]] = []
        for path in self._iter_files(months):
            papers = json.loads(path.read_text(encoding="utf-8"))
            old_month = path.stem
            for paper in papers:
                if limit and (self.stats["date_attempted"] + self.stats["abstract_attempted"]) >= limit:
                    break
                pid = str(paper.get("id") or "").strip()
                title = paper.get("title", "")[:60]
                if self.needs_date_enrichment(paper) or self.needs_abstract_enrichment(paper):
                    safe_print(f"\n[{pid[:20]}] {title}")
                    orig = copy.deepcopy(paper)
                    work = copy.deepcopy(paper)
                    date_changed = False
                    abs_changed = False
                    if only in ("", "dates") and self.needs_date_enrichment(work):
                        self.stats["date_attempted"] += 1
                        if self.enrich_date(work):
                            self.stats["date_enriched"] += 1
                            date_changed = True
                    if only in ("", "abstracts") and self.needs_abstract_enrichment(work):
                        self.stats["abstract_attempted"] += 1
                        if self.enrich_abstract(work):
                            self.stats["abstract_enriched"] += 1
                            abs_changed = True
                    if date_changed or abs_changed:
                        pending_patches.append((old_month, pid, orig, work, date_changed, abs_changed))
            if limit and (self.stats["date_attempted"] + self.stats["abstract_attempted"]) >= limit:
                break

        _DATE_KEYS = {"published", "date_status", "date_precision", "_date_precision", "published_raw", "date_source", "date_enriched_at"}
        _ABS_KEYS = {"abstract", "abstract_status", "abstract_enriched_at"}

        if pending_patches and not dry_run:
            with archive_write_lock(self.data_dir):
                recover_pending_migration(self.data_dir)
                disk_buckets: Dict[str, List[Dict]] = load_monthly_data(str(self.data_dir))
                dirty_months: Set[str] = set()

                def _find_record(preferred_month: str, paper_id: str) -> Tuple[Optional[str], Optional[int]]:
                    if not paper_id:
                        return None, None
                    pref_rows = disk_buckets.get(preferred_month, [])
                    for idx, rec in enumerate(pref_rows):
                        if str(rec.get("id") or "").strip() == paper_id:
                            return preferred_month, idx
                    for m_key, rows in disk_buckets.items():
                        if m_key == preferred_month:
                            continue
                        for idx, rec in enumerate(rows):
                            if str(rec.get("id") or "").strip() == paper_id:
                                return m_key, idx
                    return None, None

                def _id_snap(row: Dict) -> Tuple[str, str, str, str]:
                    raw_a = row.get("authors")
                    a_str = (
                        ", ".join(str(x).strip() for x in raw_a if str(x).strip())
                        if isinstance(raw_a, list)
                        else str(raw_a or "").strip()
                    )
                    return (
                        normalize_doi(row.get("doi") or ""),
                        str(row.get("title") or "").strip(),
                        a_str,
                        str(row.get("arxiv_id") or "").strip().lower(),
                    )

                for old_month, pid, orig, work, date_changed, abs_changed in pending_patches:
                    cur_month, target_idx = _find_record(old_month, pid)
                    if cur_month is None or target_idx is None:
                        continue
                    rec = disk_buckets[cur_month][target_idx]
                    orig_doi, orig_title, orig_authors, orig_arxiv = _id_snap(orig)
                    cur_doi, cur_title, cur_authors, cur_arxiv = _id_snap(rec)

                    # 若标题/作者被修改，或 DOI / arXiv ID 被并发改写为新的非空标识，则整条补丁作废
                    hard_identity_drift = (
                        cur_title != orig_title
                        or cur_authors != orig_authors
                        or (cur_doi != orig_doi and bool(cur_doi))
                        or (cur_arxiv != orig_arxiv and bool(cur_arxiv))
                    )
                    if hard_identity_drift:
                        if date_changed:
                            self.stats["date_skipped_conflict"] += 1
                        if abs_changed:
                            self.stats["abstract_skipped_conflict"] += 1
                        safe_print(f"  [conflict-skip:identity] 锁内身份字段已变更，跳过陈旧补丁 [{pid[:24]}]")
                        continue

                    # 即使原 DOI/arXiv 仅被并发清空（尚未填入新值），基于旧标识查得的日期补丁也必须放弃
                    date_identity_drift = (cur_doi != orig_doi or cur_arxiv != orig_arxiv)
                    rec_changed = False

                    if date_changed:
                        date_modified_concurrently = (
                            rec.get("published") != orig.get("published")
                            or rec.get("date_status") != orig.get("date_status")
                            or rec.get("date_precision") != orig.get("date_precision")
                        )
                        if date_identity_drift or (date_modified_concurrently and self._date_quality_rank(rec) >= self._date_quality_rank(work)):
                            self.stats["date_skipped_conflict"] += 1
                            safe_print(f"  [conflict-skip:date] 保留锁内更新后的更优日期或清空后标识 [{pid[:24]}]")
                        else:
                            for fk in _DATE_KEYS:
                                if fk in work:
                                    rec[fk] = work[fk]
                                elif fk in orig and fk not in work:
                                    rec.pop(fk, None)
                            self.stats["date_written"] += 1
                            rec_changed = True

                    if abs_changed:
                        abs_modified_concurrently = (
                            rec.get("abstract") != orig.get("abstract")
                            or rec.get("abstract_status") != orig.get("abstract_status")
                        )
                        cur_abs = str(rec.get("abstract") or "").strip()
                        if (
                            abs_modified_concurrently
                            and rec.get("abstract_status") != "unreliable_google_scholar_snippet"
                            and is_reliable_abstract(cur_abs)
                        ):
                            self.stats["abstract_skipped_conflict"] += 1
                            safe_print(f"  [conflict-skip:abstract] 保留锁内更新后的可靠摘要 [{pid[:24]}]")
                        else:
                            for fk in _ABS_KEYS:
                                if fk in work:
                                    rec[fk] = work[fk]
                            self.stats["abstract_written"] += 1
                            rec_changed = True

                    # 仅补全本轮补全真实新增或变更过的附属字段，绝不把旧快照 orig 中原本存在、但已被并发任务清空的脏字段填回
                    for fk, fval in work.items():
                        if fk in _DATE_KEYS or fk in _ABS_KEYS:
                            continue
                        if fk in ("doi", "arxiv_id") and ((fk == "doi" and cur_doi != orig_doi) or (fk == "arxiv_id" and cur_arxiv != orig_arxiv)):
                            continue
                        if not fval or rec.get(fk):
                            continue
                        if fk in orig and orig.get(fk) == fval:
                            continue
                        rec[fk] = fval
                        rec_changed = True

                    if not rec_changed:
                        continue

                    new_month = month_for_paper(rec)
                    if new_month != cur_month:
                        disk_buckets[cur_month].pop(target_idx)
                        dest_rows = disk_buckets.setdefault(new_month, [])
                        existing_idx = next(
                            (i for i, r in enumerate(dest_rows) if pid and str(r.get("id") or "").strip() == pid),
                            None,
                        )
                        if existing_idx is not None:
                            dest_rows[existing_idx] = rec
                        else:
                            dest_rows.append(rec)
                        dirty_months.update({cur_month, new_month})
                        safe_print(f"  跨桶迁移: {cur_month} -> {new_month} [{pid[:24]}]")
                    else:
                        dirty_months.add(cur_month)

                if dirty_months:
                    stored_ver = read_stored_classifier_version(str(self.data_dir))
                    commit_monthly_buckets_transactional(
                        self.data_dir,
                        {m: disk_buckets[m] for m in dirty_months},
                        remove_empty=True,
                        classifier_version=stored_ver or None,
                    )
                    safe_print(f"  事务性保存 {len(dirty_months)} 个受影响分桶并重建索引")

        safe_print(f"\n统计: {json.dumps(self.stats, ensure_ascii=False)}")
        if dry_run:
            safe_print("(dry-run 模式，未写入文件)")

    def _iter_files(self, months=None) -> Iterable[Path]:
        if months:
            for m in months:
                p = self.data_dir / f"{m}.json"
                if p.exists():
                    yield p
        else:
            for p in sorted(self.data_dir.iterdir()):
                if p.is_file() and is_month_file(p.name):
                    yield p


# ═══════════════════════════════════════════════════════════
#  CLI 入口
# ═══════════════════════════════════════════════════════════

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(DATA_DIR))
    parser.add_argument("--month", action="append", default=[], help="指定月份，如 2026-01")
    parser.add_argument("--dry-run", action="store_true", help="预览模式，不写入文件")
    parser.add_argument("--only", choices=["dates", "abstracts"], default="",
                        help="只补全日期或摘要")
    parser.add_argument("--delay", type=float, default=0.8, help="API 请求间隔（秒）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 篇（0=全部）")
    args = parser.parse_args()

    enricher = MetadataEnricher(data_dir=Path(args.data_dir), delay=args.delay)
    enricher.run(months=args.month, dry_run=args.dry_run,
                 only=args.only, limit=args.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
