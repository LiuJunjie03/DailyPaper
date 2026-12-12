#!/usr/bin/env python3
"""Archive safety guard, 3-way delta extraction/application, and per-record non-regression check.

Commands:
  1. extract-delta --base-ref <git-ref> [--data-dir data] --out <delta.json>
     Extracts record-level delta (insert, 3-way field update {base, new}, and duplicate-merge
     delete via previous_ids) in <data-dir> relative to <base-ref>:data/.

  2. apply-delta --delta <delta.json> [--target data] [--allow-prune --prune-reason <text>]
     Applies a delta bundle onto <target> using 3-way field conflict detection (preserving
     concurrent manual edits on main, never resurrecting upstream deletions, deleting merged
     duplicates only if untouched on main, and writing ONLY dirty monthly files via write_month_json).
     Fails if >20 non-paper artifacts would be purged unless --allow-prune is set.

  3. verify --against <git-ref> [--data-dir data] [--allow-prune --prune-reason <text>]
     Verifies aggregate metrics, per-record non-regression (authors, reliable abstract, direct PDF),
     and artifact-purge threshold (<=20 unless --allow-prune), handling all-zero refs safely.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.classify import is_non_paper_artifact
from daily_paper.enrich import _has_reliable_abstract
from daily_paper.health_monitor import evaluate_health_alerts
from daily_paper.merge import has_formal_doi, merge_two_papers, should_merge_papers
from daily_paper.normalizer import is_direct_pdf_url
from daily_paper.storage import (
    archive_write_lock,
    build_month_index,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    month_for_paper,
    read_stored_classifier_version,
    recover_pending_migration,
    write_json_if_changed,
    write_month_json,
)
from daily_paper.text import normalize_arxiv_id, normalize_doi

ARTIFACT_WARN_THRESHOLD = 20
_PROTECTED_NONEMPTY_FIELDS = {"authors", "abstract", "pdf_url", "preprint_pdf_url"}
_MERGED_FIELDS = _PROTECTED_NONEMPTY_FIELDS | {
    "previous_ids", "sources", "citation_count", "first_seen", "chinese_first_seen",
    "enrich_attempts", "enrich_last_attempt", "authors_source", "authors_enriched_at",
    "abstract_status", "abstract_source", "abstract_enriched_at",
}
_DATE_FIELDS = ("published", "date_precision", "date_status", "date_source", "published_raw", "_date_precision")
_REPLACEABLE_COLLECTION_FIELDS = {
    "tags",
    "primary_domain",
    "keywords",
    "custom_keywords",
    "official_keywords",
    "categories",
    "venue_candidate",
}


def _has_authors(paper: Dict) -> bool:
    val = paper.get("authors")
    if isinstance(val, list):
        return any(str(x).strip() for x in val)
    return bool(str(val or "").strip())


def _has_direct_pdf(paper: Dict) -> bool:
    for key in ("pdf_url", "preprint_pdf_url"):
        val = str(paper.get(key) or "").strip()
        if val and is_direct_pdf_url(val):
            return True
    return False


def _append_step_summary(markdown_text: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as sf:
            sf.write(markdown_text + ("\n" if not markdown_text.endswith("\n") else ""))
    except OSError:
        pass


def report_filtered_artifacts(context_label: str, artifacts: List[Dict]) -> None:
    count = len(artifacts)
    ids = [str(p.get("id") or p.get("doi") or p.get("title") or "?")[:80] for p in artifacts]
    if count == 0:
        print(f"[{context_label}] Filtered non-paper artifacts: 0")
        return
    preview = ", ".join(ids[:25]) + (" ..." if count > 25 else "")
    print(f"[{context_label}] Filtered {count} non-paper artifact(s): {preview}")
    if count > ARTIFACT_WARN_THRESHOLD:
        print(
            f"::warning::[{context_label}] Filtered {count} non-paper artifacts (> {ARTIFACT_WARN_THRESHOLD}); review IDs: {preview}"
        )
    _append_step_summary(
        f"### Archive Guard ({context_label})\n"
        f"- Filtered non-paper artifacts: **{count}**\n"
        f"- Sample IDs: `{preview}`\n"
    )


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
    if arx and "arxiv_id" not in (paper.get("pending_identifiers") or ()):
        keys.append(f"arxiv:{arx}")
    return keys


def _different_formal_dois(a: Dict, b: Dict) -> bool:
    return (has_formal_doi(a) and has_formal_doi(b)
            and normalize_doi(a["doi"]) != normalize_doi(b["doi"]))


def merge_preserving_enrichments(base: Dict, incoming: Dict) -> Dict:
    """Merge incoming record onto base record without losing enriched fields."""
    merged = merge_two_papers(base, incoming)

    if not _has_authors(merged):
        for cand in (base, incoming):
            if _has_authors(cand):
                merged["authors"] = cand["authors"]
                for k in ("authors_source", "authors_enriched_at"):
                    if k in cand:
                        merged[k] = cand[k]
                break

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


def extract_delta_from_papers(
    base_papers: Iterable[Dict],
    current_papers: Iterable[Dict],
    latest_run: Optional[Dict] = None,
    pipeline_health: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Compute record-level delta (insert, 3-way field update, and duplicate-merge delete)."""
    base_list = [p for p in base_papers if not is_non_paper_artifact(p)]
    base_by_exact_id: Dict[str, Dict] = {}
    base_by_key: Dict[str, List[Dict]] = {}
    for bp in base_list:
        exact_id = str(bp.get("id") or "").strip()
        if exact_id:
            base_by_exact_id[exact_id] = bp
        for k in _record_keys(bp):
            bucket = base_by_key.setdefault(k, [])
            if not any(x is bp for x in bucket):
                bucket.append(bp)

    artifacts = []
    valid_current: List[Dict] = []
    for cur in current_papers:
        if is_non_paper_artifact(cur):
            artifacts.append(cur)
        else:
            valid_current.append(cur)

    cur_exact_ids: Set[str] = {
        str(c.get("id") or "").strip() for c in valid_current if str(c.get("id") or "").strip()
    }
    # Count each row once per ID, including former IDs and case variants.
    # An ambiguous claim must never depend on the iteration order of the archive.
    id_owners: Dict[str, Optional[str]] = {}
    for cur in valid_current:
        cur_id = str(cur.get("id") or "").strip()
        for key in set(_record_keys(cur)):
            if key.startswith("id:"):
                id_owners[key] = None if key in id_owners else cur_id

    delta_entries: List[Dict[str, Any]] = []
    matched_base_ids: Set[str] = set()

    for cur in valid_current:
        cur_id = str(cur.get("id") or "").strip()
        matched_base = base_by_exact_id.get(cur_id) if cur_id else None
        independent_ids: Set[str] = set()
        if matched_base is None:
            cand_bases: List[Dict] = []
            seen_bp_ptrs: Set[int] = set()
            for k in _record_keys(cur):
                for bp in base_by_key.get(k, ()):
                    if id(bp) in seen_bp_ptrs:
                        continue
                    seen_bp_ptrs.add(id(bp))
                    bp_id = str(bp.get("id") or "").strip()
                    # 若某条旧记录的主 ID 仍在当前全量集合中独立存活，或已被其他记录认领，则绝不可被另一条新记录借共享辅助键吞并
                    if bp_id and (bp_id in cur_exact_ids or bp_id in matched_base_ids):
                        independent_ids.add(bp_id)
                        continue
                    if should_merge_papers(bp, cur):
                        cand_bases.append(bp)
            if len(cand_bases) == 1:
                matched_base = cand_bases[0]
        if matched_base is None:
            delta_entries.append({
                "op": "insert",
                "record": cur,
                "base_id": None,
                "changed_fields": None,
                # Unchanged rows do not have their own delta entry. Keep the
                # evidence that a shared key does not identify this insertion.
                "independent_ids": sorted(independent_ids),
            })
        else:
            mb_id = str(matched_base.get("id") or "").strip()
            if mb_id:
                matched_base_ids.add(mb_id)
            if cur != matched_base:
                all_keys = sorted(set(matched_base.keys()) | set(cur.keys()))
                changed_fields = {
                    fk: {"base": matched_base.get(fk), "new": cur.get(fk)}
                    for fk in all_keys
                    if matched_base.get(fk) != cur.get(fk)
                }
                if changed_fields:
                    delta_entries.append({
                        "op": "update",
                        "record": cur,
                        "base_id": mb_id,
                        "changed_fields": changed_fields,
                    })

    # Emit delete ops ONLY for base records absorbed into another surviving record's previous_ids
    for bp in base_list:
        bp_id = str(bp.get("id") or "").strip()
        if not bp_id or bp_id in cur_exact_ids or bp_id in matched_base_ids:
            continue
        merged_into = id_owners.get(f"id:{bp_id.lower()}")
        if (merged_into and merged_into.lower() != bp_id.lower()
                and id_owners.get(f"id:{merged_into.lower()}") == merged_into):
            delta_entries.append({
                "op": "delete",
                "target_id": bp_id,
                "merged_into": merged_into,
                "base_record": bp,
            })

    report_filtered_artifacts("extract-delta", artifacts)
    return {
        "delta_records": delta_entries,
        "latest_run": latest_run,
        "pipeline_health": pipeline_health,
    }


def merge_latest_run_monotonic(
    existing_lr: Optional[Dict[str, Any]],
    incoming_lr: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """合并 latest_run.json，确保已确立的正式日更日期单调不回退、辅助运行标识不污染主日更日期。"""
    ext = dict(existing_lr) if isinstance(existing_lr, dict) else {}
    inc = {k: v for k, v in (incoming_lr or {}).items() if k != "new_count"} if isinstance(incoming_lr, dict) else {}
    if not ext:
        return inc
    if not inc:
        return {k: v for k, v in ext.items() if k != "new_count"}

    def _daily_date_of(rec: Dict[str, Any]) -> str:
        last_d = str(rec.get("last_daily_date") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_d):
            return last_d
        cand = str(rec.get("date") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cand) and rec.get("run_mode") not in ("backfill", "subset"):
            return cand
        return ""

    ext_daily = _daily_date_of(ext)
    inc_daily = _daily_date_of(inc)
    ext_ts = str(ext.get("updated_at") or "").strip()
    inc_ts = str(inc.get("updated_at") or "").strip()
    best_daily = max(ext_daily, inc_daily) if (ext_daily or inc_daily) else ""

    if ext_daily and (not inc_daily or (ext_daily, ext_ts) > (inc_daily, inc_ts)):
        merged = dict(ext)
    else:
        merged = dict(inc)
        if not merged.get("updated_at") and ext.get("updated_at"):
            merged["updated_at"] = ext["updated_at"]
        if not merged.get("classifier_version") and ext.get("classifier_version"):
            merged["classifier_version"] = ext["classifier_version"]

    merged["date"] = best_daily
    if best_daily or "last_daily_date" in ext or "last_daily_date" in inc:
        merged["last_daily_date"] = best_daily

    ext_aux_at = str(ext.get("last_aux_run_at") or "").strip()
    inc_aux_at = str(inc.get("last_aux_run_at") or "").strip()
    if ext_aux_at > inc_aux_at:
        merged["last_aux_run_at"] = ext_aux_at
        if ext.get("last_aux_mode"):
            merged["last_aux_mode"] = ext["last_aux_mode"]
    elif inc_aux_at:
        merged["last_aux_run_at"] = inc_aux_at
        if inc.get("last_aux_mode"):
            merged["last_aux_mode"] = inc["last_aux_mode"]

    merged.pop("new_count", None)
    return merged


def _load_project_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """读取项目配置用于健康告警重算，缺失或异常时回退空字典。"""
    target = config_path or (ROOT / "config.yaml")
    if not target.is_file():
        return {}
    try:
        import yaml

        loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def merge_pipeline_health_history(
    existing_ph: Optional[Dict[str, Any]],
    incoming_ph: Optional[Dict[str, Any]],
    max_days: Optional[int] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按有效配置合并 pipeline_health.json 的正式日更序列与辅助运行序列，确保告警阈值与保留窗口与采集端完全一致。"""
    eff_cfg = config if config is not None else _load_project_config()
    hl_cfg = (eff_cfg.get("health_alerts") or {}) if isinstance(eff_cfg, dict) else {}
    eff_max_days = max(1, int(max_days if max_days is not None else hl_cfg.get("history_days", 14)))

    ext = dict(existing_ph) if isinstance(existing_ph, dict) else {}
    inc = dict(incoming_ph) if isinstance(incoming_ph, dict) else {}
    by_date: Dict[str, Dict[str, Any]] = {}
    by_aux: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for src in (ext, inc):
        for item in src.get("history") or []:
            if not isinstance(item, dict):
                continue
            d = str(item.get("date") or "").strip()
            if not d:
                continue
            item_mode = str(item.get("run_mode") or "daily").strip().lower()
            if item_mode != "daily":
                prev_aux = by_aux.get((d, item_mode))
                if prev_aux is None or str(item.get("updated_at") or "") >= str(prev_aux.get("updated_at") or ""):
                    by_aux[(d, item_mode)] = dict(item)
                continue
            prev = by_date.get(d)
            if prev is None or str(item.get("updated_at") or "") >= str(prev.get("updated_at") or ""):
                by_date[d] = dict(item)
        for item in src.get("aux_history") or []:
            if not isinstance(item, dict):
                continue
            d = str(item.get("date") or "").strip()
            if not d:
                continue
            item_mode = str(item.get("run_mode") or "aux").strip().lower()
            prev_aux = by_aux.get((d, item_mode))
            if prev_aux is None or str(item.get("updated_at") or "") >= str(prev_aux.get("updated_at") or ""):
                by_aux[(d, item_mode)] = dict(item)

    merged_hist = [by_date[d] for d in sorted(by_date)[-eff_max_days:]]
    merged_aux = [by_aux[k] for k in sorted(by_aux)[-eff_max_days:]]
    out = dict(inc or ext)
    if "max_days" in out or max_days is not None or config is not None:
        out["max_days"] = eff_max_days
    if merged_hist:
        out["history"] = merged_hist
        recalc_alerts = evaluate_health_alerts(merged_hist, eff_cfg)
        out["latest_alerts"] = [{"title": t, "message": m} for t, m in recalc_alerts]
    if merged_aux:
        out["aux_history"] = merged_aux
    u_vals = [str(s.get("updated_at") or "") for s in (ext, inc) if s.get("updated_at")]
    if u_vals:
        out["updated_at"] = max(u_vals)
    return out


def apply_delta_bundle(
    delta_bundle: Dict[str, Any],
    target_dir: Path,
    allow_prune: bool = False,
    prune_reason: str = "",
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int, int, int]:
    """Apply delta bundle onto target_dir using 3-way field merge and exclusive archive lock."""
    target_dir.mkdir(parents=True, exist_ok=True)
    with archive_write_lock(target_dir):
        return _apply_delta_bundle_locked(
            delta_bundle,
            target_dir,
            allow_prune=allow_prune,
            prune_reason=prune_reason,
            config=config,
        )


def _apply_delta_bundle_locked(
    delta_bundle: Dict[str, Any],
    target_dir: Path,
    allow_prune: bool = False,
    prune_reason: str = "",
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int, int, int]:
    recover_pending_migration(target_dir)
    month_buckets = load_monthly_data(str(target_dir))
    dirty_months: Set[str] = set()
    dest_months: Set[str] = set()

    # Check non-paper artifacts in target; block >20 deletions unless --allow-prune is set
    purged_artifacts = []
    for month, rows in list(month_buckets.items()):
        kept = []
        for p in rows:
            if is_non_paper_artifact(p):
                purged_artifacts.append(p)
                dirty_months.add(month)
            else:
                kept.append(p)
        month_buckets[month] = kept

    if purged_artifacts:
        report_filtered_artifacts("apply-delta:target", purged_artifacts)
        if len(purged_artifacts) > ARTIFACT_WARN_THRESHOLD:
            reason_clean = str(prune_reason or "").strip()
            if not (allow_prune and reason_clean):
                raise RuntimeError(
                    f"Refusing to delete {len(purged_artifacts)} non-paper artifacts (> {ARTIFACT_WARN_THRESHOLD}) "
                    f"from target archive without --allow-prune and --prune-reason."
                )
            _append_step_summary(
                f"### Archive Guard Artifact Purge Approved\n"
                f"- Purged count: **{len(purged_artifacts)}**\n"
                f"- Reason: `{reason_clean}`\n"
            )

    exact_id_to_loc: Dict[str, Tuple[str, int]] = {}
    key_to_locs: Dict[str, List[Tuple[str, int]]] = {}

    def _rebuild_index_for_months(months_subset: Optional[Iterable[str]] = None):
        if months_subset is None:
            exact_id_to_loc.clear()
            key_to_locs.clear()
            target_months = month_buckets.keys()
        else:
            target_months = set(months_subset)
            stale_eids = [k for k, (m, _) in exact_id_to_loc.items() if m in target_months]
            for k in stale_eids:
                exact_id_to_loc.pop(k, None)
            for k in list(key_to_locs.keys()):
                kept_locs = [loc_item for loc_item in key_to_locs[k] if loc_item[0] not in target_months]
                if kept_locs:
                    key_to_locs[k] = kept_locs
                else:
                    key_to_locs.pop(k, None)
        for m in target_months:
            for idx, rec in enumerate(month_buckets.get(m, [])):
                eid = str(rec.get("id") or "").strip()
                if eid:
                    exact_id_to_loc[eid] = (m, idx)
                for k in _record_keys(rec):
                    lst = key_to_locs.setdefault(k, [])
                    if (m, idx) not in lst:
                        lst.append((m, idx))

    _rebuild_index_for_months()

    added = 0
    updated = 0
    deleted = 0
    skipped_deleted = 0
    inc_artifacts = []
    field_conflicts: List[Tuple[str, str, Any, Any, Any]] = []

    raw_entries = delta_bundle.get("delta_records") or []
    upsert_entries = [e for e in raw_entries if e.get("op") != "delete"]
    delete_entries = [e for e in raw_entries if e.get("op") == "delete"]
    upsert_ids = {str((e.get("record") or {}).get("id") or "").strip() for e in upsert_entries}

    for entry in upsert_entries:
        inc = entry.get("record") or {}
        if is_non_paper_artifact(inc):
            inc_artifacts.append(inc)
            continue

        loc = None
        base_id = str(entry.get("base_id") or "").strip()
        inc_id = str(inc.get("id") or "").strip()
        is_update_of_existing = entry.get("op") == "update" or entry.get("changed_fields") is not None
        rekey = is_update_of_existing and bool(base_id) and inc_id != base_id
        if rekey:
            # A rename must still be anchored by the old key. Accept a replay
            # only if the new record is itself the unique owner of that key.
            old_locs = key_to_locs.get(f"id:{base_id.lower()}", [])
            new_locs = key_to_locs.get(f"id:{inc_id.lower()}", [])
            if len(old_locs) == 1:
                loc = old_locs[0]
            if (not inc_id or len(old_locs) > 1 or (new_locs and new_locs != old_locs)
                    or (loc and loc not in (exact_id_to_loc.get(base_id), exact_id_to_loc.get(inc_id)))):
                raise RuntimeError(f"Archive identity conflict: cannot rekey {base_id} to {inc_id}.")
        elif base_id and base_id in exact_id_to_loc:
            loc = exact_id_to_loc[base_id]
        elif inc_id and inc_id in exact_id_to_loc:
            loc = exact_id_to_loc[inc_id]
        elif base_id and f"id:{base_id.lower()}" in key_to_locs and len(key_to_locs[f"id:{base_id.lower()}"]) == 1:
            loc = key_to_locs[f"id:{base_id.lower()}"][0]
        if loc is None and not rekey:
            cand_locs: List[Tuple[str, int]] = []
            independent_ids = set(entry.get("independent_ids") or [])
            for k in _record_keys(inc):
                for cand_loc in key_to_locs.get(k, ()):
                    if cand_loc in cand_locs:
                        continue
                    cm, cidx = cand_loc
                    cand_rec = month_buckets[cm][cidx]
                    cand_id = str(cand_rec.get("id") or "").strip()
                    if (cand_id in independent_ids or (cand_id != inc_id and cand_id in upsert_ids)
                            or _different_formal_dois(cand_rec, inc)):
                        continue
                    if should_merge_papers(cand_rec, inc):
                        cand_locs.append(cand_loc)
            # 仅当辅助键在采集层业务规则下唯一匹配到单条目标记录时才合并；一对多冲突保留独立记录供复核
            if len(cand_locs) == 1:
                loc = cand_locs[0]

        if loc is None:
            if is_update_of_existing:
                # Paper existed at CI checkout BASE_SHA, so its absence on main means upstream deleted it!
                skipped_deleted += 1
                continue
            dest_month = month_for_paper(inc)
            month_buckets.setdefault(dest_month, []).append(dict(inc))
            dirty_months.add(dest_month)
            dest_months.add(dest_month)
            _rebuild_index_for_months({dest_month})
            added += 1
        else:
            old_month, r_idx = loc
            upstream_rec = month_buckets[old_month][r_idx]
            exact_update = is_update_of_existing and not rekey and upstream_rec.get("id") == base_id
            if not exact_update and _different_formal_dois(upstream_rec, inc):
                raise RuntimeError(f"Archive identity conflict: different formal DOIs for {base_id or inc_id} and {inc_id}.")
            changed_fields = entry.get("changed_fields")
            explicit_overrides: Dict[str, Any] = {}
            explicit_deletes: Set[str] = set()
            date_owner = None
            if isinstance(changed_fields, dict) and changed_fields:
                # 3-way field merge: apply CI's new value ONLY if main still holds the checkout base value
                patched_inc = dict(upstream_rec)
                rec_id = str(upstream_rec.get("id") or base_id or inc_id)
                # A concurrent change to even an untouched date component
                # invalidates the whole date patch, including the target month.
                if any(isinstance(changed_fields.get(k), dict) and "base" in changed_fields[k]
                       for k in _DATE_FIELDS):
                    wanted = {k: inc.get(k) for k in _DATE_FIELDS}
                    base = {k: changed_fields[k].get("base") if isinstance(changed_fields.get(k), dict)
                            else wanted[k] for k in _DATE_FIELDS}
                    current = {k: upstream_rec.get(k) for k in _DATE_FIELDS}
                    date_owner = inc
                    if current != base and current != wanted:
                        date_owner = upstream_rec
                        field_conflicts.append((rec_id, "publication date", base, current, wanted))
                for fk, spec in changed_fields.items():
                    if date_owner is not None and fk in _DATE_FIELDS:
                        continue
                    if isinstance(spec, dict) and "base" in spec and "new" in spec:
                        cur_val = upstream_rec.get(fk)
                        if cur_val == spec["base"]:
                            new_val = spec["new"]
                            if new_val is None and fk not in inc:
                                patched_inc.pop(fk, None)
                                if fk not in _MERGED_FIELDS:
                                    explicit_deletes.add(fk)
                            else:
                                patched_inc[fk] = new_val
                                # Source ranking must not undo an accepted correction.
                                if fk not in _MERGED_FIELDS:
                                    explicit_overrides[fk] = new_val
                        elif cur_val != spec["new"]:
                            field_conflicts.append((rec_id, fk, spec["base"], cur_val, spec["new"]))
                    else:
                        patched_inc[fk] = spec
                        if fk not in _PROTECTED_NONEMPTY_FIELDS and (
                            spec in (None, "", [], {}) or fk in _REPLACEABLE_COLLECTION_FIELDS
                        ):
                            explicit_overrides[fk] = spec
            else:
                patched_inc = inc
                for fk in _REPLACEABLE_COLLECTION_FIELDS:
                    if fk in inc and inc[fk] in ("", [], {}) and upstream_rec.get(fk) not in (None, "", [], {}):
                        explicit_overrides[fk] = inc[fk]
            merged = merge_preserving_enrichments(upstream_rec, patched_inc)
            for fk in explicit_deletes:
                merged.pop(fk, None)
            for fk, fval in explicit_overrides.items():
                merged[fk] = fval
            if date_owner is not None:
                for fk in _DATE_FIELDS:
                    if fk in date_owner:
                        merged[fk] = date_owner[fk]
                    else:
                        merged.pop(fk, None)
            if rekey:
                aliases = set(merged.get("previous_ids") or []) | {base_id}
                merged["previous_ids"] = sorted(aliases - {merged["id"]})
            new_month = month_for_paper(merged)
            if new_month == old_month:
                if merged != upstream_rec:
                    month_buckets[old_month][r_idx] = merged
                    dirty_months.add(old_month)
                    _rebuild_index_for_months({old_month})
                    updated += 1
            else:
                month_buckets[old_month].pop(r_idx)
                month_buckets.setdefault(new_month, []).append(merged)
                dirty_months.update({old_month, new_month})
                dest_months.add(new_month)
                _rebuild_index_for_months({old_month, new_month})
                updated += 1

    # Apply duplicate-absorption delete operations safely (only if unmodified on main since BASE_SHA)
    delete_targets = Counter(str(e.get("target_id") or "").strip().lower() for e in delete_entries)
    for entry in delete_entries:
        target_id = str(entry.get("target_id") or "").strip()
        merged_into = str(entry.get("merged_into") or "").strip()
        base_record = entry.get("base_record")
        if not target_id or not merged_into or target_id.lower() == merged_into.lower():
            continue
        if not isinstance(base_record, dict) or delete_targets[target_id.lower()] != 1:
            continue
        t_loc = exact_id_to_loc.get(target_id)
        owners = key_to_locs.get(f"id:{merged_into.lower()}", [])
        if t_loc is None or len(owners) != 1:
            continue
        m_loc = owners[0]
        # Only the target itself and one distinct survivor may claim the old ID.
        # A stale CI instruction cannot manufacture absorption evidence on main.
        if t_loc == m_loc or set(key_to_locs.get(f"id:{target_id.lower()}", [])) != {t_loc, m_loc}:
            continue
        t_month, t_idx = t_loc
        upstream_target = month_buckets[t_month][t_idx]
        if upstream_target != base_record:
            print(f"[apply-delta] Kept {target_id}: modified on main since BASE_SHA (skipping duplicate delete).")
            continue
        m_month, m_idx = m_loc
        surviving = month_buckets[m_month][m_idx]
        survivor_id = str(surviving.get("id") or "").strip().lower()
        if (not survivor_id or survivor_id in delete_targets
                or key_to_locs.get(f"id:{survivor_id}") != [m_loc]):
            continue
        previous = surviving.get("previous_ids")
        if not isinstance(previous, list) or target_id.lower() not in {str(p).strip().lower() for p in previous}:
            continue
        month_buckets[t_month].pop(t_idx)
        dirty_months.add(t_month)
        _rebuild_index_for_months({t_month, m_month})
        deleted += 1

    if inc_artifacts:
        report_filtered_artifacts("apply-delta:incoming", inc_artifacts)
    if skipped_deleted:
        print(f"[apply-delta] Preserved {skipped_deleted} upstream deletion(s) (did not resurrect).")
    if deleted:
        print(f"[apply-delta] Removed {deleted} duplicate record(s) absorbed into formal versions via previous_ids.")
    if field_conflicts:
        lines = [
            f"- `{rid}` field `{fk}`: kept main `{main_v!r}` over CI `{ci_v!r}` (base was `{base_v!r}`)"
            for rid, fk, base_v, main_v, ci_v in field_conflicts[:20]
        ]
        print(f"[apply-delta] Preserved {len(field_conflicts)} concurrent manual field edit(s) via 3-way merge.")
        _append_step_summary(
            f"### Archive Guard 3-Way Field Conflicts ({len(field_conflicts)} kept main)\n" + "\n".join(lines) + "\n"
        )

    latest_run = delta_bundle.get("latest_run")
    latest_run_path = target_dir / "latest_run.json"
    merged_lr: Optional[Dict[str, Any]] = None
    if isinstance(latest_run, dict) and latest_run:
        existing_lr = None
        if latest_run_path.is_file():
            try:
                existing_lr = json.loads(latest_run_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing_lr = None
        merged_lr = merge_latest_run_monotonic(existing_lr, latest_run)

    pipeline_health = delta_bundle.get("pipeline_health")
    health_path = target_dir / "pipeline_health.json"
    merged_ph: Optional[Dict[str, Any]] = None
    if isinstance(pipeline_health, dict) and pipeline_health:
        existing_ph = None
        if health_path.is_file():
            try:
                existing_ph = json.loads(health_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing_ph = None
        merged_ph = merge_pipeline_health_history(existing_ph, pipeline_health, config=config)

    stored_cls_ver = read_stored_classifier_version(str(target_dir))
    merged_cls_ver = str((merged_lr or {}).get("classifier_version") or "").strip() if isinstance(merged_lr, dict) else ""
    resolved_cls_ver = merged_cls_ver or stored_cls_ver
    need_index = bool(dirty_months) or not (target_dir / "index.json").exists() or bool(
        resolved_cls_ver and resolved_cls_ver != stored_cls_ver
    )

    extra_files: Dict[str, Dict[str, Any]] = {}
    if merged_ph:
        extra_files["pipeline_health.json"] = merged_ph
    if merged_lr:
        extra_files["latest_run.json"] = merged_lr

    written_files = 0
    if dirty_months or extra_files or need_index:
        written_files = commit_monthly_buckets_transactional(
            target_dir,
            {m: month_buckets.get(m, []) for m in dirty_months},
            remove_empty=False,
            classifier_version=resolved_cls_ver or None,
            extra_files=extra_files or None,
            rebuild_index=need_index,
        )

    total_records = sum(len(v) for v in month_buckets.values())
    _append_step_summary(
        f"### Archive Delta Apply Summary\n"
        f"- Total archive records: **{total_records}**\n"
        f"- Inserted: **{added}** | Updated: **{updated}** | Merged-duplicate deleted: **{deleted}**\n"
        f"- Preserved upstream deletions: **{skipped_deleted}** | 3-way field conflicts kept main: **{len(field_conflicts)}**\n"
        f"- Filtered artifacts (target/incoming): **{len(purged_artifacts)} / {len(inc_artifacts)}** | Written month files: **{written_files}**\n"
    )
    return total_records, added, updated, written_files


def find_per_record_regressions(before_papers: Iterable[Dict], after_papers: Iterable[Dict]) -> Dict[str, List[str]]:
    """Detect any existing record whose authors, reliable abstract, or direct PDF went from True -> False."""
    after_by_exact_id: Dict[str, List[Dict]] = {}
    after_by_key: Dict[str, List[Dict]] = {}
    for ap in after_papers:
        if is_non_paper_artifact(ap):
            continue
        exact_id = str(ap.get("id") or "").strip()
        if exact_id:
            after_by_exact_id.setdefault(exact_id, []).append(ap)
        for k in _record_keys(ap):
            after_by_key.setdefault(k, []).append(ap)

    lost_authors: List[str] = []
    lost_abstracts: List[str] = []
    lost_pdfs: List[str] = []
    missing_records: List[str] = []

    for bp in before_papers:
        if is_non_paper_artifact(bp):
            continue
        exact_id = str(bp.get("id") or "").strip()
        pid = exact_id or str(bp.get("doi") or "?").strip()
        candidates: List[Dict] = list(after_by_exact_id.get(exact_id, [])) if exact_id else []
        if not candidates:
            seen_ids: Set[int] = set()
            for k in _record_keys(bp):
                for ap in after_by_key.get(k, []):
                    if id(ap) not in seen_ids:
                        seen_ids.add(id(ap))
                        candidates.append(ap)
        if not candidates:
            missing_records.append(pid)
            continue
        if _has_authors(bp) and not any(_has_authors(ap) for ap in candidates):
            lost_authors.append(pid)
        if _has_reliable_abstract(bp) and not any(_has_reliable_abstract(ap) for ap in candidates):
            lost_abstracts.append(pid)
        if _has_direct_pdf(bp) and not any(_has_direct_pdf(ap) for ap in candidates):
            lost_pdfs.append(pid)

    return {
        "missing_records": missing_records,
        "lost_authors": lost_authors,
        "lost_abstracts": lost_abstracts,
        "lost_pdfs": lost_pdfs,
    }


def _count_absorbed_duplicates(before_papers: Iterable[Dict], after_papers: Iterable[Dict]) -> int:
    """Count records in before_papers whose exact ID was absorbed into another surviving record's previous_ids."""
    after_valid = [ap for ap in after_papers if not is_non_paper_artifact(ap)]
    after_exact_ids = {str(ap.get("id") or "").strip() for ap in after_valid if str(ap.get("id") or "").strip()}
    after_prev_ids = {
        str(oid or "").strip().lower()
        for ap in after_valid
        for oid in (ap.get("previous_ids") or [])
        if str(oid or "").strip()
    }
    absorbed = 0
    seen_before: Set[str] = set()
    for bp in before_papers:
        if is_non_paper_artifact(bp):
            continue
        bid = str(bp.get("id") or "").strip()
        if bid and bid not in seen_before and bid not in after_exact_ids and bid.lower() in after_prev_ids:
            seen_before.add(bid)
            absorbed += 1
    return absorbed


def is_zero_git_ref(git_ref: str) -> bool:
    ref = str(git_ref or "").strip()
    return not ref or bool(re.fullmatch(r"0+", ref))


def verify_non_regression(
    repo_root: Path,
    data_dir: Path,
    git_ref: str,
    allow_prune: bool = False,
    prune_reason: str = "",
) -> Tuple[bool, Dict[str, int], Dict[str, int], List[str]]:
    raw_after = load_dir_papers(data_dir)
    after_artifacts = [p for p in raw_after if is_non_paper_artifact(p)]
    report_filtered_artifacts("verify:after", after_artifacts)
    after = compute_archive_metrics(raw_after)

    if is_zero_git_ref(git_ref):
        print(f"Info: base ref {git_ref!r} is empty/zero (new branch); skipping baseline comparison.")
        if len(after_artifacts) > ARTIFACT_WARN_THRESHOLD and not (allow_prune and str(prune_reason or "").strip()):
            return False, after, after, [
                f"Filtered non-paper artifacts ({len(after_artifacts)}) exceeds threshold {ARTIFACT_WARN_THRESHOLD}"
            ]
        return True, after, after, []

    before_papers = load_git_ref_papers(repo_root, git_ref)
    after_exact_ids = {str(p.get("id") or "").strip() for p in raw_after}
    removed_as_artifacts = [
        p for p in before_papers
        if is_non_paper_artifact(p) and str(p.get("id") or "").strip() not in after_exact_ids
    ]
    if removed_as_artifacts:
        report_filtered_artifacts("verify:removed-from-baseline", removed_as_artifacts)

    before = compute_archive_metrics(before_papers)
    per_rec = find_per_record_regressions(before_papers, raw_after)
    absorbed_dups = _count_absorbed_duplicates(before_papers, raw_after)

    regressions: List[str] = []
    if len(after_artifacts) > ARTIFACT_WARN_THRESHOLD:
        regressions.append(
            f"Filtered non-paper artifacts in working data ({len(after_artifacts)}) exceeds threshold {ARTIFACT_WARN_THRESHOLD}"
        )
    if len(removed_as_artifacts) > ARTIFACT_WARN_THRESHOLD:
        sample_art = ", ".join(str(p.get("id") or "?") for p in removed_as_artifacts[:15])
        regressions.append(
            f"Removed {len(removed_as_artifacts)} baseline records classified as non-paper artifacts (> {ARTIFACT_WARN_THRESHOLD}): {sample_art}"
        )

    for metric in ("total_papers", "non_empty_authors", "reliable_abstracts", "direct_pdfs"):
        allowed_drop = absorbed_dups if metric in ("total_papers", "non_empty_authors", "reliable_abstracts", "direct_pdfs") else 0
        if after[metric] < before[metric] - allowed_drop:
            regressions.append(
                f"Aggregate {metric} regressed: {before[metric]} -> {after[metric]} (delta {after[metric] - before[metric]})"
            )

    if per_rec["missing_records"]:
        sample = ", ".join(per_rec["missing_records"][:15])
        regressions.append(f"Removed {len(per_rec['missing_records'])} existing paper(s): {sample}")
    for field_key, label in (
        ("lost_authors", "authors"),
        ("lost_abstracts", "reliable abstract"),
        ("lost_pdfs", "direct PDF URL"),
    ):
        ids = per_rec[field_key]
        if ids:
            sample = ", ".join(ids[:15])
            regressions.append(f"{len(ids)} paper(s) lost {label}: {sample}")

    if regressions and allow_prune:
        reason_clean = str(prune_reason or "").strip()
        if not reason_clean:
            regressions.append("--allow-prune requires a non-empty --prune-reason")
            return False, before, after, regressions
        msg = f"Allowing archive prune/override (reason: {reason_clean}). Bypassed notices: {regressions}"
        print(msg)
        _append_step_summary(f"### Archive Guard Override\n- **Reason**: {reason_clean}\n- Notices: `{regressions}`\n")
        surviving_field_losses = [
            r for r in regressions if "lost authors" in r or "lost reliable abstract" in r or "lost direct PDF URL" in r
        ]
        if surviving_field_losses:
            return False, before, after, surviving_field_losses
        return True, before, after, []

    return len(regressions) == 0, before, after, regressions


def main() -> int:
    parser = argparse.ArgumentParser(description="DailyPaper archive safety guard & 3-way delta merge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract-delta", help="Extract record-level delta relative to a git ref")
    p_ext.add_argument("--base-ref", required=True, help="Git SHA at start of CI checkout")
    p_ext.add_argument("--data-dir", default="data", help="Post-fetch data directory")
    p_ext.add_argument("--repo-root", default=str(ROOT), help="Git repository root")
    p_ext.add_argument("--out", required=True, help="Output delta JSON file path")

    p_app = sub.add_parser("apply-delta", help="Apply extracted delta bundle onto target data dir")
    p_app.add_argument("--delta", required=True, help="Input delta JSON file path")
    p_app.add_argument("--target", default="data", help="Target archive data directory")
    p_app.add_argument("--allow-prune", action="store_true", help="Allow >20 artifact purges")
    p_app.add_argument("--prune-reason", default="", help="Required audit reason when --allow-prune is set")

    p_verify = sub.add_parser("verify", help="Verify aggregate + per-record archive non-regression")
    p_verify.add_argument("--against", default="origin/main", help="Git ref to compare against")
    p_verify.add_argument("--data-dir", default="data", help="Working archive data directory")
    p_verify.add_argument("--repo-root", default=str(ROOT), help="Git repository root")
    p_verify.add_argument("--allow-prune", action="store_true", help="Allow intentional record pruning")
    p_verify.add_argument("--prune-reason", default="", help="Required audit reason when --allow-prune is set")

    args = parser.parse_args()

    if args.cmd == "extract-delta":
        repo_root = Path(args.repo_root)
        data_dir = Path(args.data_dir)
        base_papers = load_git_ref_papers(repo_root, args.base_ref)
        cur_papers = load_dir_papers(data_dir)
        latest_run = None
        lr_file = data_dir / "latest_run.json"
        if lr_file.exists():
            try:
                raw_lr = json.loads(lr_file.read_text(encoding="utf-8"))
                latest_run = (
                    {k: v for k, v in raw_lr.items() if k != "new_count"}
                    if isinstance(raw_lr, dict)
                    else None
                )
            except Exception:
                latest_run = None
        pipeline_health = None
        ph_file = data_dir / "pipeline_health.json"
        if ph_file.exists():
            try:
                pipeline_health = json.loads(ph_file.read_text(encoding="utf-8"))
            except Exception:
                pipeline_health = None
        bundle = extract_delta_from_papers(
            base_papers,
            cur_papers,
            latest_run=latest_run,
            pipeline_health=pipeline_health,
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        recs = bundle["delta_records"]
        n_ins = sum(1 for r in recs if r.get("op") == "insert")
        n_upd = sum(1 for r in recs if r.get("op") == "update")
        n_del = sum(1 for r in recs if r.get("op") == "delete")
        print(
            f"Extracted delta against {args.base_ref}: {len(recs)} op(s) "
            f"(insert={n_ins}, update={n_upd}, delete={n_del})."
        )
        _append_step_summary(
            f"### Archive Delta Extract Summary (`{args.base_ref[:12]}`)\n"
            f"- Total delta ops: **{len(recs)}** (`insert={n_ins}`, `update={n_upd}`, `delete={n_del}`)\n"
        )
        return 0

    if args.cmd == "apply-delta":
        bundle = json.loads(Path(args.delta).read_text(encoding="utf-8"))
        try:
            total, added, updated, written = apply_delta_bundle(
                bundle,
                Path(args.target),
                allow_prune=args.allow_prune,
                prune_reason=args.prune_reason,
            )
        except RuntimeError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(
            f"Applied delta cleanly: total={total}, added={added}, updated={updated}, written_month_files={written}"
        )
        return 0

    if args.cmd == "verify":
        ok, before, after, regressions = verify_non_regression(
            Path(args.repo_root),
            Path(args.data_dir),
            args.against,
            allow_prune=args.allow_prune,
            prune_reason=args.prune_reason,
        )
        print(f"Archive metrics before ({args.against}): {before}")
        print(f"Archive metrics after  ({args.data_dir}): {after}")
        if not ok:
            for line in regressions:
                print(f"ERROR: {line}", file=sys.stderr)
            return 1
        print("OK: Archive aggregate and per-record non-regression checks passed.")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
