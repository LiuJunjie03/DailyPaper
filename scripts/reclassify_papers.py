"""
修复脚本：对现有论文数据重新运行层级分类。
解决 2026-02 到 2026-06 论文缺少 "流体力学 / 智能CFD / ..." 层级标签的问题。
"""
import os
import sys
import json
import re

# 将项目根目录加入 path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fetch_papers import PaperFetcher
from daily_paper.classify import classify_paper, compute_classifier_version
from daily_paper.storage import (
    archive_write_lock,
    build_month_index,
    commit_monthly_buckets_transactional,
    is_month_file,
    load_monthly_data,
    read_stored_classifier_version,
    recover_pending_migration,
)


def _text_fingerprint(paper: dict) -> tuple:
    return (
        str(paper.get("title") or ""),
        str(paper.get("abstract") or ""),
        str(paper.get("venue") or ""),
        str(paper.get("conference") or ""),
        tuple(str(c) for c in (paper.get("categories") or ())),
    )


def reclassify(data_dir: str | None = None, config: dict | None = None):
    if config is None or data_dir is None:
        fetcher = PaperFetcher()
        if config is None:
            config = fetcher.config
        if data_dir is None:
            data_dir = config.get("output", {}).get("data_dir", "data")

    total_papers = 0
    reclassified = 0
    # 锁外只读预计算每篇论文的文本指纹与分类结果；锁内若正文发生并发修改或新增记录，立即基于最新正文重算
    planned: dict[str, tuple[tuple, list[str], str]] = {}

    for filename in sorted(os.listdir(data_dir)):
        if not is_month_file(filename):
            continue

        path = os.path.join(data_dir, filename)
        with open(path, "r", encoding="utf-8") as f:
            papers = json.load(f)

        for paper in papers:
            total_papers += 1
            pid = str(paper.get("id") or "").strip()
            new_tags = classify_paper(paper, config)
            if pid:
                planned[pid] = (_text_fingerprint(paper), new_tags, new_tags[-1] if new_tags else "")

    ver = compute_classifier_version(config)
    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        disk_buckets = load_monthly_data(str(data_dir))
        updated_buckets: dict[str, list[dict]] = {}
        for month, latest_papers in sorted(disk_buckets.items()):
            month_changed = False
            for rec in latest_papers:
                pid = str(rec.get("id") or "").strip()
                plan_entry = planned.get(pid)
                if plan_entry is not None and _text_fingerprint(rec) == plan_entry[0]:
                    new_tags, new_domain = plan_entry[1], plan_entry[2]
                else:
                    # 锁外期间正文已变更、跨桶迁移或为并发新增记录：按当前最新磁盘正文重算
                    new_tags = classify_paper(rec, config)
                    new_domain = new_tags[-1] if new_tags else ""
                if rec.get("tags", []) != new_tags or rec.get("primary_domain", "") != new_domain:
                    rec["tags"] = new_tags
                    rec["primary_domain"] = new_domain
                    month_changed = True
                    reclassified += 1
            if month_changed:
                updated_buckets[month] = latest_papers
                print(f"  {month}.json: updated")

        if updated_buckets:
            commit_monthly_buckets_transactional(
                data_dir,
                updated_buckets,
                remove_empty=False,
                classifier_version=ver,
            )
        elif read_stored_classifier_version(str(data_dir)) != ver:
            build_month_index(str(data_dir), classifier_version=ver)

    print(f"\nDone: {total_papers} papers scanned, {reclassified} reclassified (classifier_version={ver}).")
    return total_papers, reclassified, ver


if __name__ == "__main__":
    reclassify()
