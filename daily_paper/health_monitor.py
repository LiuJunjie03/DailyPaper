"""14-day rolling pipeline health metrics persistence and automatic CI ::warning:: alerts."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from daily_paper.enrich import MAX_ENRICH_ATTEMPTS, paper_needs_enrichment_work
from daily_paper.storage import (
    archive_write_lock,
    load_monthly_data,
    recover_pending_migration,
    write_json_if_changed,
)

logger = logging.getLogger(__name__)

HEALTH_FILENAME = "pipeline_health.json"


def count_active_backoff_queue(data_dir: str | Path) -> int:
    """Count archive records currently sitting in active enrichment backoff (1 <= attempts < MAX and still incomplete)."""
    root = Path(data_dir)
    if not root.is_dir():
        return 0
    month_map = load_monthly_data(str(root))
    count = 0
    for rows in month_map.values():
        for rec in rows:
            attempts = int(rec.get("enrich_attempts") or 0)
            if 0 < attempts < MAX_ENRICH_ATTEMPTS and paper_needs_enrichment_work(rec):
                count += 1
    return count


def load_health_payload(data_dir: str | Path) -> Dict[str, Any]:
    """Load full pipeline_health.json payload defensively."""
    fp = Path(data_dir) / HEALTH_FILENAME
    if not fp.is_file():
        return {}
    try:
        payload = json.loads(fp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(payload, dict):
        return dict(payload)
    if isinstance(payload, list):
        return {"history": [dict(x) for x in payload if isinstance(x, dict) and x.get("date")]}
    return {}


def load_health_history(data_dir: str | Path) -> List[Dict[str, Any]]:
    """Load rolling daily health history entries from data/pipeline_health.json."""
    payload = load_health_payload(data_dir)
    hist = payload.get("history")
    if isinstance(hist, list):
        return [dict(x) for x in hist if isinstance(x, dict) and x.get("date")]
    return []


def evaluate_health_alerts(
    history: List[Dict[str, Any]],
    config: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str]]:
    """Evaluate 4 automatic stability alerts over the rolling daily history.

    Returns a list of (warning_title, warning_message) tuples.
    """
    if not history:
        return []
    cfg = ((config or {}).get("health_alerts") or {}) if isinstance(config, dict) else {}
    s2_min_ok = int(cfg.get("s2_min_queries_succeeded", 3))
    s2_streak = max(1, int(cfg.get("s2_low_streak_days", 3)))
    oa_max_credits = int(cfg.get("openalex_max_daily_credits", 2000))
    backoff_streak = max(2, int(cfg.get("backoff_growth_streak_days", 7)))
    max_elapsed_s = float(cfg.get("max_elapsed_seconds", 1200.0))

    ordered = sorted(history, key=lambda x: str(x.get("date", "")))
    latest = ordered[-1]
    alerts: List[Tuple[str, str]] = []

    # 1. S2 consecutive low completion (e.g., < 3 succeeded queries for 3 consecutive days)
    s2_enabled_days = [d for d in ordered if int(d.get("s2_queries_total") or 0) > 0]
    if len(s2_enabled_days) >= s2_streak:
        tail_s2 = s2_enabled_days[-s2_streak:]
        if all(int(d.get("s2_queries_succeeded") or 0) < s2_min_ok for d in tail_s2):
            detail = ", ".join(
                f"{d['date']}:{d.get('s2_queries_succeeded', 0)}/{d.get('s2_queries_total', 0)}"
                for d in tail_s2
            )
            alerts.append((
                "Pipeline Health: Semantic Scholar Low Completion",
                f"Semantic Scholar 连续 {s2_streak} 天跑完检索式少于 {s2_min_ok} 条 ({detail})",
            ))

    # 2. OpenAlex single-day credits > threshold (default 2000)
    oa_credits = int(latest.get("openalex_credits_used") or 0)
    if oa_credits > oa_max_credits:
        alerts.append((
            "Pipeline Health: OpenAlex High Credit Usage",
            f"OpenAlex 当日消耗 {oa_credits} credits，超过告警阈值 {oa_max_credits} credits",
        ))

    # 3. Backoff queue strictly growing across backoff_streak consecutive days
    if len(ordered) >= backoff_streak:
        tail_bo = ordered[-backoff_streak:]
        sizes = [int(d.get("backoff_queue_size") or 0) for d in tail_bo]
        if all(sizes[i] < sizes[i + 1] for i in range(len(sizes) - 1)):
            seq = " -> ".join(f"{d['date']}:{int(d.get('backoff_queue_size') or 0)}" for d in tail_bo)
            alerts.append((
                "Pipeline Health: Backoff Queue Growing",
                f"级联补全退避队列已连续 {backoff_streak} 天单调增长 ({seq})",
            ))

    # 4. Total pipeline elapsed time > 20 minutes (1200s)
    elapsed_s = float(latest.get("elapsed_seconds") or 0.0)
    if elapsed_s > max_elapsed_s:
        alerts.append((
            "Pipeline Health: Runtime Exceeded Threshold",
            f"本次抓取补全写盘总耗时 {elapsed_s:.1f}s ({elapsed_s / 60.0:.1f}m)，超过告警阈值 {max_elapsed_s:.0f}s",
        ))

    # 5. Any enabled source with zero successful output in the latest daily run
    s2_total = int(latest.get("s2_queries_total") or 0)
    s2_ok = int(latest.get("s2_queries_succeeded") or 0)
    s2_rec = int(latest.get("s2_deferred_recovered") or 0)
    failed_sources = [str(s).strip() for s in (latest.get("failed_enabled_sources") or []) if str(s).strip()]
    if s2_total > 0 and s2_ok == 0:
        alerts.append((
            "Pipeline Health: Enabled Source Zero Success",
            f"Semantic Scholar 当日全部检索失败 (0/{s2_total} 成功，延后重试恢复 {s2_rec} 条)",
        ))
    for src_name in failed_sources:
        if "semantic scholar" in src_name.lower() and s2_total > 0 and s2_ok == 0:
            continue
        alerts.append((
            "Pipeline Health: Enabled Source Zero Success",
            f"已启用来源 {src_name} 当日抓取全失败 (0 篇输出)",
        ))

    return alerts


def _should_replace_health_entry(existing: Optional[Dict[str, Any]], incoming: Dict[str, Any]) -> bool:
    if existing is None:
        return True
    old_ts = str(existing.get("updated_at") or "").strip()
    new_ts = str(incoming.get("updated_at") or "").strip()
    if old_ts and new_ts and new_ts < old_ts:
        return False
    return True


def record_and_check_pipeline_health(
    data_dir: str | Path,
    entry: Dict[str, Any],
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[Tuple[str, str]]]:
    """在排他归档锁内按日单调合并健康快照（隔离 subset/backfill 至 aux_history），避免并发丢告警。"""
    cfg = ((config or {}).get("health_alerts") or {}) if isinstance(config, dict) else {}
    max_days = max(1, int(cfg.get("history_days", 14)))
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)

    entry_copy = dict(entry)
    if not str(entry_copy.get("updated_at") or "").strip():
        entry_copy["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    mode = str(entry_copy.get("run_mode") or "daily").strip().lower()

    with archive_write_lock(root):
        recover_pending_migration(root)
        existing_payload = load_health_payload(root)
        existing_hist = [
            dict(x)
            for x in (existing_payload.get("history") or [])
            if isinstance(x, dict) and x.get("date") and str(x.get("run_mode") or "daily").strip().lower() == "daily"
        ]
        existing_aux = [
            dict(x)
            for x in (existing_payload.get("aux_history") or [])
            if isinstance(x, dict) and x.get("date")
        ]

        if mode == "daily":
            by_date: Dict[str, Dict[str, Any]] = {}
            for item in existing_hist:
                dk = str(item["date"])
                if _should_replace_health_entry(by_date.get(dk), item):
                    by_date[dk] = dict(item)
            dk_new = str(entry_copy["date"])
            if _should_replace_health_entry(by_date.get(dk_new), entry_copy):
                by_date[dk_new] = entry_copy
            trimmed = [by_date[k] for k in sorted(by_date.keys())[-max_days:]]
            alerts = evaluate_health_alerts(trimmed, config)
            payload: Dict[str, Any] = {
                "max_days": max_days,
                "latest_alerts": [{"title": t, "message": m} for t, m in alerts],
                "history": trimmed,
            }
            if existing_aux:
                payload["aux_history"] = existing_aux[-max_days:]
        else:
            by_aux_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for item in existing_aux:
                ak = (str(item["date"]), str(item.get("run_mode") or "aux").strip().lower())
                if _should_replace_health_entry(by_aux_key.get(ak), item):
                    by_aux_key[ak] = dict(item)
            ak_new = (str(entry_copy["date"]), mode)
            if _should_replace_health_entry(by_aux_key.get(ak_new), entry_copy):
                by_aux_key[ak_new] = entry_copy
            trimmed_aux = [by_aux_key[k] for k in sorted(by_aux_key.keys())[-max_days:]]
            ordered_hist = sorted(existing_hist, key=lambda x: str(x.get("date", "")))[-max_days:]
            alerts = evaluate_health_alerts(ordered_hist, config) if ordered_hist else []
            payload = {
                "max_days": max_days,
                "latest_alerts": [{"title": t, "message": m} for t, m in alerts],
                "history": ordered_hist,
                "aux_history": trimmed_aux,
            }

        write_json_if_changed(root / HEALTH_FILENAME, payload)
        return payload, alerts
