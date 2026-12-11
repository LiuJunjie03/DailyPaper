"""PDF 全文补全模块 — 通过浏览器抓取出版商网页，尝试提取可下载的 PDF 链接。

依赖学校图书馆网络 / VPN 访问付费全文页面。
使用 Chrome DevTools Protocol 自动化（复用项目已有的浏览器框架）。
"""

import ipaddress
import logging
import re
import time
from typing import Callable, Dict, Iterable, List, Optional
from urllib.parse import urljoin, urlparse, urlsplit, urlunparse

import requests

from daily_paper.outbound import pinned_outbound_connection, sanitize_public_url, validate_and_resolve_public_url
from daily_paper.sources.browser import evaluate_in_chrome
from daily_paper.text import normalize_doi

logger = logging.getLogger(__name__)

_REDIRECTOR_DOMAINS = ("doi.org", "dx.doi.org")

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa", ".corp")
DEFAULT_ALLOWED_BROWSER_DOMAINS = (
    "doi.org",
    "dx.doi.org",
    "arxiv.org",
    "sciencedirect.com",
    "elsevier.com",
    "springer.com",
    "springernature.com",
    "nature.com",
    "wiley.com",
    "tandfonline.com",
    "cambridge.org",
    "aip.org",
    "scitation.org",
    "aps.org",
    "aiaa.org",
    "ieee.org",
    "asme.org",
    "siam.org",
    "mdpi.com",
    "frontiersin.org",
    "openreview.net",
    "jmlr.org",
    "pnas.org",
    "science.org",
    "annualreviews.org",
    "iop.org",
    "acs.org",
    "rsc.org",
    "sagepub.com",
    "oup.com",
    "worldscientific.com",
    "begellhouse.com",
    "cnki.net",
    "wanfangdata.com.cn",
    "cqvip.com",
    "xml-journal.net",
    "cstam.org.cn",
    "buaa.edu.cn",
    "iphy.ac.cn",
    "ncbi.nlm.nih.gov",
    "europepmc.org",
    "hal.science",
    "semanticscholar.org",
)


def _is_non_internal_http_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    if parts.username or parts.password:
        return False
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or any(host.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        return False
    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            not ip_obj.is_global
            or ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False
    except ValueError:
        pass
    return True


def _is_safe_browser_url(url: str, allowed_domains: Optional[Iterable[str]] = None) -> bool:
    """Allow navigating the authenticated browser only to public allowlisted scholarly domains."""
    if not _is_non_internal_http_url(url):
        return False
    host = (urlsplit(url.strip()).hostname or "").strip().lower().rstrip(".")
    domains = list(allowed_domains) if allowed_domains is not None else list(DEFAULT_ALLOWED_BROWSER_DOMAINS)
    for dom in domains:
        d = str(dom or "").strip().lower().lstrip(".").rstrip(".")
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


def _is_redirector_url(url: str) -> bool:
    host = (urlsplit(str(url or "").strip()).hostname or "").strip().lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in _REDIRECTOR_DOMAINS)


def _resolve_safe_browser_destination(
    url: str,
    allowed_domains: Optional[Iterable[str]] = None,
    *,
    max_redirects: int = 5,
    http_get: Optional[Callable[..., requests.Response]] = None,
    getaddrinfo_fn: Optional[Callable[..., object]] = None,
) -> Optional[str]:
    """Trace DOI/redirector hops without cookies and verify the destination host is allowlisted."""
    getter = http_get or requests.get
    try:
        current_url, host, port, infos = validate_and_resolve_public_url(url, getaddrinfo_fn=getaddrinfo_fn)
    except ValueError:
        return None

    for _ in range(max_redirects + 1):
        try:
            with pinned_outbound_connection(host, port, infos):
                resp = getter(
                    current_url,
                    timeout=10.0,
                    allow_redirects=False,
                    stream=True,
                    headers={"User-Agent": "DailyPaperBot/1.0"},
                )
        except requests.RequestException:
            return None
        try:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("Location") or "").strip()
                if not loc:
                    return None
                next_url = urljoin(current_url, loc)
                try:
                    current_url, host, port, infos = validate_and_resolve_public_url(
                        next_url, getaddrinfo_fn=getaddrinfo_fn
                    )
                except ValueError:
                    return None
                continue
            if resp.status_code >= 400 and _is_redirector_url(current_url):
                return None
            if _is_safe_browser_url(current_url, allowed_domains=allowed_domains):
                return current_url
            return None
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()
    return None

# ── 非正文 PDF 关键词过滤 ──────────────────────────────────
_SKIP_PDF_KEYWORDS = (
    "supplement", "appendix", "cover", "toc", "table of contents",
    "license", "rights", "citation", "references", "editorial",
    "correction", "front matter", "back matter", "index",
)


def _is_body_pdf(url: str) -> bool:
    """判断 PDF 链接是否指向正文全文（而非附录/封面/目录等）"""
    lower_url = url.lower()
    # 按单词边界匹配，避免子串误伤（如 toc 误伤 stochastic）
    for kw in _SKIP_PDF_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", lower_url):
            return False
    return True


def _has_pdf(paper: Dict, skip_if_any_pdf: bool) -> bool:
    """检查论文是否已有 PDF（受配置驱动）

    Args:
        paper: 论文字典
        skip_if_any_pdf: True=已有任一 PDF 跳过；False=只跳过正式 pdf_url

    Returns:
        True 表示已有 PDF，应跳过
    """
    if paper.get("pdf_url"):
        logger.debug("跳过 PDF 补全: 已有 pdf_url (%s)", paper["pdf_url"][:60])
        return True
    if skip_if_any_pdf and paper.get("preprint_pdf_url"):
        logger.debug("跳过 PDF 补全: skip_if_any_pdf=True 且已有 preprint_pdf_url")
        return True
    return False


def _target_url(paper: Dict, pdf_config: Optional[Dict] = None) -> Optional[str]:
    """获取受信任白名单内的目标 URL（不合规外部 URL 将回落到 https://doi.org/<doi> 或跳过）。"""
    allowed_domains = (pdf_config or {}).get("allowed_domains")
    url = (paper.get("paper_url") or "").strip()
    if url:
        if _is_safe_browser_url(url, allowed_domains=allowed_domains):
            return url
        logger.warning("PDF 补全拦截未在白名单内的 paper_url: %s", url[:80])
    doi = normalize_doi(paper.get("doi") or "")
    if doi:
        return f"https://doi.org/{doi}"
    return None


PDF_EXTRACT_SCRIPT = """
async () => {
  // 等待动态内容加载
  const delayMs = typeof globalThis.__DAILYPAPER_PDF_WAIT_MS === 'number'
    ? globalThis.__DAILYPAPER_PDF_WAIT_MS
    : 1500;
  if (delayMs > 0) {
    await new Promise(r => setTimeout(r, delayMs));
  }

  const pageUrl = String(globalThis.location?.href || '');
  const links = [];

  // 1. meta 标签（citation_pdf_url 最权威）
  for (const name of ['citation_pdf_url', 'dc.identifier', 'citation_fulltext_url']) {
    const meta = document.querySelector(`meta[name="${name}"], meta[property="${name}"]`);
    if (meta && meta.content) {
      const href = meta.content.trim();
      if (href.toLowerCase().includes('.pdf') || href.includes('/pdf/')) {
        links.push({ href, type: 'meta' });
      }
    }
  }

  // 2. 所有 <a> 标签
  document.querySelectorAll('a[href]').forEach(a => {
    const href = a.getAttribute('href') || '';
    const text = (a.textContent || '').trim().toLowerCase();
    if (href.toLowerCase().includes('.pdf') || href.includes('/pdf/')) {
      links.push({ href, type: 'link', text: text.slice(0, 80) });
    }
  });

  // 3. 归一化 + 过滤畸形链接
  const results = links.map(l => {
    try {
      const resolved = new URL(l.href, location.href).href;
      if (!/^https?:\\/\\//i.test(resolved)) return null;
      return {
        href: resolved,
        type: l.type,
        text: l.text || '',
      };
    } catch (_) {
      return null;
    }
  }).filter(Boolean);

  return { url: pageUrl, resultCount: results.length, results };
}
"""


def _browser_fetch_pdf(paper: Dict, config: Dict, pdf_config: Dict) -> bool:
    """通过浏览器访问论文页面，尝试提取 PDF 链接

    Args:
        paper: 论文字典（原地修改）
        config: 全局配置
        pdf_config: pdf_enrich 配置段

    Returns:
        True 当找到并写入新 PDF，否则 False
    """
    url = _target_url(paper, pdf_config)
    if not url:
        logger.info("  → 跳过 PDF 补全: 无受信任 paper_url 和有效 doi")
        return False

    allowed_domains = pdf_config.get("allowed_domains")
    effective_domains = list(allowed_domains) if allowed_domains is not None else list(DEFAULT_ALLOWED_BROWSER_DOMAINS)
    if _is_redirector_url(url) or pdf_config.get("resolve_redirects"):
        resolved = _resolve_safe_browser_destination(url, allowed_domains=effective_domains)
        if not resolved:
            logger.warning("  → PDF 补全拦截重定向落点（越出白名单或不可达）: %s", url[:80])
            return False
        url = resolved

    guarded_cfg = dict(pdf_config)
    guarded_cfg["allowed_domains"] = effective_domains

    try:
        logger.info("  → PDF 补全浏览器访问: %s", url[:80])
        data = evaluate_in_chrome(url, PDF_EXTRACT_SCRIPT, "PDF Enricher", config, guarded_cfg)
    except Exception as e:
        logger.warning("  → PDF 补全浏览器异常 [%s]: %s (%s)", type(e).__name__, url[:60], e)
        return False

    if data is None:
        logger.info("  → PDF 补全: evaluate_in_chrome 返回 None（Chrome 未运行？），跳过")
        return False

    final_page_url = str(data.get("url") or "").strip()
    if final_page_url and not _is_safe_browser_url(final_page_url, allowed_domains=effective_domains):
        logger.warning("  → PDF 补全放弃白名单外跳转页面结果: %s", final_page_url[:80])
        return False

    if data.get("error"):
        logger.warning(
            "  → PDF 补全提取脚本报错 [%s]: %s (%s)",
            data.get("error_type", "ScriptError"),
            data.get("error"),
            url[:60],
        )
        return False

    results = data.get("results", [])
    if not results:
        logger.info("  → PDF 补全: 页面未找到 PDF 链接 (%s)", url[:60])
        return False

    # 按优先级选第一个非正文 PDF 链接（严格过滤签名/临时/代理链接，防止进入公开归档）
    for item in results:
        href = (item.get("href") or "").strip()
        if not href or not _is_non_internal_http_url(href):
            continue
        if not _is_body_pdf(href):
            logger.debug("  → 过滤非正文 PDF: %s", href[:80])
            continue
        clean_href = sanitize_public_url(href, is_pdf=True)
        if not clean_href:
            logger.debug("  → 过滤临时/签名/代理 PDF 链接: %s", href[:80])
            continue
        href = clean_href

        # 判断是 arXiv 预印本还是正式 PDF
        if "arxiv.org/pdf/" in href.lower() or "arxiv.org/abs/" in href.lower():
            # 归一化：去除 query/fragment，确保 .pdf 后缀
            parsed = urlparse(href)
            path = re.sub(r"/abs/", "/pdf/", parsed.path)
            if not path.endswith(".pdf"):
                path += ".pdf"
            normalized = urlunparse(parsed._replace(path=path, query="", fragment=""))
            paper["preprint_pdf_url"] = normalized
            paper["pdf_url"] = paper.get("pdf_url") or ""
            paper["pdf_source"] = "browser_enrich"
            logger.info("  → PDF 补全: 找到 arXiv 预印本 → %s", normalized[:80])
        elif href.lower().endswith(".pdf") or "/pdf/" in href.lower() or "download" in href.lower():
            paper["pdf_url"] = href
            paper["pdf_source"] = "browser_enrich"
            logger.info("  → PDF 补全: 找到正式 PDF → %s", href[:80])
        else:
            # 可能是需要登录的链接，但仍是可用链接
            paper["pdf_url"] = href
            paper["pdf_source"] = "browser_enrich"
            logger.info("  → PDF 补全: 找到 PDF 链接（可能需认证）→ %s", href[:80])
        return True  # 只取第一个有效 PDF

    logger.debug("  → PDF 补全: 全部链接被过滤（无正文 PDF）(%s)", url[:60])
    return False


def enrich_pdfs(papers: List[Dict], config: Dict) -> None:
    """对论文列表进行 PDF 全文补全（机会性增强，失败即跳过）

    仅在 config.pdf_enrich.enabled: true 时执行。
    遍历无 PDF 的论文，通过浏览器访问其出版页面尝试提取 PDF 链接。

    Args:
        papers: 论文列表（原地修改）
        config: 全局配置
    """
    pdf_config = config.get("pdf_enrich", {})
    if not pdf_config.get("enabled", False):
        logger.info("PDF 补全未启用 (pdf_enrich.enabled=false)")
        return

    max_papers = int(pdf_config.get("max_papers", 20))
    delay = float(pdf_config.get("delay_seconds", 1.5))
    skip_if_any = bool(pdf_config.get("skip_if_any_pdf", True))

    candidates = []
    for p in papers:
        if not _has_pdf(p, skip_if_any) and _target_url(p, pdf_config):
            candidates.append(p)

    if not candidates:
        logger.info("PDF 补全: 所有论文已有 PDF 或无可访问 URL")
        return

    total = min(len(candidates), max_papers)
    logger.info("PDF 补全: 共 %d 篇待补全，本次处理 %d 篇", len(candidates), total)

    success = 0
    for i, paper in enumerate(candidates[:total]):
        if _browser_fetch_pdf(paper, config, pdf_config):
            success += 1
        if i < total - 1:
            time.sleep(delay)
        if (i + 1) % 10 == 0:
            logger.info("PDF 补全进度: %d/%d", i + 1, total)

    logger.info("PDF 补全完成: 成功 %d/%d 篇", success, total)
