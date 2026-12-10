#!/usr/bin/env python3
"""
更新论文数据 - 从 arXiv comment 提取显式已接收/已发表期刊/会议信息。

关键约束：
1. 仅识别明确的接收/发表声明（accepted in/by/at, published in, to appear in 等），
   排除否定句、他文引用（related/companion paper）及投稿/审稿/拒稿意向；
2. 单次扫描同时返回同一处证据对应的 (venue, pub_type, evidence_clause)，杜绝跨句拼装；
3. `--repair-false-formal` 仅对可追溯至旧版 `update_venue` 规则误匹配的记录执行自动降级并留存逐条证据，
   对来源不明、刊会不在词表或仅含页数备注的记录保留原字段并输出待核实清单；
4. 遵循两阶段锁外扫描 + archive_write_lock + recover_pending_migration + 磁盘重读合并 +
   commit_monthly_buckets_transactional 原子提交。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Dict, List, Optional, Tuple
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_paper.merge import has_formal_doi
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, VENUE_TIERS, get_impact_factor, venue_key
from daily_paper.storage import (
    archive_write_lock,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    read_stored_classifier_version,
    recover_pending_migration,
)

_INTENT_OR_NONFORMAL_RE = re.compile(
    r"\b(?:"
    r"preprint|submitted|to\s+be\s+submitted|for\s+submission|"
    r"under\s+review|in\s+review|pending\s+review|rejected|withdrawn|"
    r"in\s+preparation|prepared\s+for|resubmitted|"
    r"under\s+(?:(?:major|minor)\s+)?revisions?|in\s+revisions?|pending\s+revisions?|submitted\s+for\s+revisions?|"
    r"companion\s+paper|earlier\s+version|intended\s+for"
    r")\b",
    re.I,
)

_NEGATION_BEFORE_ACCEPT_RE = re.compile(
    r"\b(?:"
    r"not|never|no\s+longer|not\s+yet|wasn't|isn't|aren't|hasn't|haven't|"
    r"cannot|can't|won't|neither|nor|without\s+being"
    r")\b",
    re.I,
)

_OTHER_WORK_SUBJECT_RE = re.compile(
    r"\b(?:"
    r"(?:related|companion|previous|earlier|prior|another|separate|follow-up)\s+"
    r"(?:paper|work|article|study|manuscript|version|part)|"
    r"other\s+(?:papers|works|articles|studies)|"
    r"comment\s+on|reply\s+to|response\s+to|erratum|corrigendum|retraction|cited\s+in"
    r")\b",
    re.I,
)

_ACCEPTANCE_PREFIX_RE = re.compile(
    r"\b(?:"
    r"accepted(?:\s+for\s+publication|\s+(?:after|with)\s+(?:(?:minor|major)\s+)?revisions?)?\s+(?:in|at|by|to)|"
    r"published\s+(?:in|by|at)|"
    r"to\s+appear\s+(?:in|at)|"
    r"appears\s+in|appearing\s+in|forthcoming\s+in|"
    r"in\s+proceedings\s+of"
    r")\s+(?:the\s+)?",
    re.I,
)

_SINGLE_WORD_CONTINUATION_STOPWORDS = {
    "communications",
    "physics",
    "advances",
    "reports",
    "methods",
    "letters",
    "reviews",
    "materials",
    "engineering",
    "technology",
    "and",
    "of",
    "&",
}


def load_config() -> Dict:
    """加载项目根目录的 config.yaml"""
    config_path = ROOT / "config.yaml"
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _venue_candidates_with_types(
    conferences: Optional[List[str]] = None,
    journals: Optional[List[str]] = None,
) -> List[Tuple[str, str]]:
    """展开去重后的 (短刊会名, publication_type) 候选表，按名称长度降序排列。"""
    candidates: List[Tuple[str, str]] = []
    seen = set()
    for venue_list, pub_type in ((conferences or [], "conference"), (journals or [], "journal")):
        for venue in venue_list:
            venue_name = venue.split("(")[0].strip() if "(" in venue else str(venue).strip()
            if venue_name and venue_name.lower() not in seen:
                seen.add(venue_name.lower())
                candidates.append((venue_name, pub_type))
    candidates.sort(key=lambda item: len(item[0]), reverse=True)
    return candidates


def extract_venue_match_from_comment(
    comment: str,
    *,
    conferences: Optional[List[str]] = None,
    journals: Optional[List[str]] = None,
) -> Optional[Tuple[str, str, str]]:
    """单次扫描 comment 提取同一句证据对应的 (刊会展示名, publication_type, 原句证据)。"""
    if not comment:
        return None

    candidates = _venue_candidates_with_types(conferences=conferences, journals=journals)
    if not candidates:
        return None

    clauses = re.split(r"(?<=[.!?;])\s+|\n+", str(comment).strip())
    for clause in clauses:
        clause = clause.strip()
        if not clause or _INTENT_OR_NONFORMAL_RE.search(clause):
            continue

        for prefix_match in _ACCEPTANCE_PREFIX_RE.finditer(clause):
            pre_clause = clause[:prefix_match.start()]
            if _NEGATION_BEFORE_ACCEPT_RE.search(pre_clause) or _OTHER_WORK_SUBJECT_RE.search(pre_clause):
                continue

            tail = clause[prefix_match.end():].lstrip()
            if not tail:
                continue
            for venue_name, pub_type in candidates:
                pat = re.compile(
                    r"^" + re.escape(venue_name) + r"(?=$|[\s,.;:!?()\[\]/])(?:\s+((?:19|20)\d{2})\b)?",
                    re.I,
                )
                m = pat.match(tail)
                if not m:
                    continue

                if len(venue_name.split()) == 1 and not m.group(1):
                    after = tail[m.end():].lstrip(" ,;:")
                    next_word_m = re.match(r"([A-Za-z&]+)", after)
                    if next_word_m and next_word_m.group(1).lower() in _SINGLE_WORD_CONTINUATION_STOPWORDS:
                        continue

                year = m.group(1)
                formatted = f"{venue_name} {year}" if year else venue_name
                return formatted, pub_type, clause

    return None


def extract_venue_from_comment(comment: str, venues: list = None) -> Optional[str]:
    """兼容封装：从明确的接收/发表声明中提取会议/期刊名称。"""
    if not comment or not venues:
        return None
    matched = extract_venue_match_from_comment(comment, journals=list(venues))
    return matched[0] if matched else None


def _legacy_extract_venue_from_comment(comment: str, venues: List[str]) -> Optional[str]:
    """还原旧版无约束备注提取规则，专用于在 --repair-false-formal 中追溯可疑脏记录成因。"""
    if not comment or not venues:
        return None
    low = comment.strip().lower()
    if "preprint" in low:
        return None
    for venue in venues:
        venue_name = venue.split("(")[0].strip() if "(" in venue else str(venue).strip()
        if not venue_name:
            continue
        if re.search(r"\b" + re.escape(venue_name) + r"\b", comment, re.I):
            m = re.search(r"\b(19|20)\d{2}\b", comment)
            return f"{venue_name} {m.group(0)}" if m else venue_name
    return None


def _evaluate_false_formal_repair(
    rec: Dict,
    *,
    conferences: List[str],
    journals: List[str],
) -> Tuple[str, Dict]:
    """判定历史记录是否可追溯至旧版 comment 规则误升级，避免把“无解析证据”当成“必错”。"""
    pid = str(rec.get("id") or "").strip()
    if has_formal_doi(rec) or str(rec.get("journal_ref") or "").strip():
        return "ok", {}
    sources = {str(s).strip().lower() for s in (rec.get("sources") or []) if s}
    if rec.get("source"):
        sources.add(str(rec["source"]).strip().lower())
    if "arxiv" not in sources:
        return "ok", {}
    raw_types = [str(t).strip().lower() for t in (rec.get("publication_types") or []) if str(t).strip()]
    if raw_types and not all("preprint" in pt for pt in raw_types):
        return "ok", {}
    if rec.get("is_preprint") is not False and rec.get("publication_type") not in ("journal", "conference"):
        return "ok", {}

    comment = str(rec.get("comment") or "").strip()
    cur_venue = str(rec.get("venue") or rec.get("conference") or "").strip()
    if extract_venue_match_from_comment(comment, conferences=conferences, journals=journals) is not None:
        return "ok", {}

    all_venues = list(conferences) + list(journals)
    legacy_match = _legacy_extract_venue_from_comment(comment, all_venues) if comment else None
    if legacy_match and cur_venue and (
        legacy_match.lower() == cur_venue.lower() or venue_key(legacy_match) == venue_key(cur_venue)
    ):
        return "auto_downgrade", {
            "id": pid,
            "old_venue": cur_venue,
            "old_publication_type": str(rec.get("publication_type") or ""),
            "legacy_matched_venue": legacy_match,
            "comment": comment[:200],
            "reason": "legacy_comment_false_formal",
        }

    return "needs_review", {
        "id": pid,
        "cur_venue": cur_venue,
        "cur_publication_type": str(rec.get("publication_type") or ""),
        "legacy_matched_venue": legacy_match or "",
        "comment": comment[:200],
        "reason": "untraceable_formal_status_needs_review",
    }


def update_papers_with_venue(
    data_dir: str | Path = "data",
    config: Optional[Dict] = None,
    *,
    repair_false_formal: bool = False,
) -> Dict:
    """更新论文数据：锁外扫描 comment 提取计划，锁内恢复事务日志并合并到最新磁盘分桶后事务提交。"""
    cfg = config if config is not None else load_config()
    conf_venues = list((cfg.get("venues") or {}).get("conferences", []) or [])
    jour_venues = list((cfg.get("venues") or {}).get("journals", []) or [])
    print(f"📋 已加载 {len(conf_venues) + len(jour_venues)} 个会议/期刊名称")

    root = Path(data_dir)
    if not root.exists():
        print(f"❌ {root} 目录不存在")
        return {
            "scanned": 0,
            "updated": 0,
            "repaired_false_formal": 0,
            "needs_review_count": 0,
            "repaired_records": [],
            "needs_review_records": [],
            "written_months": 0,
        }

    monthly_files = sorted(p for p in root.iterdir() if p.is_file() and is_month_file(p.name))
    if not monthly_files:
        print("❌ 未找到月度数据文件")
        return {
            "scanned": 0,
            "updated": 0,
            "repaired_false_formal": 0,
            "needs_review_count": 0,
            "repaired_records": [],
            "needs_review_records": [],
            "written_months": 0,
        }

    # 1. 锁外只读扫描：单次提取同一句证据对应的 (orig_comment, venue, pub_type, evidence)
    planned: Dict[str, Tuple[str, Optional[str], str]] = {}
    scanned = 0
    for file_path in monthly_files:
        papers = json.loads(file_path.read_text(encoding="utf-8"))
        for paper in papers:
            scanned += 1
            pid = str(paper.get("id") or "").strip()
            comment = str(paper.get("comment") or "").strip()
            if not pid or not comment:
                continue
            matched = extract_venue_match_from_comment(comment, conferences=conf_venues, journals=jour_venues)
            venue, pub_type = (matched[0], matched[1]) if matched else (None, "")
            planned[pid] = (comment, venue, pub_type)

    updated_count = 0
    repaired_records: List[Dict] = []
    needs_review_records: List[Dict] = []
    venue_count: Dict[str, int] = {}
    written_months = 0

    # 2. 锁内原子事务流程：先恢复残留日志 → 重读最新磁盘分桶 → 按 id 应用字段补丁 → 事务提交并重建索引
    with archive_write_lock(root):
        recover_pending_migration(root)
        disk_buckets = load_monthly_data(str(root))
        dirty_buckets: Dict[str, List[Dict]] = {}

        for month in sorted(disk_buckets.keys()):
            rows = disk_buckets[month]
            month_dirty = False
            for rec in rows:
                pid = str(rec.get("id") or "").strip()
                comment = str(rec.get("comment") or "").strip()
                plan_entry = planned.get(pid)
                if plan_entry is not None and plan_entry[0] == comment:
                    venue, pub_type = plan_entry[1], plan_entry[2]
                elif comment:
                    matched = extract_venue_match_from_comment(comment, conferences=conf_venues, journals=jour_venues)
                    venue, pub_type = (matched[0], matched[1]) if matched else (None, "")
                else:
                    venue, pub_type = None, ""

                if venue:
                    # 若已有正式出版商 DOI 且已有明确 venue，不再用 comment 覆盖正式期刊名
                    if has_formal_doi(rec) and str(rec.get("venue") or "").strip():
                        continue
                    if (
                        rec.get("venue") != venue
                        or rec.get("conference") != venue
                        or rec.get("is_preprint") is not False
                        or rec.get("publication_type") != pub_type
                    ):
                        rec["conference"] = rec["venue"] = venue
                        rec["is_preprint"] = False
                        rec["publication_type"] = pub_type
                        rec["impact_factor"] = get_impact_factor(rec, IMPACT_FACTOR_TABLE)
                        rec["venue_tier"] = VENUE_TIERS.get(venue_key(venue), "")
                        month_dirty = True
                        updated_count += 1
                    v_head = venue.split()[0]
                    venue_count[v_head] = venue_count.get(v_head, 0) + 1
                elif repair_false_formal:
                    verdict, evidence = _evaluate_false_formal_repair(
                        rec, conferences=conf_venues, journals=jour_venues
                    )
                    if verdict == "auto_downgrade":
                        old_vc = str(rec.get("venue_candidate") or "").strip()
                        rec["venue"] = ""
                        rec["conference"] = ""
                        rec["is_preprint"] = True
                        rec["publication_type"] = "preprint"
                        rec["impact_factor"] = None
                        rec["venue_tier"] = ""
                        if old_vc:
                            is_subword_science = (
                                old_vc.lower() == "science"
                                and not re.search(r"\b(?:in|by|at)\s+science\b", comment, re.I)
                            )
                            is_companion = "companion paper" in comment.lower() and old_vc.lower() in comment.lower()
                            if is_subword_science or is_companion:
                                rec.pop("venue_candidate", None)
                        month_dirty = True
                        repaired_records.append(evidence)
                    elif verdict == "needs_review":
                        needs_review_records.append(evidence)
                    elif comment:
                        old_vc = str(rec.get("venue_candidate") or "").strip()
                        if (
                            old_vc.lower() == "science"
                            and not has_formal_doi(rec)
                            and not str(rec.get("journal_ref") or "").strip()
                            and not re.search(r"\b(?:in|by|at)\s+science\b", comment, re.I)
                        ):
                            rec.pop("venue_candidate", None)
                            month_dirty = True

            if month_dirty:
                dirty_buckets[month] = rows

        if dirty_buckets:
            stored_ver = read_stored_classifier_version(str(root))
            written_months = commit_monthly_buckets_transactional(
                root,
                dirty_buckets,
                remove_empty=False,
                classifier_version=stored_ver or None,
                rebuild_index=True,
            )

    print(f"\n{'=' * 40}")
    print("✅ 全部更新完成！")
    print("📊 统计：")
    print(f"  - 扫描总论文数：{scanned}")
    print(f"  - 更新正式会议/期刊：{updated_count} 篇")
    if repair_false_formal:
        print(f"  - 可追溯修正误升级预印本：{len(repaired_records)} 篇")
        if needs_review_records:
            print(f"  - 保留原字段待核实记录：{len(needs_review_records)} 篇")
    print(f"  - 事务写入月份数：{written_months}")

    if venue_count:
        print("\n📍 会议/期刊分布：")
        for venue, count in sorted(venue_count.items(), key=lambda x: x[1], reverse=True)[:10]:
            print(f"  - {venue}: {count} 篇")

    return {
        "scanned": scanned,
        "updated": updated_count,
        "repaired_false_formal": len(repaired_records),
        "needs_review_count": len(needs_review_records),
        "repaired_records": repaired_records,
        "needs_review_records": needs_review_records,
        "written_months": written_months,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default="data", help="Archive data directory")
    parser.add_argument(
        "--repair-false-formal",
        action="store_true",
        help="Downgrade historical preprint records traceably misclassified by legacy comment rules.",
    )
    args = parser.parse_args()
    update_papers_with_venue(args.data_dir, repair_false_formal=args.repair_false_formal)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
