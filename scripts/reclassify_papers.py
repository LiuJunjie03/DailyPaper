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
    read_stored_classifier_version,
    recover_pending_migration,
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
    # 锁外只读计算每个 (filename, paper_id) 的分类标签补丁，防止覆盖锁内并发进程更新
    patches_by_file: dict[str, dict[str, tuple[list[str], str]]] = {}

    for filename in sorted(os.listdir(data_dir)):
        if not is_month_file(filename):
            continue

        path = os.path.join(data_dir, filename)
        with open(path, "r", encoding="utf-8") as f:
            papers = json.load(f)

        file_patches: dict[str, tuple[list[str], str]] = {}
        for paper in papers:
            total_papers += 1
            old_tags = paper.get("tags", [])
            new_tags = classify_paper(paper, config)
            if new_tags != old_tags:
                pid = str(paper.get("id") or "").strip()
                if pid:
                    file_patches[pid] = (new_tags, new_tags[-1] if new_tags else "")
        if file_patches:
            patches_by_file[filename] = file_patches

    ver = compute_classifier_version(config)
    with archive_write_lock(data_dir):
        recover_pending_migration(data_dir)
        updated_buckets: dict[str, list[dict]] = {}
        for filename, file_patches in sorted(patches_by_file.items()):
            path = os.path.join(data_dir, filename)
            if not os.path.isfile(path):
                continue
            with open(path, "r", encoding="utf-8") as f:
                latest_papers = json.load(f)
            month_changed = False
            for rec in latest_papers:
                pid = str(rec.get("id") or "").strip()
                if pid in file_patches:
                    new_tags, new_domain = file_patches[pid]
                    if rec.get("tags", []) != new_tags or rec.get("primary_domain", "") != new_domain:
                        rec["tags"] = new_tags
                        rec["primary_domain"] = new_domain
                        month_changed = True
                        reclassified += 1
            if month_changed:
                updated_buckets[filename[:-5]] = latest_papers
                print(f"  {filename}: updated")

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
