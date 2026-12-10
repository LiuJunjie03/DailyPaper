#!/usr/bin/env python3
"""Historical archive deduplication & legacy noise cleanup with human-review manifest.

Rules:
1. Auto-merge exact `arxiv_id` duplicates and same-title (`ratio >= 0.94`) duplicates ONLY when:
   - Not a Comment / Reply / Discussion / Erratum title;
   - At least one author surname overlaps (and single-author initials do not conflict);
   - Both records have known 4-digit publication years within `|year_a - year_b| <= 2`;
   - At most ONE distinct formal publisher DOI exists in the group (preprint/repository DOIs such as
     arXiv `10.48550/arxiv.*`, SSRN `10.2139/ssrn.*`, Preprints.org `10.20944/preprints*`,
     Research Square `10.21203/rs.*`, bioRxiv `10.1101/*`/`10.64898/*`, Authorea/ESSOAr `10.22541/*`,
     ChemRxiv `10.26434/chemrxiv.*`, EarthArXiv `10.31223/*`, Zenodo `10.5281/zenodo.*`, and
     Figshare supplement `10.60893/figshare.*` yield to the formal journal DOI; pairs with two
     distinct formal conference/journal DOIs are held back for human review).
2. Always keep the formal published record as primary, inherit missing arXiv/PDF/abstract/author
   fields from the preprint, and record all absorbed record IDs in `previous_ids`.
3. Emit a structured Markdown review manifest (`reports/archive_dedup_review.md`) for every
   held-back group so zero ambiguous pairs are silently collapsed.
"""

from __future__ import annotations

import argparse
import collections
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.classify import compute_classifier_version, is_relevant_paper
from daily_paper.merge import _author_signature, _publication_year, _split_authors, merge_two_papers, source_rank
from daily_paper.normalizer import finalize_paper, is_direct_pdf_url
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    load_monthly_data,
    month_for_paper,
    recover_pending_migration,
)
from daily_paper.text import normalize_arxiv_id, normalize_doi, normalize_title

PREPRINT_OR_REPO_DOI_PREFIXES = (
    "10.48550/arxiv.",
    "10.2139/ssrn.",
    "10.20944/preprints",
    "10.21203/rs.",
    "10.1101/",
    "10.64898/",
    "10.22541/",
    "10.26434/chemrxiv.",
    "10.31223/",
    "10.5281/zenodo.",
    "10.60893/figshare.",
)

COMMENT_OR_REPLY_PREFIXES = (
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

IGNORED_AUTHOR_TOKENS = {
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
    nd = normalize_doi(doi or "")
    return bool(nd) and nd.startswith(PREPRINT_OR_REPO_DOI_PREFIXES)


def has_formal_doi(paper: Dict[str, Any]) -> bool:
    nd = normalize_doi(paper.get("doi") or "")
    return bool(nd) and not is_preprint_or_repo_doi(nd)


def effective_arxiv_id(paper: Dict[str, Any]) -> str:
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
    return low.startswith(COMMENT_OR_REPLY_PREFIXES)


def extract_author_signatures(paper: Dict[str, Any]) -> List[Tuple[str, str]]:
    sigs: List[Tuple[str, str]] = []
    raw_authors = paper.get("authors") or ""
    if isinstance(raw_authors, list):
        raw_authors = "; ".join(str(x) for x in raw_authors)
    for part in _split_authors(str(raw_authors)):
        sn, init = _author_signature(part)
        if len(sn) >= 2 and sn not in IGNORED_AUTHOR_TOKENS:
            sigs.append((sn, init))
        for zh in re.findall(r"[\u3400-\u9fff]{2,}", part):
            if zh not in IGNORED_AUTHOR_TOKENS:
                sigs.append((zh, ""))
    return sigs


def authors_share_valid_surname(paper_a: Dict[str, Any], paper_b: Dict[str, Any]) -> Tuple[bool, str]:
    sigs_a = extract_author_signatures(paper_a)
    sigs_b = extract_author_signatures(paper_b)
    if not sigs_a or not sigs_b:
        return False, "missing_or_anonymous_authors"
    surnames_a = {s for s, _ in sigs_a}
    surnames_b = {s for s, _ in sigs_b}
    shared = surnames_a & surnames_b
    if not shared:
        return False, f"disjoint_authors ({sorted(surnames_a)[:2]} vs {sorted(surnames_b)[:2]})"
    # Guard single-author common-surname collision with conflicting given-name initials (e.g. Wei Wang vs Li Wang)
    if len(sigs_a) == 1 and len(sigs_b) == 1:
        (_, init_a), (_, init_b) = sigs_a[0], sigs_b[0]
        if init_a and init_b and init_a != init_b:
            return False, f"single_author_initial_conflict ({sigs_a[0]} vs {sigs_b[0]})"
    return True, f"shared_surnames={sorted(shared)[:3]}"


def _record_priority_tuple(paper: Dict[str, Any]) -> Tuple[int, int, int, int, str]:
    formal_doi = 1 if has_formal_doi(paper) else 0
    not_preprint = 1 if not paper.get("is_preprint") and paper.get("source") != "arxiv" else 0
    has_venue = 1 if str(paper.get("venue") or "").strip() else 0
    return (
        formal_doi,
        not_preprint,
        has_venue,
        source_rank(paper),
        str(paper.get("published") or ""),
    )


def merge_duplicate_cluster(records: List[Dict[str, Any]], config: Dict[str, Any]) -> Dict[str, Any]:
    """Merge a verified duplicate cluster keeping the formal published record as primary and preserving previous_ids."""
    ordered = sorted(records, key=_record_priority_tuple, reverse=True)
    primary = dict(ordered[0])

    # Ensure arXiv IDs embedded only in 10.48550/arxiv.* DOIs are explicitly surfaced before merging
    for rec in ordered:
        ax = effective_arxiv_id(rec)
        if ax and not rec.get("arxiv_id"):
            rec = dict(rec)
            rec["arxiv_id"] = ax

    acc = dict(primary)
    ax0 = effective_arxiv_id(acc)
    if ax0 and not acc.get("arxiv_id"):
        acc["arxiv_id"] = ax0

    for sec in ordered[1:]:
        sec_copy = dict(sec)
        ax_s = effective_arxiv_id(sec_copy)
        if ax_s and not sec_copy.get("arxiv_id"):
            sec_copy["arxiv_id"] = ax_s
            sec_copy.setdefault("arxiv_url", f"https://arxiv.org/abs/{ax_s}")
            sec_copy.setdefault("preprint_pdf_url", f"https://arxiv.org/pdf/{ax_s}")

        merged = merge_two_papers(sec_copy, acc, finalize_fn=None)

        # Explicitly enforce formal primary ownership over preprint/repository fields
        if has_formal_doi(acc) and not has_formal_doi(sec_copy):
            for k in ("id", "doi", "published", "venue", "conference", "source", "paper_url"):
                if str(acc.get(k) or "").strip():
                    merged[k] = acc[k]
            merged["is_preprint"] = False
            if sec_copy.get("published") and not merged.get("preprint_published"):
                merged["preprint_published"] = sec_copy["published"]

        # Never lose a direct PDF URL (archive_guard non-regression invariant)
        has_dir_pdf = any(
            is_direct_pdf_url(str(merged.get(k) or "").strip())
            for k in ("pdf_url", "preprint_pdf_url")
        )
        if not has_dir_pdf:
            for cand in (acc, sec_copy):
                for k in ("pdf_url", "preprint_pdf_url"):
                    v = str(cand.get(k) or "").strip()
                    if v and is_direct_pdf_url(v):
                        target_k = "preprint_pdf_url" if "arxiv.org/pdf/" in v.lower() else k
                        if not str(merged.get(target_k) or "").strip():
                            merged[target_k] = v
                        elif not is_direct_pdf_url(str(merged.get("pdf_url") or "").strip()):
                            merged["pdf_url"] = v

        # Ensure every absorbed record ID + its previous_ids are preserved on merged["previous_ids"]
        final_id = str(merged.get("id") or "").strip()
        prev_ids: Set[str] = set(merged.get("previous_ids") or [])
        for cand in (acc, sec_copy):
            cid = str(cand.get("id") or "").strip()
            if cid and cid != final_id:
                prev_ids.add(cid)
            for pid in cand.get("previous_ids") or []:
                pid_s = str(pid or "").strip()
                if pid_s and pid_s != final_id:
                    prev_ids.add(pid_s)
        if prev_ids:
            merged["previous_ids"] = sorted(prev_ids)

        acc = merged

    # Preserve formal DOI if finalize_paper would otherwise touch anything
    formal_doi_keep = acc.get("doi") if has_formal_doi(acc) else ""
    finalized = finalize_paper(acc, config)
    if formal_doi_keep:
        finalized["doi"] = formal_doi_keep
        finalized["is_preprint"] = False
    return finalized


def evaluate_group_for_auto_merge(records: List[Dict[str, Any]], match_kind: str) -> Tuple[bool, str]:
    """Check whether a duplicate candidate group satisfies all safety gates for automatic merging."""
    if len(records) < 2:
        return False, "singleton"

    # Check Comment / Reply / Discussion titles
    if match_kind != "exact_doi":
        for rec in records:
            if is_comment_or_reply_title(rec.get("title", "")):
                return False, "comment_or_discussion_title"

    # Check distinct formal publisher DOIs (protect conference paper + extended journal paper pairs!)
    formal_dois = {
        normalize_doi(rec.get("doi") or "")
        for rec in records
        if has_formal_doi(rec)
    }
    if len(formal_dois) > 1:
        return False, f"multiple_distinct_formal_dois ({sorted(formal_dois)})"

    # Check pairwise title similarity (for title groups), author surname overlap, and <= 2-year gap
    anchor = records[0]
    anchor_nt = normalize_title(anchor.get("title") or "")
    years = [_publication_year(rec) for rec in records]
    if any(y is None for y in years):
        return False, f"missing_publication_year ({years})"
    valid_years = [int(y) for y in years if y is not None]
    if max(valid_years) - min(valid_years) > 2:
        return False, f"year_gap_gt_2 ({min(valid_years)}..{max(valid_years)})"

    for other in records[1:]:
        if match_kind == "title":
            other_nt = normalize_title(other.get("title") or "")
            ratio = SequenceMatcher(None, anchor_nt, other_nt).ratio()
            if ratio < 0.94:
                return False, f"title_similarity_lt_0.94 ({ratio:.3f})"
        ok_auth, auth_note = authors_share_valid_surname(anchor, other)
        if not ok_auth:
            return False, auth_note

    return True, "passed_all_gates"


def _compute_dedup_plan(
    data_dir: Path,
    config: Dict[str, Any],
    *,
    prune_irrelevant: bool = False,
):
    month_map = load_monthly_data(str(data_dir))
    dirty_months: Set[str] = set()

    # 1. Optional pruning of records failing current is_relevant_paper()
    pruned_irrelevant: List[Tuple[str, Dict[str, Any]]] = []
    if prune_irrelevant:
        for month, rows in list(month_map.items()):
            kept = []
            for rec in rows:
                if not is_relevant_paper(rec):
                    pruned_irrelevant.append((month, rec))
                    dirty_months.add(month)
                else:
                    kept.append(rec)
            month_map[month] = kept

    # Flatten surviving records with stable indices
    flat: List[Tuple[str, int, Dict[str, Any]]] = []
    for month in sorted(month_map.keys()):
        for idx, rec in enumerate(month_map[month]):
            flat.append((month, idx, rec))

    # Union-Find over flat indices for exact_doi, exact_arxiv, and normalized_title (>=25 chars)
    n = len(flat)
    parent = list(range(n))
    edge_reasons: Dict[int, Set[str]] = collections.defaultdict(set)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int, kind: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra > rb:
                ra, rb = rb, ra
            parent[rb] = ra
        edge_reasons[find(a)].add(kind)

    by_doi: Dict[str, List[int]] = collections.defaultdict(list)
    by_arxiv: Dict[str, List[int]] = collections.defaultdict(list)
    by_title: Dict[str, List[int]] = collections.defaultdict(list)

    for i, (_, _, rec) in enumerate(flat):
        nd = normalize_doi(rec.get("doi") or "")
        if nd and not nd.startswith("10.48550/arxiv."):
            by_doi[nd].append(i)
        na = effective_arxiv_id(rec)
        if na:
            by_arxiv[na].append(i)
        nt = normalize_title(rec.get("title") or "")
        if len(nt) >= 25:
            by_title[nt].append(i)

    for indices in by_doi.values():
        for j in indices[1:]:
            union(indices[0], j, "exact_doi")
    for indices in by_arxiv.values():
        for j in indices[1:]:
            union(indices[0], j, "arxiv_id")
    for indices in by_title.values():
        for j in indices[1:]:
            union(indices[0], j, "title")

    clusters: Dict[int, List[int]] = collections.defaultdict(list)
    for i in range(n):
        clusters[find(i)].append(i)

    dup_clusters = {root: idxs for root, idxs in clusters.items() if len(idxs) > 1}

    auto_merged_groups: List[Dict[str, Any]] = []
    review_groups: List[Dict[str, Any]] = []
    remove_locs: Set[Tuple[str, int]] = set()
    insert_records: List[Tuple[str, Dict[str, Any]]] = []

    for root, idxs in sorted(dup_clusters.items()):
        kinds = sorted(edge_reasons.get(root) or {"title"})
        primary_kind = "exact_doi" if "exact_doi" in kinds else ("arxiv_id" if "arxiv_id" in kinds else "title")
        group_entries = [flat[i] for i in idxs]
        group_recs = [rec for _, _, rec in group_entries]

        can_merge, reason = evaluate_group_for_auto_merge(group_recs, primary_kind)
        if can_merge:
            merged_rec = merge_duplicate_cluster(group_recs, config)
            dest_month = month_for_paper(merged_rec)
            for m, orig_idx, _ in group_entries:
                remove_locs.add((m, orig_idx))
                dirty_months.add(m)
            insert_records.append((dest_month, merged_rec))
            dirty_months.add(dest_month)
            auto_merged_groups.append({
                "match_kind": "+".join(kinds),
                "surviving_month": dest_month,
                "surviving_id": merged_rec.get("id"),
                "surviving_doi": merged_rec.get("doi"),
                "previous_ids": merged_rec.get("previous_ids", []),
                "title": merged_rec.get("title", ""),
                "absorbed_count": len(group_recs) - 1,
            })
        else:
            review_groups.append({
                "match_kind": "+".join(kinds),
                "hold_reason": reason,
                "title": group_recs[0].get("title", ""),
                "records": [
                    {
                        "month": m,
                        "id": rec.get("id", ""),
                        "source": rec.get("source", ""),
                        "doi": rec.get("doi", ""),
                        "arxiv_id": effective_arxiv_id(rec),
                        "published": rec.get("published", ""),
                        "venue": rec.get("venue", ""),
                        "authors": str(rec.get("authors") or ""),
                    }
                    for m, _, rec in group_entries
                ],
            })

    return month_map, dirty_months, remove_locs, insert_records, auto_merged_groups, review_groups, pruned_irrelevant


def run_archive_dedup(
    data_dir: Path,
    config: Dict[str, Any],
    *,
    review_manifest_path: Optional[Path] = None,
    prune_irrelevant: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    if dry_run:
        month_map, dirty_months, remove_locs, insert_records, auto_merged_groups, review_groups, pruned_irrelevant = _compute_dedup_plan(
            data_dir, config, prune_irrelevant=prune_irrelevant
        )
        if review_manifest_path is not None:
            _write_review_manifest(review_manifest_path, auto_merged_groups, review_groups, pruned_irrelevant)
        written_files = 0
    else:
        with archive_write_lock(data_dir):
            recover_pending_migration(data_dir)
            month_map, dirty_months, remove_locs, insert_records, auto_merged_groups, review_groups, pruned_irrelevant = _compute_dedup_plan(
                data_dir, config, prune_irrelevant=prune_irrelevant
            )
            if review_manifest_path is not None:
                _write_review_manifest(review_manifest_path, auto_merged_groups, review_groups, pruned_irrelevant)

            written_files = 0
            if dirty_months:
                new_month_map: Dict[str, List[Dict[str, Any]]] = {}
                for month, rows in month_map.items():
                    survivors = [rec for idx, rec in enumerate(rows) if (month, idx) not in remove_locs]
                    new_month_map[month] = survivors
                for dest_month, merged_rec in insert_records:
                    new_month_map.setdefault(dest_month, []).append(merged_rec)

                written_files = commit_monthly_buckets_transactional(
                    data_dir,
                    {month: new_month_map.get(month, []) for month in sorted(dirty_months)},
                    remove_empty=True,
                    classifier_version=compute_classifier_version(config),
                    rebuild_index=True,
                )

    absorbed_total = sum(g["absorbed_count"] for g in auto_merged_groups)
    return {
        "pruned_irrelevant_count": len(pruned_irrelevant),
        "auto_merged_groups": len(auto_merged_groups),
        "absorbed_records": absorbed_total,
        "review_groups": len(review_groups),
        "written_files": written_files,
    }


def _write_review_manifest(
    out_path: Path,
    auto_merged: List[Dict[str, Any]],
    review_groups: List[Dict[str, Any]],
    pruned_irrelevant: List[Tuple[str, Dict[str, Any]]],
) -> None:
    lines: List[str] = [
        "# DailyPaper 历史文献去重与复核清单",
        "",
        "## 一、本次自动处理汇总",
        "",
        f"- **自动合并组数（满足高置信门槛并写入 `previous_ids`）**：**{len(auto_merged)} 组**（吸收冗余记录 **{sum(g['absorbed_count'] for g in auto_merged)} 条**）",
        f"- **保留待人工复核组数（未自动合并）**：**{len(review_groups)} 组**",
        f"- **剔除历史遗留非流体噪声记录**：**{len(pruned_irrelevant)} 条**",
        "",
        "> 自动合并门槛：`arxiv_id` 相同或标题相似度 `>= 0.94`（排除 Comment/Reply/Discussion），且作者至少一个姓氏重合（单作者首字母不冲突），且双方发表年份已知、相差不超过 2 年，且组内最多只有 1 个正式出版商 DOI（预印本/SSRN/Preprints.org/Research Square/bioRxiv/ChemRxiv/Authorea/Zenodo/Figshare 让位于正式期刊 DOI；若存在两个不同正式会议/期刊 DOI 则归入下方复核清单）。",
        "",
    ]

    if pruned_irrelevant:
        lines.extend([
            "## 二、已剔除的非相关噪声记录（`is_relevant_paper == False`）",
            "",
            "| 月份 | ID / DOI | 来源 | 期刊/会议 | 标题 |",
            "|---|---|---|---|---|",
        ])
        for m, rec in pruned_irrelevant:
            t = str(rec.get("title") or "").replace("|", "/")
            v = str(rec.get("venue") or "").replace("|", "/")
            lines.append(f"| `{m}` | `{rec.get('id')}` | `{rec.get('source')}` | {v} | {t} |")
        lines.append("")

    lines.extend([
        "## 三、待人工复核的同标题 / 跨版本候选组（未做自动合并）",
        "",
    ])
    for idx, grp in enumerate(review_groups, 1):
        lines.append(f"### {idx}. {grp['title']}")
        lines.append(f"- **匹配维度**：`{grp['match_kind']}` | **拦截原因**：`{grp['hold_reason']}`")
        lines.append("")
        lines.append("| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for r in grp["records"]:
            v = str(r["venue"] or "-").replace("|", "/")[:42]
            au = str(r["authors"] or "-").replace("|", "/")[:48]
            lines.append(
                f"| `{r['month']}` | `{r['source']}` | `{r['id']}` | `{r['doi'] or '-'}` | "
                f"`{r['arxiv_id'] or '-'}` | `{r['published']}` | {v} | {au} |"
            )
        lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Deduplicate DailyPaper historical archive with previous_ids & review manifest")
    parser.add_argument("--data-dir", default=str(ROOT / "data"), help="Archive data directory")
    parser.add_argument("--config", default=str(ROOT / "config.yaml"), help="Path to config.yaml")
    parser.add_argument(
        "--review-out",
        default=str(ROOT / "reports" / "archive_dedup_review.md"),
        help="Output Markdown path for held-back human review groups",
    )
    parser.add_argument("--prune-irrelevant", action="store_true", help="Also prune records failing current is_relevant_paper()")
    parser.add_argument("--dry-run", action="store_true", help="Preview counts and generate review manifest without modifying data/")
    args = parser.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    summary = run_archive_dedup(
        Path(args.data_dir),
        cfg,
        review_manifest_path=Path(args.review_out) if args.review_out else None,
        prune_irrelevant=args.prune_irrelevant,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
