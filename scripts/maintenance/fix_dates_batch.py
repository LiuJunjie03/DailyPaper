"""
批量补全论文日期脚本（委托事务安全的 repair_publication_dates.repair_dates_in_directory）。
修复原先按脚本子目录拼接固定数据路径及无锁整月覆写的问题。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
from typing import Dict, Iterable, Optional
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS_DIR = ROOT / "scripts"
for _p in (ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import repair_publication_dates  # noqa: E402

DELAY = 3  # 请求间隔秒数
_FULL_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def fetch_json(url, retries=3):
    """获取 JSON 数据，带指数退避重试"""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "DailyPaperBot/1.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = DELAY * (attempt + 2)
                print(f"    [429 速率限制] 等待 {wait}s...")
                time.sleep(wait)
            else:
                print(f"    [HTTP {e.code}] {url[:80]}")
                return None
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(DELAY)
            else:
                print(f"    [ERROR] {e}")
                return None
    return None


def extract_date_from_crossref_parts(parts):
    """仅从包含完整年月日的 CrossRef date-parts 提取日期字符串（缺月/缺日返回 None）。"""
    if parts and parts.get("date-parts") and parts["date-parts"][0]:
        dp = parts["date-parts"][0]
        if len(dp) >= 3 and dp[0] and dp[1] and dp[2]:
            return f"{int(dp[0]):04d}-{int(dp[1]):02d}-{int(dp[2]):02d}"
    return None


def lookup_crossref_by_doi(doi):
    """通过 DOI 从 CrossRef 获取发布日期"""
    url = f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='')}"
    data = fetch_json(url)
    if not data:
        return None
    msg = data.get("message", {})
    for field in ["published-print", "published-online", "created", "deposited"]:
        result = extract_date_from_crossref_parts(msg.get(field, {}))
        if result:
            return result
    return None


def lookup_arxiv(arxiv_id):
    """通过 arXiv API 获取发布日期"""
    clean_id = re.sub(r"v\d+$", "", str(arxiv_id or "").strip(), flags=re.I)
    url = f"http://export.arxiv.org/api/query?id_list={clean_id}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DailyPaperBot/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8")
        root = ET.fromstring(text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is not None:
            published = entry.find("atom:published", ns)
            if published is not None and published.text:
                cand = published.text[:10]
                if _FULL_DATE_RE.fullmatch(cand):
                    return cand
    except Exception as e:
        print(f"    [ERROR] arXiv: {e}")
    return None


def lookup_crossref_by_title(title):
    """通过标题从 CrossRef 查找"""
    encoded = urllib.parse.quote(title[:300])
    url = f"https://api.crossref.org/works?query={encoded}&rows=5&select=DOI,title,published-print,published-online,created"
    data = fetch_json(url)
    if not data:
        return None
    items = data.get("message", {}).get("items", [])
    for item in items:
        titles = item.get("title", [])
        if not titles:
            continue
        ref = titles[0].lower().replace("–", "-").replace("—", "-").replace("'", "'").strip()
        src = title.lower().replace("–", "-").replace("—", "-").replace("'", "'").strip()
        ref_short = ref[:40].strip()
        src_short = src[:40].strip()
        if ref_short and src_short and (ref_short in src_short or src_short in ref_short):
            for field in ["published-print", "published-online", "created"]:
                result = extract_date_from_crossref_parts(item.get(field, {}))
                if result:
                    return result
    return None


def lookup_semantic_scholar_by_title(title):
    """通过标题从 Semantic Scholar 查找完整 YYYY-MM-DD 日期"""
    encoded = urllib.parse.quote(title[:200])
    url = f"https://api.semanticscholar.org/graph/v1/paper/search?query={encoded}&limit=3&fields=externalIds,title,publicationDate"
    data = fetch_json(url)
    if not data or not data.get("data"):
        return None
    for paper in data["data"]:
        pd = str(paper.get("publicationDate") or "").strip()
        if _FULL_DATE_RE.fullmatch(pd):
            return pd
    return None


def find_date(paper, delay: float = DELAY) -> Optional[str]:
    """查找一篇论文的完整日期"""
    pid = str(paper.get("id") or "")
    title = str(paper.get("title") or "")

    if pid.startswith("2") and ("arxiv" in paper.get("arxiv_url", "") or "arxiv" in paper.get("pdf_url", "")):
        print(f"  [arXiv] {pid}")
        date = lookup_arxiv(pid)
        if date:
            return date
        if delay:
            time.sleep(delay)

    if pid.startswith("10."):
        print(f"  [CrossRef DOI] {pid}")
        date = lookup_crossref_by_doi(pid)
        if date:
            return date
        if delay:
            time.sleep(delay)

    print(f"  [CrossRef 标题] {title[:60]}...")
    date = lookup_crossref_by_title(title)
    if date:
        return date
    if delay:
        time.sleep(delay)

    print(f"  [Semantic Scholar] {title[:60]}...")
    date = lookup_semantic_scholar_by_title(title)
    if date:
        return date
    return None


def _default_data_dir() -> Path:
    cwd_data = Path("data")
    if cwd_data.is_dir():
        return cwd_data
    return ROOT / "data"


def run_fix_dates_batch(
    data_dir: str | Path | None = None,
    months: Iterable[str] = ("2025-01", "2026-01"),
    *,
    dry_run: bool = False,
    delay: float = DELAY,
) -> Dict[str, int]:
    """统一委托受归档锁与事务日志保护的日期修复入口。"""
    target_dir = Path(data_dir) if data_dir is not None else _default_data_dir()

    def _repair_one(paper: Dict) -> Optional[Dict]:
        new_date = find_date(paper, delay=delay)
        if delay:
            time.sleep(delay)
        if new_date and _FULL_DATE_RE.fullmatch(new_date):
            return {"published": new_date, "publication_date_source": "maintenance_batch"}
        return None

    return repair_publication_dates.repair_dates_in_directory(
        target_dir,
        months=list(months),
        dry_run=dry_run,
        repair_fn=_repair_one,
    )


def main(argv: Optional[Iterable[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=None, help="归档数据目录")
    parser.add_argument("--month", action="append", default=[], help="指定修复月份（默认 2025-01 与 2026-01）")
    parser.add_argument("--dry-run", action="store_true", help="仅预览不写入文件")
    args = parser.parse_args(list(argv) if argv is not None else None)

    target_months = args.month or ["2025-01", "2026-01"]
    summary = run_fix_dates_batch(args.data_dir, months=target_months, dry_run=args.dry_run)
    print(f"\n总计本轮更新: {summary['updated']} 篇，跨桶迁移: {summary['migrated']} 篇")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
