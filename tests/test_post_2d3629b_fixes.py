"""Regression tests for 2026-12-10 post-2d3629b review (Items #1-#5)."""

from __future__ import annotations

import copy
import datetime as dt
import io
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "scripts" / "maintenance") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts" / "maintenance"))

from daily_paper import storage
from daily_paper.sources import crossref_fetcher
import fetch_papers
import fix_dates
import fix_dates_batch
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
# #1: 内容指纹或数量不匹配必须在 daily / subset / backfill 全模式拒绝写入归档
# ═══════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "mode_flags",
    [
        ["--run-mode", "daily"],
        ["--run-mode", "subset", "--only-sources", "crossref"],
        ["--run-mode", "backfill", "--month", "2026-11"],
    ],
)
def test_2d3629b_1_tampered_staged_payload_rejected_before_archive_write(tmp_path, monkeypatch, mode_flags):
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    d_dir = tmp_path / "archive"
    seed = _paper("seed-1", "2026-11-05", title="Original Seed Paper")
    storage.save_monthly_data({"2026-11": [seed]}, str(d_dir), rebuild_index=True)
    orig_lr = {"date": "2026-12-09", "last_daily_date": "2026-12-09", "run_mode": "daily"}
    (d_dir / "latest_run.json").write_text(json.dumps(orig_lr), encoding="utf-8")

    before_month = (d_dir / "2026-11.json").read_text(encoding="utf-8")
    before_index = (d_dir / "index.json").read_text(encoding="utf-8")
    before_lr = (d_dir / "latest_run.json").read_text(encoding="utf-8")

    cand = _paper("staged-tamper-1", "2026-11-18", title="Original Clean Title")
    f_cli = _make_fetcher(d_dir)
    payload = fetch_papers.build_staged_payload(
        [cand],
        run_mode="daily" if "--run-mode" in mode_flags and "daily" in mode_flags else "backfill",
        collected_date_bj=beijing_today,
        source_health=[{"source": "Crossref", "status": "ok", "count": 1, "queries_planned": 1, "queries_succeeded": 1}],
        config=f_cli.config,
    )
    # 篡改标题但保留原 papers_sha256
    payload["papers"][0]["title"] = "Tampered Title After Export"
    staged_file = tmp_path / "tampered.json"
    staged_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_cli)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", *mode_flags, "--apply-input", str(staged_file)])
    with pytest.raises(SystemExit) as exc_info:
        fetch_papers.main()
    assert exc_info.value.code == 1

    # 月份文件、index.json 与 latest_run.json 必须保持原封不动
    assert (d_dir / "2026-11.json").read_text(encoding="utf-8") == before_month
    assert (d_dir / "index.json").read_text(encoding="utf-8") == before_index
    assert (d_dir / "latest_run.json").read_text(encoding="utf-8") == before_lr


def test_2d3629b_1_bare_array_and_unmodified_backfill_remain_compatible(tmp_path, monkeypatch):
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    d_bare = tmp_path / "bare"
    d_bare.mkdir()
    bare_file = tmp_path / "bare.json"
    bare_file.write_text(json.dumps([_paper("bare-1", "2026-11-12")]), encoding="utf-8")
    f_bare = _make_fetcher(d_bare)
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_bare)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "backfill", "--month", "2026-11", "--apply-input", str(bare_file)])
    fetch_papers.main()
    assert [r["id"] for r in storage.load_monthly_data(str(d_bare))["2026-11"]] == ["bare-1"]

    d_env = tmp_path / "valid_bf"
    d_env.mkdir()
    f_env = _make_fetcher(d_env)
    cand = _paper("bf-valid-1", "2026-11-19")
    env_file = tmp_path / "env_bf.json"
    env_file.write_text(
        json.dumps(
            fetch_papers.build_staged_payload(
                [cand],
                run_mode="backfill",
                collected_date_bj=beijing_today,
                source_health=[{"source": "Crossref", "status": "ok", "count": 1}],
                config=f_env.config,
            ),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_env)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "backfill", "--month", "2026-11", "--apply-input", str(env_file)])
    fetch_papers.main()
    assert [r["id"] for r in storage.load_monthly_data(str(d_env))["2026-11"]] == ["bf-valid-1"]


# ═══════════════════════════════════════════════════════════
# #2: 保护 day/reliable 元旦记录 + 标题/作者/DOI 核验 + created/deposited 降级语义
# ═══════════════════════════════════════════════════════════

def test_2d3629b_2_reliable_jan1_protected_mismatch_rejected_and_metadata_ts_demoted(tmp_path, monkeypatch):
    # (a) 已标记 day + reliable 的 2024-01-01 必须跳过，绝不被三个日期脚本重修
    d_prot = tmp_path / "prot"
    data_dir = d_prot / "data"
    reliable_jan1 = _paper(
        "rel-jan1",
        "2024-01-01",
        date_precision="day",
        date_status="reliable",
        published_raw="2024-01-01",
    )
    storage.save_monthly_data({"2024-01": [reliable_jan1]}, str(data_dir), rebuild_index=True)

    called = []
    res_dir = repair_publication_dates.repair_dates_in_directory(data_dir, repair_fn=lambda p: called.append(p["id"]))
    assert res_dir["checked"] == 0 and called == []

    monkeypatch.chdir(d_prot)
    with patch.object(fix_dates, "fetch_crossref_date_detail", side_effect=lambda *a: called.append("fd")):
        with patch.object(fix_dates, "fetch_semantic_scholar_date", side_effect=lambda *a, **kw: called.append("s2")):
            res_fd = fix_dates.run_fix_dates(delay_crossref=0.0, delay_s2=0.0)
    assert res_fd["checked"] == 0 and called == []

    with patch.object(fix_dates_batch, "find_date_detail", side_effect=lambda *a, **kw: called.append("fb")):
        res_fb = fix_dates_batch.run_fix_dates_batch(data_dir, months=("2024-01",), delay=0.0)
    assert res_fb["checked"] == 0 and called == []

    # (b) Semantic Scholar 返回标题明显不同的论文，以及多候选日期冲突 -> fix_dates & fix_dates_batch 均拒绝采纳
    d_mis = tmp_path / "mismatch"
    unconfirmed_jan1 = _paper(
        "unconf-1",
        "2025-01-01",
        doi="",
        title="Physics-informed neural operators for hypersonic shock boundary layer flows",
        authors="Alice Smith, Bob Jones",
    )
    storage.save_monthly_data({"2025-01": [unconfirmed_jan1]}, str(d_mis), rebuild_index=True)

    wrong_resp = {
        "data": [
            {
                "title": "Unrelated medical imaging segmentation benchmark",
                "publicationDate": "2025-07-22",
                "authors": [{"name": "Z. Other"}],
                "externalIds": {},
            }
        ]
    }
    monkeypatch.setattr(fix_dates.requests, "get", lambda *a, **kw: type("R", (), {"status_code": 200, "json": lambda self: wrong_resp})())
    res_mis = fix_dates.run_fix_dates(d_mis, delay_crossref=0.0, delay_s2=0.0)
    assert res_mis["updated"] == 0
    assert storage.load_monthly_data(str(d_mis))["2025-01"][0]["published"] == "2025-01-01"

    # 多候选标题匹配但日期冲突 -> fix_dates_batch 拒绝猜测
    conflict_s2 = {
        "data": [
            {
                "title": "Physics-informed neural operators for hypersonic shock boundary layer flows",
                "publicationDate": "2025-04-10",
                "authors": [{"name": "Alice Smith"}],
                "externalIds": {},
            },
            {
                "title": "Physics-informed neural operators for hypersonic shock boundary layer flows",
                "publicationDate": "2025-09-18",
                "authors": [{"name": "Alice Smith"}],
                "externalIds": {},
            },
        ]
    }
    with patch.object(fix_dates_batch, "lookup_crossref_by_title", return_value=None):
        with patch.object(fix_dates_batch, "fetch_json", return_value=conflict_s2):
            res_conf = fix_dates_batch.run_fix_dates_batch(d_mis, months=("2025-01",), delay=0.0)
    assert res_conf["updated"] == 0
    assert storage.load_monthly_data(str(d_mis))["2025-01"][0]["published"] == "2025-01-01"

    # (c) Crossref 仅返回 created（或 deposited）而无 published-online/print -> 绝不标为 reliable
    d_created = tmp_path / "created_only"
    p_cr = _paper("cr-only-1", "2025-01-01", doi="10.1016/j.jcp.2025.55555")
    storage.save_monthly_data({"2025-01": [p_cr]}, str(d_created), rebuild_index=True)

    cr_msg = {"message": {"DOI": "10.1016/j.jcp.2025.55555", "created": {"date-parts": [[2025, 3, 19]]}}}
    monkeypatch.setattr(
        fix_dates.requests,
        "get",
        lambda url, **kw: type("R", (), {"status_code": 200, "json": lambda self: cr_msg})(),
    )
    res_cr = fix_dates.run_fix_dates(d_created, delay_crossref=0.0, delay_s2=0.0)
    assert res_cr["updated"] == 1
    migrated_rec = storage.load_monthly_data(str(d_created))["2025-03"][0]
    assert migrated_rec["published"] == "2025-03-19"
    assert migrated_rec["date_status"] == "metadata_created"
    assert migrated_rec["date_source"] == "crossref_doi_created"


# ═══════════════════════════════════════════════════════════
# #3: Crossref 零查询计划返回 SourceSkipped 不得推进日更；真 1 次查询空返回可推进
# ═══════════════════════════════════════════════════════════

def test_2d3629b_3_zero_planned_crossref_queries_skipped_vs_real_zero_result(tmp_path, monkeypatch):
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

    # (a) Crossref 启用但 queries=[] 且无期刊查询 -> 0 次请求，skipped，导入后不推进日更
    d_zero_q = tmp_path / "zero_q"
    d_zero_q.mkdir()
    staged_skip = tmp_path / "staged_skip.json"
    f_zero = _make_fetcher(d_zero_q, enabled_only=("crossref",))
    f_zero.config["sources"]["crossref"]["queries"] = []
    f_zero.config["sources"]["crossref"]["chinese_journal_issns"] = []
    f_zero.config["sources"]["crossref"]["chinese_journal_queries"] = []
    f_zero._print_health_report = lambda: None

    req_calls = []
    monkeypatch.setattr(crossref_fetcher, "request_json", lambda *a, **kw: req_calls.append(a))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_zero)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_skip)])
    fetch_papers.main()

    assert req_calls == []
    assert f_zero._source_health[0]["status"] == "skipped"
    assert f_zero._source_health[0]["queries_planned"] == 0

    cons_zero = _make_fetcher(d_zero_q, enabled_only=("crossref",))
    cons_zero.config["sources"]["crossref"]["queries"] = []
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_zero)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_skip)])
    fetch_papers.main()
    assert not (d_zero_q / "latest_run.json").exists()

    # (b) 对照正例：有 1 条查询且真实发起 1 次请求返回 0 篇 -> empty，queries_planned>=1，queries_succeeded>=1，可推进
    d_real_empty = tmp_path / "real_empty"
    d_real_empty.mkdir()
    staged_empty = tmp_path / "staged_real_empty.json"
    f_empty = _make_fetcher(d_real_empty, enabled_only=("crossref",))
    f_empty.config["sources"]["crossref"]["queries"] = ["zzzz-nonexistent-fluid-term"]
    f_empty.config["sources"]["crossref"]["days_back"] = 3
    f_empty.config["sources"]["crossref"]["chinese_journal_issns"] = []
    f_empty.config["sources"]["crossref"]["chinese_journal_queries"] = []
    f_empty._print_health_report = lambda: None

    empty_calls = []

    def fake_cr_empty(*args, **kwargs):
        empty_calls.append(args)
        return {"message": {"items": []}}

    monkeypatch.setattr(crossref_fetcher, "request_json", fake_cr_empty)
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_empty)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_empty)])
    fetch_papers.main()

    assert len(empty_calls) == 1
    assert f_empty._source_health[0]["status"] == "empty"
    assert f_empty._source_health[0]["queries_planned"] == 1
    assert f_empty._source_health[0]["queries_succeeded"] == 1

    cons_empty = _make_fetcher(d_real_empty, enabled_only=("crossref",))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_empty)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_empty)])
    fetch_papers.main()
    lr = json.loads((d_real_empty / "latest_run.json").read_text(encoding="utf-8"))
    assert lr["date"] == beijing_today


# ═══════════════════════════════════════════════════════════
# #4: 来源抓回 0 篇 + 历史退避维护更新 1 篇的分账往返签收
# ═══════════════════════════════════════════════════════════

def test_2d3629b_4_zero_source_with_historical_maintenance_roundtrip_accepted(tmp_path, monkeypatch):
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    d_hist = tmp_path / "hist_maint"
    hist_rec = _paper(
        "hist-due-1",
        "2026-10-12",
        abstract="",
        enrich_attempts=1,
        enrich_last_attempt="2026-12-01",
    )
    storage.save_monthly_data({"2026-10": [hist_rec]}, str(d_hist), rebuild_index=True)

    f_prod = _make_fetcher(d_hist, enabled_only=("crossref",))
    f_prod.config["sources"]["crossref"]["queries"] = ["empty-query"]
    f_prod.config["sources"]["crossref"]["days_back"] = 3
    f_prod.config["sources"]["crossref"]["chinese_journal_issns"] = []
    f_prod.config["sources"]["crossref"]["chinese_journal_queries"] = []
    f_prod._print_health_report = lambda: None

    monkeypatch.setattr(crossref_fetcher, "request_json", lambda *a, **kw: {"message": {"items": []}})

    def fake_cascade_inc_attempts(pool, cfg, **kwargs):
        for p in pool:
            if p.get("id") == "hist-due-1":
                p["enrich_attempts"] = 2
                p["enrich_last_attempt"] = beijing_today
        return {"attempted": 1, "breaker_skipped": 0, "deadline_skipped": 0, "enriched_updated": 1, "providers": {}}

    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", fake_cascade_inc_attempts)
    staged_file = tmp_path / "staged_hist_maint.json"
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_prod)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_file)])
    fetch_papers.main()

    env_obj = json.loads(staged_file.read_text(encoding="utf-8"))
    assert env_obj["meta"]["source_raw_count"] == 0
    assert env_obj["meta"]["source_candidate_count"] == 0
    assert env_obj["meta"]["historical_maintenance_count"] == 1
    assert env_obj["meta"]["paper_count"] == 1

    f_cons = _make_fetcher(d_hist, enabled_only=("crossref",))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_cons)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_file)])
    fetch_papers.main()

    lr = json.loads((d_hist / "latest_run.json").read_text(encoding="utf-8"))
    assert lr["date"] == beijing_today
    saved = storage.load_monthly_data(str(d_hist))["2026-10"][0]
    assert saved["enrich_attempts"] == 2

    # 混合批次：来源抓回 2 篇 + 历史维护 1 篇 -> 输出 3 篇，往返合法签收
    d_mix = tmp_path / "mixed_batch"
    hist_mix = _paper("hist-mix-1", "2026-10-15", abstract="", enrich_attempts=1, enrich_last_attempt="2026-12-01")
    storage.save_monthly_data({"2026-10": [hist_mix]}, str(d_mix), rebuild_index=True)
    f_mix_p = _make_fetcher(d_mix, enabled_only=("crossref",))
    f_mix_p.config["sources"]["crossref"]["queries"] = ["fluid-mix"]
    f_mix_p.config["sources"]["crossref"]["days_back"] = 3
    f_mix_p.config["sources"]["crossref"]["chinese_journal_issns"] = []
    f_mix_p.config["sources"]["crossref"]["chinese_journal_queries"] = []
    f_mix_p._print_health_report = lambda: None
    new_mix_1 = _paper("mix-new-1", "2026-12-09", title="Turbulent Navier-Stokes neural operator one")
    new_mix_2 = _paper("mix-new-2", "2026-12-09", title="Physics-informed compressible flow solver two")
    f_mix_p.fetch_crossref_papers = lambda: [new_mix_1, new_mix_2]
    # 模拟真实 crossref 报告有执行查询且成功
    monkeypatch.setattr(
        fetch_papers,
        "get_last_crossref_report",
        lambda: {"queries_planned": 1, "queries_executed": 1, "queries_succeeded": 1, "queries_failed": 0},
    )

    def fake_cascade_mix(pool, cfg, **kwargs):
        for p in pool:
            if p.get("id") == "hist-mix-1":
                p["enrich_attempts"] = 2
                p["enrich_last_attempt"] = beijing_today
        return {"attempted": 1, "breaker_skipped": 0, "deadline_skipped": 0, "enriched_updated": 1, "providers": {}}

    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", fake_cascade_mix)
    mix_staged = tmp_path / "staged_mix.json"
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_mix_p)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(mix_staged)])
    fetch_papers.main()
    mix_env = json.loads(mix_staged.read_text(encoding="utf-8"))
    assert mix_env["meta"]["source_raw_count"] == 2
    assert mix_env["meta"]["source_candidate_count"] == 2
    assert mix_env["meta"]["historical_maintenance_count"] == 1
    assert mix_env["meta"]["paper_count"] == 3

    f_mix_c = _make_fetcher(d_mix, enabled_only=("crossref",))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_mix_c)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(mix_staged)])
    fetch_papers.main()
    assert json.loads((d_mix / "latest_run.json").read_text(encoding="utf-8"))["date"] == beijing_today
    assert len(storage.load_monthly_data(str(d_mix))["2026-12"]) == 2

    # 伪造预算不足（声称 historical_maintenance_count=0 且 source_raw_count=0 却含 1 篇论文）仍应拒绝签收
    d_forged = tmp_path / "forged_budget"
    d_forged.mkdir()
    f_forged = _make_fetcher(d_forged, enabled_only=("crossref",))
    forged_payload = fetch_papers.build_staged_payload(
        [hist_rec],
        run_mode="daily",
        collected_date_bj=beijing_today,
        source_health=[{"source": "Crossref", "status": "empty", "count": 0, "queries_planned": 1, "queries_succeeded": 1}],
        config=f_forged.config,
        accounting={"source_raw_count": 0, "source_candidate_count": 0, "historical_maintenance_count": 0},
    )
    forged_file = tmp_path / "forged.json"
    forged_file.write_text(json.dumps(forged_payload), encoding="utf-8")
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: f_forged)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(forged_file)])
    fetch_papers.main()
    assert not (d_forged / "latest_run.json").exists()


# ═══════════════════════════════════════════════════════════
# #5: 共用日期修复层拒绝非法日历日期（2024-02-30 / 2023-02-29 / 非法月份），接受 2024-02-29
# ═══════════════════════════════════════════════════════════

def test_2d3629b_5_calendar_date_validation_rejects_invalid_and_accepts_leap(tmp_path):
    assert repair_publication_dates.is_complete_publication_date("2024-02-29") is True
    assert repair_publication_dates.is_complete_publication_date("2023-02-29") is False
    assert repair_publication_dates.is_complete_publication_date("2024-02-30") is False
    assert repair_publication_dates.is_complete_publication_date("2024-13-01") is False
    assert repair_publication_dates.is_complete_publication_date("2024-00-10") is False

    d_cal = tmp_path / "cal_dir"
    records = [
        _paper("leap-ok", "2024-01-01"),
        _paper("bad-feb30", "2024-01-01"),
        _paper("bad-nonleap", "2023-01-01"),
        _paper("bad-month13", "2024-01-01"),
    ]
    storage.save_monthly_data(
        {"2024-01": [records[0], records[1], records[3]], "2023-01": [records[2]]},
        str(d_cal),
        rebuild_index=True,
    )

    cand_map = {
        "leap-ok": {"published": "2024-02-29", "publication_date_source": "crossref_doi"},
        "bad-feb30": {"published": "2024-02-30", "publication_date_source": "crossref_doi"},
        "bad-nonleap": {"published": "2023-02-29", "publication_date_source": "crossref_doi"},
        "bad-month13": {"published": "2024-13-01", "publication_date_source": "crossref_doi"},
    }
    res = repair_publication_dates.repair_dates_in_directory(d_cal, repair_fn=lambda p: cand_map[p["id"]])
    assert res["updated"] == 1
    assert res["migrated"] == 1

    buckets = storage.load_monthly_data(str(d_cal))
    assert [r["id"] for r in buckets.get("2024-02", [])] == ["leap-ok"]
    assert {r["id"] for r in buckets["2024-01"]} == {"bad-feb30", "bad-month13"}
    assert [r["id"] for r in buckets["2023-01"]] == ["bad-nonleap"]
    for bad_row in buckets["2024-01"] + buckets["2023-01"]:
        assert bad_row["published"] in ("2024-01-01", "2023-01-01")
