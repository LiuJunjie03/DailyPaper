#!/usr/bin/env python3
"""
生成静态网页脚本
将论文数据生成为 HTML 页面（适配按月份拆分的 JSON 数据源）
"""

import argparse
import json
import gzip
from pathlib import Path
from datetime import datetime, timedelta, timezone
from daily_paper.normalizer import ensure_early_access, is_direct_pdf_url, publication_view, refresh_site_metadata
from daily_paper.classify import refresh_site_classification
import re
from typing import List, Dict
import logging
import yaml
import os
import hashlib
from daily_paper.storage import is_month_file, paper_publication_status
from jinja2 import Environment, FileSystemLoader

# 关键词规范化与相关性判断：从 fetch_papers 导入，保持单一数据源
from fetch_papers import KEYWORD_CANONICAL, is_relevant_paper

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


BEIJING_TZ = timezone(timedelta(hours=8))


INGEST_RECENT_WINDOW_DAYS = 30
SMALL_MONTH_BUNDLE_MAX_PAPERS = 100
SMALL_MONTH_BUNDLE_MIN_MONTHS = 4
ABS_HEAD_MIN_PAPERS = 120
ABS_HEAD_RECENT_COUNT = 35
ABS_HEAD_CITED_COUNT = 10


def _parse_iso_day(value: str):
    raw = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return None


def is_complete_publication_date(value: str) -> bool:
    """Return True only for complete YYYY-MM-DD date strings."""
    return _parse_iso_day(value) is not None


NON_PUBLICATION_DATE_STATUSES = frozenset({
    "year_only",
    "unreliable",
    "metadata_created",
    "metadata_deposited",
})
NON_DAY_DATE_PRECISIONS = frozenset({"month", "year", "unknown", "metadata"})


def has_day_level_publication_date(paper: dict) -> bool:
    """Return True only when paper has genuine day-level publication evidence (not month/year-only or metadata created/deposited timestamps)."""
    if not isinstance(paper, dict):
        return False
    pub = str(paper.get("published") or "")
    if not is_complete_publication_date(pub):
        return False
    prec = str(paper.get("date_precision") or paper.get("_date_precision") or "").strip().lower()
    if prec in NON_DAY_DATE_PRECISIONS:
        return False
    status = str(paper.get("date_status") or "").strip().lower()
    if status in NON_PUBLICATION_DATE_STATUSES:
        return False
    return True


def is_daily_ingested_paper(
    paper: dict,
    seen_date: str | None = None,
    window_days: int = INGEST_RECENT_WINDOW_DAYS,
) -> bool:
    """Return True iff paper was newly ingested on seen_date (or any recorded day) within the daily 30-day publication window (excluding historical backfills and month/year-only approximations)."""
    fs = str(paper.get("first_seen") or "")
    fs_dt = _parse_iso_day(fs)
    if fs_dt is None:
        return False
    if seen_date is not None and fs != seen_date:
        return False
    if not has_day_level_publication_date(paper):
        return False
    pub = str(paper.get("published") or "")
    min_pub = (fs_dt - timedelta(days=window_days)).strftime("%Y-%m-%d")
    return pub >= min_pub


def compute_ingestion_stats(
    papers: list,
    reference_today: str | None = None,
    window_days: int = INGEST_RECENT_WINDOW_DAYS,
) -> dict:
    """Compute non-backfill ingestion metrics directly from archive records."""
    today = reference_today or datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    recorded_seen_dates = set()
    seen_counts: Dict[str, int] = {}
    for p in papers:
        fs = str(p.get("first_seen") or "")
        if _parse_iso_day(fs) is None:
            continue
        recorded_seen_dates.add(fs)
        if is_daily_ingested_paper(p, window_days=window_days):
            seen_counts[fs] = seen_counts.get(fs, 0) + 1

    positive_dates = sorted(d for d, cnt in seen_counts.items() if cnt > 0 and d <= today)
    if not positive_dates and seen_counts:
        positive_dates = sorted(d for d, cnt in seen_counts.items() if cnt > 0)

    all_dates_sorted = sorted(recorded_seen_dates)
    min_seen_date = (
        positive_dates[0]
        if positive_dates
        else (all_dates_sorted[0] if all_dates_sorted else "")
    )

    if positive_dates:
        latest_seen_date = positive_dates[-1]
        prev_seen_date = positive_dates[-2] if len(positive_dates) >= 2 else (
            (_parse_iso_day(latest_seen_date) - timedelta(days=1)).strftime("%Y-%m-%d")
        )
    elif all_dates_sorted:
        in_range = [d for d in all_dates_sorted if d <= today]
        latest_seen_date = in_range[-1] if in_range else all_dates_sorted[-1]
        prev_seen_date = (_parse_iso_day(latest_seen_date) - timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        latest_seen_date = today
        today_parsed = _parse_iso_day(today) or datetime.now(BEIJING_TZ)
        prev_seen_date = (today_parsed - timedelta(days=1)).strftime("%Y-%m-%d")

    latest_seen_count = seen_counts.get(latest_seen_date, 0)
    latest_dt = _parse_iso_day(latest_seen_date) or datetime.now(BEIJING_TZ)
    seen_win7_start = (latest_dt - timedelta(days=6)).strftime("%Y-%m-%d")
    seen_7d_count = sum(
        cnt for d, cnt in seen_counts.items()
        if seen_win7_start <= d <= latest_seen_date
    )

    if min_seen_date and prev_seen_date < min_seen_date:
        prev_seen_date = min_seen_date

    return {
        "has_seen_records": bool(recorded_seen_dates),
        "latest_seen_date": latest_seen_date,
        "latest_seen_short": latest_seen_date[5:] if len(latest_seen_date) == 10 else latest_seen_date,
        "latest_seen_count": latest_seen_count,
        "seen_7d_count": seen_7d_count,
        "seen_win7_start": seen_win7_start,
        "min_seen_date": min_seen_date,
        "prev_seen_date": prev_seen_date,
        "seen_counts": seen_counts,
    }


# 加载config.yaml的函数
def load_config(config_path: str | Path | None = None):
    """加载配置文件（默认读取项目根目录 config.yaml）"""
    target_path = Path(config_path) if config_path else (Path(__file__).resolve().parent.parent / "config.yaml")
    if not target_path.exists():
        logger.error(f"配置文件不存在: {target_path}")
        raise FileNotFoundError(f"config.yaml not found at {target_path}")

    with open(target_path, "r", encoding="utf-8") as f:
        loaded = yaml.safe_load(f) or {}
    logger.info(f"成功加载配置文件，包含分类: {list(loaded.get('categories', {}).keys())}")
    return loaded


# 加载配置（全局默认，支持 HTMLGenerator 实例级覆盖）
config = load_config()
# 获取配置里的分类列表
CATEGORIES = list(config.get('categories', {}).keys())


def build_subdir_trends(papers_by_month: dict, categories: list | None = None) -> dict:
    """计算智能CFD子方向按月的论文数量，用于前端趋势折线图"""
    cats = categories if categories is not None else CATEGORIES
    # 子方向列表：以 "流体力学 / 智能CFD /" 开头的分类
    subdirs = [c for c in cats if c.startswith("流体力学 / 智能CFD /")]
    months = sorted(papers_by_month.keys())
    # 只取最近 12 个月
    recent_months = months[-12:] if len(months) > 12 else months
    trends = {}
    for month in recent_months:
        papers = papers_by_month.get(month, [])
        for subdir in subdirs:
            count = sum(1 for p in papers if subdir in p.get('tags', []))
            trends.setdefault(subdir, {})[month] = count
    # 子方向简称（取最后一段）
    short_names = {s: s.split('/')[-1].strip() for s in subdirs}
    return {"months": recent_months, "subdirs": subdirs, "short_names": short_names, "trends": trends}


def build_smart_cfd_trends(papers_by_month: dict, categories: list | None = None) -> dict:
    """Build yearly and quarterly trends for each Smart CFD subcategory."""
    cats = categories if categories is not None else CATEGORIES
    subdirs = [c for c in cats if c.startswith("流体力学 / 智能CFD /")]
    short_names = {subdir: subdir.split("/")[-1].strip() for subdir in subdirs}
    month_keys = sorted(
        month for month in papers_by_month
        if re.fullmatch(r"\d{4}-\d{2}", str(month))
    )
    years = sorted({month[:4] for month in month_keys})
    default_year = datetime.now(BEIJING_TZ).strftime("%Y")
    if default_year not in years and years:
        default_year = years[-1]

    yearly = {}
    for year in years:
        labels = [f"{year}-{month:02d}" for month in range(1, 13)]
        display_labels = [f"{month}月" for month in range(1, 13)]
        year_data = {
            "labels": labels,
            "display_labels": display_labels,
            "trends": {subdir: [] for subdir in subdirs},
        }
        for label in labels:
            papers = papers_by_month.get(label, [])
            for subdir in subdirs:
                year_data["trends"][subdir].append(
                    sum(1 for paper in papers if subdir in paper.get("tags", []))
                )
        yearly[year] = year_data

    quarter_buckets = {}
    for month in month_keys:
        year = int(month[:4])
        month_number = int(month[5:7])
        quarter = (month_number - 1) // 3 + 1
        quarter_buckets.setdefault(f"{year} Q{quarter}", []).extend(papers_by_month.get(month, []))

    quarter_labels = sorted(
        quarter_buckets,
        key=lambda label: (int(label[:4]), int(label[-1])),
    )
    quarters = {"labels": quarter_labels, "trends": {subdir: [] for subdir in subdirs}}
    for label in quarter_labels:
        papers = quarter_buckets.get(label, [])
        for subdir in subdirs:
            quarters["trends"][subdir].append(
                sum(1 for paper in papers if subdir in paper.get("tags", []))
            )

    return {
        "years": years,
        "default_year": default_year,
        "subdirs": subdirs,
        "short_names": short_names,
        "yearly": yearly,
        "quarters": quarters,
    }


def build_dashboard_stats(papers: list, papers_by_month: dict) -> dict:
    """纯计算，无 I/O，可单测。返回模板所需的全部统计数据。"""
    today_dt = datetime.now(BEIJING_TZ)
    today = today_dt.strftime("%Y-%m-%d")
    current_month = today_dt.strftime("%Y-%m")

    today_count = sum(1 for p in papers if has_day_level_publication_date(p) and str(p.get('published', '')) == today)
    week_start = (today_dt - timedelta(days=today_dt.weekday())).strftime("%Y-%m-%d")
    this_week_count = sum(
        1 for p in papers
        if has_day_level_publication_date(p)
        and week_start <= str(p.get('published', '')) <= today
    )
    win7_start = (today_dt - timedelta(days=6)).strftime("%Y-%m-%d")
    last_7d_count = sum(
        1 for p in papers
        if has_day_level_publication_date(p)
        and win7_start <= str(p.get('published', '')) <= today
    )
    win30_start = (today_dt - timedelta(days=29)).strftime("%Y-%m-%d")
    last_30d_count = sum(
        1 for p in papers
        if has_day_level_publication_date(p)
        and win30_start <= str(p.get('published', '')) <= today
    )
    prev_win30_end = (today_dt - timedelta(days=30)).strftime("%Y-%m-%d")
    prev_win30_start = (today_dt - timedelta(days=59)).strftime("%Y-%m-%d")
    prev_30d_count = sum(
        1 for p in papers
        if has_day_level_publication_date(p)
        and prev_win30_start <= str(p.get('published', '')) <= prev_win30_end
    )
    current_month_count = sum(
        1 for p in papers
        if is_complete_publication_date(p.get('published', ''))
        and str(p.get('date_precision') or p.get('_date_precision') or '').strip().lower() not in ('year', 'unknown', 'metadata')
        and str(p.get('date_status') or '').strip().lower() not in NON_PUBLICATION_DATE_STATUSES
        and str(p.get('published', '')).startswith(current_month)
    )
    previous_month = (today_dt.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    previous_month_count = sum(
        1 for p in papers
        if is_complete_publication_date(p.get('published', ''))
        and str(p.get('date_precision') or p.get('_date_precision') or '').strip().lower() not in ('year', 'unknown', 'metadata')
        and str(p.get('date_status') or '').strip().lower() not in NON_PUBLICATION_DATE_STATUSES
        and str(p.get('published', '')).startswith(previous_month)
    )
    month_delta = current_month_count - previous_month_count
    if month_delta > 0:
        month_compare_text = f"较上月 +{month_delta}"
    elif month_delta < 0:
        month_compare_text = f"较上月 {month_delta}"
    else:
        month_compare_text = "较上月持平"

    pub_statuses = [paper_publication_status(p) for p in papers]
    published_count = sum(1 for s in pub_statuses if s == "published")
    preprint_count = sum(1 for s in pub_statuses if s == "preprint")
    unknown_count = sum(1 for s in pub_statuses if s == "unknown")
    pdf_count = sum(
        1 for p in papers
        if is_direct_pdf_url(p.get('pdf_url')) or is_direct_pdf_url(p.get('preprint_pdf_url')) or p.get('arxiv_id')
    )
    smart_cfd_count = sum(1 for p in papers if "流体力学 / 智能CFD" in p.get('tags', []))
    early_access_count = sum(1 for p in papers if p.get('is_early_access'))
    code_count = sum(1 for p in papers if p.get('code_link'))

    total_count = max(len(papers), 1)
    pdf_rate = round(pdf_count * 100 / total_count)
    published_rate = round(published_count * 100 / total_count)
    smart_cfd_rate = round(smart_cfd_count * 100 / total_count)
    early_access_rate = round(early_access_count * 100 / total_count)
    code_rate = round(code_count * 100 / total_count)

    radar_categories = (
        "前沿算法 / 离散格式与界面算子嵌入",
        "前沿算法 / 闭环与后验训练 (SITL)",
        "前沿算法 / 物理守恒与硬约束架构",
        "前沿算法 / 离散残差与PINN混合训练",
    )
    radar_counts = {
        cat: sum(
            1
            for p in papers
            if any(t == cat or str(t).startswith(cat + " / ") for t in p.get("tags", []))
        )
        for cat in radar_categories
    }

    excluded_radar_leaves = {
        "流体力学 / 智能CFD / 代理模型与算子学习",
        "流体力学 / 智能CFD / 物理信息神经网络",
    }
    smart_leaf_counts = {}
    for paper in papers:
        for tag in paper.get('tags', []):
            if str(tag).startswith("流体力学 / 智能CFD /") and tag not in excluded_radar_leaves:
                smart_leaf_counts[tag] = smart_leaf_counts.get(tag, 0) + 1
    smart_top = sorted(smart_leaf_counts.items(), key=lambda item: item[1], reverse=True)[:2]
    smart_top_lines = [f"{name.split('/')[-1].strip()} {count}" for name, count in smart_top] or ["子方向待积累"]
    smart_top_html = "<br>".join(smart_top_lines)

    quality_combos: Dict[str, int] = {}
    for m_pdf in (0, 1):
        for m_pub in (0, 1):
            for m_ea in (0, 1):
                for m_code in (0, 1):
                    key = f"{m_pdf}{m_pub}{m_ea}{m_code}"
                    quality_combos[key] = sum(
                        1
                        for p in papers
                        if (not m_pdf or bool(is_direct_pdf_url(p.get("pdf_url")) or is_direct_pdf_url(p.get("preprint_pdf_url")) or p.get("arxiv_id")))
                        and (not m_pub or paper_publication_status(p) == "published")
                        and (not m_ea or bool(p.get("is_early_access")))
                        and (not m_code or bool(p.get("code_link")))
                    )

    ingest_stats = compute_ingestion_stats(papers, reference_today=today)
    recent_pub_counts: Dict[str, int] = {}
    for p in papers:
        pub = str(p.get("published") or "")
        if has_day_level_publication_date(p) and prev_win30_start <= pub <= today:
            recent_pub_counts[pub] = recent_pub_counts.get(pub, 0) + 1

    return {
        "today": today,
        "today_short": today[5:],
        "win7_start": win7_start,
        "win7_start_short": win7_start[5:],
        "current_month": current_month,
        "today_count": today_count,
        "this_week_count": this_week_count,
        "last_7d_count": last_7d_count,
        "last_30d_count": last_30d_count,
        "prev_30d_count": prev_30d_count,
        "recent_pub_counts": recent_pub_counts,
        "current_month_count": current_month_count,
        "previous_month_count": previous_month_count,
        "month_compare_text": month_compare_text,
        "has_seen_records": ingest_stats["has_seen_records"],
        "latest_seen_date": ingest_stats["latest_seen_date"],
        "latest_seen_short": ingest_stats["latest_seen_short"],
        "latest_seen_count": ingest_stats["latest_seen_count"],
        "seen_7d_count": ingest_stats["seen_7d_count"],
        "seen_win7_start": ingest_stats["seen_win7_start"],
        "min_seen_date": ingest_stats["min_seen_date"],
        "prev_seen_date": ingest_stats["prev_seen_date"],
        "seen_counts": ingest_stats["seen_counts"],
        "published_count": published_count,
        "preprint_count": preprint_count,
        "unknown_count": unknown_count,
        "pdf_count": pdf_count,
        "smart_cfd_count": smart_cfd_count,
        "early_access_count": early_access_count,
        "code_count": code_count,
        "total_count": len(papers),
        "pdf_rate": pdf_rate,
        "published_rate": published_rate,
        "smart_cfd_rate": smart_cfd_rate,
        "early_access_rate": early_access_rate,
        "code_rate": code_rate,
        "radar_counts": radar_counts,
        "quality_combos": quality_combos,
        "radar_default_detail": f"全库占比 {smart_cfd_rate}% | 四类快筛",
        "smart_top_text": " / ".join(smart_top_lines),
        "smart_top_html": smart_top_html,
        "smart_top_lines": smart_top_lines,
    }


def _previous_ids(paper):
    values = paper.get("previous_ids")
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


def _site_id_aliases(papers_by_month):
    """Resolve aliases across every published month before projecting any single month."""
    primary_ids = {}
    targets = {}
    aliases = {}
    for papers in papers_by_month.values():
        for paper in papers:
            pid = str(paper.get("id") or "").strip()
            if not pid:
                continue
            key = pid.lower()
            primary_ids[key] = None if key in primary_ids else pid
            for old_id in _previous_ids(paper):
                # Deep-link matching on the site also compares IDs in lower case.
                targets.setdefault(old_id.lower(), set()).add(pid)
                aliases[old_id] = pid
    return {
        old_id: pid for old_id, pid in aliases.items()
        # Favorites and read history use exact strings. A case-only former
        # spelling is safe only when its sole owner is this same active paper.
        if old_id != pid and primary_ids.get(pid.lower()) == pid
        and primary_ids.get(old_id.lower(), pid) == pid and len(targets[old_id.lower()]) == 1
    }


class HTMLGenerator:
    """HTML 生成器（适配按月份拆分的数据源）"""

    def __init__(self, data_dir: str = "data",
                 output_dir: str = "docs",
                 config_path: str | Path | None = None):
        self.data_dir = Path(data_dir)
        self.output_dir = Path(output_dir)
        self.config = load_config(config_path) if config_path else config
        self.categories = list((self.config or {}).get("categories", {}).keys())
        self.papers = []
        self.papers_by_month = {}  # 按月份分组的论文
        self.month_hashes = {}
        self.month_abs_bytes = {}
        self.month_abs_head_hashes = {}
        self.frontier_hash = ""
        self.frontier_count = 0
        self.id_aliases_hash = ""
        self.small_months_bundle = None
        self.id_aliases = {}
        self._assert_safe_output_dir()

    def _assert_safe_output_dir(self):
        """Bidirectionally prevent output_dir (or any nested symlink/subtree) from overlapping source data_dir."""
        src = self.data_dir.resolve()
        out = self.output_dir.resolve()

        def _overlaps(a: Path, b: Path) -> bool:
            return a == b or a in b.parents or b in a.parents

        if _overlaps(src, out):
            raise ValueError(
                f"Unsafe output_dir {str(self.output_dir)!r}: output_dir {str(out)!r} overlaps source data_dir {str(src)!r}"
            )
        for rel_sub in (
            "data",
            "data/lite",
            "data/abs",
            "data/abs-head",
            "data/index.json",
            "data/id-aliases.json",
            "data/latest_run.json",
            "data/frontier.json",
            "js",
            "css",
            "vendor",
        ):
            raw_sub = self.output_dir / rel_sub
            resolved_sub = raw_sub.resolve()
            if _overlaps(src, resolved_sub):
                raise ValueError(
                    f"Unsafe output_dir {str(self.output_dir)!r}: output subpath {str(raw_sub)!r} -> {str(resolved_sub)!r} overlaps source data_dir {str(src)!r}"
                )
        if self.output_dir.exists():
            # Walk existing output tree without infinite symlink recursion, resolving every link target
            for dirpath, dirnames, filenames in os.walk(self.output_dir, followlinks=False):
                dp = Path(dirpath)
                for name in list(dirnames) + list(filenames):
                    entry = dp / name
                    if entry.is_symlink():
                        target = entry.resolve()
                        if _overlaps(src, target):
                            raise ValueError(
                                f"Unsafe output_dir {str(self.output_dir)!r}: symlink {str(entry)!r} -> {str(target)!r} overlaps source data_dir {str(src)!r}"
                            )

    @staticmethod
    def _write_asset(path: Path, text: str) -> str:
        """Only reuse verified output bytes. A sidecar can survive a failed copy."""
        payload = text.encode("utf-8")
        version = hashlib.md5(payload).hexdigest()[:12]
        if not path.is_file() or path.read_bytes() != payload:
            path.write_bytes(payload)
            logger.info("更新站点资源: %s", path.name)
        sidecar = path.with_name(path.name + ".hash")
        if not sidecar.is_file() or sidecar.read_bytes() != version.encode("ascii"):
            sidecar.write_bytes(version.encode("ascii"))
        return version

    def _asset_version(self, relative_path: str) -> str:
        return hashlib.md5((self.output_dir / relative_path).read_bytes()).hexdigest()[:12]

    @staticmethod
    def frontend_paper(paper):
        """Project an archive record onto the fields consumed by the website."""
        paper = publication_view(paper)
        required = ("id", "title", "authors", "published", "source")
        optional = (
            "paper_url", "arxiv_url", "pdf_url", "preprint_pdf_url", "access_url",
            "zotero_lookup_url", "code_link", "doi", "arxiv_id", "semantic_scholar_id",
            "venue", "conference", "venue_tier", "publication_type", "is_preprint", "is_early_access",
            "citation_count", "impact_factor", "tags", "abstract", "abstract_status", "date_status",
            "date_precision", "published_raw", "first_seen", "previous_ids",
            "creator_role", "citation_source",
        )
        row = {field: paper.get(field) or "" for field in required}
        for field in optional:
            value = paper.get(field)
            if value not in (None, "", []):
                row[field] = value
        if "date_precision" not in row and paper.get("_date_precision"):
            row["date_precision"] = paper["_date_precision"]
        if row.get("conference") == row.get("venue"):
            row.pop("conference", None)
        keywords = paper.get("keywords") or []
        if keywords:
            row["keywords"] = sorted({KEYWORD_CANONICAL.get(word.lower().strip(), word)
                                      for word in keywords})
        return row

    def load_papers(self):
        """加载论文数据（从月度JSON文件读取，替代原papers.json）"""
        self.papers = []
        self.papers_by_month = {}

        month_files = [p for p in self.data_dir.glob("*.json") if is_month_file(p.name)]
        if not month_files:
            logger.warning(f"未找到任何月度数据文件（格式：YYYY-MM.json），目录：{self.data_dir}")
            return

        for month_file in sorted(month_files, reverse=True):
            year_month = month_file.stem
            try:
                with open(month_file, 'r', encoding='utf-8') as f:
                    month_papers = json.load(f)
                # Preserve disputed records in the archive until reviewed. Exclude them
                # before deriving aliases, classifications, and public counts.
                month_papers = [p for p in month_papers if p.get("identity_status") != "conflict"]
                for paper in month_papers:
                    refresh_site_metadata(paper)
                    refresh_site_classification(paper, self.config)
                ensure_early_access(month_papers)
                month_papers = [paper for paper in month_papers if is_relevant_paper(paper)]

                self.papers.extend(month_papers)
                if month_papers:
                    self.papers_by_month[year_month] = month_papers

                logger.info(f"加载月度文件: {month_file} ({len(month_papers)} 篇论文)")
            except Exception as e:
                raise ValueError(f"加载月度文件失败: {month_file}") from e

        logger.info(f"总计加载了 {len(self.papers)} 篇论文")
        logger.info(f"论文分布: {', '.join([f'{k}: {len(v)}篇' for k, v in sorted(self.papers_by_month.items(), reverse=True)])}")

    def _site_paper(self, paper):
        row = self.frontend_paper(paper)
        if "previous_ids" in row:
            # The client can fall back to row.previous_ids if the alias request fails.
            pid = str(row["id"]).strip()
            safe = [key for key in _previous_ids(row) if self.id_aliases.get(key) == pid]
            if safe:
                row["previous_ids"] = safe
            else:
                del row["previous_ids"]
        return row

    def generate_monthly_data_files(self):
        """生成按月份分离的轻量 lite 元数据与按需 abs 摘要字典（不再输出冗余整月 JSON，节省 ~49MB）"""
        self._assert_safe_output_dir()
        data_dir = self.output_dir / "data"
        lite_dir = data_dir / "lite"
        abs_dir = data_dir / "abs"
        abs_head_dir = data_dir / "abs-head"
        data_dir.mkdir(parents=True, exist_ok=True)
        lite_dir.mkdir(parents=True, exist_ok=True)
        abs_dir.mkdir(parents=True, exist_ok=True)
        abs_head_dir.mkdir(parents=True, exist_ok=True)

        self.month_hashes = {}
        self.month_abs_bytes = {}
        self.month_abs_head_hashes = {}
        self.small_months_bundle = None
        self.id_aliases = _site_id_aliases(self.papers_by_month)
        small_lite_bundle = {}
        small_abs_bundle = {}
        small_months = []

        for year_month, papers in self.papers_by_month.items():
            normalized = [self._site_paper(paper) for paper in papers]

            lite_rows = []
            abs_map = {}
            for row in normalized:
                pid = str(row.get("id") or "").strip()
                lite_row = {k: v for k, v in row.items() if k != "abstract"}
                lite_row["month"] = year_month
                raw_abs = str(row.get("abstract") or "").strip()
                if raw_abs and row.get("abstract_status") != "unreliable_google_scholar_snippet":
                    lite_row["has_abstract"] = True
                    if pid:
                        abs_map[pid] = row["abstract"]
                lite_rows.append(lite_row)

            if len(abs_map) > ABS_HEAD_MIN_PAPERS:
                abs_rows = [r for r in lite_rows if str(r.get("id") or "").strip() in abs_map]
                by_date = sorted(
                    abs_rows,
                    key=lambda r: (
                        1 if r.get("is_early_access") else 0,
                        -int((_parse_iso_day(r.get("published")) or datetime(1900, 1, 1)).strftime("%Y%m%d")),
                    ),
                )
                by_cite = sorted(
                    abs_rows,
                    key=lambda r: (int(r.get("citation_count") or 0), str(r.get("published") or "")),
                    reverse=True,
                )
                abs_head_map = {}
                for cand in by_date[:ABS_HEAD_RECENT_COUNT] + by_cite[:ABS_HEAD_CITED_COUNT]:
                    pid = str(cand.get("id") or "").strip()
                    if pid and pid not in abs_head_map:
                        abs_head_map[pid] = abs_map[pid]
                for r in lite_rows:
                    if str(r.get("id") or "").strip() in abs_head_map:
                        r["abs_head"] = 1
                abs_head_text = json.dumps(abs_head_map, ensure_ascii=False, separators=(",", ":"))
                (abs_head_dir / f"{year_month}.json").write_text(abs_head_text, encoding="utf-8")
                self.month_abs_head_hashes[year_month] = hashlib.md5(abs_head_text.encode("utf-8")).hexdigest()[:10]

            lite_text = json.dumps(lite_rows, ensure_ascii=False, separators=(",", ":"))
            abs_text = json.dumps(abs_map, ensure_ascii=False, separators=(",", ":"))
            (lite_dir / f"{year_month}.json").write_text(lite_text, encoding="utf-8")
            (abs_dir / f"{year_month}.json").write_text(abs_text, encoding="utf-8")
            self.month_hashes[year_month] = (
                hashlib.md5(lite_text.encode("utf-8")).hexdigest()[:10],
                hashlib.md5(abs_text.encode("utf-8")).hexdigest()[:10],
            )
            self.month_abs_bytes[year_month] = (
                len(gzip.compress(abs_text.encode("utf-8"), compresslevel=6)) if abs_map else 0
            )
            if len(lite_rows) <= SMALL_MONTH_BUNDLE_MAX_PAPERS:
                small_months.append(year_month)
                small_lite_bundle[year_month] = lite_rows
                small_abs_bundle[year_month] = abs_map

            logger.info(f"同步月度 lite+abs 数据: {year_month} ({len(papers)} 篇)")

        lite_bundle_file = data_dir / "lite-bundle.json"
        abs_bundle_file = data_dir / "abs-bundle.json"
        if len(small_months) >= SMALL_MONTH_BUNDLE_MIN_MONTHS:
            ordered_small = sorted(small_months, reverse=True)
            lite_bundle_text = json.dumps(
                {m: small_lite_bundle[m] for m in ordered_small},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            abs_bundle_text = json.dumps(
                {m: small_abs_bundle[m] for m in ordered_small},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            lite_bundle_file.write_text(lite_bundle_text, encoding="utf-8")
            abs_bundle_file.write_text(abs_bundle_text, encoding="utf-8")
            self.small_months_bundle = {
                "months": ordered_small,
                "lite_hash": hashlib.md5(lite_bundle_text.encode("utf-8")).hexdigest()[:10],
                "abs_hash": hashlib.md5(abs_bundle_text.encode("utf-8")).hexdigest()[:10],
            }
            logger.info(f"生成历史小月合并包: {len(ordered_small)} 个月")
        else:
            for stale_bundle in (lite_bundle_file, abs_bundle_file):
                if stale_bundle.exists():
                    stale_bundle.unlink()

        # 清理旧版整月 docs/data/<YYYY-MM>.json 及已不存在月份的残留文件
        if data_dir.resolve() != self.data_dir.resolve():
            for legacy in data_dir.glob("*.json"):
                if is_month_file(legacy.name):
                    legacy.unlink()
        for sub in (lite_dir, abs_dir):
            for stale in sub.glob("*.json"):
                if is_month_file(stale.name) and stale.stem not in self.papers_by_month:
                    stale.unlink()
        for stale in abs_head_dir.glob("*.json"):
            if stale.stem not in self.month_abs_head_hashes:
                stale.unlink()

        index_file = data_dir / "index.json"
        with open(index_file, 'w', encoding='utf-8') as f:
            json.dump(self.month_index(), f, ensure_ascii=False, separators=(",", ":"))

        logger.info(f"生成/更新月份索引文件: {index_file}")

        src_latest_run = self.data_dir / "latest_run.json"
        if src_latest_run.is_file():
            (data_dir / "latest_run.json").write_text(
                src_latest_run.read_text(encoding="utf-8"), encoding="utf-8"
            )

        frontier_papers = []
        for ym_key, m_papers in self.papers_by_month.items():
            for paper in m_papers:
                tags = paper.get("tags") or []
                if "前沿算法" in tags or any(str(t).startswith("前沿算法 / ") for t in tags):
                    row = self._site_paper(paper)
                    lite_row = {k: v for k, v in row.items() if k != "abstract"}
                    lite_row["month"] = ym_key
                    raw_abs = str(row.get("abstract") or "").strip()
                    if raw_abs and row.get("abstract_status") != "unreliable_google_scholar_snippet":
                        lite_row["has_abstract"] = True
                    frontier_papers.append(lite_row)
        frontier_file = data_dir / "frontier.json"
        frontier_text = json.dumps(frontier_papers, ensure_ascii=False, separators=(",", ":"))
        frontier_file.write_text(frontier_text, encoding="utf-8")
        self.frontier_hash = hashlib.md5(frontier_text.encode("utf-8")).hexdigest()[:10]
        self.frontier_count = len(frontier_papers)
        logger.info(f"生成前沿算法极速索引文件: {frontier_file} ({len(frontier_papers)} 篇)")

        aliases_file = data_dir / "id-aliases.json"
        aliases_text = json.dumps(self.id_aliases, ensure_ascii=False, separators=(",", ":"))
        aliases_file.write_text(aliases_text, encoding="utf-8")
        self.id_aliases_hash = hashlib.md5(aliases_text.encode("utf-8")).hexdigest()[:10]
        logger.info(f"生成按需 ID 别名映射文件: {aliases_file} ({len(self.id_aliases)} 条)")

    def month_index(self):
        months_index = []
        for year_month in sorted(self.papers_by_month.keys(), reverse=True):
            papers = self.papers_by_month[year_month]
            lite_h, abs_h = self.month_hashes.get(year_month, ("", ""))
            statuses = [paper_publication_status(p) for p in papers]
            entry = {
                'month': year_month,
                'count': len(papers),
                'published_count': sum(1 for s in statuses if s == 'published'),
                'preprint_count': sum(1 for s in statuses if s == 'preprint'),
                'unknown_count': sum(1 for s in statuses if s == 'unknown'),
                'early_access_count': sum(1 for p in papers if p.get('is_early_access')),
            }
            if lite_h:
                entry['lite_hash'] = lite_h
            if abs_h:
                entry['abs_hash'] = abs_h
            abs_head_h = self.month_abs_head_hashes.get(year_month, "")
            if abs_head_h:
                entry['abs_head_hash'] = abs_head_h
            entry['abs_bytes'] = self.month_abs_bytes.get(year_month, 0)
            months_index.append(entry)

        return months_index

    def generate_index_html(self):
        """生成主页 HTML — 通过 Jinja2 模板渲染"""
        stats = build_dashboard_stats(self.papers, self.papers_by_month)
        smart_cfd_trends = build_smart_cfd_trends(self.papers_by_month, categories=self.categories)

        # 分类统计
        category_counts = {'all': len(self.papers)}
        for category in self.categories:
            category_counts[category] = sum(1 for p in self.papers if category in p.get('tags', []))

        # 月份按钮数据
        month_buttons = [
            (ym, len(papers))
            for ym, papers in sorted(self.papers_by_month.items(), reverse=True)
        ]

        # 分类按钮数据
        category_buttons = [
            (cat, cat.replace("Natural Language Processing", "NLP"), category_counts.get(cat, 0))
            for cat in self.categories
        ]

        # 内容哈希
        template_dir = Path(__file__).parent / "templates"
        # Cache keys identify the published bytes, including any bundler transformations.
        css_hash = self._asset_version("css/style.css")
        js_hash = self._asset_version("js/app.bundle.js")
        digest = hashlib.sha256()
        for month in sorted(self.papers_by_month):
            for kind in ("lite", "abs", "abs-head"):
                rel_name = f"{kind}/{month}.json"
                p_kind = self.output_dir / "data" / kind / f"{month}.json"
                if p_kind.exists():
                    digest.update(rel_name.encode("utf-8") + b"\0")
                    digest.update(p_kind.read_bytes())
        for extra_name in ("index.json", "frontier.json", "id-aliases.json", "lite-bundle.json", "abs-bundle.json"):
            p_extra = self.output_dir / "data" / extra_name
            if p_extra.exists():
                digest.update(extra_name.encode("utf-8") + b"\0")
                digest.update(p_extra.read_bytes())
        data_hash = digest.hexdigest()[:12]

        # 加载每日模型与方程图鉴，并仅内联构建当日（北京时间）的 3 幅 SVG，其余按需懒加载
        gallery_items = []
        gallery_inline_svgs = {}
        initial_gallery = {"flow": None, "model": None, "equation": None, "flow_svg": "", "model_svg": "", "flow_caption": "", "model_caption": "", "eq_caption": ""}
        gallery_file = template_dir / "gallery.json"
        full_gallery_items = []
        if gallery_file.exists():
            gallery_items = json.loads(gallery_file.read_text(encoding="utf-8"))
            today_bj_dt = datetime.now(BEIJING_TZ).date()
            day_idx = (today_bj_dt - datetime(2026, 1, 1).date()).days

            def _imul32(a: int, b: int) -> int:
                return ((a & 0xFFFFFFFF) * (b & 0xFFFFFFFF)) & 0xFFFFFFFF

            def _shuffle_with_seed(pool_list: list, seed: int) -> list:
                a = seed & 0xFFFFFFFF
                arr = list(pool_list)
                for i in range(len(arr) - 1, 0, -1):
                    a = (a + 0x6D2B79F5) & 0xFFFFFFFF
                    t = _imul32(a ^ (a >> 15), 1 | a)
                    t = (_imul32(t ^ (t >> 7), 61 | t) + t) & 0xFFFFFFFF
                    rnd = ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296.0
                    j = int(rnd * (i + 1))
                    arr[i], arr[j] = arr[j], arr[i]
                return arr

            def _seeded_pick_at(pool_list: list, salt: int, target_day_idx: int):
                if not pool_list:
                    return None
                n = len(pool_list)
                cyc = target_day_idx // n
                pos = target_day_idx % n
                seed = ((salt & 0xFFFFFFFF) + _imul32(cyc, 2654435761)) & 0xFFFFFFFF
                arr = _shuffle_with_seed(pool_list, seed)
                if n > 1 and cyc != 0:
                    prev_seed = ((salt & 0xFFFFFFFF) + _imul32(cyc - 1, 2654435761)) & 0xFFFFFFFF
                    prev_last = _shuffle_with_seed(pool_list, prev_seed)[n - 1]
                    if prev_last and arr[0].get("id") == prev_last.get("id"):
                        arr[0], arr[1] = arr[1], arr[0]
                return arr[pos]

            def _short_origin(origin: str) -> str:
                raw = re.sub(r"\([^)]*\)", "", origin or "").strip()
                parts = [s.strip() for s in re.split(r"\s*(?:,|&)\s*", raw) if s.strip()]
                def _sur(nm: str) -> str:
                    cleaned = re.sub(r"^Lord\s+", "", nm.strip(), flags=re.I)
                    if len(parts) >= 2:
                        cleaned = re.sub(r"^(?:.*\s+)?(?:von|van|de|d')\s*", "", cleaned, flags=re.I)
                    m = re.search(r"((?:von|van|de|d')\s*\S+|\S+)$", cleaned, re.I)
                    return m.group(1) if m else cleaned
                if len(parts) == 1:
                    return _sur(parts[0])
                if len(parts) == 2:
                    return f"{_sur(parts[0])} & {_sur(parts[1])}"
                return f"{_sur(parts[0])} et al." if parts else ""

            flows_pool = [x for x in gallery_items if x.get("pool") == "flow"]
            models_pool = [x for x in gallery_items if x.get("pool") == "model"]
            eqs_pool = [x for x in gallery_items if x.get("pool") == "equation"]
            f_item = _seeded_pick_at(flows_pool, 0x13579BDF, day_idx)
            m_item = _seeded_pick_at(models_pool, 0x2468ACE1, day_idx)
            e_item = _seeded_pick_at(eqs_pool, 0x5A5A3C3C, day_idx)
            f_next = _seeded_pick_at(flows_pool, 0x13579BDF, day_idx + 1)
            m_next = _seeded_pick_at(models_pool, 0x2468ACE1, day_idx + 1)
            e_next = _seeded_pick_at(eqs_pool, 0x5A5A3C3C, day_idx + 1)

            svg_lookup = {}
            for it in gallery_items:
                if it.get("id") and it.get("svg"):
                    svg_p = template_dir / it["svg"]
                    if svg_p.exists():
                        raw_svg_txt = svg_p.read_text(encoding="utf-8")
                        if "aria-hidden=" not in raw_svg_txt[:120]:
                            raw_svg_txt = re.sub(r"^<svg\b", '<svg aria-hidden="true"', raw_svg_txt.lstrip(), count=1)
                        svg_lookup[it["id"]] = raw_svg_txt

            for chosen in (f_item, m_item, e_item, f_next, m_next, e_next):
                if chosen and chosen.get("id") in svg_lookup:
                    gallery_inline_svgs[chosen["id"]] = svg_lookup[chosen["id"]]

            # 将完整 36 条图鉴详情（含 KaTeX HTML 与矢量 SVG 文本）拆分为单次预取 JSON，首页保留轻量索引 + 当日与下一组共 <=6 条完整数据（换一组 0ms 瞬时响应）
            full_gallery_items = [
                {**it, "svg_markup": svg_lookup[it["id"]]} if it.get("id") in svg_lookup else dict(it)
                for it in gallery_items
            ]
            eager_ids = {
                x["id"] for x in (f_item, m_item, e_item, e_next)
                if isinstance(x, dict) and x.get("id")
            }
            slim_keys = ("id", "pool", "title_zh", "title_en", "year", "origin", "latex", "search_query", "svg")
            gallery_items = [
                it if it.get("id") in eager_ids else {k: it[k] for k in slim_keys if k in it}
                for it in gallery_items
            ]

            if f_item:
                initial_gallery["flow"] = f_item
                initial_gallery["flow_svg"] = gallery_inline_svgs.get(f_item["id"], "")
                initial_gallery["flow_caption"] = f"Fig. a  {f_item['title_zh']}（{_short_origin(f_item['origin'])}, {f_item['year']}）"
            if m_item:
                initial_gallery["model"] = m_item
                initial_gallery["model_svg"] = gallery_inline_svgs.get(m_item["id"], "")
                initial_gallery["model_caption"] = f"Fig. b  {m_item['title_zh']}（{_short_origin(m_item['origin'])}, {m_item['year']}）"
            if e_item:
                initial_gallery["equation"] = e_item
                initial_gallery["eq_caption"] = f"{e_item['title_zh']}（{_short_origin(e_item['origin'])}, {e_item['year']}）"

        full_gallery_out = self.output_dir / "data" / "gallery-full.json"
        full_gallery_out.write_text(
            json.dumps(full_gallery_items, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        env = Environment(loader=FileSystemLoader(str(template_dir)), autoescape=True)
        template = env.get_template("index.html")
        months_index = self.month_index()
        current_ym = datetime.now(BEIJING_TZ).strftime("%Y-%m")
        default_entry = next(
            (e for e in sorted(months_index, key=lambda x: x["month"], reverse=True)
             if e.get("count", 0) > 0 and re.fullmatch(r"\d{4}-\d{2}", e["month"]) and e["month"] <= current_ym),
            None,
        )
        default_lite_preload = None
        if default_entry and default_entry.get("lite_hash"):
            dm = default_entry["month"]
            default_lite_preload = {
                "month": dm,
                "url": f"data/lite/{dm}.json?v={default_entry['lite_hash']}",
            }
        html = template.render(
            months_index=months_index,
            css_hash=css_hash,
            js_hash=js_hash,
            katex_css_hash=self._asset_version("vendor/katex/katex.min.css"),
            katex_js_hash=self._asset_version("vendor/katex/katex-esm.js"),
            chart_hash=self._asset_version("js/chart-4.4.9.umd.js"),
            data_hash=data_hash,
            frontier_hash=self.frontier_hash or data_hash,
            frontier_count=self.frontier_count,
            id_aliases_count=len(self.id_aliases),
            id_aliases_hash=self.id_aliases_hash or data_hash,
            default_lite_preload=default_lite_preload,
            small_months_bundle=self.small_months_bundle,
            gallery_hash=self._asset_version("data/gallery-full.json"),
            categories=self.categories,
            smart_cfd_trends=smart_cfd_trends,
            gallery_items=gallery_items,
            gallery_inline_svgs=gallery_inline_svgs,
            initial_gallery=initial_gallery,
            now=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
            year=datetime.now(timezone.utc).year,
            stats=stats,
            month_buttons=month_buttons,
            category_buttons=category_buttons,
            category_counts=category_counts,
        )

        output_file = self.output_dir / "index.html"
        output_file.parent.mkdir(parents=True, exist_ok=True)
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(html)

        logger.info(f"生成主页: {output_file}")

    def generate_css(self):
        """生成 CSS 样式 — 从模板文件读取"""
        template_path = Path(__file__).parent / "templates" / "style.css"
        css = template_path.read_text(encoding="utf-8")
        css_dir = self.output_dir / "css"
        css_dir.mkdir(parents=True, exist_ok=True)
        self._write_asset(css_dir / "style.css", css)

    def generate_js(self):
        """生成 JavaScript 模块 — 将 templates/ 下所有 .js 文件复制到 docs/js/"""
        template_dir = Path(__file__).parent / "templates"
        js_dir = self.output_dir / "js"
        js_dir.mkdir(parents=True, exist_ok=True)

        bundle_modules = (
            "state.js",
            "utils.js",
            "math.js",
            "paper-card.js",
            "dashboard.js",
            "filters.js",
            "data-loader.js",
            "gallery.js",
            "main.js",
        )
        bundle_parts = []
        for mod_name in bundle_modules:
            src = (template_dir / mod_name).read_text(encoding="utf-8")
            src = re.sub(r"^import\s+.*?;[ \t]*\r?$", "", src, flags=re.M)
            src = re.sub(r"^export\s+(?=(?:async\s+)?(?:function|const|let|var|class)\b)", "", src, flags=re.M)
            bundle_parts.append(f"// === {mod_name} ===\n" + src)
        trend_src = (template_dir / "trend-chart.js").read_text(encoding="utf-8")
        bundle_parts.append("// === trend-chart.js ===\n{\n" + trend_src + "\n}\n")
        bundle_content = "\n".join(bundle_parts)
        version = self._write_asset(js_dir / "app.bundle.js", bundle_content)
        for js_file in sorted(template_dir.glob("*.js")):
            content = js_file.read_text(encoding="utf-8")
            content = re.sub(r"(from '\./[\w.-]+\.js)'", rf"\1?v={version}'", content)
            self._write_asset(js_dir / js_file.name, content)

    def generate_vendor(self):
        """同步本地静态第三方资源（如 KaTeX 样式与字体）到输出目录"""
        vendor_src = Path(__file__).parent / "templates" / "vendor"
        if not vendor_src.exists():
            return
        vendor_dst = self.output_dir / "vendor"
        for src_file in vendor_src.rglob("*"):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(vendor_src)
            dst_file = vendor_dst / rel
            data = src_file.read_bytes()
            if dst_file.exists() and dst_file.read_bytes() == data:
                continue
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            dst_file.write_bytes(data)

    def run(self):
        """运行生成流程"""
        logger.info("开始生成静态网页...")

        self.load_papers()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        nojekyll = self.output_dir / ".nojekyll"
        if not nojekyll.exists():
            nojekyll.write_text("", encoding="utf-8")
        self.generate_monthly_data_files()
        self.generate_css()
        self.generate_js()
        self.generate_vendor()
        self.generate_index_html()

        logger.info(f"网页生成完成! 输出目录: {self.output_dir}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成 DailyPaper 静态网页与按月轻量数据包")
    parser.add_argument("--data-dir", default="data", help="归档数据目录（默认 data）")
    parser.add_argument("--output-dir", default="docs", help="静态网页输出目录（默认 docs）")
    parser.add_argument("--config", default=None, help="自定义配置文件路径（默认项目根目录 config.yaml）")
    args = parser.parse_args(argv)
    generator = HTMLGenerator(data_dir=args.data_dir, output_dir=args.output_dir, config_path=args.config)
    generator.run()


if __name__ == "__main__":
    main()
