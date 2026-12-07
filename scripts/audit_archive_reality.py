#!/usr/bin/env python3
"""Quarterly / on-demand DailyPaper archive composition & duplicate diagnostic tool.

Usage:
    python scripts/audit_archive_reality.py [--data-dir data] [--months 12] [--json-out report.json]
"""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.classify import (
    is_intelligent_cfd_paper,
    is_non_paper_artifact,
    is_relevant_paper,
)
from daily_paper.storage import load_monthly_data
from daily_paper.text import normalize_arxiv_id, normalize_doi, normalize_title


def audit_archive(data_dir: str | Path, recent_months_limit: int = 12) -> Dict[str, Any]:
    month_map = load_monthly_data(str(data_dir))
    all_records: List[Tuple[str, Dict[str, Any]]] = [
        (m, rec) for m in sorted(month_map.keys()) for rec in month_map[m]
    ]

    total = len(all_records)
    no_abstract = 0
    pure_fluid_no_ml = 0
    tagged_icfd = 0
    tagged_icfd_without_ml = 0
    tagged_frontier = 0
    passes_strict_icfd = 0
    fails_current_relevant: List[Dict[str, Any]] = []
    non_paper_hits: List[Dict[str, Any]] = []
    by_source: collections.Counter[str] = collections.Counter()

    by_norm_doi: Dict[str, List[Tuple[str, Dict[str, Any]]]] = collections.defaultdict(list)
    by_norm_arxiv: Dict[str, List[Tuple[str, Dict[str, Any]]]] = collections.defaultdict(list)
    by_norm_title: Dict[str, List[Tuple[str, Dict[str, Any]]]] = collections.defaultdict(list)
    monthly_stats: Dict[str, Dict[str, int]] = {}

    for month, rec in all_records:
        tags = rec.get("tags") or []
        src = str(rec.get("source") or "unknown")
        by_source[src] += 1
        if not str(rec.get("abstract") or "").strip():
            no_abstract += 1

        rel_now = is_relevant_paper(rec)
        if not rel_now:
            fails_current_relevant.append({
                "month": month,
                "id": rec.get("id"),
                "source": src,
                "title": rec.get("title", ""),
                "tags": tags,
            })
        if is_non_paper_artifact(rec):
            non_paper_hits.append({
                "month": month,
                "id": rec.get("id"),
                "source": src,
                "title": rec.get("title", ""),
            })

        has_ml_tag = "机器学习" in tags
        has_icfd_tag = "流体力学 / 智能CFD" in tags
        has_frontier_tag = any(str(t).startswith("前沿算法") for t in tags)
        strict_icfd = is_intelligent_cfd_paper(rec)

        if has_icfd_tag:
            tagged_icfd += 1
            if not has_ml_tag:
                tagged_icfd_without_ml += 1
        if has_frontier_tag:
            tagged_frontier += 1
        if strict_icfd:
            passes_strict_icfd += 1
        if not has_icfd_tag and not has_frontier_tag and not has_ml_tag:
            pure_fluid_no_ml += 1

        if re.fullmatch(r"\d{4}-\d{2}", month):
            st = monthly_stats.setdefault(
                month,
                {
                    "total": 0,
                    "pure_fluid": 0,
                    "tagged_icfd": 0,
                    "strict_icfd": 0,
                    "tagged_frontier": 0,
                    "fails_relevant": 0,
                },
            )
            st["total"] += 1
            if not has_icfd_tag and not has_frontier_tag and not has_ml_tag:
                st["pure_fluid"] += 1
            if has_icfd_tag:
                st["tagged_icfd"] += 1
            if strict_icfd:
                st["strict_icfd"] += 1
            if has_frontier_tag:
                st["tagged_frontier"] += 1
            if not rel_now:
                st["fails_relevant"] += 1

        nd = normalize_doi(rec.get("doi") or "")
        if nd and not nd.startswith("10.48550/arxiv."):
            by_norm_doi[nd].append((month, rec))
        na = normalize_arxiv_id(rec.get("arxiv_id") or "")
        if na:
            by_norm_arxiv[na].append((month, rec))
        nt = normalize_title(rec.get("title") or "")
        if len(nt) >= 25:
            by_norm_title[nt].append((month, rec))

    dup_doi = {k: v for k, v in by_norm_doi.items() if len(v) > 1}
    dup_arxiv = {k: v for k, v in by_norm_arxiv.items() if len(v) > 1}
    dup_title = {k: v for k, v in by_norm_title.items() if len(v) > 1}

    preprint_journal_twins = 0
    same_type_title_dups = 0
    for items in dup_title.values():
        has_pre = any(r.get("is_preprint") or r.get("source") == "arxiv" for _, r in items)
        has_pub = any(not r.get("is_preprint") and r.get("source") != "arxiv" for _, r in items)
        if has_pre and has_pub:
            preprint_journal_twins += 1
        else:
            same_type_title_dups += 1

    recent_months = sorted(monthly_stats.keys())[-max(1, recent_months_limit):]
    return {
        "total_papers": total,
        "month_files": len(month_map),
        "sources": dict(by_source),
        "missing_abstract": no_abstract,
        "pure_fluid_no_ml": pure_fluid_no_ml,
        "tagged_icfd": tagged_icfd,
        "tagged_icfd_without_ml": tagged_icfd_without_ml,
        "tagged_frontier": tagged_frontier,
        "passes_strict_icfd": passes_strict_icfd,
        "fails_current_relevant_count": len(fails_current_relevant),
        "fails_current_relevant_samples": fails_current_relevant[:20],
        "non_paper_artifact_count": len(non_paper_hits),
        "duplicate_doi_groups": len(dup_doi),
        "duplicate_doi_extra_records": sum(len(v) - 1 for v in dup_doi.values()),
        "duplicate_arxiv_groups": len(dup_arxiv),
        "duplicate_arxiv_extra_records": sum(len(v) - 1 for v in dup_arxiv.values()),
        "duplicate_title_groups": len(dup_title),
        "duplicate_title_extra_records": sum(len(v) - 1 for v in dup_title.values()),
        "preprint_journal_twin_groups": preprint_journal_twins,
        "same_type_title_dup_groups": same_type_title_dups,
        "recent_monthly": {m: monthly_stats[m] for m in recent_months},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit DailyPaper archive composition, tag purity, and duplicates")
    parser.add_argument("--data-dir", default=str(ROOT / "data"), help="Archive data directory (default: data/)")
    parser.add_argument("--months", type=int, default=12, help="Number of recent YYYY-MM months to display")
    parser.add_argument("--json-out", default="", help="Optional path to save structured JSON report")
    args = parser.parse_args()

    rep = audit_archive(args.data_dir, recent_months_limit=args.months)
    tot = max(1, rep["total_papers"])

    print(f"=== ARCHIVE REALITY AUDIT: {rep['total_papers']} papers across {rep['month_files']} files ===")
    print(f"Sources: {rep['sources']}")
    print(f"Missing abstract: {rep['missing_abstract']} ({rep['missing_abstract'] * 100 / tot:.1f}%)")
    print(f"1. Pure Traditional Fluid (no ML): {rep['pure_fluid_no_ml']} ({rep['pure_fluid_no_ml'] * 100 / tot:.1f}%)")
    print(
        f"2. Tagged '流体力学 / 智能CFD': {rep['tagged_icfd']} ({rep['tagged_icfd'] * 100 / tot:.1f}%) "
        f"[without '机器学习': {rep['tagged_icfd_without_ml']}] | Tagged '前沿算法': {rep['tagged_frontier']}"
    )
    print(f"3. Passes strict is_intelligent_cfd_paper(): {rep['passes_strict_icfd']} ({rep['passes_strict_icfd'] * 100 / tot:.1f}%)")
    print(f"4. Fails current is_relevant_paper(): {rep['fails_current_relevant_count']}")
    print(f"5. Matches is_non_paper_artifact(): {rep['non_paper_artifact_count']}")
    print(f"6. Exact DOI duplicate groups: {rep['duplicate_doi_groups']} (extra: {rep['duplicate_doi_extra_records']})")
    print(f"7. Exact ArXiv duplicate groups: {rep['duplicate_arxiv_groups']} (extra: {rep['duplicate_arxiv_extra_records']})")
    print(
        f"8. Normalized-title duplicate groups (len>=25): {rep['duplicate_title_groups']} "
        f"(extra: {rep['duplicate_title_extra_records']}; preprint+journal twins: {rep['preprint_journal_twin_groups']}, "
        f"same-type: {rep['same_type_title_dup_groups']})"
    )

    print("\n=== RECENT MONTHLY BREAKDOWN ===")
    print("Month   | Total | PureFluid | Tagged_ICFD | Strict_ICFD | Frontier | FailsRelevant")
    for m, st in rep["recent_monthly"].items():
        print(
            f"{m} | {st['total']:5d} | {st['pure_fluid']:9d} | {st['tagged_icfd']:11d} | "
            f"{st['strict_icfd']:11d} | {st['tagged_frontier']:8d} | {st['fails_relevant']:13d}"
        )

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nSaved JSON audit report to: {out_p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
