#!/usr/bin/env python3
"""Enrich unreliable Google Scholar snippets and CNKI records with real abstracts.

The script scans monthly data files and tries trusted sources in this order:
CNKI detail pages for CNKI records; otherwise arXiv, Semantic Scholar,
OpenAlex, Crossref, then publisher metadata.

Legacy 独立 CLI 工具 — 仅作为命令行补全脚本使用。
主流程（fetch_papers.py）通过 daily_paper.enrich 执行补全。
"""

import argparse
import copy
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import requests
import yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.sources.cnki_detail import enrich_cnki_paper
from daily_paper.enrich import request_json, openalex_abstract, title_matches, is_reliable_abstract
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    load_monthly_data,
    month_for_paper,
    read_stored_classifier_version,
    recover_pending_migration,
)
from daily_paper.text import clean_text as clean_abstract


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = ROOT / "config.yaml"
USER_AGENT = "DailyPaper abstract enricher (mailto:example@example.com)"


def complete_date(value: str) -> str:
    value = str(value or "")
    return value if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""


def fetch_arxiv(paper: Dict) -> Optional[Tuple[str, Dict]]:
    arxiv_id = (paper.get("arxiv_id") or "").strip()
    if not arxiv_id:
        match = re.search(r"arxiv\.org/(?:abs|pdf)/([^?#]+)", paper.get("arxiv_url") or paper.get("paper_url") or "")
        arxiv_id = match.group(1).replace(".pdf", "") if match else ""
    if not arxiv_id:
        return None

    try:
        response = requests.get(
            "https://export.arxiv.org/api/query",
            params={"id_list": arxiv_id},
            timeout=20,
            headers={"User-Agent": USER_AGENT},
        )
        if response.status_code != 200:
            return None
        soup = BeautifulSoup(response.text, "xml")
        entry = soup.find("entry")
        if not entry:
            return None
        title_tag = entry.find("title")
        summary_tag = entry.find("summary")
        title = clean_abstract(title_tag.get_text(" ") if title_tag else "")
        abstract = clean_abstract(summary_tag.get_text(" ") if summary_tag else "")
        if title_matches(paper.get("title", ""), title) and is_reliable_abstract(abstract):
            return abstract, {"abstract_source": "arxiv", "arxiv_id": arxiv_id}
    except requests.RequestException:
        return None
    return None


def fetch_semantic_scholar(paper: Dict) -> Optional[Tuple[str, Dict]]:
    data = request_json(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params={
            "query": paper.get("title", ""),
            "fields": "paperId,title,abstract,externalIds,url,openAccessPdf,publicationDate",
            "limit": 3,
        },
    )
    for item in (data or {}).get("data", []):
        abstract = clean_abstract(item.get("abstract") or "")
        if title_matches(paper.get("title", ""), item.get("title", "")) and is_reliable_abstract(abstract):
            ext = item.get("externalIds") or {}
            return abstract, {
                "abstract_source": "semantic_scholar",
                "semantic_scholar_id": item.get("paperId", ""),
                "doi": ext.get("DOI") or paper.get("doi", ""),
                "arxiv_id": ext.get("ArXiv") or paper.get("arxiv_id", ""),
                "published": complete_date(item.get("publicationDate", "")) or paper.get("published", ""),
            }
    return None


def fetch_openalex(paper: Dict) -> Optional[Tuple[str, Dict]]:
    data = request_json(
        "https://api.openalex.org/works",
        params={"search": paper.get("title", ""), "per-page": 3},
    )
    for item in (data or {}).get("results", []):
        abstract = clean_abstract(openalex_abstract(item.get("abstract_inverted_index")))
        if title_matches(paper.get("title", ""), item.get("title", "")) and is_reliable_abstract(abstract):
            return abstract, {
                "abstract_source": "openalex",
                "doi": (item.get("doi") or "").replace("https://doi.org/", "") or paper.get("doi", ""),
                "openalex_id": item.get("id", ""),
                "published": complete_date(item.get("publication_date", "")) or paper.get("published", ""),
            }
    return None


def fetch_crossref(paper: Dict) -> Optional[Tuple[str, Dict]]:
    doi = (paper.get("doi") or "").strip()
    if doi:
        data = request_json(f"https://api.crossref.org/works/{doi}")
        items = [((data or {}).get("message") or {})]
    else:
        data = request_json(
            "https://api.crossref.org/works",
            params={"query.title": paper.get("title", ""), "rows": 3},
        )
        items = ((data or {}).get("message") or {}).get("items", [])

    for item in items:
        title = " ".join(item.get("title") or [])
        abstract = clean_abstract(item.get("abstract") or "")
        if title_matches(paper.get("title", ""), title) and is_reliable_abstract(abstract):
            return abstract, {
                "abstract_source": "crossref",
                "doi": item.get("DOI") or paper.get("doi", ""),
            }
    return None


def fetch_publisher_meta(paper: Dict) -> Optional[Tuple[str, Dict]]:
    url = paper.get("paper_url") or ""
    if not url.startswith(("http://", "https://")):
        return None
    try:
        response = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
        if response.status_code != 200:
            return None
        soup = BeautifulSoup(response.text, "lxml")
        selectors = [
            ("meta", {"name": "citation_abstract"}),
            ("meta", {"name": "dc.description"}),
            ("meta", {"name": "description"}),
            ("meta", {"property": "og:description"}),
        ]
        for tag_name, attrs in selectors:
            tag = soup.find(tag_name, attrs=attrs)
            abstract = clean_abstract(tag.get("content", "") if tag else "")
            if is_reliable_abstract(abstract):
                return abstract, {"abstract_source": "publisher_meta"}
    except requests.RequestException:
        return None
    return None


FETCHERS = [
    fetch_arxiv,
    fetch_semantic_scholar,
    fetch_openalex,
    fetch_crossref,
    fetch_publisher_meta,
]


def safe_print(text: str):
    sys.stdout.buffer.write(str(text).encode("utf-8", errors="replace") + b"\n")
    sys.stdout.flush()


def iter_month_files(data_dir: Path) -> Iterable[Path]:
    return sorted(data_dir.glob("????-??.json"))


def load_config(path: Path) -> Dict:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def needs_enrichment(paper: Dict, include_cnki: bool = True) -> bool:
    if paper.get("abstract_status") == "unreliable_google_scholar_snippet":
        return True
    if not str(paper.get("authors") or "").strip():
        return True
    if not (paper.get("abstract") or "").strip():
        if paper.get("source") == "cnki":
            return bool(include_cnki and paper.get("paper_url"))
        return True
    return False


def enrich_paper(
    paper: Dict,
    delay: float,
    top_config: Optional[Dict] = None,
    cnki_config: Optional[Dict] = None,
    cnki_session: Optional[requests.Session] = None,
) -> Optional[Dict]:
    if paper.get("source") == "cnki" and top_config and cnki_config:
        before = (paper.get("abstract") or "").strip()
        updated = enrich_cnki_paper(top_config, paper, cnki_config, session=cnki_session)
        after = (updated.get("abstract") or "").strip()
        if after and after != before:
            return updated
        return None

    for fetcher in FETCHERS:
        try:
            result = fetcher(paper)
        except Exception as exc:
            safe_print(f"[warn] {fetcher.__name__} failed for {paper.get('title')}: {exc}")
            result = None
        if delay:
            time.sleep(delay)
        if not result:
            continue
        abstract, metadata = result
        paper["abstract"] = abstract
        paper["abstract_status"] = "enriched"
        paper["abstract_enriched_at"] = datetime.now(timezone.utc).isoformat()
        for key, value in metadata.items():
            if value:
                paper[key] = value
        return paper
    return None


def run_enrich_abstracts(
    data_dir: Path,
    config: Dict,
    *,
    limit: int = 0,
    dry_run: bool = False,
    delay: float = 0.8,
    no_cnki: bool = False,
) -> Dict[str, int]:
    cnki_config = (config.get("sources", {}) or {}).get("cnki", {})
    cnki_enabled = bool(cnki_config and not no_cnki)
    cnki_session = requests.Session() if cnki_enabled else None
    attempted = enriched = 0
    pending_patches: List[Tuple[str, str, Dict, Dict]] = []

    for path in iter_month_files(data_dir):
        papers = json.loads(path.read_text(encoding="utf-8"))
        old_month = path.stem
        for paper in papers:
            if not needs_enrichment(paper, include_cnki=not no_cnki):
                continue
            if limit and attempted >= limit:
                break
            attempted += 1
            orig = copy.deepcopy(paper)
            work = copy.deepcopy(paper)
            updated = enrich_paper(
                work,
                delay,
                top_config=config,
                cnki_config=cnki_config,
                cnki_session=cnki_session,
            )
            if updated:
                enriched += 1
                pending_patches.append((old_month, str(paper.get("id") or "").strip(), orig, updated))
                safe_print(f"[ok] {work.get('title')} <- {work.get('abstract_source')}")
            else:
                safe_print(f"[missing] {paper.get('title')}")
        if limit and attempted >= limit:
            break

    written_months = 0
    if pending_patches and not dry_run:
        with archive_write_lock(data_dir):
            recover_pending_migration(data_dir)
            disk_buckets = load_monthly_data(str(data_dir))
            dirty_months: Set[str] = set()

            def _find_rec(preferred_month: str, paper_id: str) -> Tuple[Optional[str], Optional[int]]:
                if not paper_id:
                    return None, None
                for idx, rec in enumerate(disk_buckets.get(preferred_month, [])):
                    if str(rec.get("id") or "").strip() == paper_id:
                        return preferred_month, idx
                for m_key, rows in disk_buckets.items():
                    if m_key == preferred_month:
                        continue
                    for idx, rec in enumerate(rows):
                        if str(rec.get("id") or "").strip() == paper_id:
                            return m_key, idx
                return None, None

            for old_month, pid, orig, updated in pending_patches:
                cur_month, target_idx = _find_rec(old_month, pid)
                if cur_month is None or target_idx is None:
                    continue
                rec = disk_buckets[cur_month][target_idx]
                cur_abs = str(rec.get("abstract") or "").strip()
                abs_modified_concurrently = (
                    rec.get("abstract") != orig.get("abstract")
                    or rec.get("abstract_status") != orig.get("abstract_status")
                )
                if (
                    abs_modified_concurrently
                    and rec.get("abstract_status") != "unreliable_google_scholar_snippet"
                    and is_reliable_abstract(cur_abs)
                ):
                    continue

                rec_changed = False
                for key in ("abstract", "abstract_status", "abstract_enriched_at", "abstract_source"):
                    if key in updated and updated[key] and rec.get(key) != updated[key]:
                        rec[key] = updated[key]
                        rec_changed = True
                for fk, fval in updated.items():
                    if fk in ("abstract", "abstract_status", "abstract_enriched_at", "abstract_source"):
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
                else:
                    dirty_months.add(cur_month)

            if dirty_months:
                stored_ver = read_stored_classifier_version(str(data_dir))
                written_months = commit_monthly_buckets_transactional(
                    data_dir,
                    {m: disk_buckets.get(m, []) for m in dirty_months},
                    remove_empty=True,
                    classifier_version=stored_ver or None,
                    rebuild_index=True,
                )

    return {"attempted": attempted, "enriched": enriched, "written_months": written_months, "dry_run": int(dry_run)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(DATA_DIR))
    parser.add_argument("--limit", type=int, default=0, help="Maximum records to attempt; 0 means all.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--delay", type=float, default=0.8)
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--no-cnki", action="store_true", help="Skip CNKI detail-page enrichment.")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    config = load_config(Path(args.config))
    res = run_enrich_abstracts(
        data_dir,
        config,
        limit=args.limit,
        dry_run=args.dry_run,
        delay=args.delay,
        no_cnki=args.no_cnki,
    )
    safe_print(json.dumps({"attempted": res["attempted"], "enriched": res["enriched"], "dry_run": args.dry_run}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
