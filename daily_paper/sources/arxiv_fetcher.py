"""ArXiv 数据源"""
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import arxiv
import requests

from daily_paper.http import PartialSourceError
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, finalize_paper, get_impact_factor
from daily_paper.classify import extract_paper_keywords, extract_official_keywords
from daily_paper.text import clean_text, normalize_doi
from daily_paper.sources._citation_batch import batch_get_citation_counts  # noqa: F401

logger = logging.getLogger(__name__)

_RETRYABLE_ARXIV_STATUS = {429, 500, 502, 503, 504}


class ResilientArxivClient(arxiv.Client):
    """带大单页容量 (500)、请求超时保护与 429/5xx 指数退避的 ArXiv 客户端。"""

    def __init__(
        self,
        page_size: int = 500,
        delay_seconds: float = 5.0,
        num_retries: int = 4,
        request_timeout: float = 45.0,
    ):
        super().__init__(page_size=page_size, delay_seconds=delay_seconds, num_retries=num_retries)
        self.request_timeout = request_timeout
        self._install_resilient_get()

    def _install_resilient_get(self) -> None:
        raw_get = self._session.get
        failure_counts: Dict[str, int] = {}

        def _compute_backoff(attempt: int, retry_after_header: str = "") -> float:
            exp_wait = min(60.0, 10.0 * (2 ** attempt))
            if retry_after_header and retry_after_header.strip().isdigit():
                return min(90.0, max(float(retry_after_header.strip()), exp_wait))
            return exp_wait

        def _wrapped_get(url: str, **kwargs):
            kwargs.setdefault("timeout", self.request_timeout)
            headers = dict(kwargs.get("headers") or {})
            base_ua = headers.get("user-agent") or headers.get("User-Agent") or "python-arxiv"
            headers["user-agent"] = (
                f"DailyPaper-CFD/1.0 (https://github.com/LiuJunjie03/DailyPaper; mailto:2280594276@qq.com) {base_ua}"
            )
            kwargs["headers"] = headers

            attempt = failure_counts.get(url, 0)
            try:
                resp = raw_get(url, **kwargs)
            except requests.exceptions.Timeout as exc:
                if attempt < self.num_retries:
                    failure_counts[url] = attempt + 1
                    wait_s = _compute_backoff(attempt)
                    logger.warning("ArXiv 请求超时 (try %d/%d)，退避 %.1fs 后重试: %s", attempt + 1, self.num_retries, wait_s, exc)
                    time.sleep(wait_s)
                else:
                    failure_counts.pop(url, None)
                # 转为 ConnectionError 以便 arxiv.Client._parse_feed 纳入重试链路
                raise requests.exceptions.ConnectionError(str(exc)) from exc
            except requests.exceptions.ConnectionError as exc:
                if attempt < self.num_retries:
                    failure_counts[url] = attempt + 1
                    wait_s = _compute_backoff(attempt)
                    logger.warning("ArXiv 连接异常 (try %d/%d)，退避 %.1fs 后重试: %s", attempt + 1, self.num_retries, wait_s, exc)
                    time.sleep(wait_s)
                else:
                    failure_counts.pop(url, None)
                raise

            if resp.status_code in _RETRYABLE_ARXIV_STATUS:
                if attempt < self.num_retries:
                    failure_counts[url] = attempt + 1
                    wait_s = _compute_backoff(attempt, resp.headers.get("Retry-After", ""))
                    logger.warning(
                        "ArXiv 返回 HTTP %d (try %d/%d)，指数退避 %.1fs 后重试...",
                        resp.status_code,
                        attempt + 1,
                        self.num_retries,
                        wait_s,
                    )
                    time.sleep(wait_s)
                else:
                    failure_counts.pop(url, None)
            else:
                failure_counts.pop(url, None)
            return resp

        self._session.get = _wrapped_get


def build_arxiv_client() -> ResilientArxivClient:
    """构建默认的高韧性 ArXiv 客户端（单页 500 条，单月一次请求拉完，规避高频翻页 429）。"""
    return ResilientArxivClient(page_size=500, delay_seconds=5.0, num_retries=4, request_timeout=45.0)


# ═══════════════════════════════════════════════════════════
#  流水线子函数
# ═══════════════════════════════════════════════════════════

def _build_arxiv_query(arxiv_config: Dict) -> Tuple[str, datetime, Optional[datetime], Dict]:
    """从配置构建 ArXiv 搜索查询、日期范围和搜索对象"""
    arxiv_categories = arxiv_config.get("categories", [])
    days_back = arxiv_config.get("days_back", 60)
    configured_start = arxiv_config.get("start_date", "")
    configured_end = arxiv_config.get("end_date", "")
    max_results = arxiv_config.get("max_results", 1000)

    # 构建分类查询：若仅配置了纯流体专属分类（physics.flu-dyn），直接拉取该分类全量新稿交由本地分类器判定，
    # 避免未加引号的多词短语在 arXiv API 中既漏掉“two-phase / Navier-Stokes / Lattice Boltzmann”新稿又易触发复杂查询 HTTP 429；
    # 若包含 cs.LG / math.NA 等宽泛分类，则使用严格加引号的流体关键词做服务端收敛。
    if arxiv_categories:
        cat_query = " OR ".join([f"cat:{cat}" for cat in arxiv_categories])
    else:
        cat_query = ""
    pure_fluid_cats = bool(arxiv_categories) and all(str(c).startswith("physics.flu-dyn") for c in arxiv_categories)
    fluid_kw = (
        '"CFD" OR "fluid dynamics" OR "turbulence" OR "aerodynamics" '
        'OR "multiphase flow" OR "two-phase flow" OR "Navier-Stokes" '
        'OR "computational fluid dynamics" OR "Lattice Boltzmann"'
    )
    kw_query = "" if pure_fluid_cats else f"({fluid_kw})"

    # 构建日期过滤：无论是按月回填还是日常增量模式，都在服务端附带 submittedDate 窗口，
    # 避免 export.arxiv.org 对 3.6 万篇历史库做全表重排及多页深翻触发 HTTP 429。
    now_utc = datetime.now(timezone.utc)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(configured_start or "")):
        end_value = (
            configured_end
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(configured_end or ""))
            else (now_utc + timedelta(days=1)).strftime("%Y-%m-%d")
        )
        start_token = str(configured_start).replace("-", "") + "0000"
        end_token = str(end_value).replace("-", "") + "2359"
    else:
        start_token = (now_utc - timedelta(days=days_back)).strftime("%Y%m%d") + "0000"
        end_token = (now_utc + timedelta(days=1)).strftime("%Y%m%d") + "2359"
    date_query = f"submittedDate:[{start_token} TO {end_token}]"

    if cat_query and kw_query:
        query = f"({cat_query}) AND {kw_query}"
    elif cat_query:
        query = f"({cat_query})" if len(arxiv_categories) > 1 else cat_query
    else:
        query = kw_query
    if date_query:
        query = f"({query}) AND {date_query}" if (" " in query) else f"{query} AND {date_query}"

    # 计算时间范围
    start_date = (
        datetime.strptime(configured_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(configured_start or ""))
        else datetime.now(timezone.utc) - timedelta(days=days_back)
    )
    end_date = (
        datetime.strptime(configured_end, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(configured_end or ""))
        else None
    )

    search = arxiv.Search(
        query=query,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.SubmittedDate,
        sort_order=arxiv.SortOrder.Descending,
    )

    logger.info(f"ArXiv查询条件: {query}")
    logger.info(f"开始抓取：近{days_back}天，最多{max_results}篇，分类：{arxiv_categories}")
    return start_date, end_date, search, max_results


def _arxiv_result_to_paper(result, config: Dict) -> Dict:
    """将 ArXiv search result 转换为论文字典（保留上游原生 DOI 与 journal_ref 及出处，正式发表状态留待独立出版源核实）"""
    published = result.published
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)

    entry_arxiv_id = result.entry_id.split("/")[-1]
    upstream_doi = normalize_doi(str(getattr(result, "doi", "") or "").strip())
    upstream_journal_ref = clean_text(str(getattr(result, "journal_ref", "") or "")).strip()
    raw_comment = str(getattr(result, "comment", "") or "").strip()

    external_ids = {"ArXiv": entry_arxiv_id}
    if upstream_doi:
        external_ids["DOI"] = upstream_doi

    paper = {
        "id": entry_arxiv_id,
        "title": result.title,
        "authors": ", ".join([author.name for author in result.authors]),
        "abstract": result.summary.replace("\n", " ").strip(),
        "published": published.strftime("%Y-%m-%d"),
        "paper_url": result.entry_id,
        "arxiv_id": entry_arxiv_id,
        "arxiv_url": result.entry_id,
        "pdf_url": result.pdf_url,
        "categories": result.categories,
        "venue": "",
        "conference": "",
        "publication_types": ["Preprint"],
        "publication_type": "preprint",
        "is_preprint": True,
        "doi": upstream_doi,
        "external_ids": external_ids,
        "code_link": "",
        "tags": [],
        "source": "arxiv",
        "official_keywords": extract_official_keywords(result),
        "custom_keywords": [],
        "keywords": [],
    }
    if upstream_doi:
        paper["doi_source"] = "arxiv"
    if upstream_journal_ref:
        paper["journal_ref"] = upstream_journal_ref
        paper["journal_ref_source"] = "arxiv"
    if raw_comment:
        paper["comment"] = raw_comment

    # venue 候选提取（优先核查 journal_ref，其次 comment 字段；不直接断言正式发表）
    venues = config.get("venues", {})
    all_venues = venues.get("conferences", []) + venues.get("journals", [])
    for candidate_text in (upstream_journal_ref, raw_comment):
        if not candidate_text:
            continue
        lower_text = candidate_text.lower()
        matched_venue = next((v for v in all_venues if v.lower() in lower_text), "")
        if matched_venue:
            paper["venue_candidate"] = matched_venue
            break

    # 分类 + 关键词
    paper = finalize_paper(paper, config)
    paper["custom_keywords"] = extract_paper_keywords(paper, config)
    paper["keywords"] = list(set(paper["official_keywords"] + paper["custom_keywords"]))
    paper["impact_factor"] = get_impact_factor(paper, IMPACT_FACTOR_TABLE)
    return paper


def _filter_and_collect_arxiv(
    client,
    search,
    start_date: datetime,
    end_date: Optional[datetime],
    config: Dict,
    partial_errors: Optional[List[str]] = None,
) -> Tuple[List[Dict], List[Dict]]:
    """遍历 ArXiv 搜索结果，过滤日期并收集论文（按 SubmittedDate 降序，连续超出窗口即提前终止翻页；若后续页异常则保留已抓到的前序页结果并登记部分失败）"""
    papers_high_if = []
    papers_other = []
    consecutive_older = 0
    seen_any = False
    try:
        for result in client.results(search):
            seen_any = True
            published = result.published
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            if published < start_date:
                consecutive_older += 1
                if consecutive_older >= 25:
                    break
                continue
            consecutive_older = 0
            if end_date and published > end_date:
                continue

            paper = _arxiv_result_to_paper(result, config)
            # 按影响因子分组
            if paper["tags"]:
                if paper["impact_factor"] and paper["impact_factor"] >= 3.0:
                    papers_high_if.append(paper)
                else:
                    papers_other.append(paper)
    except Exception as exc:
        if seen_any:
            kept = len(papers_high_if) + len(papers_other)
            logger.warning(
                "ArXiv 翻页中途遇到异常（已保留前序成功抓到的 %d 篇相关论文）: %s",
                kept,
                exc,
            )
            if partial_errors is not None:
                partial_errors.append(f"ArXiv pagination truncated after {kept} papers: {exc}")
        else:
            raise
    return papers_high_if, papers_other


def _apply_citations_and_sort(papers_high_if: List[Dict], papers_other: List[Dict], max_results: int, ss_api_key: str) -> List[Dict]:
    """批量获取引用数，并按影响因子优先排序"""
    all_collected = papers_high_if + papers_other
    if all_collected:
        logger.info(f"批量获取 {len(all_collected)} 篇 ArXiv 论文的引用数...")
        citation_map = batch_get_citation_counts(all_collected, ss_api_key=ss_api_key)
        for p in all_collected:
            p["citation_count"] = citation_map.get(p["id"], None)

    selected = papers_high_if[:max_results]
    if len(selected) < max_results:
        selected += papers_other[:max_results - len(selected)]
    logger.info(f"抓取完成：高影响因子{len(papers_high_if)}篇，其他{len(papers_other)}篇，实际返回{len(selected)}篇")
    return selected


# ═══════════════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════════════

def _build_arxiv_frontier_query(arxiv_config: Dict) -> Optional[arxiv.Search]:
    """构建面向嵌入式求解与 SITL 闭环训练算法的窄口径补充查询"""
    frontier_cats = arxiv_config.get("frontier_categories") or []
    frontier_max = int(arxiv_config.get("frontier_max_results", 0) or 0)
    if not frontier_cats or frontier_max <= 0:
        return None

    cat_query = " OR ".join([f"cat:{cat}" for cat in frontier_cats])
    frontier_kw = (
        '("solver-in-the-loop" OR "a posteriori training" OR "differentiable solver" '
        'OR "differentiable physics" OR "pushforward" '
        'OR (("WENO" OR "Rusanov" OR "Riemann solver" OR "flux limiter" OR "shock-capturing" '
        'OR "level set" OR "sharp interface" OR "volume of fluid" OR "entropy-stable") '
        'AND ("neural" OR "learned" OR "machine learning" OR "deep learning")))'
    )
    configured_start = arxiv_config.get("start_date", "")
    configured_end = arxiv_config.get("end_date", "")
    days_back = arxiv_config.get("days_back", 60)
    now_utc = datetime.now(timezone.utc)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(configured_start or "")):
        end_value = (
            configured_end
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(configured_end or ""))
            else (now_utc + timedelta(days=1)).strftime("%Y-%m-%d")
        )
        start_token = str(configured_start).replace("-", "") + "0000"
        end_token = str(end_value).replace("-", "") + "2359"
    else:
        start_token = (now_utc - timedelta(days=days_back)).strftime("%Y%m%d") + "0000"
        end_token = (now_utc + timedelta(days=1)).strftime("%Y%m%d") + "2359"
    date_query = f"submittedDate:[{start_token} TO {end_token}]"

    query = f"({cat_query}) AND {frontier_kw}"
    if date_query:
        query = f"({query}) AND {date_query}"

    logger.info(f"ArXiv前沿求解补充流查询: {query} (max={frontier_max})")
    return arxiv.Search(
        query=query,
        max_results=frontier_max,
        sort_by=arxiv.SortCriterion.SubmittedDate,
        sort_order=arxiv.SortOrder.Descending,
    )


def fetch_arxiv_papers(config: Dict, ss_api_key: str = "", arxiv_client=None) -> List[Dict]:
    """从 ArXiv 抓取论文（编排流水线）"""
    arxiv_source_config = config.get("sources", {}).get("arxiv", {})
    if not arxiv_source_config.get("enabled", False):
        logger.warning("ArXiv数据源已禁用！")
        return []

    if arxiv_client is None:
        arxiv_client = build_arxiv_client()

    start_date, end_date, search, max_results = _build_arxiv_query(arxiv_source_config)
    partial_errors: List[str] = []
    papers_high_if, papers_other = _filter_and_collect_arxiv(
        arxiv_client, search, start_date, end_date, config, partial_errors=partial_errors
    )

    frontier_search = _build_arxiv_frontier_query(arxiv_source_config)
    if frontier_search is not None:
        try:
            f_high, f_other = _filter_and_collect_arxiv(
                arxiv_client, frontier_search, start_date, end_date, config, partial_errors=partial_errors
            )
            seen_ids = {p["id"] for p in papers_high_if} | {p["id"] for p in papers_other}
            added = 0
            for p in f_high:
                if p["id"] not in seen_ids:
                    papers_high_if.append(p)
                    seen_ids.add(p["id"])
                    added += 1
            for p in f_other:
                if p["id"] not in seen_ids:
                    papers_other.append(p)
                    seen_ids.add(p["id"])
                    added += 1
            logger.info(f"ArXiv前沿求解补充流新增去重候选: {added} 篇")
            max_results += int(arxiv_source_config.get("frontier_max_results", 0) or 0)
        except Exception as exc:
            logger.warning(f"ArXiv前沿求解补充流抓取异常（不影响主流）: {exc}")
            partial_errors.append(f"ArXiv frontier supplement failed: {exc}")

    selected = _apply_citations_and_sort(papers_high_if, papers_other, max_results, ss_api_key)
    if partial_errors:
        raise PartialSourceError("; ".join(partial_errors), selected)
    return selected
