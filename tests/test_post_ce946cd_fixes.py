"""Regression tests for 2026-12-10 post-ce946cd review (Items #1-#6)."""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
from pathlib import Path
import subprocess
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

from daily_paper import health_monitor, storage
import backfill_first_seen_from_git
import fetch_papers
import repair_publication_dates
import update_venue


class _SimulatedCrash(RuntimeError):
    """Simulated crash mid-transaction."""


def _paper(pid: str, pub: str, title: str = "", **extra) -> dict:
    rec = {
        "id": pid,
        "title": title or f"Physics-informed Navier-Stokes solver {pid}",
        "authors": "A. Author",
        "abstract": "Turbulent Navier-Stokes computational fluid dynamics simulation with neural operators.",
        "published": pub,
        "source": "arxiv",
        "publication_type": "preprint",
        "is_preprint": True,
        "tags": ["机器学习", "流体力学", "流体力学 / 智能CFD"],
        "primary_domain": "流体力学 / 智能CFD",
    }
    rec.update(extra)
    return rec


# ═══════════════════════════════════════════════════════════
# #1: 旧日期维护脚本统一事务锁协议 + 导入无副作用
# ═══════════════════════════════════════════════════════════

def test_ce946cd_1_legacy_date_scripts_import_safe_and_concurrent_safe(tmp_path, monkeypatch):
    # (a) 仅导入 fix_dates / fix_dates_batch 绝不发起任何网络请求或写磁盘
    import fix_dates
    import fix_dates_batch

    net_calls = []
    monkeypatch.setattr(fix_dates.requests, "get", lambda *a, **kw: net_calls.append(a))
    importlib.reload(fix_dates)
    importlib.reload(fix_dates_batch)
    assert net_calls == []

    # (b) 完整复现报告交错场景：临时目录放一月占位记录 A -> 查询三月日期期间，独立子进程调用真实中文采集入口新增一月 C
    # 最终 2026-01.json 仅有 C，2026-03.json 仅有 A，index.json 计数均为 1
    d_interleave = tmp_path / "fix_dates_interleave"
    data_dir = d_interleave / "data"
    rec_a = _paper(
        "A-jan-placeholder",
        "2026-01-01",
        doi="10.1016/j.jcp.2026.10001",
        source="crossref",
        publication_type="journal",
        is_preprint=False,
    )
    storage.save_monthly_data({"2026-01": [rec_a]}, str(data_dir), rebuild_index=True)

    child_code = f"""
import pathlib, sys, yaml
sys.path.insert(0, {str(ROOT)!r})
from daily_paper import chinese_pipeline
cfg = yaml.safe_load(pathlib.Path({str(ROOT / 'config.yaml')!r}).read_text('utf-8'))
cand_c = {{
    'id': 'C-cn-interleaved',
    'title': '物理信息神经网络求解超声速燃烧湍流流场',
    'authors': '李明',
    'abstract': '基于物理信息神经网络的多物理场计算流体力学数值模拟方法。',
    'published': '2026-01-18',
    'source': 'official_chinese_journals',
    'doi': '10.1000/cn.interleaved.c',
    'publication_type': 'journal',
    'is_preprint': False,
}}
chinese_pipeline.merge_and_save([], [cand_c], pathlib.Path({str(data_dir)!r}), cfg)
"""
    child_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

    def fake_crossref(doi: str) -> str | None:
        proc = subprocess.run(
            [sys.executable, "-c", child_code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=child_env,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return "2026-03-14"

    monkeypatch.chdir(d_interleave)
    with patch.object(fix_dates, "fetch_crossref_date", side_effect=fake_crossref):
        summary = fix_dates.run_fix_dates(delay_crossref=0.0, delay_s2=0.0)

    assert summary["updated"] == 1
    assert summary["migrated"] == 1
    buckets = storage.load_monthly_data(str(data_dir))
    assert [r["id"] for r in buckets["2026-01"]] == ["C-cn-interleaved"]
    assert [r["id"] for r in buckets["2026-03"]] == ["A-jan-placeholder"]
    assert buckets["2026-03"][0]["published"] == "2026-03-14"
    idx = json.loads((data_dir / "index.json").read_text(encoding="utf-8"))
    assert {e["month"]: e["count"] for e in idx} == {"2026-01": 1, "2026-03": 1}

    # (c) fix_dates_batch 通过 --data-dir 运行同样支持跨桶迁移与事务提交
    d_batch = tmp_path / "batch_dir"
    rec_b = _paper("B-batch", "2026-01-01", doi="10.1016/j.jcp.2026.10002", source="crossref", publication_type="journal", is_preprint=False)
    storage.save_monthly_data({"2026-01": [rec_b]}, str(d_batch), rebuild_index=True)
    with patch.object(fix_dates_batch, "find_date", return_value="2026-04-09"):
        res_b = fix_dates_batch.run_fix_dates_batch(d_batch, months=("2026-01",), delay=0.0)
    assert res_b["migrated"] == 1
    buckets_b = storage.load_monthly_data(str(d_batch))
    assert "2026-01" not in buckets_b
    assert [r["id"] for r in buckets_b["2026-04"]] == ["B-batch"]

    # (d) backfill_first_seen_from_git 使用事务提交且两桶中断可恢复
    d_bf = tmp_path / "bf_git"
    p_b1 = _paper("bf-1", "2026-01-10")
    p_b2 = _paper("bf-2", "2026-02-12")
    storage.save_monthly_data({"2026-01": [p_b1], "2026-02": [p_b2]}, str(d_bf), rebuild_index=True)
    fake_commits = [
        {"sha": "seed0000000", "date": "2026-01-01", "subject": "init", "blobs": []},
        {"sha": "day20000000", "date": "2026-12-05", "subject": "Auto update papers - 2026-12-05", "blobs": [("2026-01.json", "b1"), ("2026-02.json", "b2")]},
    ]
    fake_blobs = {"b1": [p_b1], "b2": [p_b2]}

    step = 0
    real_wmj = storage.write_month_json

    def crash_on_second(path, rows):
        nonlocal step
        step += 1
        if step == 2:
            raise _SimulatedCrash("crash during backfill commit")
        return real_wmj(path, rows)

    with patch.object(backfill_first_seen_from_git, "parse_git_data_commits", return_value=fake_commits):
        with patch.object(backfill_first_seen_from_git, "batch_read_json_blobs", return_value=fake_blobs):
            with patch.object(backfill_first_seen_from_git.subprocess, "check_output", return_value=""):
                with patch.object(storage, "write_month_json", side_effect=crash_on_second):
                    with pytest.raises(_SimulatedCrash):
                        backfill_first_seen_from_git.backfill_from_git(ROOT, d_bf, dry_run=False)
    assert storage.recover_pending_migration(d_bf) is True
    after_bf = storage.load_monthly_data(str(d_bf))
    assert after_bf["2026-01"][0]["first_seen"] == "2026-12-05"
    assert after_bf["2026-02"][0]["first_seen"] == "2026-12-05"


# ═══════════════════════════════════════════════════════════
# #2: 生产端与消费端共享回执信封及完整来源身份校验
# ═══════════════════════════════════════════════════════════

def test_ce946cd_2_staged_envelope_roundtrip_and_incomplete_receipt_rejection(tmp_path, monkeypatch):
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    base_cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    real_fetcher_cls = fetch_papers.PaperFetcher

    def _make_fetcher(data_dir: Path, *, enabled_only: tuple[str, ...] = ("arxiv", "crossref")):
        f = real_fetcher_cls.__new__(real_fetcher_cls)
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
        f._is_subset_run = False
        f._is_historical_backfill = False
        f.run_mode = "daily"
        return f

    # (a) 生产端 --collect-output -> 消费端 --apply-input 真实往返（合法全启用来源零新增可推进 daily 标记）
    from daily_paper.sources import crossref_fetcher
    d_ok = tmp_path / "roundtrip_empty"
    d_ok.mkdir()
    staged_file = tmp_path / "staged_ok.json"
    prod_fetcher = _make_fetcher(d_ok)
    prod_fetcher.config["sources"]["crossref"]["queries"] = ["fluid-empty-test"]
    prod_fetcher.config["sources"]["crossref"]["days_back"] = 3
    prod_fetcher.config["sources"]["crossref"]["chinese_journal_issns"] = []
    prod_fetcher.config["sources"]["crossref"]["chinese_journal_queries"] = []
    prod_fetcher.fetch_arxiv_papers = lambda: []
    monkeypatch.setattr(crossref_fetcher, "request_json", lambda *a, **kw: {"message": {"items": []}})
    prod_fetcher._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: prod_fetcher)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--collect-output", str(staged_file)])
    fetch_papers.main()

    produced = json.loads(staged_file.read_text(encoding="utf-8"))
    assert produced["schema"] == fetch_papers.STAGED_ENVELOPE_SCHEMA
    assert [r["source"] for r in produced["meta"]["source_health"]] == ["ArXiv", "Crossref"]

    cons_fetcher = _make_fetcher(d_ok)
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_fetcher)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(staged_file)])
    fetch_papers.main()
    lr_ok = json.loads((d_ok / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_ok["date"] == beijing_today
    assert lr_ok["run_mode"] == "daily"

    # (b) 反例：缺来源名 empty / 未知来源 / 仅部分启用来源 / papers_sha256 被篡改 / 过期日期 -> 绝不生成标记
    bad_cases = [
        ("missing_source_name", [{"source": "", "status": "empty", "count": 0}, {"source": "Crossref", "status": "empty", "count": 0}], beijing_today, None),
        ("no_source_key", [{"status": "empty", "count": 0}], beijing_today, None),
        ("unknown_source", [{"source": "RogueSrc", "status": "empty", "count": 0}, {"source": "Crossref", "status": "empty", "count": 0}], beijing_today, None),
        ("partial_enabled_subset", [{"source": "ArXiv", "status": "empty", "count": 0}], beijing_today, None),
        ("stale_date", [{"source": "ArXiv", "status": "empty", "count": 0}, {"source": "Crossref", "status": "empty", "count": 0}], "2026-12-09", None),
        ("digest_tampered", [{"source": "ArXiv", "status": "empty", "count": 0}, {"source": "Crossref", "status": "empty", "count": 0}], beijing_today, "tamper_digest"),
    ]
    for label, sh, cdate, mutate in bad_cases:
        d_bad = tmp_path / f"bad_{label}"
        d_bad.mkdir()
        f_bad = _make_fetcher(d_bad)
        payload = fetch_papers.build_staged_payload(
            [],
            run_mode="daily",
            collected_date_bj=cdate,
            source_health=sh,
            config=f_bad.config,
        )
        if mutate == "tamper_digest":
            payload["meta"]["papers_sha256"] = "0" * 64
        bf = tmp_path / f"staged_{label}.json"
        bf.write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda f=f_bad: f)
        monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "daily", "--apply-input", str(bf)])
        if mutate == "tamper_digest":
            with pytest.raises(SystemExit) as exc_info:
                fetch_papers.main()
            assert exc_info.value.code == 1
        else:
            fetch_papers.main()
        assert not (d_bad / "latest_run.json").exists(), f"Should reject {label}"

    # (c) --run-mode backfill --month 往返：论文落盘但不伪造 daily 日期
    d_bf = tmp_path / "roundtrip_backfill"
    d_bf.mkdir()
    bf_staged = tmp_path / "staged_bf.json"
    cand_bf = _paper("bf-roundtrip-1", "2026-02-10", doi="10.1016/j.jcp.2026.77701", is_preprint=False, publication_type="journal")
    prod_bf = _make_fetcher(d_bf, enabled_only=("arxiv",))
    prod_bf.fetch_arxiv_papers = lambda: [cand_bf]
    prod_bf._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", lambda *_a, **_kw: None)
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: prod_bf)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "backfill", "--month", "2026-02", "--collect-output", str(bf_staged)])
    fetch_papers.main()

    cons_bf = _make_fetcher(d_bf, enabled_only=("arxiv",))
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: cons_bf)
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--run-mode", "backfill", "--month", "2026-02", "--apply-input", str(bf_staged)])
    fetch_papers.main()
    assert len(storage.load_monthly_data(str(d_bf))["2026-02"]) == 1
    lr_bf = json.loads((d_bf / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_bf["last_daily_date"] == ""


# ═══════════════════════════════════════════════════════════
# #3: 健康写入前先恢复旧事务日志，防止重放覆盖后续日更告警
# ═══════════════════════════════════════════════════════════

def test_ce946cd_3_health_write_recovers_pending_journal_before_merge(tmp_path):
    d_hp = tmp_path / "health_journal_handoff"
    d_hp.mkdir()

    old_health_payload = {
        "max_days": 14,
        "latest_alerts": [],
        "history": [
            {
                "date": "2026-12-09",
                "run_mode": "daily",
                "updated_at": "2026-12-09 09:30:00 UTC",
                "elapsed_seconds": 80.0,
                "s2_queries_total": 10,
                "s2_queries_succeeded": 10,
                "openalex_credits_used": 50,
            }
        ],
    }
    journal_payload = {
        "version": 1,
        "remove_empty": False,
        "rebuild_index": True,
        "classifier_version": "",
        "buckets": {"2026-12": [_paper("tx-p1", "2026-12-09")]},
        "extra_files": {"pipeline_health.json": old_health_payload},
    }
    (d_hp / storage.MIGRATION_JOURNAL_NAME).write_text(json.dumps(journal_payload), encoding="utf-8")

    # 在旧日志尚未恢复清理的情况下，健康入口直接保存新一天的 S2 0/10 告警
    health_monitor.record_and_check_pipeline_health(
        d_hp,
        {
            "date": "2026-12-10",
            "run_mode": "daily",
            "updated_at": "2026-12-10 09:30:00 UTC",
            "elapsed_seconds": 120.0,
            "s2_queries_total": 10,
            "s2_queries_succeeded": 0,
            "s2_deferred_recovered": 0,
            "openalex_credits_used": 90,
        },
    )

    # 再显式重复恢复两次：两天历史及最新 0/10 告警必须完好保留
    assert storage.recover_pending_migration(d_hp) is False
    assert storage.recover_pending_migration(d_hp) is False

    final_hp = health_monitor.load_health_payload(d_hp)
    assert [h["date"] for h in final_hp["history"]] == ["2026-12-09", "2026-12-10"]
    assert final_hp["history"][1]["s2_queries_succeeded"] == 0
    assert any("0/10" in a["message"] for a in final_hp.get("latest_alerts", []))
    assert [r["id"] for r in storage.load_monthly_data(str(d_hp))["2026-12"]] == ["tx-p1"]


# ═══════════════════════════════════════════════════════════
# #4 & #5: 刊会备注否定/他文/修订语义 + 同句匹配返回 (venue, type, evidence)
# ═══════════════════════════════════════════════════════════

def test_ce946cd_4_and_5_comment_negation_other_work_revisions_and_same_sentence_type(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    confs = cfg["venues"]["conferences"]
    jours = cfg["venues"]["journals"]

    # #4: 否定与他文主语拦截 vs 修订后接收与正例识别
    assert update_venue.extract_venue_match_from_comment("Not accepted by NeurIPS 2026", conferences=confs, journals=jours) is None
    assert update_venue.extract_venue_match_from_comment("A related paper was published in Science.", conferences=confs, journals=jours) is None

    rev_match = update_venue.extract_venue_match_from_comment("After revisions, accepted by NeurIPS 2026", conferences=confs, journals=jours)
    assert rev_match is not None
    assert rev_match[0] == "NeurIPS 2026"
    assert rev_match[1] == "conference"

    rev_in_match = update_venue.extract_venue_match_from_comment("Accepted after minor revisions in Physics of Fluids", conferences=confs, journals=jours)
    assert rev_in_match is not None
    assert rev_in_match[0] == "Physics of Fluids"
    assert rev_in_match[1] == "journal"

    # #5: 成对回归：名称、类型与证据必须出自同一句，禁止“期刊句 + 会议句”拼出 (期刊名, conference)
    journal_first = "Published in Journal of Fluid Mechanics. Companion benchmark accepted in NeurIPS 2026."
    m_jf = update_venue.extract_venue_match_from_comment(journal_first, conferences=confs, journals=jours)
    assert m_jf == ("Journal of Fluid Mechanics", "journal", "Published in Journal of Fluid Mechanics.")

    conf_first = "Accepted in NeurIPS 2026. Prior analysis published in Journal of Fluid Mechanics."
    m_cf = update_venue.extract_venue_match_from_comment(conf_first, conferences=confs, journals=jours)
    assert m_cf == ("NeurIPS 2026", "conference", "Accepted in NeurIPS 2026.")

    # 端到端写回检查
    d_pair = tmp_path / "pair_same_sentence"
    storage.save_monthly_data(
        {
            "2026-11": [
                _paper("jf-1", "2026-11-10", comment=journal_first),
                _paper("cf-1", "2026-11-11", comment=conf_first),
            ]
        },
        str(d_pair),
        rebuild_index=True,
    )
    update_venue.update_papers_with_venue(d_pair, cfg)
    by_id = {r["id"]: r for r in storage.load_monthly_data(str(d_pair))["2026-11"]}
    assert by_id["jf-1"]["venue"] == "Journal of Fluid Mechanics"
    assert by_id["jf-1"]["publication_type"] == "journal"
    assert by_id["cf-1"]["venue"] == "NeurIPS 2026"
    assert by_id["cf-1"]["publication_type"] == "conference"


# ═══════════════════════════════════════════════════════════
# #6: --repair-false-formal 仅降级可追溯旧规则误匹配记录，保留不可追溯原字段
# ═══════════════════════════════════════════════════════════

def test_ce946cd_6_repair_false_formal_requires_traceable_legacy_evidence(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    d_trace = tmp_path / "traceable_repair"

    # 1) 备注仅有页数图数，无旧规则误匹配依据 -> 保留原字段，进入 needs_review
    pages_only = _paper(
        "pages-only-1",
        "2026-11-10",
        publication_types=["Preprint"],
        publication_type="journal",
        is_preprint=False,
        venue="Journal of Computational Physics",
        conference="Journal of Computational Physics",
        comment="12 pages, 5 figures",
    )
    # 2) venue 不在配置词表中（可能来自外部来源）-> 保留原字段，进入 needs_review
    off_vocab = _paper(
        "off-vocab-1",
        "2026-11-11",
        publication_types=["Preprint"],
        publication_type="journal",
        is_preprint=False,
        venue="External Unlisted Journal of Flows",
        conference="External Unlisted Journal of Flows",
        comment="Preliminary version uploaded to arXiv",
    )
    # 3) 可追溯旧规则将投稿意向升级为 JCP -> 精确自动降级并留存逐条证据
    traceable_bad = _paper(
        "traceable-1",
        "2026-11-12",
        publication_types=["Preprint"],
        publication_type="journal",
        is_preprint=False,
        venue="Journal of Computational Physics",
        conference="Journal of Computational Physics",
        comment="68 pages, 16 figures, to be submitted to Journal of Computational Physics",
    )
    storage.save_monthly_data({"2026-11": [pages_only, off_vocab, traceable_bad]}, str(d_trace), rebuild_index=True)

    res = update_venue.update_papers_with_venue(d_trace, cfg, repair_false_formal=True)
    assert res["repaired_false_formal"] == 1
    assert [r["id"] for r in res["repaired_records"]] == ["traceable-1"]
    assert res["needs_review_count"] == 2
    assert {r["id"] for r in res["needs_review_records"]} == {"pages-only-1", "off-vocab-1"}

    rows = {r["id"]: r for r in storage.load_monthly_data(str(d_trace))["2026-11"]}
    assert rows["pages-only-1"]["venue"] == "Journal of Computational Physics"
    assert rows["pages-only-1"]["is_preprint"] is False
    assert rows["off-vocab-1"]["venue"] == "External Unlisted Journal of Flows"
    assert rows["off-vocab-1"]["is_preprint"] is False
    assert rows["traceable-1"]["is_preprint"] is True
    assert rows["traceable-1"]["publication_type"] == "preprint"
    assert rows["traceable-1"]["venue"] == ""
