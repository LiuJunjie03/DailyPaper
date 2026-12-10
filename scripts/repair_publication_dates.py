#!/usr/bin/env python3
"""Repair year-only and default publication dates in monthly data files."""

import argparse
import copy
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import requests

from daily_paper.dates import validate_date
from daily_paper.enrich import request_json as _enrich_request_json, title_matches
from daily_paper.merge import _author_signature, _split_authors
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    month_for_paper,
    read_stored_classifier_version,
    recover_pending_migration,
)
from daily_paper.text import normalize_doi

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
USER_AGENT = "DailyPaperBot/1.0"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YEAR_RE = re.compile(r"^\d{4}$")


def is_complete_publication_date(value: str) -> bool:
    """严格校验字符串是否为真实有效的公历 YYYY-MM-DD 日期（拒绝 2024-02-30 / 2023-02-29 等非法日历日期）。"""
    return bool(validate_date(str(value or "").strip()))


def is_placeholder_publication_date(value: str, month: str = "", paper: Optional[Dict] = None) -> bool:
    """判断日期是否为待修复占位日期（保护已确认日精度且可靠的元旦发表日期）。"""
    value = str(value or "").strip()
    if YEAR_RE.fullmatch(value):
        return True
    if not DATE_RE.fullmatch(value):
        return value.lower() in {"", "unknown", "none"}
    if not validate_date(value):
        return True
    if not (value.endswith("-01-01") and (not month or value[:7] == month)):
        return False
    if paper is not None:
        precision = str(paper.get("date_precision") or paper.get("_date_precision") or "").strip().lower()
        status = str(paper.get("date_status") or "").strip().lower()
        pub_raw = str(paper.get("published_raw") or "").strip()
        src = str(paper.get("publication_date_source") or paper.get("date_source") or "").strip().lower()
        raw_is_coarse = bool(pub_raw and (re.fullmatch(r"\d{4}", pub_raw) or re.fullmatch(r"\d{4}-\d{2}", pub_raw)))
        src_is_unreliable = src in {
            "year_only",
            "placeholder",
            "crossref_created",
            "crossref_title_created",
            "crossref_deposited",
        } or src.endswith(("_created", "_deposited"))
        if precision == "day" and status == "reliable" and not raw_is_coarse and not src_is_unreliable:
            return False
    return True


def _extract_surnames_and_initials(raw_authors: Any) -> List[Tuple[str, str]]:
    if not raw_authors:
        return []
    parts: List[str] = []
    if isinstance(raw_authors, list):
        for item in raw_authors:
            if isinstance(item, dict):
                given = str(item.get("given") or "").strip()
                family = str(item.get("family") or "").strip()
                full = str(item.get("name") or item.get("fullname") or "").strip()
                if family and given:
                    parts.append(f"{given} {family}")
                elif full:
                    parts.append(full)
                elif family:
                    parts.append(family)
            elif item:
                parts.extend(_split_authors(str(item)))
    else:
        parts.extend(_split_authors(str(raw_authors)))

    ignored = {"anonymous", "unknown", "et", "al", "and", "the", "none"}
    sigs: List[Tuple[str, str]] = []
    for part in parts:
        sn, init = _author_signature(part)
        if len(sn) >= 2 and sn not in ignored:
            sigs.append((sn, init))
        for zh in re.findall(r"[\u3400-\u9fff]{2,}", part):
            if zh not in ignored:
                sigs.append((zh, ""))
    return sigs


def candidate_matches_paper(
    paper: Dict,
    cand_title: str,
    *,
    cand_doi: str = "",
    cand_authors: Any = None,
) -> bool:
    """严格核验标题检索返回候选是否属于同一篇论文（DOI / 标题 / 作者姓氏不得冲突）。"""
    orig_doi = normalize_doi(paper.get("doi") or "")
    c_doi = normalize_doi(cand_doi or "")
    if orig_doi and c_doi and orig_doi != c_doi:
        return False

    orig_title = str(paper.get("title") or "").strip()
    c_title = str(cand_title or "").strip()
    if not c_title or not title_matches(orig_title, c_title):
        return False

    orig_sigs = _extract_surnames_and_initials(paper.get("authors"))
    cand_sigs = _extract_surnames_and_initials(cand_authors)
    if orig_sigs and cand_sigs:
        surnames_a = {s for s, _ in orig_sigs}
        surnames_b = {s for s, _ in cand_sigs}
        if not (surnames_a & surnames_b):
            return False
        if len(orig_sigs) == 1 and len(cand_sigs) == 1:
            (_, init_a), (_, init_b) = orig_sigs[0], cand_sigs[0]
            if init_a and init_b and init_a != init_b:
                return False

    return True


def select_consistent_candidate_result(candidates: List[Dict]) -> Optional[Dict]:
    """当标题检索产出多个通过身份校验的候选时，仅在合法日期无冲突时采纳；日期冲突则留待人工核实。"""
    valid = [c for c in candidates if isinstance(c, dict) and is_complete_publication_date(c.get("published", ""))]
    if not valid:
        return None
    distinct_dates = {str(c["published"]) for c in valid}
    if len(distinct_dates) > 1:
        return None
    return valid[0]


# 复用 daily_paper.enrich 的 request_json
request_json = _enrich_request_json


def date_from_crossref_parts(value: Dict) -> str:
    parts = (value or {}).get("date-parts") or []
    if not parts or not parts[0] or len(parts[0]) < 3:
        return ""
    try:
        year, month, day = int(parts[0][0]), int(parts[0][1]), int(parts[0][2])
    except (TypeError, ValueError):
        return ""
    return validate_date(f"{year:04d}-{month:02d}-{day:02d}")


def extract_crossref_date_with_status(item: Dict, source_prefix: str = "crossref") -> Tuple[str, str, str]:
    """区分 Crossref 真实发表日与元数据 created/deposited 时间戳，返回 (date, date_status, source_label)。"""
    for field in ("published-online", "published-print", "published"):
        date = date_from_crossref_parts((item or {}).get(field) or {})
        if date:
            return date, "reliable", source_prefix
    created_date = date_from_crossref_parts((item or {}).get("created") or {})
    if created_date:
        return created_date, "metadata_created", f"{source_prefix}_created"
    deposited_date = date_from_crossref_parts((item or {}).get("deposited") or {})
    if deposited_date:
        return deposited_date, "metadata_deposited", f"{source_prefix}_deposited"
    return "", "", ""


def fetch_crossref_date(paper: Dict) -> Optional[Dict]:
    doi = normalize_doi(paper.get("doi") or "")
    if doi:
        data = request_json(f"https://api.crossref.org/works/{quote(doi, safe='')}")
        item = (data or {}).get("message") or {}
        if item:
            date, dstatus, dsource = extract_crossref_date_with_status(item, "crossref_doi")
            if date:
                return {
                    "published": date,
                    "publication_date_source": dsource,
                    "date_status": dstatus,
                    "doi": normalize_doi(item.get("DOI") or "") or doi,
                }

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
                "publication_date_source": dsource,
                "date_status": dstatus,
                "doi": normalize_doi(cand_doi) or doi,
            })
    return select_consistent_candidate_result(matched)


def fetch_openalex_date(paper: Dict) -> Optional[Dict]:
    data = request_json(
        "https://api.openalex.org/works",
        params={"search": paper.get("title", ""), "per-page": 5, "mailto": "research@example.com"},
    )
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
        date = item.get("publication_date") or ""
        if is_complete_publication_date(date):
            matched.append({
                "published": date,
                "publication_date_source": "openalex",
                "date_status": "reliable",
                "doi": normalize_doi(cand_doi) or normalize_doi(paper.get("doi") or ""),
                "openalex_id": item.get("id", ""),
            })
    return select_consistent_candidate_result(matched)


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
            if not is_placeholder_publication_date(paper.get("published", ""), old_month, paper=paper):
                continue
            if record_filter is not None and not record_filter(paper, old_month):
                continue
            total_checked += 1
            work_paper = copy.deepcopy(paper)
            result = repair_fn(work_paper)
            if not result or not is_complete_publication_date(result.get("published", "")):
                continue
            cleaned_result = dict(result)
            cleaned_result["published"] = validate_date(str(cleaned_result["published"]).strip())
            if not cleaned_result["published"]:
                continue
            pending_patches.append((
                old_month,
                str(paper.get("id") or "").strip(),
                str(paper.get("published") or ""),
                str(paper.get("title") or ""),
                cleaned_result,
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
            # 若锁外查询期间已被并发任务修复为完整非占位日期（含 day/reliable 元旦），保留更新后的并发结果
            if not is_placeholder_publication_date(paper.get("published", ""), cur_month, paper=paper):
                continue
            if not is_complete_publication_date(result.get("published", "")):
                continue

            cur_pub = paper.get("published", "")
            resolved_status = str(result.get("date_status") or "reliable").strip() or "reliable"
            paper.update({k: v for k, v in result.items() if v})
            paper["date_status"] = resolved_status
            if resolved_status == "reliable":
                paper["date_precision"] = "day"
            else:
                paper["date_precision"] = result.get("date_precision") or "day"
            if result.get("publication_date_source"):
                paper["date_source"] = result["publication_date_source"]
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
