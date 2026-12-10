"""通过 CrossRef / Semantic Scholar 补全非 ArXiv 的占位日期（委托受锁与事务保护的修复入口）。"""
from __future__ import annotations

import argparse
import inspect
from pathlib import Path
import re
import sys
import time
from typing import Dict, Iterable, List, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS_DIR = ROOT / "scripts"
for _p in (ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import repair_publication_dates  # noqa: E402
from daily_paper.dates import validate_date  # noqa: E402
from daily_paper.text import normalize_doi  # noqa: E402

DATA_DIR = "data"
_FULL_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def fetch_crossref_date_detail(doi: str) -> Optional[Dict[str, str]]:
    """从 CrossRef 获取真实发表日期与来源语义（区分 published-* 与 created 元数据时间戳）。"""
    clean_doi = normalize_doi(doi or "")
    if not clean_doi:
        return None
    url = f"https://api.crossref.org/works/{clean_doi}"
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "DailyPaper/1.0"})
        if resp.status_code == 200:
            item = (resp.json() or {}).get("message") or {}
            date, dstatus, dsource = repair_publication_dates.extract_crossref_date_with_status(item, "crossref_doi")
            if date:
                return {
                    "published": date,
                    "date_status": dstatus,
                    "publication_date_source": dsource,
                }
    except Exception as e:
        print(f"  CrossRef 查询失败 {doi}: {e}")
    return None


def fetch_crossref_date(doi: str) -> Optional[str]:
    """从 CrossRef 获取完整且有效公历发表日期（仅读取 published-print/published-online/published）。"""
    clean_doi = normalize_doi(doi or "")
    if not clean_doi:
        return None
    url = f"https://api.crossref.org/works/{clean_doi}"
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "DailyPaper/1.0"})
        if resp.status_code == 200:
            data = (resp.json() or {}).get("message") or {}
            for field in ["published-print", "published-online", "published"]:
                date = repair_publication_dates.date_from_crossref_parts(data.get(field) or {})
                if date:
                    return date
    except Exception as e:
        print(f"  CrossRef 查询失败 {doi}: {e}")
    return None


_DEFAULT_FETCH_CROSSREF_DATE = fetch_crossref_date


def fetch_semantic_scholar_date(
    title: str,
    *,
    doi: str = "",
    authors: str = "",
) -> Optional[str]:
    """从 Semantic Scholar 搜索并严格校验 DOI/标题/作者后返回一致且合法的 YYYY-MM-DD 发表日期。"""
    if not title:
        return None
    url = "https://api.semanticscholar.org/graph/v1/paper/search"
    params = {
        "query": title,
        "fields": "title,publicationDate,externalIds,authors",
        "limit": 5,
    }
    paper_ref = {"title": title, "doi": doi, "authors": authors}
    matched: List[Dict[str, str]] = []
    try:
        resp = requests.get(url, params=params, timeout=10)
        if resp.status_code == 200:
            data = resp.json() or {}
            for item in data.get("data") or []:
                if not isinstance(item, dict):
                    continue
                pub_date = validate_date(str(item.get("publicationDate") or "").strip())
                if not pub_date:
                    continue
                ext_ids = item.get("externalIds") or {}
                cand_doi = ext_ids.get("DOI") or ""
                cand_title = str(item.get("title") or "").strip()
                cand_authors = item.get("authors") or []
                if not repair_publication_dates.candidate_matches_paper(
                    paper_ref,
                    cand_title,
                    cand_doi=cand_doi,
                    cand_authors=cand_authors,
                ):
                    continue
                matched.append({"published": pub_date})
    except Exception:
        return None

    chosen = repair_publication_dates.select_consistent_candidate_result(matched)
    return chosen["published"] if chosen else None


_DEFAULT_FETCH_S2_DATE = fetch_semantic_scholar_date


def _is_january_placeholder_target(paper: Dict, month_file: str) -> bool:
    pub = str(paper.get("published") or "")
    source = str(paper.get("source") or "")
    if source == "arxiv" or not pub.endswith("-01-01"):
        return False
    if pub[:7] != month_file or not month_file.endswith("-01"):
        return False
    return repair_publication_dates.is_placeholder_publication_date(pub, month_file, paper=paper)


def run_fix_dates(
    data_dir: str | Path | None = None,
    *,
    dry_run: bool = False,
    delay_crossref: float = 0.5,
    delay_s2: float = 1.0,
) -> Dict[str, int]:
    """使用事务锁修复未确认的占位日期（跳过 day/reliable 元旦记录）并校验日历合法性。"""
    target_dir = Path(data_dir) if data_dir is not None else Path(DATA_DIR)

    def _repair_one(paper: Dict) -> Optional[Dict]:
        doi = str(paper.get("doi") or "").strip()
        title = str(paper.get("title") or "").strip()
        authors = paper.get("authors") or ""

        if doi:
            if fetch_crossref_date is not _DEFAULT_FETCH_CROSSREF_DATE:
                cr_date = validate_date(str(fetch_crossref_date(doi) or "").strip())
                if delay_crossref:
                    time.sleep(delay_crossref)
                if cr_date:
                    return {
                        "published": cr_date,
                        "publication_date_source": "crossref_doi",
                        "date_status": "reliable",
                    }
            else:
                cr_detail = fetch_crossref_date_detail(doi)
                if delay_crossref:
                    time.sleep(delay_crossref)
                if cr_detail and validate_date(cr_detail.get("published", "")):
                    return cr_detail

        if fetch_semantic_scholar_date is not _DEFAULT_FETCH_S2_DATE:
            sig = inspect.signature(fetch_semantic_scholar_date)
            if "doi" in sig.parameters and "authors" in sig.parameters:
                s2_raw = fetch_semantic_scholar_date(title, doi=doi, authors=authors)
            else:
                s2_raw = fetch_semantic_scholar_date(title)
        else:
            s2_raw = fetch_semantic_scholar_date(title, doi=doi, authors=authors)
        if delay_s2:
            time.sleep(delay_s2)
        s2_date = validate_date(str(s2_raw or "").strip())
        if s2_date:
            return {
                "published": s2_date,
                "publication_date_source": "semantic_scholar",
                "date_status": "reliable",
            }
        return None

    summary = repair_publication_dates.repair_dates_in_directory(
        target_dir,
        dry_run=dry_run,
        repair_fn=_repair_one,
        record_filter=_is_january_placeholder_target,
    )
    print(
        f"\n检查: {summary['checked']} 篇，补全: {summary['updated']} 篇，跨桶迁移: {summary['migrated']} 篇"
    )
    return summary


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=None, help="归档数据目录（默认使用当前工作目录下 data）")
    parser.add_argument("--dry-run", action="store_true", help="仅预览不写入文件")
    args = parser.parse_args(list(argv) if argv is not None else None)
    run_fix_dates(data_dir=args.data_dir, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
