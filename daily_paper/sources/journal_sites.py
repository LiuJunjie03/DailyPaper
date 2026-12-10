"""Public official-journal current-issue collector for Chinese intelligent CFD."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from daily_paper.classify import is_intelligent_cfd_paper
from daily_paper.dates import in_date_window
from daily_paper.sources.chinese_html import build_paper, request_html
from daily_paper.text import clean_text, normalize_title

logger = logging.getLogger(__name__)


def _canonical_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def parse_issue_links(html: str, base_url: str, profile: dict) -> list[dict]:
    soup = BeautifulSoup(html or "", "lxml")
    include = re.compile(profile.get("article_link_pattern") or r"/(?:cn/)?article/(?:doi|id)/|/CN/10\.", re.I)
    exclude = re.compile(profile.get("exclude_link_pattern") or r"(?:pdf|preview|viewType=|citedby|javascript:)", re.I)
    records = []
    seen = set()
    for link in soup.select(profile.get("article_link_selector") or "a[href]"):
        href = link.get("href", "")
        title = clean_text(link.get("title") or link.get_text(" "))
        absolute = _canonical_url(urljoin(base_url, href))
        if not include.search(href) or exclude.search(href) or not (4 <= len(title) <= 160):
            continue
        key = absolute
        if key in seen:
            continue
        seen.add(key)
        records.append({"title": title, "paper_url": absolute, "venue": profile.get("name", "")})
    return records


_TOC_FLUID_HINTS = (
    "流", "气动", "湍", "涡", "激波", "边界层", "翼型", "高超声速", "超声速", "亚声速",
    "燃烧", "传热", "对流", "多相", "两相", "液滴", "气泡", "空化", "水动力", "风洞",
    "推进", "喷管", "叶轮", "压气机", "涡轮", "格点", "玻尔兹曼", "偏微分", "守恒律",
    "网格", "求解器", "数值模拟", "数值计算", "纳维",
    "fluid", "flow", "cfd", "turbulen", "aerodynam", "airfoil", "navier", "rans", "les",
    "vortex", "shock", "multiphase", "combustion", "boltzmann", "pde", "solver", "mesh",
)

_TOC_INTELLIGENT_HINTS = (
    "机器学习", "深度学习", "神经网络", "算子", "物理信息", "代理模型", "降阶", "数据驱动",
    "数据同化", "强化学习", "智能", "重构", "重建", "预测", "超分辨", "生成", "扩散",
    "多保真", "可微", "贝叶斯", "不确定性", "反问题", "优化", "transformer", "pinn",
    "deeponet", "fno", "koopman", "pod", "autoencoder", "neural", "learning", "surrogate",
    "data-driven", "assimilation", "differentiable",
)


def _toc_title_potentially_relevant(title: str) -> bool:
    """Fast TOC title pre-filter so we only fetch detail pages for candidate fluid/intelligent papers."""
    low = clean_text(title or "").lower()
    if not low:
        return False
    has_fluid = any(tok in low for tok in _TOC_FLUID_HINTS)
    has_ml = any(tok in low for tok in _TOC_INTELLIGENT_HINTS)
    return has_fluid and has_ml


def fetch_official_journal_papers(config: dict) -> list[dict]:
    source_config = config.get("sources", {}).get("official_chinese_journals", {})
    if not source_config.get("enabled", False):
        return []
    days_back = int(source_config.get("days_back", 180))
    today_utc = datetime.now(timezone.utc)
    from_date = source_config.get("start_date") or (today_utc - timedelta(days=days_back)).strftime("%Y-%m-%d")
    until_date = source_config.get("end_date", "")

    # /current pages only hold the latest ~1-3 months; skip redundant live hits on older historical backfills
    if until_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(until_date)):
        cutoff = (today_utc - timedelta(days=120)).strftime("%Y-%m-%d")
        if str(until_date) < cutoff:
            logger.info("中文期刊官网仅提供当期目录，跳过早于 %s 的历史月份窗口 (%s ~ %s)", cutoff, from_date, until_date)
            from daily_paper.http import SourceSkipped
            return SourceSkipped()

    active_profiles = [
        p for p in (source_config.get("journals") or [])
        if isinstance(p, dict) and p.get("enabled", True) and p.get("mode", "official_page") == "official_page" and str(p.get("current_url") or "").strip()
    ]
    if not active_profiles:
        from daily_paper.http import SourceSkipped
        logger.info("中文期刊官网未配置有效当期目录 URL，跳过采集")
        return SourceSkipped()

    max_per_journal = int(source_config.get("max_results_per_journal", 40))
    detail_delay = float(source_config.get("detail_delay", 0.6))
    toc_timeout = int(source_config.get("toc_timeout", 10))
    detail_timeout = int(source_config.get("detail_timeout", 10))
    wall_clock_limit = max(15.0, float(source_config.get("wall_clock_limit_seconds", 75.0)))
    deadline = time.monotonic() + wall_clock_limit
    pre_screen_titles = bool(source_config.get("pre_screen_toc_titles", True))

    papers = []
    seen_titles = set()
    for profile in source_config.get("journals", []):
        if time.monotonic() > deadline:
            logger.warning("中文期刊官网采集达到总墙钟上限 (%.0fs)，停止剩余期刊扫描", wall_clock_limit)
            break
        if not profile.get("enabled", True) or profile.get("mode", "official_page") != "official_page":
            continue
        current_url = profile.get("current_url", "")
        html = request_html(current_url, timeout=toc_timeout)
        if not html:
            logger.info("期刊官网暂不可达（已跳过）: %s", profile.get("name", current_url))
            continue
        records = parse_issue_links(html, current_url, profile)[:max_per_journal]
        journal_count = 0
        inspected_details = 0
        for record in records:
            if time.monotonic() > deadline:
                break
            raw_title = record.get("title", "")
            title_key = normalize_title(raw_title)
            if not title_key or title_key in seen_titles:
                continue
            if pre_screen_titles and not _toc_title_potentially_relevant(raw_title):
                continue
            record["venue"] = profile.get("name", "")
            inspected_details += 1
            paper = build_paper(
                config,
                "official_journal",
                profile.get("name", "中文期刊官网"),
                "journal",
                record,
                {"enrich_details": True, "detail_delay": detail_delay, "detail_timeout": detail_timeout},
            )
            if not paper:
                continue
            if paper.get("_waf_blocked"):
                logger.info("期刊官网 %s 详情页触发访问频率验证，安全停止该刊本轮详情读取", profile.get("name"))
                break
            paper["journal_priority"] = int(profile.get("priority", 2))
            paper["journal_profile"] = profile.get("name", "")
            paper["access_url"] = paper.get("pdf_url") or paper.get("paper_url") or ""
            paper["fulltext_status"] = "link_available" if paper.get("pdf_url") else "journal_page"
            if not in_date_window(paper.get("published", ""), from_date, until_date):
                continue
            if not is_intelligent_cfd_paper(paper):
                continue
            seen_titles.add(title_key)
            papers.append(paper)
            journal_count += 1
        logger.info("期刊官网 %s: 目录 %d 篇 -> 预筛查详情 %d 篇 -> 命中智能 CFD %d 篇", profile.get("name"), len(records), inspected_details, journal_count)
        time.sleep(float(source_config.get("journal_delay", 0.3)))
    return papers
