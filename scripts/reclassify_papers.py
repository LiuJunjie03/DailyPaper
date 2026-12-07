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
from daily_paper.storage import build_month_index, is_month_file, write_month_json

def reclassify():
    fetcher = PaperFetcher()
    config = fetcher.config
    data_dir = config.get("output", {}).get("data_dir", "data")

    total_papers = 0
    reclassified = 0

    for filename in sorted(os.listdir(data_dir)):
        if not is_month_file(filename):
            continue

        path = os.path.join(data_dir, filename)
        with open(path, "r", encoding="utf-8") as f:
            papers = json.load(f)

        changed = False
        for paper in papers:
            total_papers += 1
            old_tags = paper.get("tags", [])

            # 重新分类
            new_tags = classify_paper(paper, config)

            if new_tags != old_tags:
                paper["tags"] = new_tags
                # 同步更新 primary_domain
                paper["primary_domain"] = new_tags[-1] if new_tags else ""
                changed = True
                reclassified += 1

        if changed:
            write_month_json(path, papers)
            print(f"  {filename}: updated")

    ver = compute_classifier_version(config)
    build_month_index(data_dir, classifier_version=ver)
    print(f"\nDone: {total_papers} papers scanned, {reclassified} reclassified (classifier_version={ver}).")


if __name__ == "__main__":
    reclassify()
