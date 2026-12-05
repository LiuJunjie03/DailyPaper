#!/usr/bin/env python3
"""Archive safety guard & lossless record-level merge for CI and local updates.

Commands:
  1. merge-dir --incoming <dir> --target <dir>
     Losslessly merges fetched monthly JSON records from <incoming> into <target>
     by paper identity (id / DOI / arXiv ID) without ever overwriting non-empty
     authors, reliable abstracts, direct PDF URLs, or code links with empty values,
     and drops non-paper artifacts (peer-review stubs, errata, retractions).

  2. verify --against <git-ref> [--data-dir data]
     Compares valid paper metrics (total papers, non-empty authors, reliable
     abstracts, direct PDF URLs) in <data-dir> against <git-ref>:data/ and exits
     non-zero if any metric regressed.
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.classify import is_non_paper_artifact
from daily_paper.merge import merge_two_papers
from daily_paper.normalizer import is_direct_pdf_url
from daily_paper.storage import build_month_index, is_month_file, split_papers_by_month
from daily_paper.text import normalize_arxiv_id, normalize_doi


def _has_authors(paper: Dict) -> bool:
    val = paper.get("authors")
    if isinstance(val, list):
        return any(str(x).strip() for x in val)
    return bool(str(val or "").strip())


def _has_reliable_abstract(paper: Dict) -> bool:
    raw = str(paper.get("abstract") or "").strip()
    return bool(raw) and paper.get("abstract_status") != "unreliable_google_scholar_snippet"


def _has_direct_pdf(paper: Dict) -> bool:
    for key in ("pdf_url", "preprint_pdf_url"):
        val = str(paper.get(key) or "").strip()
        if val and is_direct_pdf_url(val):
            return True
    return False


def compute_archive_metrics(papers: Iterable[Dict]) -> Dict[str, int]:
    total = 0
    authors = 0
    abstracts = 0
    pdfs = 0
    for p in papers:
        if is_non_paper_artifact(p):
            continue
        total += 1
        if _has_authors(p):
            authors += 1
        if _has_reliable_abstract(p):
            abstracts += 1
        if _has_direct_pdf(p):
            pdfs += 1
    return {
        "total_papers": total,
        "non_empty_authors": authors,
        "reliable_abstracts": abstracts,
        "direct_pdfs": pdfs,
    }


def load_dir_papers(data_dir: Path) -> List[Dict]:
    out: List[Dict] = []
    if not data_dir.exists():
        return out
    for mf in sorted(data_dir.iterdir()):
        if not mf.is_file() or not is_month_file(mf.name):
            continue
        rows = json.loads(mf.read_text(encoding="utf-8"))
        if isinstance(rows, list):
            out.extend(rows)
    return out


def load_git_ref_papers(repo_root: Path, git_ref: str) -> List[Dict]:
    ls_out = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-tree", "--name-only", git_ref, "data/"],
        text=True,
        encoding="utf-8",
    )
    out: List[Dict] = []
    for rel in ls_out.splitlines():
        fname = Path(rel).name
        if not is_month_file(fname):
            continue
        raw = subprocess.check_output(
            ["git", "-C", str(repo_root), "show", f"{git_ref}:{rel}"],
            encoding="utf-8",
        )
        rows = json.loads(raw)
        if isinstance(rows, list):
            out.extend(rows)
    return out


def _record_keys(paper: Dict) -> List[str]:
    keys = []
    pid = str(paper.get("id") or "").strip()
    if pid:
        keys.append(f"id:{pid.lower()}")
    for old_id in paper.get("previous_ids") or []:
        oid = str(old_id or "").strip()
        if oid:
            keys.append(f"id:{oid.lower()}")
    doi = normalize_doi(paper.get("doi") or "")
    if doi:
        keys.append(f"doi:{doi}")
    arx = normalize_arxiv_id(paper.get("arxiv_id") or "")
    if arx:
        keys.append(f"arxiv:{arx}")
    return keys


def merge_preserving_enrichments(base: Dict, incoming: Dict) -> Dict:
    """Merge incoming record onto base record without losing enriched fields."""
    merged = merge_two_papers(base, incoming)

    # Never lose authors if either record has them
    if not _has_authors(merged):
        for cand in (base, incoming):
            if _has_authors(cand):
                merged["authors"] = cand["authors"]
                for k in ("authors_source", "authors_enriched_at"):
                    if k in cand:
                        merged[k] = cand[k]
                break

    # Prefer enriched / longer reliable abstract over empty or snippet abstract
    base_good = _has_reliable_abstract(base)
    inc_good = _has_reliable_abstract(incoming)
    if base_good or inc_good:
        chosen = base if (base_good and not inc_good) else incoming if (inc_good and not base_good) else None
        if chosen is None:
            b_abs = str(base.get("abstract") or "").strip()
            i_abs = str(incoming.get("abstract") or "").strip()
            if base.get("abstract_status") == "enriched" and incoming.get("abstract_status") != "enriched":
                chosen = base
            elif len(b_abs) > len(i_abs) + 40:
                chosen = base
            else:
                chosen = incoming if len(i_abs) >= len(b_abs) else base
        merged["abstract"] = chosen["abstract"]
        for k in ("abstract_status", "abstract_source", "abstract_enriched_at"):
            if k in chosen:
                merged[k] = chosen[k]

    # Never lose direct PDF URL, code link, or venue
    for field in ("pdf_url", "preprint_pdf_url", "code_link", "venue"):
        cur_v = str(merged.get(field) or "").strip()
        if field in ("pdf_url", "preprint_pdf_url") and cur_v and not is_direct_pdf_url(cur_v):
            cur_v = ""
        if not cur_v:
            for cand in (base, incoming):
                cand_v = str(cand.get(field) or "").strip()
                if field in ("pdf_url", "preprint_pdf_url") and cand_v and not is_direct_pdf_url(cand_v):
                    continue
                if cand_v:
                    merged[field] = cand_v
                    break

    return merged


def merge_directories(incoming_dir: Path, target_dir: Path) -> Tuple[int, int, int]:
    base_papers = [p for p in load_dir_papers(target_dir) if not is_non_paper_artifact(p)]
    inc_papers = [p for p in load_dir_papers(incoming_dir) if not is_non_paper_artifact(p)]

    records: List[Dict] = []
    key_to_idx: Dict[str, int] = {}

    def _index_record(idx: int, rec: Dict):
        for k in _record_keys(rec):
            key_to_idx[k] = idx

    for p in base_papers:
        idx = len(records)
        records.append(dict(p))
        _index_record(idx, p)

    added = 0
    updated = 0
    for inc in inc_papers:
        match_idx = None
        for k in _record_keys(inc):
            if k in key_to_idx:
                match_idx = key_to_idx[k]
                break
        if match_idx is None:
            idx = len(records)
            records.append(dict(inc))
            _index_record(idx, inc)
            added += 1
        else:
            records[match_idx] = merge_preserving_enrichments(records[match_idx], inc)
            _index_record(match_idx, records[match_idx])
            updated += 1

    month_buckets = split_papers_by_month(records)
    target_dir.mkdir(parents=True, exist_ok=True)
    for existing in list(target_dir.iterdir()):
        if existing.is_file() and is_month_file(existing.name) and existing.stem not in month_buckets:
            existing.unlink()
    for month, items in sorted(month_buckets.items()):
        out_path = target_dir / f"{month}.json"
        out_path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    latest_run_src = incoming_dir / "latest_run.json"
    if latest_run_src.exists():
        shutil.copy2(latest_run_src, target_dir / "latest_run.json")

    build_month_index(str(target_dir))
    return len(records), added, updated


def verify_non_regression(repo_root: Path, data_dir: Path, git_ref: str) -> Tuple[bool, Dict[str, int], Dict[str, int], List[str]]:
    before = compute_archive_metrics(load_git_ref_papers(repo_root, git_ref))
    after = compute_archive_metrics(load_dir_papers(data_dir))
    regressions = []
    for metric in ("total_papers", "non_empty_authors", "reliable_abstracts", "direct_pdfs"):
        if after[metric] < before[metric]:
            regressions.append(f"{metric} regressed: {before[metric]} -> {after[metric]} (delta {after[metric] - before[metric]})")
    return len(regressions) == 0, before, after, regressions


def main() -> int:
    parser = argparse.ArgumentParser(description="DailyPaper archive safety guard & lossless merge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_merge = sub.add_parser("merge-dir", help="Losslessly merge incoming data dir onto target data dir")
    p_merge.add_argument("--incoming", required=True, help="Incoming fetched data directory")
    p_merge.add_argument("--target", default="data", help="Target archive data directory")

    p_verify = sub.add_parser("verify", help="Verify archive metrics did not regress against a git ref")
    p_verify.add_argument("--against", default="origin/main", help="Git ref to compare against")
    p_verify.add_argument("--data-dir", default="data", help="Working archive data directory")
    p_verify.add_argument("--repo-root", default=str(ROOT), help="Git repository root")

    args = parser.parse_args()
    if args.cmd == "merge-dir":
        total, added, updated = merge_directories(Path(args.incoming), Path(args.target))
        print(f"Merged archive cleanly: total={total}, added={added}, updated={updated}")
        return 0

    if args.cmd == "verify":
        ok, before, after, regressions = verify_non_regression(
            Path(args.repo_root), Path(args.data_dir), args.against
        )
        print(f"Archive metrics before ({args.against}): {before}")
        print(f"Archive metrics after  ({args.data_dir}): {after}")
        if not ok:
            for line in regressions:
                print(f"ERROR: {line}", file=sys.stderr)
            return 1
        print("OK: Archive non-regression check passed.")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
