"""DailyPaper 主入口：抓取、分类、存储论文

职责：编排各专门模块（classifier / enrich / merger / normalizer / store），
保持向后兼容的公共 API（normalize_title, is_relevant_paper, PaperFetcher 等）。
"""

import os
import re
import copy
import calendar
import hashlib
import json
import logging
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from daily_paper.http import (
    PartialSourceError,
    SourceSkipped,
    get_openalex_rate_limit_summary,
    get_s2_rate_limit_summary,
    reset_domain_rate_limiters,
    reset_openalex_rate_limit_state,
    reset_s2_rate_limit_state,
)
from daily_paper.sources.crossref_fetcher import (
    get_last_crossref_report,
    reset_last_crossref_report,
)
from daily_paper.sources.openalex_fetcher import (
    get_last_openalex_report,
    record_and_strip_openalex_channels,
    reset_last_openalex_report,
)
from daily_paper.sources.semantic_scholar import (
    get_last_s2_report,
    reset_last_s2_report,
    retry_failed_semantic_scholar_queries,
)
from daily_paper.sources.openreview_fetcher import (
    get_last_openreview_report,
    reset_last_openreview_report,
)
from daily_paper.sources.journal_sites import (
    get_last_journal_sites_report,
    reset_last_journal_sites_report,
)

import yaml
import arxiv

# 从 daily_paper 包导入核心模块
from daily_paper.text import normalize_title  # noqa: F401 — 向后兼容再导出
from daily_paper.classify import (
    classify_paper,
    compute_classifier_version,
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
from daily_paper.enrich import (
    ENRICH_PROVIDER_ORDER,
    MAX_ENRICH_ATTEMPTS,
    cascade_enrich_papers,
    inherit_missing_from_historical,
    is_enrichment_due,
    paper_needs_enrichment_work,
)
from daily_paper.merge import (
    PreprintMatchIndex,
    _direct_identity_match,
    formal_preprint_replacement_reason,
    identity_keys,
    is_formal_published_record,
    merge_paper_list as _merge_paper_list,
    wos_preprint_replacement_reason,
)
from daily_paper.normalizer import (
    finalize_paper as _finalize_paper,
    normalize_dates,
    ensure_early_access,
)
from daily_paper.health_monitor import (
    count_active_backoff_queue,
    record_and_check_pipeline_health,
)
from daily_paper.storage import (
    archive_write_lock,
    build_month_index,
    commit_monthly_buckets_transactional,
    load_monthly_data,
    read_stored_classifier_version,
    recover_pending_migration,
    save_monthly_data,
    split_papers_by_month,
    write_json_if_changed,
)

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


STAGED_ENVELOPE_SCHEMA = "dailypaper.staged_candidates.v1"


def _beijing_today() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


_SOURCE_SPECS = (
    ("ArXiv", "arxiv", "fetch_arxiv_papers"),
    ("Crossref", "crossref", "fetch_crossref_papers"),
    ("OpenAlex", "openalex", "fetch_openalex_papers"),
    ("Semantic Scholar", "semantic_scholar", "fetch_semantic_scholar_papers"),
    ("OpenReview", "openreview", "fetch_openreview_papers"),
    ("Official Chinese Journals", "official_chinese_journals", "fetch_official_chinese_journals_papers"),
    ("Google Scholar", "google_scholar", "fetch_google_scholar_papers"),
    ("ScienceDirect", "sciencedirect", "fetch_sciencedirect_papers"),
    ("Web of Science", "webofscience", "fetch_webofscience_papers"),
    ("Wanfang", "wanfang", "fetch_wanfang_papers"),
    ("CQVIP", "cqvip", "fetch_cqvip_papers"),
    ("CNKI", "cnki", "fetch_cnki_papers"),
)


def _enabled_source_names(config: Optional[Dict]) -> List[str]:
    sources_cfg = (config or {}).get("sources") or {}
    return [
        display_name
        for display_name, cfg_key, _method_name in _SOURCE_SPECS
        if isinstance(sources_cfg.get(cfg_key), dict) and sources_cfg[cfg_key].get("enabled", False)
    ]


def _source_succeeded(row: Dict) -> bool:
    """A real query with zero hits is valid. A skipped or unexecuted source is not."""
    return (
        isinstance(row, dict)
        and bool(str(row.get("source") or "").strip())
        and row.get("status") in ("ok", "empty", "partial")
        and all(
            isinstance(row[k], int) and not isinstance(row[k], bool) and row[k] > 0
            for k in ("queries_planned", "queries_succeeded") if k in row
        )
    )


def _check_source_outcome(rows: List[Dict], mode: str) -> None:
    failed = [row["source"] for row in rows if row["status"] == "error"]
    if failed and all(row["status"] in ("error", "skipped") for row in rows):
        raise RuntimeError("采集失败的来源：" + "、".join(failed))
    if mode != "daily" and not any(_source_succeeded(row) for row in rows):
        raise RuntimeError(f"{mode} 没有实际成功执行的来源，请检查指定来源和日期范围")


def _compute_papers_digest(papers: List[Dict]) -> str:
    canonical = json.dumps(papers, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_staged_payload(
    papers: List[Dict],
    *,
    run_mode: str,
    collected_date_bj: str,
    source_health: Optional[List[Dict]] = None,
    config: Optional[Dict] = None,
    accounting: Optional[Dict[str, int]] = None,
) -> Dict[str, object]:
    """构造 --collect-output 与 --apply-input 共用的带来源身份、分账计数与数据摘要回执信封。"""
    health_rows = [dict(r) for r in (source_health or []) if isinstance(r, dict)]
    raw_sum = sum(int(r.get("count") or 0) for r in health_rows if not isinstance(r.get("count"), bool))
    acc = accounting if isinstance(accounting, dict) else {}
    src_raw_cnt = int(acc.get("source_raw_count", raw_sum))
    src_cand_cnt = int(acc.get("source_candidate_count", min(len(papers), src_raw_cnt) if not acc else acc.get("source_candidate_count", 0)))
    hist_maint_cnt = int(acc.get("historical_maintenance_count", 0))
    return {
        "schema": STAGED_ENVELOPE_SCHEMA,
        "meta": {
            "run_mode": str(run_mode or "").strip().lower(),
            "collected_date_bj": str(collected_date_bj or "").strip(),
            "collected_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "paper_count": len(papers),
            "papers_sha256": _compute_papers_digest(papers),
            "source_raw_count": src_raw_cnt,
            "source_candidate_count": src_cand_cnt,
            "historical_maintenance_count": hist_maint_cnt,
            "enabled_sources": _enabled_source_names(config),
            "source_health": health_rows,
        },
        "papers": papers,
    }


def verify_staged_payload_integrity(raw_staged: object) -> Tuple[List[Dict], Optional[Dict], bool]:
    """独立校验暂存文件格式与内容完整性（适用于 daily/subset/backfill 全模式；摘要或篇数不符立即抛 ValueError）。"""
    if isinstance(raw_staged, list):
        if not all(isinstance(paper, dict) for paper in raw_staged):
            raise ValueError("Staged candidates must be a JSON array of paper objects")
        return raw_staged, None, False

    if not isinstance(raw_staged, dict) or not isinstance(raw_staged.get("papers"), list):
        raise ValueError("Staged candidates must be a JSON array of paper objects or staged envelope")

    papers = raw_staged["papers"]
    if not all(isinstance(paper, dict) for paper in papers):
        raise ValueError("Staged candidates must contain paper objects")

    meta = raw_staged.get("meta")
    has_envelope_schema = raw_staged.get("schema") == STAGED_ENVELOPE_SCHEMA
    has_integrity_claims = isinstance(meta, dict) and ("paper_count" in meta or "papers_sha256" in meta)
    if has_envelope_schema or has_integrity_claims:
        if not isinstance(meta, dict):
            raise ValueError("Staged envelope missing valid meta dictionary")
        declared_count = meta.get("paper_count")
        declared_digest = meta.get("papers_sha256")
        if isinstance(declared_count, bool) or not isinstance(declared_count, int) or declared_count != len(papers):
            raise ValueError(
                f"Staged payload integrity check failed: paper_count mismatch (meta={declared_count!r}, actual={len(papers)})"
            )
        actual_digest = _compute_papers_digest(papers)
        if not isinstance(declared_digest, str) or declared_digest != actual_digest:
            raise ValueError("Staged payload integrity check failed: papers_sha256 mismatch")

    return papers, meta if isinstance(meta, dict) else None, has_envelope_schema


def validate_staged_daily_receipt(
    raw_staged: object,
    *,
    today_bj: str,
    config: Optional[Dict],
    effective_cli_mode: str,
) -> Tuple[bool, List[Dict], List[Dict], str]:
    """先验证内容完整性（不符必抛出），再判定该批次能否签收当日 daily 完成日期。"""
    papers, meta, has_envelope_schema = verify_staged_payload_integrity(raw_staged)
    if meta is None:
        return False, papers, [], "bare_array_without_receipt"
    if not has_envelope_schema:
        return False, papers, [], "invalid_or_missing_schema"

    staged_health_raw = meta.get("source_health")
    valid_struct_health = [
        dict(r)
        for r in (staged_health_raw if isinstance(staged_health_raw, list) else [])
        if isinstance(r, dict) and str(r.get("source") or "").strip()
    ]

    if effective_cli_mode != "daily":
        return False, papers, valid_struct_health, f"non_daily_cli_mode:{effective_cli_mode}"
    if str(meta.get("run_mode") or "").strip().lower() != "daily":
        return False, papers, valid_struct_health, f"non_daily_meta_mode:{meta.get('run_mode')!r}"
    if str(meta.get("collected_date_bj") or "").strip() != today_bj:
        return False, papers, valid_struct_health, f"stale_or_mismatched_date:{meta.get('collected_date_bj')!r}"

    enabled_sources = set(_enabled_source_names(config))
    if not enabled_sources:
        return False, papers, valid_struct_health, "no_enabled_sources"
    if not isinstance(staged_health_raw, list) or not staged_health_raw:
        return False, papers, valid_struct_health, "empty_source_health"

    allowed_statuses = {"ok", "empty", "partial", "error", "skipped"}
    seen_sources: set = set()
    healthy_or_empty = 0
    total_reported_count = 0
    for row in staged_health_raw:
        if not isinstance(row, dict):
            return False, papers, valid_struct_health, "invalid_health_entry_type"
        src = str(row.get("source") or "").strip()
        if not src:
            return False, papers, valid_struct_health, "missing_source_name"
        if src not in enabled_sources:
            return False, papers, valid_struct_health, f"unknown_or_disabled_source:{src}"
        if src in seen_sources:
            return False, papers, valid_struct_health, f"duplicate_source:{src}"
        seen_sources.add(src)

        status = str(row.get("status") or "").strip()
        if status not in allowed_statuses:
            return False, papers, valid_struct_health, f"invalid_status:{status}"

        cnt = row.get("count")
        if isinstance(cnt, bool) or not isinstance(cnt, int) or cnt < 0:
            return False, papers, valid_struct_health, f"invalid_count:{cnt!r}"
        if status == "empty" and cnt != 0:
            return False, papers, valid_struct_health, f"empty_status_nonzero_count:{src}"
        if status == "ok" and cnt <= 0:
            return False, papers, valid_struct_health, f"ok_status_zero_count:{src}"

        qp = row.get("queries_planned")
        qs = row.get("queries_succeeded")
        if qp is not None:
            if isinstance(qp, bool) or not isinstance(qp, int) or qp < 0:
                return False, papers, valid_struct_health, f"invalid_queries_planned:{src}"
            if status in ("ok", "empty", "partial") and qp == 0:
                return False, papers, valid_struct_health, f"zero_queries_planned:{src}"
        if qs is not None:
            if isinstance(qs, bool) or not isinstance(qs, int) or qs < 0:
                return False, papers, valid_struct_health, f"invalid_queries_succeeded:{src}"
            if status in ("ok", "empty", "partial") and qs == 0:
                return False, papers, valid_struct_health, f"zero_queries_succeeded:{src}"

        if status in ("ok", "empty", "partial"):
            healthy_or_empty += 1
        total_reported_count += cnt

    if seen_sources != enabled_sources:
        missing = sorted(enabled_sources - seen_sources)
        return False, papers, valid_struct_health, f"missing_enabled_sources:{','.join(missing)}"
    if healthy_or_empty == 0:
        return False, papers, valid_struct_health, "no_healthy_or_empty_source"

    # 分账验证：来源抓回数 / 进入补全的来源候选数 / 历史维护数 / 最终输出条数
    src_raw_decl = meta.get("source_raw_count", total_reported_count)
    src_cand_decl = meta.get("source_candidate_count", total_reported_count)
    hist_maint_decl = meta.get("historical_maintenance_count", 0)
    for fname, fval in (
        ("source_raw_count", src_raw_decl),
        ("source_candidate_count", src_cand_decl),
        ("historical_maintenance_count", hist_maint_decl),
    ):
        if isinstance(fval, bool) or not isinstance(fval, int) or fval < 0:
            return False, papers, valid_struct_health, f"invalid_accounting:{fname}"

    if src_raw_decl != total_reported_count:
        return False, papers, valid_struct_health, "source_raw_count_mismatch"
    if src_cand_decl > total_reported_count:
        return False, papers, valid_struct_health, "source_candidate_exceeds_raw"
    if len(papers) > (src_cand_decl + hist_maint_decl) or len(papers) > (total_reported_count + hist_maint_decl):
        return False, papers, valid_struct_health, "final_count_exceeds_accounting_budget"

    return True, papers, [dict(r) for r in staged_health_raw], "ok"


class PaperFetcher:
    """论文抓取编排器 — 委托给各专门模块"""

    def __init__(self, config_path: str = "config.yaml"):
        """初始化：读取你的自定义yaml配置"""
        self.config = self._load_config(config_path)
        self._validate_config()
        from daily_paper.sources.arxiv_fetcher import build_arxiv_client
        self.arxiv_client = build_arxiv_client()
        self.ss_api_key = (
            self.config.get("sources", {}).get("semantic_scholar", {}).get("api_key", "")
            or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "")
        ).strip()
        self._source_health = []  # 数据源健康报告
        self._raw_by_source: Dict[str, List[Dict]] = {}
        self._cached_historical_data: tuple | None = None
        self._last_run_stats: Dict[str, int] = {}
        self._is_subset_run = False
        self._is_historical_backfill = False
        self.run_mode = "daily"

    def set_run_mode(self, mode: str) -> None:
        normalized = str(mode or "").strip().lower()
        if normalized not in {"daily", "backfill", "subset"}:
            raise ValueError(f"无效的运行模式: {mode!r}（仅允许 daily / backfill / subset）")
        if normalized == "daily" and (
            getattr(self, "_is_historical_backfill", False) or getattr(self, "_is_subset_run", False)
        ):
            raise ValueError("--run-mode daily 不能与 --month / --start-date / --end-date / --only-sources 混用")
        self.run_mode = normalized
        if normalized == "backfill":
            self._is_historical_backfill = True
        elif normalized == "subset":
            self._is_subset_run = True

    def _effective_run_mode(self) -> str:
        mode = getattr(self, "run_mode", "daily")
        if mode in {"backfill", "subset"}:
            return mode
        if getattr(self, "_is_historical_backfill", False):
            return "backfill"
        if getattr(self, "_is_subset_run", False):
            return "subset"
        return "daily"

    def _get_historical_data(self, data_dir: str) -> Dict[str, List[Dict]]:
        cached = getattr(self, "_cached_historical_data", None)
        if cached is not None and cached[0] == data_dir and cached[1] is not None:
            return cached[1]
        loaded = load_monthly_data(data_dir) if os.path.isdir(data_dir) else {}
        self._cached_historical_data = (data_dir, loaded)
        return loaded

    def set_date_window(self, start_date: str = "", end_date: str = ""):
        """Apply a date window to sources that support month/range fetching."""
        if not start_date and not end_date:
            return
        self._is_historical_backfill = True
        if getattr(self, "run_mode", "daily") == "daily":
            self.run_mode = "backfill"
        for source_name in (
            "arxiv", "crossref", "openalex", "semantic_scholar", "openreview",
            "official_chinese_journals", "wanfang", "cqvip", "sciencedirect", "webofscience",
        ):
            sources = self.config.setdefault("sources", {})
            source = sources.setdefault(source_name, {})
            if start_date:
                source["start_date"] = start_date
            if end_date:
                source["end_date"] = end_date

    def set_only_sources(self, only_sources_csv: str) -> None:
        """Restrict execution to a comma-separated subset of sources (supports ``openalex_issn`` fast mode)."""
        tokens = {tok.strip().lower() for tok in (only_sources_csv or "").split(",") if tok.strip()}
        if not tokens:
            raise ValueError("--only-sources 至少需要一个有效的数据源名称")
        sources = self.config.setdefault("sources", {})
        known_sources = {
            k.lower() for k, v in sources.items() if isinstance(v, dict)
        } | {
            "arxiv", "crossref", "openalex", "openalex_issn", "semantic_scholar",
            "openreview", "official_chinese_journals", "google_scholar",
            "sciencedirect", "webofscience", "wanfang", "cqvip", "cnki",
        }
        unknown_tokens = sorted(tokens - known_sources)
        if unknown_tokens:
            raise ValueError(
                f"未知的 --only-sources 数据源: {', '.join(unknown_tokens)}（可选: {', '.join(sorted(known_sources))}）"
            )
        self._is_subset_run = True
        if getattr(self, "run_mode", "daily") == "daily":
            self.run_mode = "subset"
        use_oa_issn_only = "openalex_issn" in tokens and "openalex" not in tokens
        allowed = set(tokens)
        if use_oa_issn_only:
            allowed.add("openalex")
        for key, src_cfg in list(sources.items()):
            if isinstance(src_cfg, dict):
                src_cfg["enabled"] = key.lower() in allowed
        if use_oa_issn_only and isinstance(sources.get("openalex"), dict):
            sources["openalex"]["issn_only_mode"] = True

    def _validate_config(self):
        """校验 config.yaml 关键字段是否存在"""
        sources = self.config.get("sources")
        if not sources or not isinstance(sources, dict):
            logger.warning("config.yaml 缺少 sources 配置，将不会抓取任何数据源")
            return

        for source_name in [
            "arxiv", "semantic_scholar", "openreview", "official_chinese_journals",
            "google_scholar", "cnki", "wanfang", "cqvip", "crossref", "openalex",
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

    def fetch_openreview_papers(self) -> List[Dict]:
        """从 OpenReview 官方 API v2 抓取 AI 顶会/TMLR 流体与神经算子论文"""
        from daily_paper.sources.openreview_fetcher import fetch_openreview_papers as _fetch
        return _fetch(self.config)

    def fetch_official_chinese_journals_papers(self) -> List[Dict]:
        """从国内核心力学/航空/工程期刊官网抓取公开当期目录、摘要与 OA PDF 链接"""
        from daily_paper.sources.journal_sites import fetch_official_journal_papers as _fetch
        return _fetch(self.config)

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
        preprint_index = PreprintMatchIndex(historical_data) if historical_data is not None else None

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
                        if not is_known and preprint_index is not None and is_formal_published_record(p):
                            is_known = bool(preprint_index.find_matches(p))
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
        reset_last_crossref_report()
        reset_last_openalex_report()
        reset_last_s2_report()
        reset_last_openreview_report()
        reset_last_journal_sites_report()
        self._raw_by_source = {}

        self._source_health = []
        papers = []
        for name, key, method_name in _SOURCE_SPECS:
            if not self.config.get("sources", {}).get(key, {}).get("enabled", False):
                continue
            fetch_fn = getattr(self, method_name)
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
            health_row = {
                "source": name,
                "status": status,
                "count": len(fetched),
                "exclusive_raw": 0,
                "exclusive_relevant": 0,
                "exclusive_new": None,
                "elapsed_s": elapsed,
                "error": error,
            }
            if name == "Crossref":
                cr_rep = get_last_crossref_report()
                health_row["queries_planned"] = int(cr_rep.get("queries_planned") or 0)
                health_row["queries_succeeded"] = int(cr_rep.get("queries_succeeded") or 0)
            elif name == "OpenAlex":
                oa_rep = get_last_openalex_report()
                oa_passes = oa_rep.get("passes") or []
                health_row["queries_planned"] = sum(int(p.get("queries_total") or 0) for p in oa_passes)
                health_row["queries_succeeded"] = sum(int(p.get("queries_succeeded") or 0) for p in oa_passes)
            elif name == "Semantic Scholar":
                s2_rep_cur = get_last_s2_report()
                health_row["queries_planned"] = int(s2_rep_cur.get("queries_total") or 0)
                health_row["queries_succeeded"] = int(s2_rep_cur.get("queries_succeeded") or 0)
            elif name == "OpenReview":
                or_rep = get_last_openreview_report()
                health_row["queries_planned"] = int(or_rep.get("queries_planned") or 0)
                health_row["queries_succeeded"] = int(or_rep.get("queries_succeeded") or 0)
            elif name == "Official Chinese Journals":
                cn_rep = get_last_journal_sites_report()
                health_row["queries_planned"] = int(cn_rep.get("journals_planned") or 0)
                health_row["queries_succeeded"] = int(cn_rep.get("journals_succeeded") or 0)
            self._source_health.append(health_row)
            papers.extend(fetched)

        data_dir = self.config.get("output", {}).get("data_dir", "data")
        hist_for_excl = load_monthly_data(data_dir) if os.path.isdir(data_dir) else None
        self._cached_historical_data = (data_dir, hist_for_excl)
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
        # Give a retryable S2 outage its normal deferred pass even in a single-source job.
        if not s2_rep.get("pending_queries") or s2_rl.get("auth_failed"):
            _check_source_outcome(self._source_health, self._effective_run_mode())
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
        import time

        t_run0 = time.monotonic()
        # Freeze the business date before network I/O. UTC timestamps below
        # still reflect when each operation actually completed.
        run_day = _beijing_today()
        papers = self.collect_papers(run_day=run_day)
        self.save_collected_papers(papers, run_day=run_day)
        total_elapsed = round(time.monotonic() - t_run0, 1)
        self._print_health_report()
        if self._effective_run_mode() == "daily" and not any(
            row.get("status") != "skipped" for row in self._source_health
        ):
            logger.warning("本轮无来源实际执行，保留之前的日更健康记录")
            return
        self._record_rolling_health_and_alerts(total_elapsed, run_day=run_day)

    def _record_rolling_health_and_alerts(self, total_elapsed_s: float, *, run_day: Optional[str] = None) -> None:
        """持久化最近 14 天运行健康指标，并在超阈值时自动发出 ::warning:: 告警。"""
        data_dir = self.config.get("output", {}).get("data_dir", "data")
        if not os.path.isdir(data_dir):
            return
        today_bj = run_day or _beijing_today()
        s2_rep = get_last_s2_report()
        oa_rl = get_openalex_rate_limit_summary()
        run_st = getattr(self, "_last_run_stats", None) or {}
        excl_new_map = {
            row["source"]: int(row.get("exclusive_new") or 0)
            for row in (self._source_health or [])
            if row.get("exclusive_new") is not None
        }
        failed_enabled_sources = [
            str(row.get("source") or "").strip()
            for row in (self._source_health or [])
            if row.get("status") in ("error", "failed") and int(row.get("count") or 0) == 0 and row.get("source")
        ]
        backoff_q = count_active_backoff_queue(data_dir)
        effective_mode = self._effective_run_mode()
        entry = {
            "date": today_bj,
            "run_mode": effective_mode,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "elapsed_seconds": float(total_elapsed_s),
            "s2_queries_succeeded": int(s2_rep.get("queries_succeeded") or 0),
            "s2_queries_total": int(s2_rep.get("queries_total") or 0),
            "s2_deferred_recovered": int(s2_rep.get("deferred_retry_succeeded") or 0),
            "openalex_credits_used": int(oa_rl.get("credits_used") or 0),
            "backoff_queue_size": int(backoff_q),
            "backoff_skipped_in_run": int(run_st.get("backoff_skipped") or 0),
            "backoff_due_total": int(run_st.get("backoff_due_total") or 0),
            "backoff_untried_total": int(run_st.get("backoff_untried_total") or 0),
            "backoff_requeued": int(run_st.get("backoff_requeued") or 0),
            "backoff_selected_due": int(run_st.get("backoff_selected_due") or 0),
            "backoff_selected_untried": int(run_st.get("backoff_selected_untried") or 0),
            "backoff_attempted": int(run_st.get("backoff_attempted") or 0),
            "backoff_succeeded": int(run_st.get("backoff_succeeded") or 0),
            "backoff_not_due_skipped": int(run_st.get("backoff_not_due_skipped") or 0),
            "backoff_exhausted_skipped": int(run_st.get("backoff_exhausted_skipped") or 0),
            "backoff_oldest_wait_days": int(run_st.get("backoff_oldest_wait_days") or 0),
            "new_count": int(run_st.get("new_in_this_run") or 0),
            "exclusive_new_by_source": excl_new_map,
            "failed_enabled_sources": failed_enabled_sources,
        }
        payload, alerts = record_and_check_pipeline_health(data_dir, entry, self.config)
        hist_len = len(payload.get("history") or [])
        mode_note = "" if effective_mode == "daily" else f" [aux:{effective_mode}, 不覆盖日更历史]"
        health_line = (
            f"14天巡检快照 ({hist_len}d){mode_note}: 总耗时={total_elapsed_s:.1f}s | "
            f"S2完成={entry['s2_queries_succeeded']}/{entry['s2_queries_total']} | "
            f"OpenAlex={entry['openalex_credits_used']} credits | "
            f"活跃退避队列={backoff_q} 篇 | 告警={len(alerts)} 项"
        )
        logger.info(health_line)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                print(f"- {health_line}", file=summary)
        for title, msg in alerts:
            self._emit_ci_warning(title, msg)

    @staticmethod
    def _align_candidates_with_history(
        candidates: List[Dict],
        hist_by_key: Dict[str, List[Dict]],
        today_bj: str,
        preprint_index: Optional[PreprintMatchIndex] = None,
    ) -> Dict[str, int]:
        already_complete = 0
        backoff_skipped = 0
        new_to_enrich = 0
        due_retry = 0
        due_new_doi = 0

        for cand in candidates:
            matched_hist = None
            seen_hids = set()
            for k in identity_keys(cand):
                for h in hist_by_key.get(k, ()):
                    if id(h) in seen_hids:
                        continue
                    seen_hids.add(id(h))
                    if _direct_identity_match(h, cand, allow_primary_id=True) or formal_preprint_replacement_reason(h, cand):
                        matched_hist = h
                        break
                if matched_hist is not None:
                    break
            if matched_hist is None and preprint_index is not None and is_formal_published_record(cand):
                pm = preprint_index.find_matches(cand)
                if pm:
                    matched_hist = pm[0][1]

            if matched_hist is not None:
                newly_gained_doi = inherit_missing_from_historical(cand, matched_hist)
                if not paper_needs_enrichment_work(cand):
                    already_complete += 1
                    cand["_skip_enrichment"] = True
                elif is_enrichment_due(cand, today_bj, newly_gained_doi=newly_gained_doi):
                    if newly_gained_doi:
                        due_new_doi += 1
                    else:
                        due_retry += 1
                else:
                    backoff_skipped += 1
                    cand["_skip_enrichment"] = True
            else:
                if not paper_needs_enrichment_work(cand):
                    already_complete += 1
                    cand["_skip_enrichment"] = True
                else:
                    new_to_enrich += 1

        return {
            "already_complete": already_complete,
            "backoff_skipped": backoff_skipped,
            "new_to_enrich": new_to_enrich,
            "due_retry": due_retry,
            "due_new_doi": due_new_doi,
        }

    @staticmethod
    def select_due_historical_backoff_papers(
        historical_data: Dict[str, List[Dict]],
        current_candidates: List[Dict],
        today_bj: str,
        batch_limit: int = 40,
        untried_quota: int = 15,
    ) -> Tuple[List[Dict], Dict[str, int]]:
        """Sample due retry records AND previously untried incomplete historical records within daily budget."""
        stats = {
            "due_total": 0,
            "untried_total": 0,
            "selected": 0,
            "selected_due": 0,
            "selected_untried": 0,
            "oldest_wait_days": 0,
            "not_due_skipped": 0,
            "exhausted_skipped": 0,
        }
        if not historical_data or batch_limit <= 0:
            return [], stats

        try:
            today_dt = datetime.strptime(today_bj, "%Y-%m-%d").date()
        except ValueError:
            today_dt = datetime.now(timezone(timedelta(hours=8))).date()

        current_ids = {
            str(c.get("id") or "").strip()
            for c in current_candidates
            if str(c.get("id") or "").strip()
        }
        current_strong_keys = {
            k
            for c in current_candidates
            for k in identity_keys(c)
            if not k.startswith("title:")
        }

        due_pool: List[Tuple[str, int, str, Dict]] = []
        untried_pool: List[Tuple[int, int, str, Dict]] = []
        seen_rec_ids = set()
        for rows in historical_data.values():
            for rec in rows:
                if not isinstance(rec, dict):
                    continue
                rid = str(rec.get("id") or "").strip()
                if rid and (rid in current_ids or rid in seen_rec_ids):
                    continue
                rec_keys = identity_keys(rec)
                if any(k in current_strong_keys for k in rec_keys if not k.startswith("title:")):
                    continue
                if not paper_needs_enrichment_work(rec):
                    continue
                attempts = int(rec.get("enrich_attempts") or 0)
                if attempts >= MAX_ENRICH_ATTEMPTS:
                    stats["exhausted_skipped"] += 1
                    continue
                if attempts == 0:
                    if rid:
                        seen_rec_ids.add(rid)
                    has_id = 0 if (rec.get("doi") or rec.get("arxiv_id")) else 1
                    pub_digits = re.sub(r"\D", "", str(rec.get("published") or ""))[:8]
                    pub_score = -int(pub_digits) if pub_digits else 0
                    untried_pool.append((has_id, pub_score, rid, rec))
                    continue
                if not is_enrichment_due(rec, today_bj):
                    stats["not_due_skipped"] += 1
                    continue
                if rid:
                    seen_rec_ids.add(rid)
                last_str = str(rec.get("enrich_last_attempt") or "").strip()
                wait_days = 0
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_str):
                    try:
                        last_dt = datetime.strptime(last_str, "%Y-%m-%d").date()
                        wait_days = max(0, (today_dt - last_dt).days)
                    except ValueError:
                        wait_days = 0
                if wait_days > stats["oldest_wait_days"]:
                    stats["oldest_wait_days"] = wait_days
                sort_last = last_str if re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_str) else "0000-00-00"
                due_pool.append((sort_last, -wait_days, rid, rec))

        stats["due_total"] = len(due_pool)
        stats["untried_total"] = len(untried_pool)
        due_pool.sort(key=lambda item: (item[0], item[1], item[2]))
        untried_pool.sort(key=lambda item: (item[0], item[1], item[2]))

        capped_untried = min(max(0, untried_quota), len(untried_pool), batch_limit)
        due_take = min(len(due_pool), batch_limit - capped_untried)
        rem = batch_limit - due_take - capped_untried
        if rem > 0 and len(untried_pool) > capped_untried:
            extra_u = min(rem, len(untried_pool) - capped_untried)
            capped_untried += extra_u
            rem -= extra_u
        if rem > 0 and len(due_pool) > due_take:
            due_take += min(rem, len(due_pool) - due_take)

        chosen_due = [copy.deepcopy(item[3]) for item in due_pool[:due_take]]
        chosen_untried = [copy.deepcopy(item[3]) for item in untried_pool[:capped_untried]]
        chosen = chosen_due + chosen_untried
        stats["selected_due"] = len(chosen_due)
        stats["selected_untried"] = len(chosen_untried)
        stats["selected"] = len(chosen)
        return chosen, stats

    def collect_papers(self, *, run_day: Optional[str] = None):
        """抓取、初步去重、对齐历史库并按退避规则批量补全候选，暂不修改月度数据。"""
        import time

        today_bj = run_day or _beijing_today()
        papers = self._dispatch_sources()
        relevant_papers = [p for p in papers if is_relevant_paper(p)]
        record_and_strip_openalex_channels(relevant_papers, papers)

        _finalize = lambda p: _finalize_paper(p, self.config)
        papers = _merge_paper_list(relevant_papers, finalize_fn=_finalize)
        logger.info(f"抓取结果合并去重后: {len(papers)} 篇")

        # Step B: 在级联补全前先与历史库对齐，回填缺失字段，并按 1->3->7->30 天（上限 5 次）退避跳过已尝试残缺记录
        data_dir = self.config.get("output", {}).get("data_dir", "data")
        historical_data = self._get_historical_data(data_dir)
        hist_by_key: Dict[str, List[Dict]] = {}
        for rows in historical_data.values():
            for rec in rows:
                for k in identity_keys(rec):
                    hist_by_key.setdefault(k, []).append(rec)

        from typing import Optional  # local guard if needed
        preprint_index = PreprintMatchIndex(historical_data)

        triage = self._align_candidates_with_history(
            papers,
            hist_by_key,
            today_bj,
            preprint_index=preprint_index,
        )
        already_complete = triage["already_complete"]
        backoff_skipped = triage["backoff_skipped"]
        new_to_enrich = triage["new_to_enrich"]
        due_retry = triage["due_retry"]
        due_new_doi = triage["due_new_doi"]
        if not hasattr(self, "_last_run_stats") or self._last_run_stats is None:
            self._last_run_stats = {}
        self._last_run_stats["backoff_skipped"] = backoff_skipped

        hist_due_batch: List[Dict] = []
        hist_due_stats = {
            "due_total": 0,
            "untried_total": 0,
            "selected": 0,
            "selected_due": 0,
            "selected_untried": 0,
            "oldest_wait_days": 0,
            "not_due_skipped": 0,
            "exhausted_skipped": 0,
        }
        is_regular_daily = self._effective_run_mode() == "daily"
        if is_regular_daily and historical_data:
            enr_cfg = self.config.get("enrichment") or {}
            hist_batch_limit = int(enr_cfg.get("historical_backoff_batch_limit", 40))
            untried_quota = int(enr_cfg.get("historical_untried_batch_quota", 15))
            hist_due_batch, hist_due_stats = self.select_due_historical_backoff_papers(
                historical_data,
                papers,
                today_bj,
                batch_limit=hist_batch_limit,
                untried_quota=untried_quota,
            )
        self._last_run_stats["backoff_due_total"] = hist_due_stats.get("due_total", 0)
        self._last_run_stats["backoff_untried_total"] = hist_due_stats.get("untried_total", 0)
        self._last_run_stats["backoff_requeued"] = hist_due_stats.get("selected", 0)
        self._last_run_stats["backoff_selected_due"] = hist_due_stats.get("selected_due", 0)
        self._last_run_stats["backoff_selected_untried"] = hist_due_stats.get("selected_untried", 0)
        self._last_run_stats["backoff_not_due_skipped"] = hist_due_stats.get("not_due_skipped", 0)
        self._last_run_stats["backoff_exhausted_skipped"] = hist_due_stats.get("exhausted_skipped", 0)
        self._last_run_stats["backoff_oldest_wait_days"] = hist_due_stats.get("oldest_wait_days", 0)
        hist_before_snapshots = {id(hp): copy.deepcopy(hp) for hp in hist_due_batch}

        # Step C: 按源批量级联补全 + 5 分钟总墙钟上限
        oa_before_enrich = get_openalex_rate_limit_summary()
        s2_before_enrich = get_s2_rate_limit_summary()
        t_enr0 = time.monotonic()
        enrich_Pool = papers + hist_due_batch
        enrich_stats = cascade_enrich_papers(enrich_Pool, self.config, today_str=today_bj) or {}
        enr_elapsed = round(time.monotonic() - t_enr0, 1)

        for p in enrich_Pool:
            if isinstance(p, dict):
                p.pop("_skip_enrichment", None)

        touched_hist_backoff: List[Dict] = []
        hist_attempted_cnt = 0
        hist_succeeded_cnt = 0
        for hp in hist_due_batch:
            before_hp = hist_before_snapshots.get(id(hp)) or {}
            if hp != before_hp:
                touched_hist_backoff.append(hp)
            if (
                int(hp.get("enrich_attempts") or 0) > int(before_hp.get("enrich_attempts") or 0)
                or (
                    not paper_needs_enrichment_work(hp)
                    and paper_needs_enrichment_work(before_hp)
                )
            ):
                hist_attempted_cnt += 1
            if (
                (not paper_needs_enrichment_work(hp) and paper_needs_enrichment_work(before_hp))
                or (not str(before_hp.get("abstract") or "").strip() and bool(str(hp.get("abstract") or "").strip()))
            ):
                hist_succeeded_cnt += 1

        self._last_run_stats["backoff_attempted"] = hist_attempted_cnt
        self._last_run_stats["backoff_succeeded"] = hist_succeeded_cnt

        if touched_hist_backoff:
            papers.extend(touched_hist_backoff)

        hist_requeued_cnt = hist_due_stats.get("selected", 0)
        due_retry_total = due_retry + hist_requeued_cnt
        sent_to_enrich = new_to_enrich + due_retry_total + due_new_doi
        hist_backoff_note = (
            f" / 历史抽样:{hist_requeued_cnt} [到期:{hist_due_stats.get('selected_due', 0)}/{hist_due_stats.get('due_total', 0)}, "
            f"零尝试首补:{hist_due_stats.get('selected_untried', 0)}/{hist_due_stats.get('untried_total', 0)}, "
            f"实测:{hist_attempted_cnt}, 命中:{hist_succeeded_cnt}, 最老等待:{hist_due_stats.get('oldest_wait_days', 0)}d]"
            if hist_requeued_cnt > 0
            else ""
        )
        triage_line = (
            f"级联补全调度: 候选={len(papers) - len(touched_hist_backoff)} 篇 | 已完整跳过={already_complete} 篇 | "
            f"退避跳过={backoff_skipped} 篇 | 送入补全={sent_to_enrich} 篇"
            f"（新论文:{new_to_enrich} / 到期重试:{due_retry}{hist_backoff_note} / 新获DOI:{due_new_doi}）| "
            f"实际发请求={enrich_stats.get('attempted', 0)} 篇"
            f"（熔断零请求:{enrich_stats.get('breaker_skipped', 0)} / "
            f"超时留待下轮:{enrich_stats.get('deadline_skipped', 0)} / "
            f"补全更新:{enrich_stats.get('enriched_updated', 0)}）| "
            f"耗时={enr_elapsed:.1f}s"
        )
        logger.info(triage_line)

        prov_map = enrich_stats.get("providers") or {}
        cr_rl = enrich_stats.get("crossref_rate_limit") or {}
        if cr_rl.get("headers_seen"):
            cr_rl_line = (
                f"Crossref 响应头自适应限速: X-Rate-Limit={cr_rl.get('limit')}/{cr_rl.get('interval_s')}s -> "
                f"并发={cr_rl.get('recommended_concurrency')}, 最小间隔={cr_rl.get('effective_spacing_s')}s"
            )
            logger.info(cr_rl_line)
        else:
            cr_rl_line = ""

        if prov_map:
            active_parts = [
                f"{name}(覆盖:{st['candidates']},请求:{st['requests']},命中:{st['hits']},{st['elapsed_s']:.1f}s)"
                for name in ENRICH_PROVIDER_ORDER
                if (st := prov_map.get(name)) and (st.get("candidates") or st.get("requests"))
            ]
            if active_parts:
                logger.info("级联补全分项: " + " | ".join(active_parts))

        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                print(f"- {triage_line}", file=summary)
                if cr_rl_line:
                    print(f"- {cr_rl_line}", file=summary)
                if prov_map:
                    print(
                        "\n#### 级联补全分项统计\n\n"
                        "| 补全阶段/源 | 覆盖篇数 | 实际请求数 | 命中补丁篇数 | 耗时(s) |\n"
                        "|---|---:|---:|---:|---:|",
                        file=summary,
                    )
                    for name in ENRICH_PROVIDER_ORDER:
                        st = prov_map.get(name) or {}
                        print(
                            f"| {name} | {st.get('candidates', 0)} | {st.get('requests', 0)} | "
                            f"{st.get('hits', 0)} | {float(st.get('elapsed_s', 0.0)):.1f} |",
                            file=summary,
                        )
                    print("", file=summary)

        # Step C: Semantic Scholar 熔断后延后补抓重试（补全阶段结束后尝试恢复未跑检索式，仍 429 则立即放弃）
        s2_rep_before_retry = get_last_s2_report()
        s2_rl_before_retry = get_s2_rate_limit_summary()
        s2_enabled = self.config.get("sources", {}).get("semantic_scholar", {}).get("enabled", False)
        if (
            s2_enabled
            and s2_rep_before_retry.get("pending_queries")
            and not s2_rl_before_retry.get("auth_failed")
        ):
            pending_cnt = len(s2_rep_before_retry["pending_queries"])
            t_s2r0 = time.monotonic()
            recovered_s2 = retry_failed_semantic_scholar_queries(self.config, ss_api_key=self.ss_api_key)
            s2r_elapsed = round(time.monotonic() - t_s2r0, 1)
            s2_rep_after = get_last_s2_report()
            rec_q_ok = s2_rep_after.get("deferred_retry_succeeded", 0)

            rel_s2: List[Dict] = []
            if recovered_s2 or rec_q_ok > 0:
                self._raw_by_source.setdefault("Semantic Scholar", []).extend(recovered_s2)
                for row in self._source_health:
                    if row.get("source") == "Semantic Scholar":
                        row["count"] = len(self._raw_by_source["Semantic Scholar"])
                        row["queries_succeeded"] = s2_rep_after["queries_succeeded"]
                        row["elapsed_s"] = round(float(row.get("elapsed_s", 0.0)) + s2r_elapsed, 1)
                        if not s2_rep_after.get("degraded"):
                            row["status"] = "ok" if row["count"] else "empty"
                            row["error"] = ""
                        elif row["queries_succeeded"] > 0 or row["count"] > 0:
                            row["status"] = "partial"
                            row["error"] = s2_rep_after.get("error", "")
                self._refresh_exclusivity_metrics(historical_data)

            if recovered_s2:
                rel_s2 = [p for p in recovered_s2 if is_relevant_paper(p)]
                if rel_s2:
                    rel_s2 = _merge_paper_list(rel_s2, finalize_fn=_finalize)
                    self._align_candidates_with_history(
                        rel_s2,
                        hist_by_key,
                        today_bj,
                        preprint_index=preprint_index,
                    )
                    cascade_enrich_papers(
                        rel_s2,
                        self.config,
                        today_str=today_bj,
                        wall_clock_limit_seconds=60.0,
                    )
                    for rp in rel_s2:
                        if isinstance(rp, dict):
                            rp.pop("_skip_enrichment", None)
                    papers.extend(rel_s2)

            s2_retry_line = (
                f"Semantic Scholar 延后重试: 待补跑 {pending_cnt} 条 -> 恢复成功 {rec_q_ok} 条 | "
                f"补抓原始 {len(recovered_s2)} 篇（相关候选 {len(rel_s2)} 篇）| 耗时={s2r_elapsed:.1f}s"
            )
            logger.info(s2_retry_line)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                    print(f"- {s2_retry_line}", file=summary)

        if self._source_health:
            _check_source_outcome(self._source_health, self._effective_run_mode())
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

        # 重新 merge（级联补全或延后重试可能新增 DOI/arXiv ID 与候选），并分别记账来源候选 / 历史维护 / 最终输出
        hist_maint_cnt = len(touched_hist_backoff)
        src_cand_cnt = max(0, len(papers) - hist_maint_cnt)
        final_papers = _merge_paper_list(papers, finalize_fn=_finalize)
        src_raw_cnt = sum(
            int(r.get("count") or 0)
            for r in (getattr(self, "_source_health", None) or [])
            if isinstance(r, dict) and not isinstance(r.get("count"), bool)
        )
        self._last_collect_accounting = {
            "source_raw_count": src_raw_cnt,
            "source_candidate_count": src_cand_cnt,
            "historical_maintenance_count": hist_maint_cnt,
            "final_output_count": len(final_papers),
        }
        return final_papers

    def _update_latest_run_file(
        self,
        data_dir: str,
        today_bj: str,
        current_ver: str,
        *,
        has_incoming: bool = True,
        allow_daily_marker: bool = True,
    ) -> None:
        """按显式运行模式更新 latest_run.json（严禁回填/子集/无回执空暂存误刷日更日期，I/O 失败必须抛出）。"""
        latest_run_path = os.path.join(data_dir, "latest_run.json")
        enabled_sources_cnt = sum(
            1 for v in (self.config.get("sources") or {}).values() if isinstance(v, dict) and v.get("enabled")
        )
        source_health = list(getattr(self, "_source_health", None) or [])
        healthy_or_empty_cnt = sum(_source_succeeded(row) for row in source_health)
        effective_mode = self._effective_run_mode()

        if effective_mode == "daily":
            if not allow_daily_marker:
                logger.warning("本次提交缺少当日本轮抓取来源回执，不创建或推进 latest_run.json 日更日期")
                return
            if enabled_sources_cnt <= 0 and not source_health:
                return
            if not has_incoming and not source_health:
                logger.warning("空候选输入且无任何来源执行回执，不推进 latest_run.json 日更日期")
                return
            if source_health and healthy_or_empty_cnt == 0:
                logger.warning("所有数据来源均失败，不推进 latest_run.json 日更日期")
                return
        elif enabled_sources_cnt <= 0 and not source_health and not os.path.isfile(latest_run_path):
            return

        now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        prev_lr: Dict = {}
        if os.path.isfile(latest_run_path):
            with open(latest_run_path, "r", encoding="utf-8") as rf:
                loaded_lr = json.load(rf)
                if isinstance(loaded_lr, dict):
                    prev_lr = loaded_lr

        raw_prev_daily = str(prev_lr.get("last_daily_date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_prev_daily):
            cand_date = str(prev_lr.get("date") or "").strip()
            if (
                re.fullmatch(r"\d{4}-\d{2}-\d{2}", cand_date)
                and prev_lr.get("run_mode") not in ("backfill", "subset")
            ):
                raw_prev_daily = cand_date
            else:
                raw_prev_daily = ""

        if effective_mode != "daily":
            lr_payload: Dict[str, object] = {
                "date": raw_prev_daily,
                "last_daily_date": raw_prev_daily,
                "updated_at": prev_lr.get("updated_at") or "",
                "classifier_version": current_ver,
                "run_mode": effective_mode,
                "last_aux_run_at": now_utc_str,
                "last_aux_mode": effective_mode,
            }
        else:
            new_daily_date = max(today_bj, raw_prev_daily) if raw_prev_daily else today_bj
            lr_payload = {
                "date": new_daily_date,
                "last_daily_date": new_daily_date,
                "updated_at": now_utc_str,
                "classifier_version": current_ver,
                "run_mode": "daily",
            }
            if prev_lr.get("last_aux_run_at"):
                lr_payload["last_aux_run_at"] = prev_lr["last_aux_run_at"]
            if prev_lr.get("last_aux_mode"):
                lr_payload["last_aux_mode"] = prev_lr["last_aux_mode"]

        write_json_if_changed(latest_run_path, lr_payload)

    def save_collected_papers(self, papers: List[Dict], *, allow_daily_marker: bool = True, run_day: Optional[str] = None):
        """在排他归档锁内合并候选到当前月度数据（杜绝并发快照覆盖与假完成标记）。"""
        import time

        t_save0 = time.monotonic()
        today_bj = run_day or _beijing_today()
        has_incoming = bool(papers)
        for p in papers:
            if isinstance(p, dict):
                p.pop("_openalex_channel", None)
                p.pop("_skip_enrichment", None)
        data_dir = self.config.get("output", {}).get("data_dir", "data")
        os.makedirs(data_dir, exist_ok=True)
        _finalize = lambda p: _finalize_paper(p, self.config)

        # 先完成日期规范化再计算受影响分桶，彻底杜绝规范化后分桶漂移（如 YYYY-MM → YYYY-MM-01 或 unknown 保留）导致漏写
        normalize_dates(papers)

        with archive_write_lock(data_dir):
            # 进入排他锁后优先恢复任何未完成的前次事务日志，再丢弃缓存并读取最新磁盘归档
            recover_pending_migration(data_dir)
            self._cached_historical_data = None
            historical_data = self._get_historical_data(data_dir)
            self._cached_historical_data = None

            affected_months = set(split_papers_by_month(papers))
            expanded = set(affected_months)
            for m in affected_months:
                if re.fullmatch(r"\d{4}-\d{2}", m):
                    year, month_num = int(m[:4]), int(m[5:])
                    if month_num == 1:
                        expanded.add(f"{year-1}-12")
                    else:
                        expanded.add(f"{year}-{month_num-1:02d}")
            affected_months.update(m for m in expanded if os.path.isfile(os.path.join(data_dir, f"{m}.json")))

            # 检测分类规则版本（classifier_version）：若版本变化则自动全库增量重算标签，版本不变则跳过未变化历史记录重算
            current_ver = compute_classifier_version(self.config)
            stored_ver = read_stored_classifier_version(data_dir)
            reclassified_hist = 0
            if historical_data and stored_ver != current_ver:
                logger.info(
                    "检测到分类规则版本变化 (%s -> %s)，执行历史库标签增量同步...",
                    stored_ver or "unversioned",
                    current_ver,
                )
                for month, rows in historical_data.items():
                    month_changed = False
                    for rec in rows:
                        old_tags = list(rec.get("tags") or [])
                        old_domain = rec.get("primary_domain", "")
                        old_score = copy.deepcopy(rec.get("classification_score"))
                        new_tags = classify_paper(rec, self.config)
                        new_domain = new_tags[-1] if new_tags else ""
                        new_score = rec.get("classification_score")
                        if new_tags != old_tags or old_domain != new_domain or new_score != old_score:
                            rec["tags"] = new_tags
                            rec["primary_domain"] = new_domain
                            month_changed = True
                            reclassified_hist += 1
                    if month_changed:
                        affected_months.add(month)
                logger.info("历史库标签同步完成: 更新 %d 篇论文", reclassified_hist)

            # 跨源跨月预印本 → 正式出版版自动合并
            formal_candidates = [paper for paper in papers if is_formal_published_record(paper)]
            preprint_index = PreprintMatchIndex(historical_data)
            if formal_candidates:
                replacement_months = set()
                matched_preprints_cnt = 0
                for candidate in formal_candidates:
                    matches = preprint_index.find_matches(candidate)
                    if matches:
                        matched_preprints_cnt += 1
                        for m_pre, _, _ in matches:
                            replacement_months.add(m_pre)
                if replacement_months:
                    affected_months.update(replacement_months)
                    logger.info(
                        "跨月正式版匹配到 %d 篇历史预印本（涉及 %d 个历史月份: %s），将自动合并并写入 previous_ids",
                        matched_preprints_cnt,
                        len(replacement_months),
                        ", ".join(sorted(replacement_months)),
                    )

            # 与历史数据合并（仅加载受影响月份，处理去重），并为首次发现的新论文写入 first_seen
            hist_by_key: Dict[str, List[Dict]] = {}
            original_month = {}
            for month, rows in historical_data.items():
                for rec in rows:
                    original_month[id(rec)] = month
                    for k in identity_keys(rec):
                        hist_by_key.setdefault(k, []).append(rec)
            new_in_this_run = 0
            for cand in papers:
                cand_keys = identity_keys(cand)
                matched_hist = [
                    h
                    for k in cand_keys
                    for h in hist_by_key.get(k, ())
                    if _direct_identity_match(h, cand, allow_primary_id=True) or formal_preprint_replacement_reason(h, cand)
                ]
                pid = str(cand.get("id") or "").strip()
                if pid and any(h not in matched_hist for h in hist_by_key.get(f"id:{pid}", ())):
                    raise RuntimeError(f"主 ID {pid} 与历史论文信息冲突，拒绝覆盖或写入重复主键")
                if is_formal_published_record(cand):
                    seen_hist_ptrs = {id(h) for h in matched_hist}
                    for _, pre_rec, _ in preprint_index.find_matches(cand):
                        if id(pre_rec) not in seen_hist_ptrs:
                            seen_hist_ptrs.add(id(pre_rec))
                            matched_hist.append(pre_rec)
                if matched_hist:
                    # A record counted as a refetch must also participate in the
                    # write, even when its original month is far from the new one.
                    affected_months.update(original_month[id(h)] for h in matched_hist)
                    hist_seen_dates = sorted(
                        d for h in matched_hist
                        for d in (h.get("first_seen"),)
                        if isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)
                    )
                    if hist_seen_dates:
                        cand_seen = cand.get("first_seen")
                        if isinstance(cand_seen, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cand_seen):
                            cand["first_seen"] = min(hist_seen_dates[0], cand_seen)
                        else:
                            cand["first_seen"] = hist_seen_dates[0]
                    else:
                        cand.pop("first_seen", None)
                else:
                    if not (isinstance(cand.get("first_seen"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cand["first_seen"])):
                        cand["first_seen"] = today_bj
                    new_in_this_run += 1

            existing_papers = [p for month, rows in historical_data.items() if month in affected_months for p in rows]
            merged_papers = _merge_paper_list(
                existing_papers + papers,
                finalize_fn=_finalize,
                prefinalized_prefix=len(existing_papers),
            )
            logger.info(f"Merged with existing monthly data: {len(merged_papers)} papers (newly ingested: {new_in_this_run})")
            if not hasattr(self, "_last_run_stats") or self._last_run_stats is None:
                self._last_run_stats = {}
            self._last_run_stats["new_in_this_run"] = new_in_this_run
            logger.info(f"增量写入: 需重写 {len(affected_months)} 个月份文件")

            if not merged_papers:
                if historical_data and (stored_ver != current_ver or not os.path.isfile(os.path.join(data_dir, "index.json"))):
                    build_month_index(data_dir, classifier_version=current_ver)
                self._update_latest_run_file(
                    data_dir,
                    today_bj,
                    current_ver,
                    has_incoming=has_incoming,
                    allow_daily_marker=allow_daily_marker,
                )
                logger.info("本轮健康抓取无新增/无历史改写记录（零新增完成回执处理完毕）")
                return

            write_classification_report(merged_papers, data_dir)

            # 历史数据归一化（委托 normalizer.py）
            ensure_early_access(merged_papers)
            normalize_dates(merged_papers)

            # PDF 全文补全（机会性增强，需本地浏览器 + 学校网络）
            if self.config.get("pdf_enrich", {}).get("enabled", False):
                from daily_paper.pdf_enrich import enrich_pdfs
                enrich_pdfs(merged_papers, self.config)
            else:
                logger.debug("PDF 补全未启用 (pdf_enrich.enabled=false)")

            # 按月拆分 → 增量写入 JSON → 落盘对账校验 → 生成索引 → 最后原子更新运行标记
            month_papers = split_papers_by_month(merged_papers)
            months_to_write = set(affected_months) | set(month_papers.keys())
            for extra_m in (months_to_write - set(affected_months)):
                if extra_m in historical_data:
                    month_papers[extra_m] = _merge_paper_list(
                        list(historical_data[extra_m]) + list(month_papers.get(extra_m, [])),
                        finalize_fn=_finalize,
                        prefinalized_prefix=len(historical_data[extra_m]),
                    )
            seen_ids = set()
            for rows in month_papers.values():
                for rec in rows:
                    pid = str(rec.get("id") or "").strip()
                    if pid and pid in seen_ids:
                        raise RuntimeError(f"归档结果存在重复主 ID {pid}，取消写入")
                    seen_ids.add(pid)
            commit_monthly_buckets_transactional(
                data_dir,
                {m: month_papers.get(m, []) for m in months_to_write},
                remove_empty=False,
                classifier_version=current_ver,
                rebuild_index=True,
            )

            expected_ids = {str(p.get("id") or "").strip() for p in merged_papers if str(p.get("id") or "").strip()}
            persisted_buckets = load_monthly_data(data_dir, months=months_to_write)
            persisted_ids = {
                str(p.get("id") or "").strip()
                for rows in persisted_buckets.values()
                for p in rows
                if str(p.get("id") or "").strip()
            }
            missing_persisted = sorted(expected_ids - persisted_ids)
            if missing_persisted:
                raise RuntimeError(
                    f"落盘一致性对账失败：{len(missing_persisted)} 篇预期记录未出现在目标月份文件中（样例: {missing_persisted[:5]}）"
                )

            self._update_latest_run_file(
                data_dir,
                today_bj,
                current_ver,
                has_incoming=has_incoming,
                allow_daily_marker=allow_daily_marker,
            )
            save_elapsed = round(time.monotonic() - t_save0, 1)
            save_line = (
                f"历史合并与写盘完成: 涉及 {len(months_to_write)} 个月份文件 | "
                f"classifier_version={current_ver} (历史重分类:{reclassified_hist} 篇) | 耗时={save_elapsed:.1f}s"
            )
            logger.info(save_line)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                    print(f"- {save_line}", file=summary)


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
    parser.add_argument(
        "--only-sources",
        default="",
        help="Optional comma-separated source subset (e.g. openalex_issn,openreview,official_chinese_journals).",
    )
    parser.add_argument(
        "--run-mode",
        choices=("auto", "daily", "backfill", "subset"),
        default="auto",
        help="Explicit pipeline run identity (daily / backfill / subset; auto infers from flags).",
    )
    staged = parser.add_mutually_exclusive_group()
    staged.add_argument("--collect-output", type=Path, help="Collect candidates into this JSON file without writing monthly data.")
    staged.add_argument("--apply-input", type=Path, help="Merge candidates from this JSON file without fetching again.")
    args = parser.parse_args()

    try:
        fetcher = PaperFetcher()
        if args.only_sources:
            fetcher.set_only_sources(args.only_sources)
            logger.info("仅启用指定采集源子集: %s", args.only_sources)
        if args.month:
            start_date, end_date = _month_window(args.month)
            fetcher.set_date_window(start_date, end_date)
            logger.info(f"按月抓取窗口: {start_date} 到 {end_date}")
        elif args.start_date or args.end_date:
            fetcher.set_date_window(args.start_date or "", args.end_date or "")
            logger.info(f"按日期抓取窗口: {args.start_date or 'open'} 到 {args.end_date or 'open'}")
        if args.run_mode != "auto":
            fetcher.set_run_mode(args.run_mode)
        if args.collect_output:
            beijing_today = _beijing_today()
            papers = fetcher.collect_papers(run_day=beijing_today)
            staged_payload = build_staged_payload(
                papers,
                run_mode=fetcher._effective_run_mode(),
                collected_date_bj=beijing_today,
                source_health=fetcher._source_health,
                config=fetcher.config,
                accounting=getattr(fetcher, "_last_collect_accounting", None),
            )
            args.collect_output.write_text(json.dumps(staged_payload, ensure_ascii=False), encoding="utf-8")
            fetcher._print_health_report()
            logger.info("Collected %d candidates into %s (schema=%s)", len(papers), args.collect_output, STAGED_ENVELOPE_SCHEMA)
        elif args.apply_input:
            raw_staged = json.loads(args.apply_input.read_text(encoding="utf-8"))
            beijing_today = _beijing_today()
            allow_daily_marker, papers, verified_health, receipt_reason = validate_staged_daily_receipt(
                raw_staged,
                today_bj=beijing_today,
                config=fetcher.config,
                effective_cli_mode=fetcher._effective_run_mode(),
            )
            if verified_health and fetcher._effective_run_mode() != "daily":
                # Reject known skipped/failed artifacts even on replay. Legacy bare arrays
                # have no source receipts and retain their existing import behavior.
                _check_source_outcome(verified_health, fetcher._effective_run_mode())
            if verified_health and allow_daily_marker:
                fetcher._source_health = verified_health
            elif not allow_daily_marker and fetcher._effective_run_mode() == "daily":
                logger.warning("暂存输入未通过正式日更回执校验 (%s)，本次仅合并数据，不更新日更日期", receipt_reason)
            fetcher.save_collected_papers(papers, allow_daily_marker=allow_daily_marker, run_day=beijing_today)
        else:
            fetcher.save_papers()
            logger.info("\n✅ 全部完成！直接打开 docs/index.html 即可查看结果")
    except Exception as e:
        logger.error(f"运行失败：{e}", exc_info=True)
        raise SystemExit(1) from e

if __name__ == "__main__":
    main()
