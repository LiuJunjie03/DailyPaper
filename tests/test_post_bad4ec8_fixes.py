"""Regression tests for 2026-12-11 post-bad4ec8 review (Items #1-#5)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import storage
from daily_paper.http import SourceSkipped
from daily_paper.queries import flatten_queries
from daily_paper.sources import crossref_fetcher, openreview_fetcher
import enrich_metadata
import fetch_papers
import generate_html
import repair_publication_dates


def _paper(pid: str, pub: str, title: str = "", **extra) -> dict:
    rec = {
        "id": pid,
        "title": title or f"Physics-informed Navier-Stokes solver {pid}",
        "authors": "Alice Smith, Bob Jones",
        "abstract": "Turbulent Navier-Stokes computational fluid dynamics simulation with neural operators.",
        "published": pub,
        "source": "crossref",
        "doi": f"10.1016/j.jcp.2026.{abs(hash(pid)) % 90000 + 10000}",
        "publication_type": "journal",
        "is_preprint": False,
        "tags": ["机器学习", "流体力学", "流体力学 / 智能CFD"],
        "primary_domain": "流体力学 / 智能CFD",
    }
    rec.update(extra)
    return rec


_REAL_FETCHER_CLS = fetch_papers.PaperFetcher


def _make_fetcher(data_dir: Path, *, enabled_only: tuple[str, ...] = ("crossref",)) -> fetch_papers.PaperFetcher:
    base_cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    f = _REAL_FETCHER_CLS.__new__(_REAL_FETCHER_CLS)
    cfg = yaml.safe_load(yaml.safe_dump(base_cfg))
    for k, v in (cfg.get("sources") or {}).items():
        if isinstance(v, dict):
            v["enabled"] = k in enabled_only
    cfg["output"]["data_dir"] = str(data_dir)
    cfg["pdf_enrich"] = {"enabled": False}
    f.config = cfg
    f.ss_api_key = ""
    f._source_health = []
    f._raw_by_source = {}
    f._cached_historical_data = None
    f._last_run_stats = {}
    f._last_collect_accounting = {}
    f._is_subset_run = False
    f._is_historical_backfill = False
    f.run_mode = "daily"
    return f


# ═══════════════════════════════════════════════════════════
# #1: 日常 Crossref 采集必须拒绝非法日历日期，并优先读取真实 published 字段而非 created
# ═══════════════════════════════════════════════════════════

def test_bad4ec8_1_crossref_daily_rejects_invalid_calendar_and_prefers_published(monkeypatch):
    cfg = {"categories": {}, "keywords": []}

    # (a) 仅含非法公历日期 2024-02-30 -> 不得作为 day/reliable 进入候选
    bad_only = crossref_fetcher._parse_crossref_item(
        {
            "DOI": "10.1016/j.jcp.2024.99901",
            "title": ["Physics-informed Navier-Stokes solver invalid feb date"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "published-online": {"date-parts": [[2024, 2, 30]]},
            "type": "journal-article",
        },
        "2024-01-01",
        "2026-12-31",
        cfg,
        set(),
    )
    assert bad_only is None

    # (b) published-online 非法 2024-02-30，但 published-print 为合法 2024-02-28 -> 回落到合法发表日
    bad_then_valid = crossref_fetcher._parse_crossref_item(
        {
            "DOI": "10.1016/j.jcp.2024.99902",
            "title": ["Physics-informed Navier-Stokes solver valid fallback date"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "published-online": {"date-parts": [[2024, 2, 30]]},
            "published-print": {"date-parts": [[2024, 2, 28]]},
            "type": "journal-article",
        },
        "2024-01-01",
        "2026-12-31",
        cfg,
        set(),
    )
    assert bad_then_valid is not None
    assert bad_then_valid["published"] == "2024-02-28"
    assert bad_then_valid["date_status"] == "reliable"
    assert bad_then_valid["date_precision"] == "day"

    # (c) 同时存在真实 published=2023-05-07 与 created=2026-12-10 -> 必须选 2023-05-07，不得误落入 2026-12 窗口
    pub_and_created_item = {
        "DOI": "10.1016/j.jcp.2023.99903",
        "title": ["Turbulent CFD neural operator with delayed metadata deposit"],
        "author": [{"given": "Alan", "family": "Turing"}],
        "published": {"date-parts": [[2023, 5, 7]]},
        "created": {"date-parts": [[2026, 12, 10]]},
        "type": "journal-article",
    }
    assert crossref_fetcher._parse_crossref_item(pub_and_created_item, "2026-12-01", "2026-12-31", cfg, set()) is None
    parsed_full = crossref_fetcher._parse_crossref_item(pub_and_created_item, "2023-01-01", "2026-12-31", cfg, set())
    assert parsed_full is not None
    assert parsed_full["published"] == "2023-05-07"
    assert parsed_full["date_status"] == "reliable"
    assert parsed_full["date_precision"] == "day"

    # (d) 端到端走 fetch_crossref_papers：仅有 created=2026-12-10 且无任何 published 字段 -> 标为 metadata_created，不标 reliable
    created_only_item = {
        "DOI": "10.1016/j.jcp.2026.99904",
        "title": ["Turbulent Navier-Stokes neural operator metadata created only"],
        "author": [{"given": "Grace", "family": "Hopper"}],
        "created": {"date-parts": [[2026, 12, 10]]},
        "type": "journal-article",
    }
    cr_cfg = {
        "categories": {},
        "keywords": [],
        "sources": {
            "crossref": {
                "enabled": True,
                "days_back": 3,
                "start_date": "2026-12-01",
                "end_date": "2026-12-31",
                "queries": ["neural operator"],
                "max_results_per_query": 10,
                "max_pages_per_query": 1,
            }
        },
    }
    bad_only_item_raw = {
        "DOI": "10.1016/j.jcp.2024.99905",
        "title": ["Invalid Feb 30 CFD Solver"],
        "published-online": {"date-parts": [[2024, 2, 30]]},
        "type": "journal-article",
    }
    monkeypatch.setattr(
        crossref_fetcher,
        "request_json",
        lambda *a, **kw: {"message": {"items": [bad_only_item_raw, pub_and_created_item, created_only_item]}},
    )
    fetched = crossref_fetcher.fetch_crossref_papers(cr_cfg)
    assert [p["doi"] for p in fetched] == ["10.1016/j.jcp.2026.99904"]
    assert fetched[0]["published"] == "2026-12-10"
    assert fetched[0]["date_status"] == "metadata_created"
    assert fetched[0]["date_source"] == "crossref_created"
    assert fetched[0]["date_precision"] == "metadata"
    assert bad_only_item_raw["DOI"] not in {p["doi"] for p in fetched}


# ═══════════════════════════════════════════════════════════
# #2: 锁外日期查询返回后若 DOI/标题已在锁内被并发纠正，必须跳过陈旧补丁
# ═══════════════════════════════════════════════════════════

def test_bad4ec8_2_concurrent_doi_title_correction_blocks_stale_date_patch(tmp_path):
    # (a) repair_dates_in_directory：锁外按旧 DOI 查到 2026-04 日期，期间另一事务保持 id 不变并纠正 DOI 和标题
    d_repair = tmp_path / "repair_drift"
    orig_doi = "10.1016/j.jcp.2026.11111"
    corrected_doi = "10.1016/j.jcp.2026.22222"
    orig_title = "Old OCR Title Fluid Solver"
    corrected_title = "Corrected Exact Title Fluid Solver"
    seed = _paper("stable-id-1", "2026-01-01", title=orig_title, doi=orig_doi, date_status="year_only", date_precision="year")
    storage.save_monthly_data({"2026-01": [seed]}, str(d_repair), rebuild_index=True)

    def _mock_repair_and_concurrent_fix(work_paper):
        with storage.archive_write_lock(d_repair):
            cur = storage.load_monthly_data(str(d_repair))
            rec = cur["2026-01"][0]
            rec["doi"] = corrected_doi
            rec["title"] = corrected_title
            storage.commit_monthly_buckets_transactional(d_repair, {"2026-01": [rec]}, rebuild_index=True)
        return {
            "published": "2026-04-12",
            "publication_date_source": "crossref_doi",
            "date_status": "reliable",
            "doi": orig_doi,
        }

    summary = repair_publication_dates.repair_dates_in_directory(d_repair, repair_fn=_mock_repair_and_concurrent_fix)
    assert summary["updated"] == 0
    assert summary["migrated"] == 0
    assert summary["skipped_identity_conflict"] == 1
    assert not (d_repair / "2026-04.json").exists()
    final_rec = storage.load_monthly_data(str(d_repair))["2026-01"][0]
    assert final_rec["doi"] == corrected_doi
    assert final_rec["title"] == corrected_title
    assert final_rec["published"] == "2026-01-01"

    # (b) enrich_metadata.MetadataEnricher.run 同样拦截锁内身份漂移
    d_enrich = tmp_path / "enrich_drift"
    seed_e = _paper("stable-id-2", "2026-01-01", title=orig_title, doi=orig_doi, date_status="year_only", date_precision="year")
    storage.save_monthly_data({"2026-01": [seed_e]}, str(d_enrich), rebuild_index=True)

    enricher = enrich_metadata.MetadataEnricher(data_dir=d_enrich, delay=0.0)

    def _mock_enrich_date(work_paper):
        with storage.archive_write_lock(d_enrich):
            cur = storage.load_monthly_data(str(d_enrich))
            rec = cur["2026-01"][0]
            rec["doi"] = corrected_doi
            rec["title"] = corrected_title
            storage.commit_monthly_buckets_transactional(d_enrich, {"2026-01": [rec]}, rebuild_index=True)
        work_paper["published"] = "2026-04-15"
        work_paper["date_status"] = "reliable"
        work_paper["date_precision"] = "day"
        work_paper["date_source"] = "crossref_doi"
        return True

    with patch.object(enricher, "needs_abstract_enrichment", return_value=False):
        with patch.object(enricher, "enrich_date", side_effect=_mock_enrich_date):
            enricher.run()

    assert enricher.stats["date_written"] == 0
    assert enricher.stats["date_skipped_conflict"] == 1
    assert not (d_enrich / "2026-04.json").exists()
    final_e = storage.load_monthly_data(str(d_enrich))["2026-01"][0]
    assert final_e["doi"] == corrected_doi
    assert final_e["title"] == corrected_title
    assert final_e["published"] == "2026-01-01"


# ═══════════════════════════════════════════════════════════
# #3: flatten_queries 区分源配置与查询分组 + OpenReview/Crossref 零查询拦截
# ═══════════════════════════════════════════════════════════

def test_bad4ec8_3_flatten_queries_and_openreview_crossref_zero_query_protection(tmp_path, monkeypatch):
    # (a) flatten_queries 单元测试：缺 queries 键的源配置、空列表、布尔/整数错误类型、合法分组
    assert flatten_queries({"enabled": True, "days_back": 2, "mailto": "a@b.c"}) == []
    assert flatten_queries({"enabled": True, "queries": []}) == []
    assert flatten_queries({"enabled": True, "queries": {"g1": [True, 2, None, "", "  cfd solver  "]}}) == ["cfd solver"]
    assert flatten_queries({"g1": [True, 2, "pinn"], "g2": "neural operator"}) == ["pinn", "neural operator"]

    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

    # (b) OpenReview 启用但 queries=[] -> SourceSkipped，请求 0 次，导入不推进日更
    d_or = tmp_path / "openreview_empty"
    d_or.mkdir()
    staged_or = tmp_path / "staged_or.json"
    storage.save_monthly_data({}, str(d_or), rebuild_index=True)
    (d_or / "latest_run.json").write_text(json.dumps({"date": "2026-12-10", "last_daily_date": "2026-12-10"}), encoding="utf-8")

    or_calls = []
    monkeypatch.setattr(openreview_fetcher, "request_json", lambda *a, **kw: or_calls.append(a) or {"notes": []})
    f_or = _make_fetcher(d_or, enabled_only=("openreview",))
    f_or.config["sources"]["openreview"]["queries"] = []
    f_or._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_or)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_or)])
    fetch_papers.main()
    assert or_calls == []
    assert f_or._source_health[0]["status"] == "skipped"
    assert f_or._source_health[0]["queries_planned"] == 0

    cons_or = _make_fetcher(d_or, enabled_only=("openreview",))
    cons_or.config["sources"]["openreview"]["queries"] = []
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_or)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_or)])
    fetch_papers.main()
    assert json.loads((d_or / "latest_run.json").read_text(encoding="utf-8"))["last_daily_date"] == "2026-12-10"

    # (c) Crossref 启用但省略 queries 键 -> 0 请求，skipped，不生成 "True"/"2" 查询，不推进日更
    d_cr_missing = tmp_path / "crossref_missing_queries"
    d_cr_missing.mkdir()
    staged_cr = tmp_path / "staged_cr_missing.json"
    storage.save_monthly_data({}, str(d_cr_missing), rebuild_index=True)
    (d_cr_missing / "latest_run.json").write_text(json.dumps({"date": "2026-12-10", "last_daily_date": "2026-12-10"}), encoding="utf-8")

    cr_seen_params = []
    monkeypatch.setattr(
        crossref_fetcher,
        "request_json",
        lambda url, params=None, **kw: cr_seen_params.append(dict(params or {})) or {"message": {"items": []}},
    )
    f_cr = _make_fetcher(d_cr_missing, enabled_only=("crossref",))
    f_cr.config["sources"]["crossref"] = {"enabled": True, "days_back": 2, "mailto": "test@example.com"}
    f_cr._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_cr)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_cr)])
    fetch_papers.main()
    assert cr_seen_params == []
    assert f_cr._source_health[0]["status"] == "skipped"

    cons_cr = _make_fetcher(d_cr_missing, enabled_only=("crossref",))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_cr)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_cr)])
    fetch_papers.main()
    assert json.loads((d_cr_missing / "latest_run.json").read_text(encoding="utf-8"))["last_daily_date"] == "2026-12-10"

    # (d) 多来源降级场景：OpenReview 零查询被 skipped，但 Crossref 真实执行 1 条查询返回 0 篇 -> 保留 Crossref 有效回执并正常签收
    d_multi = tmp_path / "multi_degraded"
    d_multi.mkdir()
    staged_multi = tmp_path / "staged_multi.json"
    storage.save_monthly_data({}, str(d_multi), rebuild_index=True)
    (d_multi / "latest_run.json").write_text(json.dumps({"date": "2026-12-10", "last_daily_date": "2026-12-10"}), encoding="utf-8")

    cr_multi_params = []
    monkeypatch.setattr(
        crossref_fetcher,
        "request_json",
        lambda url, params=None, **kw: cr_multi_params.append(dict(params or {})) or {"message": {"items": []}},
    )
    f_multi = _make_fetcher(d_multi, enabled_only=("crossref", "openreview"))
    f_multi.config["sources"]["openreview"]["queries"] = []
    f_multi.config["sources"]["crossref"] = {
        "enabled": True,
        "days_back": 2,
        "queries": ["neural operator turbulence"],
        "chinese_journal_issns": [],
        "chinese_journal_queries": [],
    }
    f_multi._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_multi)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_multi)])
    fetch_papers.main()
    assert len(cr_multi_params) == 1
    statuses = {h["source"]: h["status"] for h in f_multi._source_health}
    assert statuses["OpenReview"] == "skipped"
    assert statuses["Crossref"] == "empty"

    cons_multi = _make_fetcher(d_multi, enabled_only=("crossref", "openreview"))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_multi)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_multi)])
    fetch_papers.main()
    lr_multi = json.loads((d_multi / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_multi["last_daily_date"] == beijing_today


# ═══════════════════════════════════════════════════════════
# #4: enrich_metadata 严格校验 DOI 冲突、作者冲突、同名无 DOI、多候选日期分歧
# ═══════════════════════════════════════════════════════════

def test_bad4ec8_4_enrich_metadata_rejects_doi_author_and_date_conflicts(monkeypatch):
    title = "Physics-informed neural operators for compressible multiphase turbulence"
    base_paper = _paper("enr-1", "2025", title=title, authors="Alice Smith, Bob Jones", doi="10.1016/j.jcp.2025.10001")

    # (a) 同标题不同非空 DOI -> S2 / OpenAlex / Crossref 标题检索均必须拒绝
    s2_diff_doi = {
        "data": [{
            "paperId": "s2-wrong",
            "title": title,
            "authors": [{"name": "Alice Smith"}],
            "publicationDate": "2025-07-12",
            "externalIds": {"DOI": "10.1016/j.jcp.2025.99999"},
        }]
    }
    monkeypatch.setattr(enrich_metadata, "request_json", lambda *a, **kw: s2_diff_doi)
    assert enrich_metadata.fetch_semantic_scholar_date(base_paper) is None

    oa_diff_doi = {
        "results": [{
            "id": "https://openalex.org/W999",
            "title": title,
            "doi": "https://doi.org/10.1016/j.jcp.2025.99999",
            "publication_date": "2025-07-12",
            "authorships": [{"author": {"display_name": "Alice Smith"}}],
        }]
    }
    monkeypatch.setattr(enrich_metadata, "request_json", lambda *a, **kw: oa_diff_doi)
    assert enrich_metadata.fetch_openalex_date(base_paper) is None

    # (b) 无 DOI 同名，但作者完全冲突 -> 拒绝；作者吻合 -> 采纳
    no_doi_paper = _paper("enr-2", "2025", title=title, authors="Alice Smith", doi="")
    s2_wrong_author = {
        "data": [{
            "paperId": "s2-other-auth",
            "title": title,
            "authors": [{"name": "Zed Miller"}],
            "publicationDate": "2025-08-20",
            "externalIds": {},
        }]
    }
    monkeypatch.setattr(enrich_metadata, "request_json", lambda *a, **kw: s2_wrong_author)
    assert enrich_metadata.fetch_semantic_scholar_date(no_doi_paper) is None

    s2_right_author = {
        "data": [{
            "paperId": "s2-right",
            "title": title,
            "authors": [{"name": "Alice Smith"}],
            "publicationDate": "2025-08-20",
            "externalIds": {"DOI": "10.1016/j.jcp.2025.77777"},
        }]
    }
    monkeypatch.setattr(enrich_metadata, "request_json", lambda *a, **kw: s2_right_author)
    ok_res = enrich_metadata.fetch_semantic_scholar_date(no_doi_paper)
    assert ok_res is not None
    assert ok_res[0] == "2025-08-20"

    # (c) 多候选通过身份初筛但日期相互冲突 -> 拒绝采纳
    s2_multi_conflict = {
        "data": [
            {"paperId": "s2-a", "title": title, "authors": [{"name": "Alice Smith"}], "publicationDate": "2025-03-10", "externalIds": {}},
            {"paperId": "s2-b", "title": title, "authors": [{"name": "Alice Smith"}], "publicationDate": "2025-09-18", "externalIds": {}},
        ]
    }
    monkeypatch.setattr(enrich_metadata, "request_json", lambda *a, **kw: s2_multi_conflict)
    assert enrich_metadata.fetch_semantic_scholar_date(no_doi_paper) is None

    # (d) 非法公历日期 2024-02-30 拒绝；Crossref created-only 返回 metadata_created 且 enrich_date 保留语义不升格为 reliable
    assert enrich_metadata.complete_date("2024-02-30") == ""
    cr_created_msg = {
        "message": {
            "DOI": "10.1016/j.jcp.2025.10001",
            "title": [title],
            "author": [{"given": "Alice", "family": "Smith"}],
            "published-online": {"date-parts": [[2024, 2, 30]]},
            "created": {"date-parts": [[2025, 4, 18]]},
        }
    }
    monkeypatch.setattr(enrich_metadata, "request_json", lambda *a, **kw: cr_created_msg)
    cr_res = enrich_metadata.fetch_crossref_date(base_paper)
    assert cr_res is not None
    assert cr_res[0] == "2025-04-18"
    assert cr_res[1]["date_status"] == "metadata_created"
    assert cr_res[1]["date_precision"] == "metadata"

    enricher = enrich_metadata.MetadataEnricher(delay=0.0)
    target = dict(base_paper)
    with patch.object(enrich_metadata, "DATE_FETCHERS", [enrich_metadata.fetch_crossref_date]):
        assert enricher.enrich_date(target) is True
    assert target["published"] == "2025-04-18"
    assert target["date_status"] == "metadata_created"
    assert target["date_precision"] == "metadata"
    assert target["date_source"] == "crossref_doi_created"


# ═══════════════════════════════════════════════════════════
# #5: metadata_created / metadata_deposited 保留记录溯源，但排除出站点日级发表/新入库统计
# ═══════════════════════════════════════════════════════════

def test_bad4ec8_5_metadata_timestamps_excluded_from_day_stats_and_retained_for_provenance(tmp_path):
    today = dt.datetime.now(generate_html.BEIJING_TZ).strftime("%Y-%m-%d")
    month = today[:7]

    p_real = _paper("day-real", today, date_status="reliable", date_precision="day", first_seen=today)
    p_meta_cr = _paper(
        "meta-created", today,
        date_status="metadata_created", date_precision="day", date_source="crossref_doi_created", first_seen=today,
    )
    p_meta_dep = _paper(
        "meta-deposited", today,
        date_status="metadata_deposited", date_precision="day", date_source="crossref_doi_deposited", first_seen=today,
    )
    all_rows = [p_real, p_meta_cr, p_meta_dep]

    assert generate_html.has_day_level_publication_date(p_real) is True
    assert generate_html.has_day_level_publication_date(p_meta_cr) is False
    assert generate_html.has_day_level_publication_date(p_meta_dep) is False
    assert generate_html.is_daily_ingested_paper(p_real, seen_date=today) is True
    assert generate_html.is_daily_ingested_paper(p_meta_cr, seen_date=today) is False
    assert generate_html.is_daily_ingested_paper(p_meta_dep, seen_date=today) is False

    stats = generate_html.build_dashboard_stats(all_rows, {month: all_rows})
    assert stats["today_count"] == 1
    assert stats["this_week_count"] == 1
    assert stats["last_7d_count"] == 1
    assert stats["last_30d_count"] == 1
    assert stats["current_month_count"] == 1
    ingest = generate_html.compute_ingestion_stats(all_rows, reference_today=today)
    assert ingest["latest_seen_count"] == 1

    # repair_publication_dates 对 metadata_created / metadata_deposited 也必须落盘 date_precision="metadata"
    d_rep = tmp_path / "rep_meta_prec"
    p_fix = _paper("rep-meta-1", "2025-01-01", date_status="year_only", date_precision="year")
    storage.save_monthly_data({"2025-01": [p_fix]}, str(d_rep), rebuild_index=True)
    res_rep = repair_publication_dates.repair_dates_in_directory(
        d_rep,
        repair_fn=lambda _: {
            "published": "2025-05-06",
            "publication_date_source": "crossref_doi_created",
            "date_status": "metadata_created",
        },
    )
    assert res_rep["updated"] == 1
    migrated = storage.load_monthly_data(str(d_rep))["2025-05"][0]
    assert migrated["date_status"] == "metadata_created"
    assert migrated["date_precision"] == "metadata"

    # 前端 JS utils.js 与后端保持一致
    js_url = (ROOT / "scripts" / "templates" / "utils.js").as_uri()
    js_script = (
        f"import {{ hasExactPublicationDay, isDailyIngestedPaper }} from {json.dumps(js_url)};"
        f"const today = {json.dumps(today)};"
        f"const rows = {json.dumps(all_rows)};"
        "console.log(JSON.stringify({"
        "exact: rows.map(r => hasExactPublicationDay(r)),"
        "daily: rows.map(r => isDailyIngestedPaper(r, today))"
        "}));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    js_out = json.loads(proc.stdout.strip())
    assert js_out["exact"] == [True, False, False]
    assert js_out["daily"] == [True, False, False]
