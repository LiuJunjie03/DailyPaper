"""Public official-journal current-issue collector for Chinese intelligent CFD."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from daily_paper.classify import is_intelligent_cfd_paper
from daily_paper.dates import in_date_window
from daily_paper.http import PartialSourceError, SourceSkipped
from daily_paper.sources.chinese_html import (
    _is_waf_challenge_title,
    build_paper,
    request_html,
    request_html_with_final_url,
)
from daily_paper.text import clean_text, normalize_doi, normalize_title

_DEFAULT_REQUEST_HTML = request_html

logger = logging.getLogger(__name__)

_LAST_JOURNAL_SITES_REPORT = {
    "journals_planned": 0,
    "journals_attempted": 0,
    "journals_succeeded": 0,
    "journals_failed": 0,
    "journals_partial": 0,
}


def reset_last_journal_sites_report() -> None:
    global _LAST_JOURNAL_SITES_REPORT
    _LAST_JOURNAL_SITES_REPORT = {
        "journals_planned": 0,
        "journals_attempted": 0,
        "journals_succeeded": 0,
        "journals_failed": 0,
        "journals_partial": 0,
    }


def get_last_journal_sites_report() -> dict[str, int]:
    return dict(_LAST_JOURNAL_SITES_REPORT)


_DROP_TRACKING_QUERY_KEYS = frozenset({
    "fbclid", "gclid", "spm", "from", "ref", "viewtype", "lang", "locale",
    "sessionid", "jsessionid", "token", "ticket", "sid",
})


def _canonical_url(url: str) -> str:
    """Canonicalize issue/article URLs while keeping article-identifying query parameters."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not (k.strip().lower().startswith("utm_") or k.strip().lower() in _DROP_TRACKING_QUERY_KEYS)
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, urlencode(kept_query, doseq=True), ""))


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
        if not absolute:
            continue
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


_LOGIN_WALL_MARKERS = (
    "用户登录",
    "会员登录",
    "账号登录",
    "统一身份认证",
    "统一认证",
    "请登录",
    "扫码登录",
    "access denied",
    "attention required",
    "just a moment",
    "安全验证",
    "访问验证",
    "访问受限",
    "人机验证",
    "sign in",
    "log in",
    "login",
    "captcha",
)
_LOGIN_URL_RE = re.compile(r"(?:^https?://(?:login|passport|sso|auth)\.|/(?:login|signin|sign-in|sso|cas/login|oauth|auth)(?:[/?#.]|$))", re.I)
_LOGIN_TITLE_RE = re.compile(r"(?:^|[\s\-_|/])(登录|登陆|login|sign\s*in|认证)(?:$|[\s\-_|/])", re.I)
_LOGIN_FORM_ACTION_RE = re.compile(r"(?:login|signin|sign-in|auth|sso)", re.I)


def _is_login_or_blocked_toc(html: str, records: list[dict], final_url: str = "") -> bool:
    """Return True if a TOC page is a login wall, SSO redirect, or WAF challenge (even with stray links)."""
    if final_url and _LOGIN_URL_RE.search(final_url):
        return True
    soup = BeautifulSoup(html or "", "lxml")
    page_title = clean_text(soup.title.get_text(" ") if soup.title else "")
    if _is_waf_challenge_title(page_title):
        return True
    if records:
        return False
    if _LOGIN_TITLE_RE.search(page_title):
        return True
    if soup.find("input", attrs={"type": re.compile(r"^password$", re.I)}):
        return True
    for form in soup.find_all("form"):
        action = str(form.get("action") or "")
        if action and _LOGIN_FORM_ACTION_RE.search(action):
            return True
    title_low = page_title.lower()
    body_text = clean_text(soup.body.get_text(" ") if soup.body else "")[:800].lower()
    if any(tok in title_low for tok in _LOGIN_WALL_MARKERS):
        return True
    return any(tok in body_text for tok in _LOGIN_WALL_MARKERS)


def fetch_official_journal_papers(config: dict) -> list[dict]:
    global _LAST_JOURNAL_SITES_REPORT
    reset_last_journal_sites_report()

    source_config = config.get("sources", {}).get("official_chinese_journals", {})
    if not source_config.get("enabled", False):
        return SourceSkipped()
    days_back = int(source_config.get("days_back", 180))
    today_utc = datetime.now(timezone.utc)
    from_date = source_config.get("start_date") or (today_utc - timedelta(days=days_back)).strftime("%Y-%m-%d")
    until_date = source_config.get("end_date", "")

    # /current pages only hold the latest ~1-3 months; skip redundant live hits on older historical backfills
    if until_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(until_date)):
        cutoff = (today_utc - timedelta(days=120)).strftime("%Y-%m-%d")
        if str(until_date) < cutoff:
            logger.info("中文期刊官网仅提供当期目录，跳过早于 %s 的历史月份窗口 (%s ~ %s)", cutoff, from_date, until_date)
            return SourceSkipped()

    active_profiles = [
        p for p in (source_config.get("journals") or [])
        if isinstance(p, dict) and p.get("enabled", True) and p.get("mode", "official_page") == "official_page" and str(p.get("current_url") or "").strip()
    ]
    if not active_profiles:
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
    seen_candidates = set()
    seen_papers = set()
    attempted = 0
    succeeded = 0
    failed = 0
    partial = 0
    failed_names = []
    for idx, profile in enumerate(active_profiles):
        if time.monotonic() > deadline:
            failed += len(active_profiles) - idx
            failed_names.extend(str(p.get("name") or p.get("current_url") or "unknown") for p in active_profiles[idx:])
            logger.warning("中文期刊官网采集达到总墙钟上限 (%.0fs)，停止剩余期刊扫描", wall_clock_limit)
            break
        attempted += 1
        current_url = profile.get("current_url", "")
        if request_html is _DEFAULT_REQUEST_HTML:
            html, final_url = request_html_with_final_url(current_url, timeout=toc_timeout)
        else:
            html, final_url = request_html(current_url, timeout=toc_timeout), ""
        if not html:
            failed += 1
            failed_names.append(str(profile.get("name") or current_url))
            logger.info("期刊官网暂不可达（已计入失败）: %s", profile.get("name", current_url))
            continue
        records = parse_issue_links(html, final_url or current_url, profile)[:max_per_journal]
        if _is_login_or_blocked_toc(html, records, final_url=final_url):
            failed += 1
            failed_names.append(str(profile.get("name") or current_url))
            logger.info("期刊官网返回登录/验证拦截页（已计入失败）: %s", profile.get("name", current_url))
            continue
        journal_count = 0
        inspected_details = 0
        waf_blocked = False
        timed_out = False
        for record in records:
            if time.monotonic() > deadline:
                timed_out = True
                logger.warning("期刊官网 %s 详情扫描达到总墙钟上限，安全中止剩余详情抓取", profile.get("name"))
                break
            raw_title = record.get("title", "")
            title_key = normalize_title(raw_title)
            rec_url = _canonical_url(record.get("paper_url", "")) or str(record.get("paper_url") or "").strip()
            candidate_key = (title_key, rec_url)
            if not title_key or candidate_key in seen_candidates:
                continue
            seen_candidates.add(candidate_key)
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
                waf_blocked = True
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
            paper_key = (
                normalize_doi(paper.get("doi") or "")
                or str(paper.get("id") or "").strip()
                or rec_url
                or title_key
            )
            if paper_key in seen_papers:
                continue
            seen_papers.add(paper_key)
            papers.append(paper)
            journal_count += 1
        if waf_blocked or timed_out:
            reason = "waf" if waf_blocked else "timeout"
            failed += 1
            failed_names.append(f"{profile.get('name') or current_url}({reason})")
            if journal_count > 0:
                partial += 1
        else:
            succeeded += 1
        logger.info("期刊官网 %s: 目录 %d 篇 -> 预筛查详情 %d 篇 -> 命中智能 CFD %d 篇", profile.get("name"), len(records), inspected_details, journal_count)
        if idx + 1 < len(active_profiles):
            time.sleep(float(source_config.get("journal_delay", 0.3)))

    _LAST_JOURNAL_SITES_REPORT = {
        "journals_planned": len(active_profiles),
        "journals_attempted": attempted,
        "journals_succeeded": succeeded,
        "journals_failed": failed,
        "journals_partial": partial,
    }
    if failed > 0 and succeeded == 0 and not papers:
        raise RuntimeError(f"Official Chinese journals unreachable (0/{len(active_profiles)} succeeded): {', '.join(failed_names[:5])}")
    if failed > 0:
        raise PartialSourceError(
            f"Official Chinese journals partial ({succeeded}/{len(active_profiles)} succeeded; failed: {', '.join(failed_names[:5])})",
            papers,
        )
    return papers
