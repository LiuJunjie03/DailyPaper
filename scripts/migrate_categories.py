"""
一次性迁移脚本：用新的分类规则重新分类所有月度 JSON 中的论文（委托事务安全的 reclassify_papers.reclassify）。

用法：python scripts/migrate_categories.py
"""

import os
import sys

# 将项目根目录与 scripts 加入搜索路径
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT_DIR, SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fetch_papers import PaperFetcher
import reclassify_papers


def main(data_dir: str | None = None, config: dict | None = None):
    if config is None or data_dir is None:
        fetcher = PaperFetcher()
        if config is None:
            config = fetcher.config
        if data_dir is None:
            data_dir = config.get("output", {}).get("data_dir", os.path.join(ROOT_DIR, "data"))

    total_papers, reclassified, ver = reclassify_papers.reclassify(data_dir=data_dir, config=config)
    print(f"\n总计: {reclassified}/{total_papers} 篇论文分类已更新 (classifier_version={ver})")
    return total_papers, reclassified, ver


if __name__ == "__main__":
    main()
