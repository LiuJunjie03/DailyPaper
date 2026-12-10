"""通过 CrossRef / Semantic Scholar 补全非 ArXiv 的 -01-01 占位日期（委托受锁与事务保护的修复入口）。"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import time
from typing import Dict, Iterable, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS_DIR = ROOT / "scripts"
for _p in (ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import repair_publication_dates  # noqa: E402

DATA_DIR = "data"
_FULL_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def fetch_crossref_date(doi: str) -> Optional[str]:
    """从 CrossRef 获取论文完整 YYYY-MM-DD 发表日期（绝不伪造缺月缺日）。"""
    if not doi:
        return None
    url = f"https://api.crossref.org/works/{doi}"
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "DailyPaper/1.0"})
        if resp.status_code == 200:
            data = resp.json()["message"]
            for field in ["published-print", "published-online", "created"]:
                parts = data.get(field, {}).get("date-parts", [[]])
                if parts and parts[0] and len(parts[0]) >= 3:
                    y, m, d = parts[0][0], parts[0][1], parts[0][2]
                    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
    except Exception as e:
        print(f"  CrossRef 查询失败 {doi}: {e}")
    return None


def fetch_semantic_scholar_date(title: str) -> Optional[str]:
    """从 Semantic Scholar 搜索获取完整 YYYY-MM-DD 发表日期（不伪造月中/年中）。"""
    if not title:
        return None
    url = "https://api.semanticscholar.org/graph/v1/paper/search"
    params = {"query": title, "fields": "publicationDate", "limit": 1}
    try:
        resp = requests.get(url, params=params, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("data"):
                pub_date = str(data["data"][0].get("publicationDate") or "").strip()
                if _FULL_DATE_RE.fullmatch(pub_date):
                    return pub_date
    except Exception:
        pass
    return None


def _is_january_placeholder_target(paper: Dict, month_file: str) -> bool:
    pub = str(paper.get("published") or "")
    source = str(paper.get("source") or "")
    return (
        source != "arxiv"
        and pub.endswith("-01-01")
        and pub[:7] == month_file
        and month_file.endswith("-01")
    )


def run_fix_dates(
    data_dir: str | Path | None = None,
    *,
    dry_run: bool = False,
    delay_crossref: float = 0.5,
    delay_s2: float = 1.0,
) -> Dict[str, int]:
    """使用事务锁修复占位日期并自动跨桶迁移、重建索引。"""
    target_dir = Path(data_dir) if data_dir is not None else Path(DATA_DIR)

    def _repair_one(paper: Dict) -> Optional[Dict]:
        doi = str(paper.get("doi") or "").strip()
        if doi:
            new_date = fetch_crossref_date(doi)
            if delay_crossref:
                time.sleep(delay_crossref)
            if new_date and _FULL_DATE_RE.fullmatch(new_date):
                return {"published": new_date, "publication_date_source": "crossref_doi"}

        new_date = fetch_semantic_scholar_date(str(paper.get("title") or ""))
        if delay_s2:
            time.sleep(delay_s2)
        if new_date and _FULL_DATE_RE.fullmatch(new_date):
            return {"published": new_date, "publication_date_source": "semantic_scholar"}
        return None

    summary = repair_publication_dates.repair_dates_in_directory(
        target_dir,
        dry_run=dry_run,
        repair_fn=_repair_one,
        record_filter=_is_january_placeholder_target,
    )
    print(
        f"\n检查: {summary['checked']} 篇，补全: {summary['updated']} 篇，跨桶迁移: {summary['migrated']} 篇"
    )
    return summary


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=None, help="归档数据目录（默认使用当前工作目录下 data）")
    parser.add_argument("--dry-run", action="store_true", help="仅预览不写入文件")
    args = parser.parse_args(list(argv) if argv is not None else None)
    run_fix_dates(data_dir=args.data_dir, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
