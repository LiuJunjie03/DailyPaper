"""
批量补全论文日期脚本（委托事务安全的 repair_publication_dates.repair_dates_in_directory）。
强制校验证据身份（DOI/标题/作者）、日历合法性与元数据创建时间降级语义。
"""
from __future__ import annotations

import argparse
import inspect
import json
from pathlib import Path
import re
import sys
import time
from typing import Dict, Iterable, List, Optional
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
from daily_paper.dates import validate_date  # noqa: E402

DELAY = 3  # 请求间隔秒数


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


def extract_date_from_crossref_parts(parts) -> Optional[str]:
    """仅从包含完整年月日的 CrossRef date-parts 提取并校验合法公历日期（缺月缺日或非法日历返回 None）。"""
    date_str = repair_publication_dates.date_from_crossref_parts(parts or {})
    return date_str or None


def lookup_crossref_by_doi(doi: str) -> Optional[Dict[str, str]]:
    """通过 DOI 从 CrossRef 获取发布日期，明确区分 published-* 与 created/deposited。"""
    url = f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='')}"
    data = fetch_json(url)
    if not data:
        return None
    msg = data.get("message", {})
    date, dstatus, dsource = repair_publication_dates.extract_crossref_date_with_status(msg, "crossref_doi")
    if date:
        return {"published": date, "date_status": dstatus, "publication_date_source": dsource}
    return None


def lookup_arxiv(arxiv_id: str) -> Optional[str]:
    """通过 arXiv API 获取发布日期并校验真实日历。"""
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
                return validate_date(published.text[:10]) or None
    except Exception as e:
        print(f"    [ERROR] arXiv: {e}")
    return None


def lookup_crossref_by_title(title: str, *, doi: str = "", authors: str = "") -> Optional[Dict[str, str]]:
    """通过标题从 CrossRef 查找，经 DOI/标题/作者一致性及日期冲突检查。"""
    encoded = urllib.parse.quote(title[:300])
    url = (
        f"https://api.crossref.org/works?query={encoded}&rows=5"
        "&select=DOI,title,author,published-print,published-online,published,created,deposited"
    )
    data = fetch_json(url)
    if not data:
        return None
    paper_ref = {"title": title, "doi": doi, "authors": authors}
    matched: List[Dict[str, str]] = []
    for item in data.get("message", {}).get("items", []):
        cand_title = " ".join(item.get("title") or []).strip()
        cand_doi = item.get("DOI") or ""
        cand_authors = item.get("author") or []
        if not repair_publication_dates.candidate_matches_paper(
            paper_ref, cand_title, cand_doi=cand_doi, cand_authors=cand_authors
        ):
            continue
        date, dstatus, dsource = repair_publication_dates.extract_crossref_date_with_status(item, "crossref_title")
        if date:
            matched.append({"published": date, "date_status": dstatus, "publication_date_source": dsource})
    return repair_publication_dates.select_consistent_candidate_result(matched)


def lookup_semantic_scholar_by_title(title: str, *, doi: str = "", authors: str = "") -> Optional[Dict[str, str]]:
    """通过标题从 Semantic Scholar 查找完整日历日期，严格核验 DOI/标题/作者并拒绝多候选日期冲突。"""
    encoded = urllib.parse.quote(title[:200])
    url = (
        "https://api.semanticscholar.org/graph/v1/paper/search"
        f"?query={encoded}&limit=5&fields=externalIds,title,authors,publicationDate"
    )
    data = fetch_json(url)
    if not data or not data.get("data"):
        return None
    paper_ref = {"title": title, "doi": doi, "authors": authors}
    matched: List[Dict[str, str]] = []
    for item in data["data"]:
        if not isinstance(item, dict):
            continue
        pd = validate_date(str(item.get("publicationDate") or "").strip())
        if not pd:
            continue
        ext_ids = item.get("externalIds") or {}
        cand_doi = ext_ids.get("DOI") or ""
        cand_title = str(item.get("title") or "").strip()
        cand_authors = item.get("authors") or []
        if not repair_publication_dates.candidate_matches_paper(
            paper_ref, cand_title, cand_doi=cand_doi, cand_authors=cand_authors
        ):
            continue
        matched.append({
            "published": pd,
            "date_status": "reliable",
            "publication_date_source": "semantic_scholar",
        })
    return repair_publication_dates.select_consistent_candidate_result(matched)


def find_date_detail(paper: Dict, delay: float = DELAY) -> Optional[Dict[str, str]]:
    """查找一篇论文的完整合法日历日期及来源语义。"""
    pid = str(paper.get("id") or "")
    title = str(paper.get("title") or "")
    doi = str(paper.get("doi") or "").strip()
    authors = paper.get("authors") or ""

    if pid.startswith("2") and ("arxiv" in paper.get("arxiv_url", "") or "arxiv" in paper.get("pdf_url", "")):
        print(f"  [arXiv] {pid}")
        date = lookup_arxiv(pid)
        if date:
            return {"published": date, "date_status": "reliable", "publication_date_source": "arxiv"}
        if delay:
            time.sleep(delay)

    lookup_doi = doi or (pid if pid.startswith("10.") else "")
    if lookup_doi:
        print(f"  [CrossRef DOI] {lookup_doi}")
        res = lookup_crossref_by_doi(lookup_doi)
        if res:
            return res
        if delay:
            time.sleep(delay)

    print(f"  [CrossRef 标题] {title[:60]}...")
    res = lookup_crossref_by_title(title, doi=doi, authors=authors)
    if res:
        return res
    if delay:
        time.sleep(delay)

    print(f"  [Semantic Scholar] {title[:60]}...")
    return lookup_semantic_scholar_by_title(title, doi=doi, authors=authors)


def find_date(paper, delay: float = DELAY) -> Optional[str]:
    """兼容旧签名的单字符串返回入口。"""
    res = find_date_detail(paper, delay=delay)
    return res["published"] if res else None


_DEFAULT_FIND_DATE = find_date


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
    """统一委托受归档锁与事务日志保护的日期修复入口（跳过已确认 day/reliable 元旦记录）。"""
    target_dir = Path(data_dir) if data_dir is not None else _default_data_dir()

    def _repair_one(paper: Dict) -> Optional[Dict]:
        if find_date is not _DEFAULT_FIND_DATE:
            sig = inspect.signature(find_date)
            raw_res = find_date(paper, delay=delay) if "delay" in sig.parameters else find_date(paper)
            if delay:
                time.sleep(delay)
            if isinstance(raw_res, dict):
                pub = validate_date(str(raw_res.get("published") or "").strip())
                if not pub:
                    return None
                return dict(raw_res, published=pub)
            pub = validate_date(str(raw_res or "").strip())
            return {"published": pub, "publication_date_source": "maintenance_batch", "date_status": "reliable"} if pub else None

        res = find_date_detail(paper, delay=delay)
        if delay:
            time.sleep(delay)
        if res and validate_date(res.get("published", "")):
            return res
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
