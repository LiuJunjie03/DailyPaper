"""DailyPaper 主入口：抓取、分类、存储论文

职责：编排各专门模块（classifier / enrich / merger / normalizer / store），
保持向后兼容的公共 API（normalize_title, is_relevant_paper, PaperFetcher 等）。
"""

import os
import re
import calendar
import json
import logging
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

from daily_paper.http import (
    PartialSourceError,
    SourceSkipped,
    get_openalex_rate_limit_summary,
    get_s2_rate_limit_summary,
    reset_domain_rate_limiters,
    reset_openalex_rate_limit_state,
    reset_s2_rate_limit_state,
)
from daily_paper.sources.openalex_fetcher import (
    get_last_openalex_report,
    record_and_strip_openalex_channels,
    reset_last_openalex_report,
)
from daily_paper.sources.semantic_scholar import (
    get_last_s2_report,
    reset_last_s2_report,
)

import yaml
import arxiv

# 从 daily_paper 包导入核心模块
from daily_paper.text import normalize_title  # noqa: F401 — 向后兼容再导出
from daily_paper.classify import (
    is_relevant_paper,
    write_classification_report,
    term_in_text,                    # noqa: F401 — 向后兼容再导出
    KEYWORD_CANONICAL,               # noqa: F401 — 向后兼容再导出
    SUBDOMAIN_RULES,                 # noqa: F401 — 向后兼容再导出
    PARENT_TAGS,                     # noqa: F401 — 向后兼容再导出
    FLUID_RELATED_TERMS,             # noqa: F401 — 向后兼容再导出
    FLUID_RELATED_TAGS,              # noqa: F401 — 向后兼容再导出
    FLUID_RELATED_CATEGORIES,        # noqa: F401 — 向后兼容再导出
)
from daily_paper.enrich import cascade_enrich_papers
from daily_paper.merge import merge_paper_list as _merge_paper_list, wos_preprint_replacement_reason
from daily_paper.normalizer import (
    finalize_paper as _finalize_paper,
    normalize_dates,
    ensure_early_access,
)
from daily_paper.storage import load_monthly_data, split_papers_by_month, save_monthly_data, build_month_index

# 向后兼容的 normalize_doi / normalize_arxiv_id（保留原始行为）
def normalize_doi(doi: str) -> str:
    doi = (doi or "").strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    return doi


def normalize_arxiv_id(arxiv_id: str) -> str:
    arxiv_id = (arxiv_id or "").strip()
    arxiv_id = arxiv_id.rsplit("/", 1)[-1]
    return re.sub(r"v\d+$", "", arxiv_id, flags=re.IGNORECASE).lower()


# 配置日志（方便查看抓取过程）
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


class PaperFetcher:
    """论文抓取编排器 — 委托给各专门模块"""

    def __init__(self, config_path: str = "config.yaml"):
        """初始化：读取你的自定义yaml配置"""
        self.config = self._load_config(config_path)
        self._validate_config()
        self.arxiv_client = arxiv.Client()
        self.ss_api_key = (
            self.config.get("sources", {}).get("semantic_scholar", {}).get("api_key", "")
            or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "")
        ).strip()
        self._source_health = []  # 数据源健康报告
        self._raw_by_source: Dict[str, List[Dict]] = {}

    def set_date_window(self, start_date: str = "", end_date: str = ""):
        """Apply a date window to sources that support month/range fetching."""
        if not start_date and not end_date:
            return
        for source_name in (
            "arxiv", "crossref", "openalex", "semantic_scholar",
            "wanfang", "cqvip", "sciencedirect", "webofscience",
        ):
            sources = self.config.setdefault("sources", {})
            source = sources.setdefault(source_name, {})
            if start_date:
                source["start_date"] = start_date
            if end_date:
                source["end_date"] = end_date

    def _validate_config(self):
        """校验 config.yaml 关键字段是否存在"""
        sources = self.config.get("sources")
        if not sources or not isinstance(sources, dict):
            logger.warning("config.yaml 缺少 sources 配置，将不会抓取任何数据源")
            return

        for source_name in [
            "arxiv", "semantic_scholar", "google_scholar", "cnki",
            "wanfang", "cqvip", "crossref", "openalex",
            "sciencedirect", "webofscience",
        ]:
            src = sources.get(source_name)
            if src and not isinstance(src, dict):
                logger.warning(f"config.yaml sources.{source_name} 格式错误（期望字典）")

        categories = self.config.get("categories")
        if not categories or not isinstance(categories, dict):
            logger.warning("config.yaml 缺少 categories 配置，论文分类将无法工作")

    def _load_config(self, config_path: str) -> Dict:
        """加载你的yaml配置，确保结构匹配"""
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"配置文件不存在：{config_path}，请确认文件路径正确")

        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)
            logger.info(f"成功加载你的配置文件：{config_path}")
            return config
        except Exception as e:
            raise ValueError(f"配置文件解析失败：{e}")

    # ═══════════════════════════════════════════════════════════
    #  数据源抓取委托
    # ═══════════════════════════════════════════════════════════

    def fetch_arxiv_papers(self) -> List[Dict]:
        """从 ArXiv 抓取论文"""
        from daily_paper.sources.arxiv_fetcher import fetch_arxiv_papers as _fetch
        return _fetch(self.config, ss_api_key=self.ss_api_key, arxiv_client=self.arxiv_client)

    def fetch_crossref_papers(self) -> List[Dict]:
        """Crossref 数据源抓取（正式发表论文）"""
        from daily_paper.sources.crossref_fetcher import fetch_crossref_papers as _fetch
        return _fetch(self.config)

    def fetch_openalex_papers(self) -> List[Dict]:
        """OpenAlex 数据源抓取（开放学术图谱）"""
        from daily_paper.sources.openalex_fetcher import fetch_openalex_papers as _fetch
        return _fetch(self.config)

    def fetch_semantic_scholar_papers(self) -> List[Dict]:
        """用 Semantic Scholar 语义搜索替代关键词匹配"""
        from daily_paper.sources.semantic_scholar import fetch_semantic_scholar_papers as _fetch
        return _fetch(self.config, ss_api_key=self.ss_api_key)

    def fetch_google_scholar_papers(self) -> List[Dict]:
        """Google Scholar 数据源抓取"""
        from daily_paper.sources.google_scholar import fetch_google_scholar_papers as _fetch
        return _fetch(self.config)

    def fetch_cnki_papers(self) -> List[Dict]:
        """CNKI 数据源抓取"""
        from daily_paper.sources.cnki import fetch_cnki_papers as _fetch
        return _fetch(self.config)

    def fetch_wanfang_papers(self) -> List[Dict]:
        """Wanfang data source."""
        from daily_paper.sources.wanfang import fetch_wanfang_papers as _fetch
        return _fetch(self.config)

    def fetch_cqvip_papers(self) -> List[Dict]:
        """CQVIP data source."""
        from daily_paper.sources.cqvip import fetch_cqvip_papers as _fetch
        return _fetch(self.config)

    def fetch_sciencedirect_papers(self) -> List[Dict]:
        """ScienceDirect (Elsevier) 数据源 — 需学校网络 + 浏览器"""
        from daily_paper.sources.sciencedirect import fetch_sciencedirect_papers as _fetch
        return _fetch(self.config)

    def fetch_webofscience_papers(self) -> List[Dict]:
        """Web of Science / SCI 数据源 — 需学校网络浏览器或 Clarivate API key"""
        from daily_paper.sources.webofscience import fetch_webofscience_papers as _fetch
        return _fetch(self.config)

    # ═══════════════════════════════════════════════════════════
    #  主编排
    # ═══════════════════════════════════════════════════════════

    @staticmethod
    def _emit_ci_warning(title: str, message: str) -> None:
        clean_msg = " ".join(str(message).split())
        logger.warning("%s: %s", title, clean_msg)
        if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("GITHUB_STEP_SUMMARY"):
            print(f"::warning title={title}::{clean_msg}", flush=True)

    @staticmethod
    def _format_openalex_quota_line(stage_label: str) -> str:
        rl = get_openalex_rate_limit_summary()
        if rl["start_remaining"] is not None or rl["end_remaining"] is not None:
            lim_part = f" / {rl['limit']}" if rl["limit"] is not None else ""
            rem_text = f"{rl['start_remaining']} -> {rl['end_remaining']}{lim_part}"
        else:
            rem_text = "N/A"
        breaker_text = f"是 ({rl['trip_reason']})" if rl["tripped"] else "否"
        return (
            f"OpenAlex 额度（{stage_label}）: 鉴权={rl['auth_mode']} | "
            f"请求={rl['requests_made']} 次（熔断跳过 {rl['skipped_calls']} 次）| "
            f"X-RateLimit-Remaining: {rem_text} | "
            f"累计消耗={rl['credits_used']} credits (${rl['cost_usd']:.4f}) | "
            f"熔断={breaker_text}"
        )

    @staticmethod
    def _format_s2_status_line(stage_label: str) -> str:
        rl = get_s2_rate_limit_summary()
        rep = get_last_s2_report()
        breaker_text = f"是 ({rl['trip_reason']})" if rl["tripped"] else "否"
        mode_part = f"模式={rep['mode']} ({rep['queries_succeeded']}/{rep['queries_total']} 查询成功) | " if rep["queries_total"] else ""
        return (
            f"Semantic Scholar 状态（{stage_label}）: 鉴权={rl['auth_mode']} | {mode_part}"
            f"请求={rl['requests_made']} 次（200:{rl['status_200']} / 429:{rl['status_429']} / 403:{rl['status_403']} / 熔断跳过:{rl['skipped_calls']}）| "
            f"熔断={breaker_text}"
        )

    @staticmethod
    def _exclusivity_keys(paper: Dict) -> set:
        from daily_paper.merge import identity_keys
        keys = set(identity_keys(paper))
        raw_id = str(paper.get("id") or "").strip().lower()
        if raw_id:
            keys.add(f"id:{raw_id}")
        return keys

    def _refresh_exclusivity_metrics(self, historical_data: Dict[str, List[Dict]] | None = None) -> None:
        """在合并前（避免 source_rank 改写归属）按源计算三列独有贡献：独有候选 / 独有相关 / 独有新增。"""
        if not self._source_health:
            return
        dedup_by_source: Dict[str, List[tuple]] = {}
        for src_name, raw_list in self._raw_by_source.items():
            seen_local: set = set()
            items = []
            for p in raw_list or []:
                ks = self._exclusivity_keys(p)
                if not ks or (ks & seen_local):
                    continue
                seen_local.update(ks)
                items.append((p, ks))
            dedup_by_source[src_name] = items

        all_hist_records = [rec for rows in (historical_data or {}).values() for rec in rows] if historical_data is not None else []
        all_hist_keys = {k for rec in all_hist_records for k in self._exclusivity_keys(rec)} if historical_data is not None else set()

        for row in self._source_health:
            src_name = row["source"]
            other_keys = {
                k
                for other_src, items in dedup_by_source.items()
                if other_src != src_name
                for _, ks in items
                for k in ks
            }
            excl_raw = 0
            excl_rel = 0
            excl_new = 0
            for p, ks in dedup_by_source.get(src_name, []):
                if ks & other_keys:
                    continue
                excl_raw += 1
                if is_relevant_paper(p):
                    excl_rel += 1
                    if historical_data is not None:
                        is_known = bool(ks & all_hist_keys)
                        if not is_known and p.get("source") == "webofscience":
                            is_known = any(wos_preprint_replacement_reason(h, p) for h in all_hist_records)
                        if not is_known:
                            excl_new += 1
            row["exclusive_raw"] = excl_raw
            row["exclusive_relevant"] = excl_rel
            row["exclusive_new"] = excl_new if historical_data is not None else None

    def _dispatch_sources(self):
        """从所有已启用的数据源抓取论文，返回原始论文列表"""
        import time

        reset_openalex_rate_limit_state()
        reset_s2_rate_limit_state()
        reset_domain_rate_limiters()
        reset_last_openalex_report()
        reset_last_s2_report()
        self._raw_by_source = {}

        source_steps = [
            ("ArXiv", self.fetch_arxiv_papers),
            ("Crossref", self.fetch_crossref_papers),
            ("OpenAlex", self.fetch_openalex_papers),
            ("Semantic Scholar", self.fetch_semantic_scholar_papers),
            ("Google Scholar", self.fetch_google_scholar_papers),
            ("ScienceDirect", self.fetch_sciencedirect_papers),
            ("Web of Science", self.fetch_webofscience_papers),
            ("Wanfang", self.fetch_wanfang_papers),
            ("CQVIP", self.fetch_cqvip_papers),
            ("CNKI", self.fetch_cnki_papers),
        ]
        self._source_health = []
        papers = []
        for name, fetch_fn in source_steps:
            key = name.lower().replace(" ", "_")
            key = {"web_of_science": "webofscience"}.get(key, key)
            if not self.config.get("sources", {}).get(key, {}).get("enabled", False):
                continue
            t0 = time.monotonic()
            try:
                fetched = fetch_fn()
                status = "skipped" if isinstance(fetched, SourceSkipped) else ("ok" if fetched else "empty")
                error = ""
            except PartialSourceError as e:
                logger.warning(f"{name} 部分完成 (partial): {e}")
                fetched = e.papers
                status = "partial"
                error = str(e)[:160]
            except Exception as e:
                logger.warning(f"{name} 抓取失败: {e}")
                fetched = []
                status = "error"
                error = str(e)[:160]
            elapsed = round(time.monotonic() - t0, 1)
            logger.info(f"{name}: {len(fetched)} 篇 ({elapsed}s)")
            self._raw_by_source[name] = list(fetched)
            self._source_health.append({
                "source": name,
                "status": status,
                "count": len(fetched),
                "exclusive_raw": 0,
                "exclusive_relevant": 0,
                "exclusive_new": None,
                "elapsed_s": elapsed,
                "error": error,
            })
            papers.extend(fetched)

        data_dir = self.config.get("output", {}).get("data_dir", "data")
        hist_for_excl = load_monthly_data(data_dir) if os.path.isdir(data_dir) else None
        self._refresh_exclusivity_metrics(hist_for_excl)

        s2_rl = get_s2_rate_limit_summary()
        s2_rep = get_last_s2_report()
        if s2_rl.get("auth_failed"):
            self._emit_ci_warning(
                "Semantic Scholar API Key Invalid",
                f"SEMANTIC_SCHOLAR_API_KEY 无效或被拒绝 ({s2_rl['trip_reason']})，已直接熔断 S2 请求（未退回无 Key 共享池），请检查或更新密钥",
            )
        elif s2_rep.get("degraded"):
            self._emit_ci_warning(
                "Semantic Scholar Partial or Rate-Limited",
                f"mode={s2_rep['mode']} succeeded={s2_rep['queries_succeeded']}/{s2_rep['queries_total']} "
                f"skipped={s2_rep['queries_skipped']} reason={s2_rep['error']} auth={s2_rl['auth_mode']}",
            )
        if s2_rep.get("zero_hit_queries"):
            self._emit_ci_warning(
                "Semantic Scholar Bulk Query Zero Hits",
                f"{len(s2_rep['zero_hit_queries'])} 条 bulk_query 在当前时间窗命中数为 0（首条: {s2_rep['zero_hit_queries'][0][:90]}）",
            )

        oa_report = get_last_openalex_report()
        oa_rl = get_openalex_rate_limit_summary()
        if oa_rl.get("auth_failed"):
            self._emit_ci_warning(
                "OpenAlex API Key Invalid",
                f"OPENALEX_API_KEY 无效或已过期 ({oa_rl['trip_reason']})，已立即熔断后续 OpenAlex 请求，请检查或更新密钥",
            )
        elif oa_report["degraded"]:
            skipped_summary = ", ".join(
                f"{p['channel']}={p['status']} (ran {p['queries_ran']}/{p['queries_total']}, skipped {p['queries_skipped']})"
                for p in oa_report["passes"]
                if p["status"] in ("partial", "skipped", "error")
            )
            self._emit_ci_warning(
                "OpenAlex Partial or Skipped Channels",
                f"{skipped_summary} | auth={oa_rl['auth_mode']} remaining={oa_rl['start_remaining']}->{oa_rl['end_remaining']}",
            )

        failed = [h["source"] for h in self._source_health if h["status"] == "error"]
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                print(
                    "### 采集来源状态（含合并前独有贡献）\n\n"
                    "| 来源 | 状态 | 候选篇数 | 独有候选 | 独有相关 | 独有新增 | 耗时(s) |\n"
                    "|---|---|---:|---:|---:|---:|---:|",
                    file=summary,
                )
                for row in self._source_health:
                    excl_new_txt = "-" if row.get("exclusive_new") is None else str(row["exclusive_new"])
                    print(
                        f"| {row['source']} | {row['status']} | {row['count']} | "
                        f"{row.get('exclusive_raw', 0)} | {row.get('exclusive_relevant', 0)} | "
                        f"{excl_new_txt} | {row['elapsed_s']:.1f} |",
                        file=summary,
                    )
                if s2_rl["requests_made"] or s2_rl["skipped_calls"] or s2_rep["queries_total"]:
                    print(f"\n- {self._format_s2_status_line('抓取阶段')}", file=summary)
                if oa_report["passes"]:
                    print(
                        "\n#### OpenAlex 子通道与额度状态\n\n"
                        "| 子通道 | 模式 | 状态 | 拉取去重 | 筛选保留 | 已执行/总查询 | 跳过查询 | 说明 |\n"
                        "|---|---|---|---:|---:|---:|---:|---|",
                        file=summary,
                    )
                    for ch in oa_report["passes"]:
                        note = (ch["error"] or "-").replace("|", "/").replace("\n", " ")[:120]
                        raw_cnt = ch.get("raw_fetched", ch["added"])
                        ret_cnt = ch.get("retained", ch["added"])
                        print(
                            f"| {ch['channel']} | {ch['mode']} | {ch['status']} | {raw_cnt} | {ret_cnt} | "
                            f"{ch['queries_ran']}/{ch['queries_total']} | {ch['queries_skipped']} | {note} |",
                            file=summary,
                        )
                    print(f"\n- {self._format_openalex_quota_line('抓取阶段')}", file=summary)
        if failed:
            message = "采集失败的来源：" + "、".join(failed)
            self._emit_ci_warning("Source Fetch Failed", message)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                    print(message, file=summary)
            if all(h["status"] in ("error", "skipped") for h in self._source_health) and not papers:
                raise RuntimeError(message)
        return papers

    def _print_health_report(self):
        """打印数据源健康报告摘要"""
        if not self._source_health:
            return
        ok_count = sum(1 for h in self._source_health if h["status"] == "ok")
        partial_count = sum(1 for h in self._source_health if h["status"] == "partial")
        err_count = sum(1 for h in self._source_health if h["status"] == "error")
        total_fetched = sum(h["count"] for h in self._source_health)
        total_time = sum(h["elapsed_s"] for h in self._source_health)

        logger.info("=" * 60)
        logger.info("Provider Health Report")
        logger.info("=" * 60)
        for h in self._source_health:
            excl_new_txt = "-" if h.get("exclusive_new") is None else str(h["exclusive_new"])
            line = (
                f"  {h['source']:<20s} {h['status']:<7s} {h['count']:>4d} 篇 "
                f"(独有:{h.get('exclusive_raw', 0):>3d}/相关:{h.get('exclusive_relevant', 0):>3d}/新增:{excl_new_txt:>3s}) "
                f"{h['elapsed_s']:>6.1f}s"
            )
            if h["error"]:
                line += f"  ⚠ {h['error']}"
            logger.info(line)
        s2_rl = get_s2_rate_limit_summary()
        s2_rep = get_last_s2_report()
        if s2_rl["requests_made"] or s2_rl["skipped_calls"] or s2_rep["queries_total"]:
            logger.info("  " + self._format_s2_status_line("本轮总计"))
        oa_report = get_last_openalex_report()
        if oa_report["passes"]:
            for ch in oa_report["passes"]:
                raw_cnt = ch.get("raw_fetched", ch["added"])
                ret_cnt = ch.get("retained", ch["added"])
                ch_line = (
                    f"    ↳ {ch['channel']:<16s} {ch['status']:<7s} raw={raw_cnt:<3d} kept={ret_cnt:<3d} "
                    f"ran={ch['queries_ran']}/{ch['queries_total']} skipped={ch['queries_skipped']}"
                )
                if ch["error"]:
                    ch_line += f" ({ch['error'][:80]})"
                logger.info(ch_line)
            logger.info("  " + self._format_openalex_quota_line("本轮总计"))
        logger.info("-" * 60)
        logger.info(
            f"  合计: {ok_count} 正常 / {partial_count} 部分 / {err_count} 失败 / {total_fetched} 篇 / {total_time:.1f}s"
        )
        logger.info("=" * 60)

    def save_papers(self):
        self.save_collected_papers(self.collect_papers())
        self._print_health_report()

    def collect_papers(self):
        """抓取、初步去重并补全候选，暂不修改月度数据。"""
        papers = self._dispatch_sources()
        relevant_papers = [p for p in papers if is_relevant_paper(p)]
        record_and_strip_openalex_channels(relevant_papers, papers)

        _finalize = lambda p: _finalize_paper(p, self.config)
        papers = _merge_paper_list(relevant_papers, finalize_fn=_finalize)
        logger.info(f"抓取结果合并去重后: {len(papers)} 篇")

        # 级联补全元数据（Crossref → OpenAlex → Semantic Scholar → publisher meta）
        oa_before_enrich = get_openalex_rate_limit_summary()
        s2_before_enrich = get_s2_rate_limit_summary()
        cascade_enrich_papers(papers, self.config)
        oa_after_enrich = get_openalex_rate_limit_summary()
        s2_after_enrich = get_s2_rate_limit_summary()
        if (
            oa_after_enrich["requests_made"] > oa_before_enrich["requests_made"]
            or oa_after_enrich["skipped_calls"] > oa_before_enrich["skipped_calls"]
        ):
            quota_line = self._format_openalex_quota_line("抓取+级联补全合计")
            logger.info(quota_line)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                    print(f"- {quota_line}", file=summary)
        if (
            s2_after_enrich["requests_made"] > s2_before_enrich["requests_made"]
            or s2_after_enrich["skipped_calls"] > s2_before_enrich["skipped_calls"]
        ):
            s2_line = self._format_s2_status_line("抓取+级联补全合计")
            logger.info(s2_line)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                    print(f"- {s2_line}", file=summary)

        # 重新 merge（级联补全可能新增 DOI/arXiv ID）
        return _merge_paper_list(papers, finalize_fn=_finalize)

    def save_collected_papers(self, papers: List[Dict]):
        """将候选合并到当前月度数据，保留跨月去重与归一化。"""
        for p in papers:
            if isinstance(p, dict):
                p.pop("_openalex_channel", None)
        data_dir = self.config.get("output", {}).get("data_dir", "data")
        os.makedirs(data_dir, exist_ok=True)
        _finalize = lambda p: _finalize_paper(p, self.config)

        # 记录新论文所涉及月份（含上月，处理跨月延迟收录）
        affected_months = set(split_papers_by_month(papers))
        # 扩展：每月的上月也加入（跨月收录场景）
        expanded = set(affected_months)
        for m in affected_months:
            if re.fullmatch(r"\d{4}-\d{2}", m):
                year, month_num = int(m[:4]), int(m[5:])
                if month_num == 1:
                    expanded.add(f"{year-1}-12")
                else:
                    expanded.add(f"{year}-{month_num-1:02d}")
        affected_months.update(m for m in expanded if os.path.isfile(os.path.join(data_dir, f"{m}.json")))

        # WOS 正式版可能在多年后才补充收录；其 arXiv 预印本往往位于完全不同的
        # 月份文件。先在全库定位高置信版本匹配，才能在同一事务中删除旧预印本桶。
        wos_candidates = [paper for paper in papers if paper.get("source") == "webofscience"]
        from daily_paper.merge import identity_keys
        historical_data = load_monthly_data(data_dir)
        identifiers = {k for p in papers for k in identity_keys(p) if not k.startswith("title:")}
        affected_months.update(
            month for month, records in historical_data.items()
            if any(identifiers.intersection(identity_keys(record)) for record in records)
        )
        if wos_candidates:
            replacement_months = {
                month
                for month, historical_papers in historical_data.items()
                if any(
                    wos_preprint_replacement_reason(historical, candidate)
                    for historical in historical_papers
                    for candidate in wos_candidates
                )
            }
            if replacement_months:
                affected_months.update(replacement_months)
                logger.info(
                    "WOS 正式版匹配到 %d 个含 arXiv 预印本的历史月份: %s",
                    len(replacement_months),
                    ", ".join(sorted(replacement_months)),
                )

        # 与历史数据合并（仅加载受影响月份，处理去重），并为首次发现的新论文写入 first_seen
        beijing_tz = timezone(timedelta(hours=8))
        today_bj = datetime.now(beijing_tz).strftime("%Y-%m-%d")
        all_hist_records = [rec for rows in historical_data.values() for rec in rows]
        all_hist_keys = {k for rec in all_hist_records for k in identity_keys(rec)}
        new_in_this_run = 0
        for cand in papers:
            cand_keys = identity_keys(cand)
            is_known = any(k in all_hist_keys for k in cand_keys)
            if not is_known and cand.get("source") == "webofscience":
                is_known = any(wos_preprint_replacement_reason(h, cand) for h in all_hist_records)
            if not is_known:
                if not cand.get("first_seen"):
                    cand["first_seen"] = today_bj
                new_in_this_run += 1

        existing_papers = [p for month, rows in historical_data.items() if month in affected_months for p in rows]
        papers = _merge_paper_list(existing_papers + papers, finalize_fn=_finalize)
        logger.info(f"Merged with existing monthly data: {len(papers)} papers (newly ingested: {new_in_this_run})")
        logger.info(f"增量写入: 需重写 {len(affected_months)} 个月份文件")

        latest_run_path = os.path.join(data_dir, "latest_run.json")
        try:
            with open(latest_run_path, "w", encoding="utf-8") as rf:
                json.dump(
                    {
                        "date": today_bj,
                        "new_count": new_in_this_run,
                        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    },
                    rf,
                    ensure_ascii=False,
                    indent=2,
                )
        except OSError as exc:
            logger.warning("写入 latest_run.json 失败: %s", exc)

        if not papers:
            logger.warning("未抓取到任何相关论文，且没有可整理的历史数据！")
            return

        write_classification_report(papers, data_dir)

        # 历史数据归一化（委托 normalizer.py）
        ensure_early_access(papers)
        normalize_dates(papers)

        # PDF 全文补全（机会性增强，需本地浏览器 + 学校网络）
        if self.config.get("pdf_enrich", {}).get("enabled", False):
            from daily_paper.pdf_enrich import enrich_pdfs
            enrich_pdfs(papers, self.config)
        else:
            logger.debug("PDF 补全未启用 (pdf_enrich.enabled=false)")

        # 按月拆分 → 增量写入 JSON → 生成索引（委托 store.py）
        month_papers = split_papers_by_month(papers)
        save_monthly_data(month_papers, data_dir, docs_dir="", only_months=affected_months)
        build_month_index(data_dir)


def _month_window(month: str):
    if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
        raise ValueError("--month must use YYYY-MM format")
    year, month_num = [int(part) for part in month.split("-")]
    last_day = calendar.monthrange(year, month_num)[1]
    return f"{year:04d}-{month_num:02d}-01", f"{year:04d}-{month_num:02d}-{last_day:02d}"


def main():
    """主函数：一键抓取+分类+保存+同步"""
    parser = argparse.ArgumentParser(description="Fetch DailyPaper records from configured sources.")
    parser.add_argument("--month", help="Fetch a single month, e.g. 2026-01.")
    parser.add_argument("--start-date", help="Inclusive start date, YYYY-MM-DD.")
    parser.add_argument("--end-date", help="Inclusive end date, YYYY-MM-DD.")
    staged = parser.add_mutually_exclusive_group()
    staged.add_argument("--collect-output", type=Path, help="Collect candidates into this JSON file without writing monthly data.")
    staged.add_argument("--apply-input", type=Path, help="Merge candidates from this JSON file without fetching again.")
    args = parser.parse_args()

    try:
        fetcher = PaperFetcher()
        if args.month:
            start_date, end_date = _month_window(args.month)
            fetcher.set_date_window(start_date, end_date)
            logger.info(f"按月抓取窗口: {start_date} 到 {end_date}")
        elif args.start_date or args.end_date:
            fetcher.set_date_window(args.start_date or "", args.end_date or "")
            logger.info(f"按日期抓取窗口: {args.start_date or 'open'} 到 {args.end_date or 'open'}")
        if args.collect_output:
            papers = fetcher.collect_papers()
            args.collect_output.write_text(json.dumps(papers, ensure_ascii=False), encoding="utf-8")
            fetcher._print_health_report()
            logger.info("Collected %d candidates into %s", len(papers), args.collect_output)
        elif args.apply_input:
            papers = json.loads(args.apply_input.read_text(encoding="utf-8"))
            if not isinstance(papers, list) or not all(isinstance(paper, dict) for paper in papers):
                raise ValueError("Staged candidates must be a JSON array of paper objects")
            fetcher.save_collected_papers(papers)
        else:
            fetcher.save_papers()
            logger.info("\n✅ 全部完成！直接打开 docs/index.html 即可查看结果")
    except Exception as e:
        logger.error(f"运行失败：{e}", exc_info=True)
        raise SystemExit(1) from e

if __name__ == "__main__":
    main()
