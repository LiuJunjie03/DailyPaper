#!/usr/bin/env python3
"""Repair year-only and default publication dates in monthly data files."""

import argparse
import json
import re
import time
from pathlib import Path
from typing import Dict, Iterable, Optional
from urllib.parse import quote

import requests

from daily_paper.enrich import request_json as _enrich_request_json, title_matches
from daily_paper.storage import (
    archive_write_lock,
    build_month_index,
    is_month_file,
    month_for_paper,
    read_stored_classifier_version,
    write_month_json,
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
) -> Dict[str, int]:
    """Repair placeholder publication dates under archive write lock, migrating records safely (write destination before shrinking source)."""
    ctx_cm = archive_write_lock(data_dir)
    with ctx_cm:
        buckets: Dict[str, list] = {}
        dirty_months: set[str] = set()
        dest_months: set[str] = set()

        def _get_bucket(month_key: str) -> list:
            if month_key not in buckets:
                fp = data_dir / f"{month_key}.json"
                buckets[month_key] = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else []
            return buckets[month_key]

        source_paths = [p for p in iter_month_files(data_dir, months) if p.exists()]
        for path in source_paths:
            _get_bucket(path.stem)

        total_checked = 0
        total_updated = 0
        total_migrated = 0

        for path in source_paths:
            old_month = path.stem
            current_rows = list(_get_bucket(old_month))
            retained_rows = []
            for paper in current_rows:
                if not is_placeholder_publication_date(paper.get("published", ""), old_month):
                    retained_rows.append(paper)
                    continue
                total_checked += 1
                result = repair_fn(paper)
                if not result or not is_complete_publication_date(result.get("published", "")):
                    retained_rows.append(paper)
                    continue
                old_pub = paper.get("published", "")
                paper.update({k: v for k, v in result.items() if v})
                paper["date_status"] = "reliable"
                paper["date_precision"] = "day"
                paper.pop("_date_precision", None)
                paper.pop("published_raw", None)
                new_month = month_for_paper(paper)
                changed_this = paper.get("published") != old_pub or bool(result.get("publication_date_source"))
                if changed_this:
                    total_updated += 1
                    print(f"{path.name}: {old_pub} -> {paper.get('published')} [{new_month}] {paper.get('title')}")
                if new_month != old_month:
                    dest_rows = _get_bucket(new_month)
                    pid = str(paper.get("id") or "").strip()
                    replaced = False
                    if pid:
                        for idx, existing in enumerate(dest_rows):
                            if str(existing.get("id") or "").strip() == pid:
                                dest_rows[idx] = paper
                                replaced = True
                                break
                    if not replaced:
                        dest_rows.append(paper)
                    dirty_months.update({old_month, new_month})
                    dest_months.add(new_month)
                    total_migrated += 1
                else:
                    retained_rows.append(paper)
                    if changed_this:
                        dirty_months.add(old_month)
            buckets[old_month] = retained_rows

        if dirty_months and not dry_run:
            # Write destination/migrated-into buckets BEFORE shrinking/removing source buckets so partial crashes never lose keys.
            ordered_months = sorted(dest_months) + sorted(dirty_months - dest_months)
            for m in ordered_months:
                rows = buckets.get(m, [])
                m_path = data_dir / f"{m}.json"
                if rows:
                    write_month_json(m_path, rows)
                elif m_path.exists():
                    m_path.unlink()
            stored_ver = read_stored_classifier_version(str(data_dir))
            build_month_index(str(data_dir), classifier_version=stored_ver or None)

        return {
            "checked": total_checked,
            "updated": total_updated,
            "migrated": total_migrated,
            "dry_run": dry_run,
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
