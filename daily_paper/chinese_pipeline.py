"""Chinese intelligent-CFD collection, discovery tracking and reporting."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Iterable
from contextlib import contextmanager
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


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(str(tmp_path), str(path))
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


@contextmanager
def _file_lock(path: Path, timeout: float = 10.0):
    lock_path = path.parent / f"{path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.monotonic() + float(timeout)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring lock {lock_path}")
                    time.sleep(0.01)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring lock {lock_path}")
                    time.sleep(0.01)
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        os.close(fd)


def prepare_candidates(
    candidates: list[dict],
    existing: list[dict],
    config: dict,
    *,
    day: str | None = None,
    timestamp: str | None = None,
) -> tuple[list[dict], list[dict]]:
    if day is None or timestamp is None:
        cur_day, cur_ts = discovery_now()
        day = day or cur_day
        timestamp = timestamp or cur_ts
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
            existing_cn_seen = paper.get("chinese_first_seen")
            if not (isinstance(existing_cn_seen, str) and len(existing_cn_seen) == 10 and existing_cn_seen[4] == "-" and existing_cn_seen[7] == "-"):
                paper["chinese_first_seen"] = day
        else:
            # Empty values do not overwrite historical discovery metadata during merge.
            paper["first_seen"] = ""
            paper["first_seen_at"] = ""
            paper["chinese_first_seen"] = ""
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


def merge_and_save_returning_new(
    existing: list[dict],
    candidates: list[dict],
    data_dir: Path,
    config: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """Update only touched records/months under an exclusive archive lock; return (all_records, newly_inserted)."""
    if config is None:
        import yaml
        config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text("utf8"))
    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        month_papers = load_monthly_data(str(data_dir))
        touched_months = set()
        inserted_records: list[dict] = []
        for candidate in candidates:
            is_newly_inserted = True
            for month, records in month_papers.items():
                match = next((i for i, old in enumerate(records) if matches(old, candidate)), None)
                if match is not None:
                    is_newly_inserted = False
                    # Existing record already on disk (e.g., global source first or concurrent Chinese worker):
                    # never stamp candidate's chinese_first_seen onto an existing record.
                    cand_copy = dict(candidate)
                    cand_copy.pop("chinese_first_seen", None)
                    cand_copy.pop("first_seen", None)
                    cand_copy.pop("first_seen_at", None)
                    candidate = merge_two_papers(records.pop(match), cand_copy)
                    touched_months.add(month)
                    break
            candidate = finalize_paper(candidate, config)
            month = next(iter(split_papers_by_month([candidate])))
            month_papers.setdefault(month, []).append(candidate)
            touched_months.add(month)
            if is_newly_inserted:
                inserted_records.append(candidate)

        if touched_months:
            commit_monthly_buckets_transactional(
                data_dir,
                {m: month_papers.get(m, []) for m in touched_months},
                remove_empty=False,
                rebuild_index=True,
            )
        elif not (Path(data_dir) / "index.json").is_file():
            build_month_index(str(data_dir))
        return [paper for papers in month_papers.values() for paper in papers], inserted_records


def merge_and_save(existing: list[dict], candidates: list[dict], data_dir: Path, config: dict | None = None) -> list[dict]:
    """Update only touched records/months under an exclusive archive lock; never overwrite concurrent writers."""
    all_records, _inserted = merge_and_save_returning_new(existing, candidates, data_dir, config)
    return all_records


def render_daily_report(
    new_papers: list[dict],
    all_candidates: list[dict],
    source_counts: dict[str, int],
    output_path: Path,
    *,
    day: str | None = None,
    timestamp: str | None = None,
) -> None:
    if day is None or timestamp is None:
        cur_day, cur_ts = discovery_now()
        day = day or cur_day
        timestamp = timestamp or cur_ts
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
    _atomic_write_text(output_path, "\n".join(lines).rstrip() + "\n")


_CHINESE_CHANNEL_SOURCES = frozenset({"official_journal", "cnki", "wanfang", "cqvip"})


def _build_canonical_id_map(saved_records: Iterable[dict]) -> dict[str, str]:
    """Map current IDs and historical previous_ids onto each surviving record's canonical ID."""
    alias_map: dict[str, str] = {}
    for rec in saved_records:
        if not isinstance(rec, dict):
            continue
        pid = str(rec.get("id") or "").strip()
        if not pid:
            continue
        alias_map[pid] = pid
        for old_id in rec.get("previous_ids") or []:
            oid = str(old_id or "").strip()
            if oid and oid not in alias_map:
                alias_map[oid] = pid
    return alias_map


_CHINESE_ID_PREFIXES = ("journal-", "cnki-", "wanfang-", "cqvip-", "manual_")


def _is_chinese_src_token(src: str) -> bool:
    low = str(src or "").strip().lower()
    return low in _CHINESE_CHANNEL_SOURCES or low.startswith("manual_")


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
    return any(_is_chinese_src_token(src) for src in candidates)


def _is_chinese_first_discovery(
    rec: dict,
    day: str,
    *,
    prior_chinese_aliases: set[str] | None = None,
) -> bool:
    """Return True iff rec represents an authentic Chinese-channel first discovery on `day`."""
    if not isinstance(rec, dict):
        return False
    cn_seen = str(rec.get("chinese_first_seen") or "").strip()
    if cn_seen:
        return cn_seen == day
    if str(rec.get("first_seen") or "").strip() != day:
        return False
    prev_ids = [str(oid or "").strip().lower() for oid in (rec.get("previous_ids") or [])]
    first_seen_at = str(rec.get("first_seen_at") or "").strip()
    if first_seen_at.startswith(f"{day}T") and (
        any(oid.startswith(_CHINESE_ID_PREFIXES) for oid in prev_ids) or _has_chinese_channel_source(rec)
    ):
        # Legacy pre-chinese_first_seen Chinese ingest timestamp + Chinese alias/source survives 9c43cc7 upgrades.
        return True
    if prior_chinese_aliases and any(oid.startswith(_CHINESE_ID_PREFIXES) for oid in prev_ids):
        # Legacy pre-chinese_first_seen records (e.g. 2026-07-17) are accepted only when a Chinese alias is corroborated.
        if any(oid.startswith(_CHINESE_ID_PREFIXES) and oid in prior_chinese_aliases for oid in prev_ids):
            return True
    sources = [str(s or "").strip() for s in (rec.get("sources") or []) if str(s or "").strip()]
    if sources:
        # Without explicit chinese_first_seen or verified Chinese-alias evidence, reject global-mixed records.
        return all(_is_chinese_src_token(s) for s in sources)
    return _is_chinese_src_token(str(rec.get("source") or "").strip())


def _load_prior_chinese_aliases(run_json_path: Path | None, day: str) -> tuple[set[str], dict[str, str]]:
    """Load verified Chinese-prefix IDs and persisted legacy alias evidence from that day's run log."""
    raw_aliases: set[str] = set()
    persisted_map: dict[str, str] = {}
    if run_json_path is None or not run_json_path.is_file():
        return raw_aliases, persisted_map
    try:
        old_payload = json.loads(run_json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return raw_aliases, persisted_map
    if not isinstance(old_payload, dict) or old_payload.get("run_date") != day:
        return raw_aliases, persisted_map
    for nid in old_payload.get("new_ids") or []:
        low = str(nid or "").strip().lower()
        if low and low.startswith(_CHINESE_ID_PREFIXES):
            raw_aliases.add(low)
    raw_map = old_payload.get("verified_legacy_aliases")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            ck = str(k or "").strip().lower()
            cv = str(v or "").strip().lower()
            if ck and cv and cv.startswith(_CHINESE_ID_PREFIXES):
                persisted_map[ck] = cv
    return raw_aliases, persisted_map


def _record_matching_legacy_alias(rec: dict, raw_aliases: set[str], persisted_map: dict[str, str]) -> str:
    """Return the verified Chinese legacy alias authenticating `rec`, or empty string if none."""
    if not isinstance(rec, dict):
        return ""
    cid_lower = str(rec.get("id") or "").strip().lower()
    persisted = persisted_map.get(cid_lower, "") if cid_lower else ""
    for oid in rec.get("previous_ids") or []:
        low = str(oid or "").strip().lower()
        if not low or not low.startswith(_CHINESE_ID_PREFIXES):
            continue
        if low in raw_aliases or (persisted and low == persisted):
            return low
    return ""


def collect_day_discovered_papers(
    saved_records: list[dict],
    day: str,
    run_new_papers: list[dict],
    run_json_path: Path | None = None,
) -> list[dict]:
    """Collect verified same-day Chinese first discoveries from surviving archive records, dropping orphan/external IDs."""
    alias_map = _build_canonical_id_map(saved_records)
    by_canonical: dict[str, dict] = {}
    for rec in saved_records:
        if isinstance(rec, dict):
            pid = str(rec.get("id") or "").strip()
            if pid and pid not in by_canonical:
                by_canonical[pid] = rec

    raw_aliases, persisted_map = _load_prior_chinese_aliases(run_json_path, day)

    def _aliases_for(rec: dict) -> set[str]:
        cid_low = str(rec.get("id") or "").strip().lower()
        persisted = persisted_map.get(cid_low, "") if cid_low else ""
        return (raw_aliases | {persisted}) if persisted else raw_aliases

    prior_ids: set[str] = set()
    if run_json_path is not None and run_json_path.is_file():
        try:
            old_payload = json.loads(run_json_path.read_text(encoding="utf-8"))
            if isinstance(old_payload, dict) and old_payload.get("run_date") == day:
                for nid in old_payload.get("new_ids") or []:
                    snid = str(nid or "").strip()
                    if not snid:
                        continue
                    cid = alias_map.get(snid, snid)
                    if cid in by_canonical and _is_chinese_first_discovery(
                        by_canonical[cid], day, prior_chinese_aliases=_aliases_for(by_canonical[cid])
                    ):
                        prior_ids.add(cid)
        except (OSError, ValueError):
            pass

    seen_ids: set[str] = set()
    combined: list[dict] = []

    def _add(rec: dict) -> None:
        if not isinstance(rec, dict):
            return
        raw_id = str(rec.get("id") or "").strip()
        cid = alias_map.get(raw_id, raw_id) if raw_id else ""
        if by_canonical and (not cid or cid not in by_canonical):
            return
        target = by_canonical.get(cid, rec) if cid else rec
        if not _is_chinese_first_discovery(target, day, prior_chinese_aliases=_aliases_for(target)):
            return
        tid = str(target.get("id") or cid or "").strip()
        if tid and tid in seen_ids:
            return
        if tid:
            seen_ids.add(tid)
        combined.append(target)

    for rec in run_new_papers:
        _add(rec)
    for rec in saved_records:
        pid = str(rec.get("id") or "").strip()
        cid = alias_map.get(pid, pid) if pid else ""
        if cid and cid in prior_ids:
            _add(rec)
        elif _is_chinese_first_discovery(rec, day, prior_chinese_aliases=_aliases_for(rec)):
            _add(rec)
    return combined


def write_run_json(
    new_papers: list[dict],
    all_candidates: list[dict],
    source_counts: dict[str, int],
    output_path: Path,
    *,
    day: str | None = None,
    timestamp: str | None = None,
    run_new_count: int | None = None,
    alias_map: dict[str, str] | None = None,
    replace_ids: bool = False,
    verified_legacy_aliases: dict[str, str] | None = None,
) -> None:
    if day is None or timestamp is None:
        cur_day, cur_ts = discovery_now()
        target_day = day or cur_day
        run_ts = timestamp or cur_ts
    else:
        target_day = day
        run_ts = timestamp

    aliases = alias_map or {}
    merged_ids: list[str] = []
    seen_ids: set[str] = set()
    for p in new_papers:
        raw_pid = str(p.get("id") or "").strip()
        pid = aliases.get(raw_pid, raw_pid) if raw_pid else ""
        if pid and pid not in seen_ids:
            seen_ids.add(pid)
            merged_ids.append(pid)

    with _file_lock(output_path):
        if not replace_ids and output_path.is_file():
            try:
                prev = json.loads(output_path.read_text(encoding="utf-8"))
                if isinstance(prev, dict) and prev.get("run_date") == target_day:
                    for oid in prev.get("new_ids") or []:
                        soid = str(oid or "").strip()
                        cid = aliases.get(soid, soid) if soid else ""
                        if cid and cid not in seen_ids:
                            seen_ids.add(cid)
                            merged_ids.append(cid)
            except (OSError, ValueError):
                pass

        payload = {
            "run_date": target_day,
            "run_at": run_ts,
            "new_count": len(merged_ids),
            "run_new_count": len(new_papers) if run_new_count is None else int(run_new_count),
            "candidate_count": len(all_candidates),
            "source_counts": source_counts,
            "new_ids": merged_ids,
        }
        if verified_legacy_aliases:
            cleaned_aliases = {
                str(k).strip(): str(v).strip().lower()
                for k, v in verified_legacy_aliases.items()
                if str(k or "").strip() and str(v or "").strip().lower().startswith(_CHINESE_ID_PREFIXES)
            }
            if cleaned_aliases:
                payload["verified_legacy_aliases"] = dict(sorted(cleaned_aliases.items()))
        _atomic_write_text(output_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def finalize_daily_outputs_with_stats(
    *,
    data_dir: Path,
    day: str,
    timestamp: str,
    run_new_papers: list[dict],
    all_candidates: list[dict],
    source_counts: dict[str, int],
    report_path: Path,
    run_json_path: Path,
    authoritative_run_new: bool = False,
) -> tuple[list[dict], list[dict]]:
    """Serialize daily Markdown report and run JSON updates under archive_write_lock; return (day_new, actual_run_new)."""
    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        saved_all = [paper for papers in load_monthly_data(str(data_dir)).values() for paper in papers]
        alias_map = _build_canonical_id_map(saved_all)
        raw_aliases, persisted_map = _load_prior_chinese_aliases(run_json_path, day)
        already_claimed_ids: set[str] = set()
        if not authoritative_run_new and run_json_path.is_file():
            try:
                old_payload = json.loads(run_json_path.read_text(encoding="utf-8"))
                if isinstance(old_payload, dict) and old_payload.get("run_date") == day:
                    for nid in old_payload.get("new_ids") or []:
                        snid = str(nid or "").strip()
                        if snid:
                            already_claimed_ids.add(alias_map.get(snid, snid))
            except (OSError, ValueError):
                pass
        day_new_papers = collect_day_discovered_papers(saved_all, day, run_new_papers, run_json_path)
        verified_legacy_aliases: dict[str, str] = {}
        for d in day_new_papers:
            if str(d.get("chinese_first_seen") or "").strip():
                continue
            did = str(d.get("id") or "").strip()
            matched_alias = _record_matching_legacy_alias(d, raw_aliases, persisted_map)
            if not matched_alias and str(d.get("first_seen_at") or "").strip().startswith(f"{day}T"):
                matched_alias = next(
                    (
                        str(oid or "").strip().lower()
                        for oid in (d.get("previous_ids") or [])
                        if str(oid or "").strip().lower().startswith(_CHINESE_ID_PREFIXES)
                    ),
                    "",
                )
            if did and matched_alias:
                verified_legacy_aliases[did] = matched_alias
        day_new_ids = {str(d.get("id") or "").strip() for d in day_new_papers if str(d.get("id") or "").strip()}
        actual_run_new: list[dict] = []
        seen_run_new: set[str] = set()
        for rec in run_new_papers:
            raw_id = str(rec.get("id") or "").strip()
            cid = alias_map.get(raw_id, raw_id) if raw_id else ""
            if cid and cid in day_new_ids and cid not in already_claimed_ids and cid not in seen_run_new:
                seen_run_new.add(cid)
                actual_run_new.append(rec)
        render_daily_report(
            day_new_papers,
            all_candidates,
            source_counts,
            report_path,
            day=day,
            timestamp=timestamp,
        )
        write_run_json(
            day_new_papers,
            all_candidates,
            source_counts,
            run_json_path,
            day=day,
            timestamp=timestamp,
            run_new_count=len(actual_run_new),
            alias_map=alias_map,
            replace_ids=True,
            verified_legacy_aliases=verified_legacy_aliases,
        )
        return day_new_papers, actual_run_new


def finalize_daily_outputs(
    *,
    data_dir: Path,
    day: str,
    timestamp: str,
    run_new_papers: list[dict],
    all_candidates: list[dict],
    source_counts: dict[str, int],
    report_path: Path,
    run_json_path: Path,
) -> list[dict]:
    """Backward-compatible wrapper returning daily verified papers."""
    day_new_papers, _actual_run_new = finalize_daily_outputs_with_stats(
        data_dir=data_dir,
        day=day,
        timestamp=timestamp,
        run_new_papers=run_new_papers,
        all_candidates=all_candidates,
        source_counts=source_counts,
        report_path=report_path,
        run_json_path=run_json_path,
    )
    return day_new_papers


def load_existing(data_dir: Path) -> list[dict]:
    data_dir.mkdir(parents=True, exist_ok=True)
    return [paper for papers in load_monthly_data(str(data_dir)).values() for paper in papers]
