"""Chinese intelligent-CFD collection, discovery tracking and reporting."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from daily_paper.classify import is_intelligent_cfd_paper
from daily_paper.merge import _direct_identity_match, wos_preprint_replacement_reason, merge_two_papers
from daily_paper.normalizer import finalize_paper
from daily_paper.storage import (
    archive_write_lock,
    build_month_index,
    commit_monthly_buckets_transactional,
    load_monthly_data,
    recover_pending_migration,
    save_monthly_data,
    split_papers_by_month,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def discovery_now() -> tuple[str, str]:
    now = datetime.now(SHANGHAI)
    return now.date().isoformat(), now.isoformat(timespec="seconds")


def relevance_score(paper: dict) -> int:
    """Transparent 0-100 score; classification remains the admission gate."""
    score = 45
    details = paper.get("classification_score") or {}
    if details:
        score += min(25, max(int(item.get("score", 0)) for item in details.values()) * 3)
    if paper.get("abstract"):
        score += 8
    if paper.get("official_keywords") or paper.get("keywords"):
        score += 5
    if paper.get("doi"):
        score += 4
    if paper.get("pdf_url") or paper.get("access_url"):
        score += 3
    score += min(10, int(paper.get("journal_priority", 0)) * 2)
    return max(0, min(100, score))


def matches(left, right):
    return _direct_identity_match(left, right) or bool(wos_preprint_replacement_reason(left, right))


def prepare_candidates(candidates: list[dict], existing: list[dict], config: dict) -> tuple[list[dict], list[dict]]:
    day, timestamp = discovery_now()
    known = list(existing)
    prepared = []
    new_papers = []
    for raw in candidates:
        paper = finalize_paper(raw, config)
        if not is_intelligent_cfd_paper(paper):
            continue
        is_new = not any(matches(old, paper) for old in known)
        if is_new:
            existing_seen = paper.get("first_seen")
            if not (isinstance(existing_seen, str) and len(existing_seen) == 10 and existing_seen[4] == "-" and existing_seen[7] == "-"):
                paper["first_seen"] = day
            if not paper.get("first_seen_at"):
                paper["first_seen_at"] = timestamp
        else:
            # Empty values do not overwrite historical discovery metadata during merge.
            paper["first_seen"] = ""
            paper["first_seen_at"] = ""
        paper["last_seen_at"] = timestamp
        paper["relevance_score"] = relevance_score(paper)
        paper["zotero_lookup_url"] = (
            f"https://doi.org/{paper['doi']}" if paper.get("doi") else paper.get("paper_url", "")
        )
        prepared.append(paper)
        if is_new:
            new_papers.append(paper)
            known.append(paper)
    return prepared, new_papers


def merge_and_save(existing: list[dict], candidates: list[dict], data_dir: Path, config: dict | None = None) -> list[dict]:
    """Update only touched records/months under an exclusive archive lock; never overwrite concurrent writers."""
    if config is None:
        import yaml
        config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text("utf8"))
    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        month_papers = load_monthly_data(str(data_dir))
        touched_months = set()
        for candidate in candidates:
            for month, records in month_papers.items():
                match = next((i for i, old in enumerate(records) if matches(old, candidate)), None)
                if match is not None:
                    candidate = merge_two_papers(records.pop(match), candidate)
                    touched_months.add(month)
                    break
            candidate = finalize_paper(candidate, config)
            month = next(iter(split_papers_by_month([candidate])))
            month_papers.setdefault(month, []).append(candidate)
            touched_months.add(month)

        if touched_months:
            commit_monthly_buckets_transactional(
                data_dir,
                {m: month_papers.get(m, []) for m in touched_months},
                remove_empty=False,
                rebuild_index=True,
            )
        elif not (Path(data_dir) / "index.json").is_file():
            build_month_index(str(data_dir))
        return [paper for papers in month_papers.values() for paper in papers]


def render_daily_report(
    new_papers: list[dict],
    all_candidates: list[dict],
    source_counts: dict[str, int],
    output_path: Path,
) -> None:
    day, timestamp = discovery_now()
    ranked = sorted(new_papers, key=lambda item: (-int(item.get("relevance_score", 0)), item.get("title", "")))
    lines = [
        f"# 中文智能 CFD 文献日报：{day}",
        "",
        f"- 本次运行：{timestamp}",
        f"- 首次发现：{len(ranked)} 篇",
        f"- 本次有效候选：{len(all_candidates)} 篇",
        "- 日期口径：`first_seen` 是系统首次发现日期；`published` 是来源标注的出版/网络发表日期。",
        "- 全文策略：仓库只保存链接和元数据，不保存或公开机构权限 PDF。",
        "",
        "## 来源状态",
        "",
    ]
    for source, count in sorted(source_counts.items()):
        lines.append(f"- {source}: {count} 篇")
    lines.extend(["", "## 今日首次发现", ""])
    if not ranked:
        lines.append("本次没有首次发现的相关论文。期刊非每日出版，这是正常状态。")
    for index, paper in enumerate(ranked, 1):
        title = paper.get("title", "未命名")
        page_url = paper.get("paper_url") or paper.get("zotero_lookup_url") or ""
        title_md = f"[{title}]({page_url})" if page_url else title
        fulltext = paper.get("access_url") or paper.get("pdf_url") or page_url
        zotero = paper.get("zotero_lookup_url") or page_url
        lines.extend([
            f"### {index}. {title_md}",
            "",
            f"- 作者：{paper.get('authors') or '待补全'}",
            f"- 期刊：{paper.get('venue') or '待补全'}",
            f"- 来源发表日期：{paper.get('published') or 'unknown'}",
            f"- 首次发现日期：{paper.get('first_seen') or day}",
            f"- 相关性评分：{paper.get('relevance_score', 0)}/100",
            f"- DOI：{paper.get('doi') or '无'}",
            f"- 关键词：{'、'.join(paper.get('keywords') or []) or '待补全'}",
            f"- 全文入口：{f'[打开]({fulltext})' if fulltext else '需在机构数据库中人工检索'}",
            f"- Zotero 识别入口：{f'[打开]({zotero})' if zotero else '无'}",
            f"- 摘要：{paper.get('abstract') or '待补全'}",
            "",
        ])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


_CHINESE_CHANNEL_SOURCES = frozenset({"official_journal", "cnki", "wanfang", "cqvip"})


def _is_chinese_channel_record(rec: dict) -> bool:
    """Return True iff the record originates from the Chinese collection channels (not global arXiv/Crossref/OpenAlex)."""
    if not isinstance(rec, dict):
        return False
    candidates: list[str] = []
    if rec.get("source"):
        candidates.append(str(rec.get("source") or "").strip().lower())
    for item in rec.get("sources") or []:
        if item:
            candidates.append(str(item).strip().lower())
    return any(src in _CHINESE_CHANNEL_SOURCES or src.startswith("manual_") for src in candidates)


def collect_day_discovered_papers(
    saved_records: list[dict],
    day: str,
    run_new_papers: list[dict],
    run_json_path: Path | None = None,
) -> list[dict]:
    """Union today's newly discovered Chinese records with prior same-day Chinese discoveries so reruns stay monotonic."""
    prior_ids: set[str] = set()
    if run_json_path is not None and run_json_path.is_file():
        try:
            old_payload = json.loads(run_json_path.read_text(encoding="utf-8"))
            if isinstance(old_payload, dict) and old_payload.get("run_date") == day:
                for nid in old_payload.get("new_ids") or []:
                    if str(nid or "").strip():
                        prior_ids.add(str(nid).strip())
        except (OSError, ValueError):
            pass

    seen_ids: set[str] = set()
    combined: list[dict] = []

    def _add(rec: dict) -> None:
        if not isinstance(rec, dict):
            return
        pid = str(rec.get("id") or "").strip()
        if pid and pid in seen_ids:
            return
        if pid:
            seen_ids.add(pid)
        combined.append(rec)

    for rec in run_new_papers:
        _add(rec)
    for rec in saved_records:
        pid = str(rec.get("id") or "").strip()
        if pid and pid in prior_ids:
            _add(rec)
        elif str(rec.get("first_seen") or "") == day and _is_chinese_channel_record(rec):
            _add(rec)
    return combined


def write_run_json(
    new_papers: list[dict],
    all_candidates: list[dict],
    source_counts: dict[str, int],
    output_path: Path,
    *,
    day: str | None = None,
    run_new_count: int | None = None,
) -> None:
    cur_day, timestamp = discovery_now()
    target_day = day or cur_day

    merged_ids: list[str] = []
    seen_ids: set[str] = set()
    for p in new_papers:
        pid = str(p.get("id") or "").strip()
        if pid and pid not in seen_ids:
            seen_ids.add(pid)
            merged_ids.append(pid)

    if output_path.is_file():
        try:
            prev = json.loads(output_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("run_date") == target_day:
                for oid in prev.get("new_ids") or []:
                    soid = str(oid or "").strip()
                    if soid and soid not in seen_ids:
                        seen_ids.add(soid)
                        merged_ids.append(soid)
        except (OSError, ValueError):
            pass

    payload = {
        "run_date": target_day,
        "run_at": timestamp,
        "new_count": len(merged_ids) if merged_ids else len(new_papers),
        "run_new_count": len(new_papers) if run_new_count is None else int(run_new_count),
        "candidate_count": len(all_candidates),
        "source_counts": source_counts,
        "new_ids": merged_ids,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_existing(data_dir: Path) -> list[dict]:
    data_dir.mkdir(parents=True, exist_ok=True)
    return [paper for papers in load_monthly_data(str(data_dir)).values() for paper in papers]
