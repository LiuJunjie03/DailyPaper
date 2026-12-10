#!/usr/bin/env python3
"""Repair year-only and default publication dates in monthly data files."""

import argparse
import copy
import json
import re
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import requests

from daily_paper.enrich import request_json as _enrich_request_json, title_matches
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    month_for_paper,
    read_stored_classifier_version,
    recover_pending_migration,
)

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
USER_AGENT = "DailyPaperBot/1.0"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YEAR_RE = re.compile(r"^\d{4}$")


def is_complete_publication_date(value: str) -> bool:
    return bool(DATE_RE.fullmatch(str(value or "")))


def is_placeholder_publication_date(value: str, month: str = "") -> bool:
    value = str(value or "")
    if YEAR_RE.fullmatch(value):
        return True
    if not DATE_RE.fullmatch(value):
        return value.lower() in {"", "unknown", "none"}
    return value.endswith("-01-01") and (not month or value[:7] == month)


# 复用 daily_paper.enrich 的 request_json
request_json = _enrich_request_json


def date_from_crossref_parts(value: Dict) -> str:
    parts = (value or {}).get("date-parts") or []
    if not parts or not parts[0] or len(parts[0]) < 3:
        return ""
    year, month, day = parts[0][:3]
    return f"{year:04d}-{month:02d}-{day:02d}"


def fetch_crossref_date(paper: Dict) -> Optional[Dict]:
    items = []
    doi = (paper.get("doi") or "").strip()
    if doi:
        data = request_json(f"https://api.crossref.org/works/{quote(doi, safe='')}")
        if data:
            items.append((data.get("message") or {}, "crossref_doi"))

    data = request_json(
        "https://api.crossref.org/works",
        params={"query.title": paper.get("title", ""), "rows": 5},
    )
    if data:
        items.extend((item, "crossref_title") for item in ((data.get("message") or {}).get("items") or []))

    for item, source in items:
        title = " ".join(item.get("title") or [])
        if title and not title_matches(paper.get("title", ""), title):
            continue
        for field in ("published-online", "published-print", "published", "created"):
            date = date_from_crossref_parts(item.get(field) or {})
            if date:
                return {
                    "published": date,
                    "publication_date_source": source,
                    "doi": item.get("DOI") or doi,
                }
    return None


def fetch_openalex_date(paper: Dict) -> Optional[Dict]:
    data = request_json(
        "https://api.openalex.org/works",
        params={"search": paper.get("title", ""), "per-page": 5, "mailto": "research@example.com"},
    )
    for item in (data or {}).get("results", []):
        if not title_matches(paper.get("title", ""), item.get("title", "")):
            continue
        date = item.get("publication_date") or ""
        if is_complete_publication_date(date):
            doi = (item.get("doi") or "").replace("https://doi.org/", "")
            return {
                "published": date,
                "publication_date_source": "openalex",
                "doi": doi or paper.get("doi", ""),
                "openalex_id": item.get("id", ""),
            }
    return None


def fetch_arxiv_date(paper: Dict) -> Optional[Dict]:
    arxiv_id = (paper.get("arxiv_id") or paper.get("id") or "").split("v")[0]
    if not arxiv_id or not re.match(r"^\d{4}\.\d{4,5}$", arxiv_id):
        return None
    try:
        response = requests.get(
            "https://export.arxiv.org/api/query",
            params={"id_list": arxiv_id},
            timeout=15,
            headers={"User-Agent": USER_AGENT},
        )
        if response.status_code != 200:
            return None
        match = re.search(r"<published>(\d{4}-\d{2}-\d{2})T", response.text)
        if match:
            return {"published": match.group(1), "publication_date_source": "arxiv"}
    except requests.RequestException:
        return None
    return None


def repair_paper_date(paper: Dict) -> Optional[Dict]:
    fetchers = (fetch_arxiv_date, fetch_crossref_date, fetch_openalex_date)
    for fetcher in fetchers:
        result = fetcher(paper)
        if result and is_complete_publication_date(result.get("published", "")):
            return result
        time.sleep(0.2)
    return None


def iter_month_files(data_dir: Path, months: Iterable[str]) -> Iterable[Path]:
    if months:
        for month in months:
            yield data_dir / f"{month}.json"
        return
    for p in sorted(data_dir.glob("*.json")):
        if is_month_file(p.name):
            yield p


def repair_dates_in_directory(
    data_dir: Path,
    months: Iterable[str] = (),
    dry_run: bool = False,
    repair_fn=repair_paper_date,
    record_filter: Optional[Callable[[Dict, str], bool]] = None,
) -> Dict[str, int]:
    """两阶段并发安全修复占位日期：阶段 1 锁外只读并执行外部查询，阶段 2 锁内先恢复事务日志、重读最新磁盘分桶后跨桶迁桶并事务提交。"""
    source_paths = [p for p in iter_month_files(data_dir, months) if p.exists()]
    pending_patches: List[Tuple[str, str, str, str, Dict]] = []
    total_checked = 0

    for path in source_paths:
        old_month = path.stem
        rows = json.loads(path.read_text(encoding="utf-8"))
        for paper in rows:
            if not is_placeholder_publication_date(paper.get("published", ""), old_month):
                continue
            if record_filter is not None and not record_filter(paper, old_month):
                continue
            total_checked += 1
            work_paper = copy.deepcopy(paper)
            result = repair_fn(work_paper)
            if not result or not is_complete_publication_date(result.get("published", "")):
                continue
            pending_patches.append((
                old_month,
                str(paper.get("id") or "").strip(),
                str(paper.get("published") or ""),
                str(paper.get("title") or ""),
                dict(result),
            ))

    if dry_run:
        updated_cnt = 0
        migrated_cnt = 0
        for old_month, _pid, old_pub, old_title, result in pending_patches:
            new_pub = result.get("published", "")
            new_month = month_for_paper({"published": new_pub})
            if new_pub != old_pub or bool(result.get("publication_date_source")):
                updated_cnt += 1
                print(f"{old_month}.json (dry-run): {old_pub} -> {new_pub} [{new_month}] {old_title}")
            if new_month != old_month:
                migrated_cnt += 1
        return {
            "checked": total_checked,
            "updated": updated_cnt,
            "migrated": migrated_cnt,
            "dry_run": True,
        }

    total_updated = 0
    total_migrated = 0

    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        if not pending_patches:
            return {
                "checked": total_checked,
                "updated": 0,
                "migrated": 0,
                "dry_run": False,
            }

        buckets = load_monthly_data(str(data_dir))
        dirty_months: set[str] = set()

        def _locate_record(pref_month: str, pid: str, orig_pub: str, orig_title: str) -> Tuple[Optional[str], Optional[int]]:
            def _matches(rec: Dict) -> bool:
                if pid:
                    return str(rec.get("id") or "").strip() == pid
                return str(rec.get("title") or "") == orig_title and str(rec.get("published") or "") == orig_pub

            for idx, rec in enumerate(buckets.get(pref_month, [])):
                if _matches(rec):
                    return pref_month, idx
            for m_key, m_rows in buckets.items():
                if m_key == pref_month:
                    continue
                for idx, rec in enumerate(m_rows):
                    if _matches(rec):
                        return m_key, idx
            return None, None

        for old_month, pid, orig_pub, orig_title, result in pending_patches:
            cur_month, target_idx = _locate_record(old_month, pid, orig_pub, orig_title)
            if cur_month is None or target_idx is None:
                continue
            paper = buckets[cur_month][target_idx]
            # 若锁外查询期间已被并发任务修复为完整非占位日期，保留更新后的并发结果
            if not is_placeholder_publication_date(paper.get("published", ""), cur_month):
                continue

            cur_pub = paper.get("published", "")
            paper.update({k: v for k, v in result.items() if v})
            paper["date_status"] = "reliable"
            paper["date_precision"] = "day"
            paper.pop("_date_precision", None)
            paper.pop("published_raw", None)
            new_month = month_for_paper(paper)
            changed_this = paper.get("published") != cur_pub or bool(result.get("publication_date_source"))
            if changed_this:
                total_updated += 1
                print(f"{cur_month}.json: {cur_pub} -> {paper.get('published')} [{new_month}] {paper.get('title')}")
            if new_month != cur_month:
                buckets[cur_month].pop(target_idx)
                dest_rows = buckets.setdefault(new_month, [])
                replaced = False
                if pid:
                    for idx, existing in enumerate(dest_rows):
                        if str(existing.get("id") or "").strip() == pid:
                            dest_rows[idx] = paper
                            replaced = True
                            break
                if not replaced:
                    dest_rows.append(paper)
                dirty_months.update({cur_month, new_month})
                total_migrated += 1
            elif changed_this:
                dirty_months.add(cur_month)

        if dirty_months:
            stored_ver = read_stored_classifier_version(str(data_dir))
            commit_monthly_buckets_transactional(
                data_dir,
                {m: buckets.get(m, []) for m in dirty_months},
                remove_empty=True,
                classifier_version=stored_ver or None,
                rebuild_index=True,
            )

    return {
        "checked": total_checked,
        "updated": total_updated,
        "migrated": total_migrated,
        "dry_run": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(DATA_DIR))
    parser.add_argument("--month", action="append", default=[])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    summary = repair_dates_in_directory(
        Path(args.data_dir),
        months=args.month,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
