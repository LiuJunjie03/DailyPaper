"""Regression tests for 2026-12-10 post-82b7543 review (Items #1-#7 + journal input validation)."""

from __future__ import annotations

import copy
import datetime as dt
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import chinese_pipeline, health_monitor, storage
from daily_paper.sources import openreview_fetcher
import archive_guard
import enrich_metadata
import fetch_papers
import reclassify_papers


class _SimulatedCrash(RuntimeError):
    """Simulated crash mid-transaction."""


def _paper(pid: str, pub: str, title: str = "", **extra) -> dict:
    rec = {
        "id": pid,
        "title": title or f"Physics-informed Navier-Stokes solver {pid}",
        "authors": "A. Author",
        "abstract": "Turbulent Navier-Stokes computational fluid dynamics simulation.",
        "published": pub,
        "source": "crossref",
        "doi": f"10.1016/j.jcp.2026.{pid.replace('-', '')}",
        "publication_type": "journal",
        "is_preprint": False,
        "tags": ["流体力学", "流体力学 / 智能CFD"],
    }
    rec.update(extra)
    return rec


def _epoch_ms(ymd: str) -> int:
    return int(dt.datetime.strptime(ymd, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


# ═══════════════════════════════════════════════════════════
# #1 & #2: 全入口事务提交 + 中断后换真实入口新增再多次恢复
# ═══════════════════════════════════════════════════════════

def test_post_1_save_monthly_data_swap_and_one_way_partial_bucket_crash_recovery(tmp_path):
    # (a) 两个非空月份互换 A <-> B，在第二个分桶 write_month_json 中断 -> 恢复后 A、B 均不丢
    swap_dir = tmp_path / "swap"
    a_new = _paper("A", "2025-02-10")
    b_new = _paper("B", "2025-01-12")
    storage.save_monthly_data({"2025-01": [_paper("A", "2025-01-10")], "2025-02": [_paper("B", "2025-02-12")]}, str(swap_dir))

    real_wmj = storage.write_month_json
    calls = 0

    def crash_on_second(path, rows):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise _SimulatedCrash("crash on second bucket write")
        return real_wmj(path, rows)

    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            storage.save_monthly_data({"2025-01": [b_new], "2025-02": [a_new]}, str(swap_dir))

    assert (swap_dir / storage.MIGRATION_JOURNAL_NAME).is_file()
    assert storage.recover_pending_migration(swap_dir) is True
    assert storage.recover_pending_migration(swap_dir) is False
    buckets = storage.load_monthly_data(str(swap_dir))
    assert [r["id"] for r in buckets["2025-01"]] == ["B"]
    assert [r["id"] for r in buckets["2025-02"]] == ["A"]

    # (b) 源桶保留另一论文 stay-1 的单向迁移在第二个分桶中断 -> 恢复后不重复、不丢数
    oneway_dir = tmp_path / "oneway"
    storage.save_monthly_data(
        {"2025-01": [_paper("mig-1", "2025-01-05"), _paper("stay-1", "2025-01-20")], "2025-02": [_paper("keep-2", "2025-02-01")]},
        str(oneway_dir),
    )
    calls = 0
    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            storage.save_monthly_data(
                {
                    "2025-01": [_paper("stay-1", "2025-01-20")],
                    "2025-02": [_paper("keep-2", "2025-02-01"), _paper("mig-1", "2025-02-14")],
                },
                str(oneway_dir),
                only_months={"2025-01", "2025-02"},
            )
    assert storage.recover_pending_migration(oneway_dir) is True
    ob = storage.load_monthly_data(str(oneway_dir))
    assert [r["id"] for r in ob["2025-01"]] == ["stay-1"]
    assert sorted(r["id"] for r in ob["2025-02"]) == ["keep-2", "mig-1"]


def test_post_1_2_cross_entrypoint_crash_then_real_writers_then_repeat_recover(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))

    # Case A: 维护事务(含 A 迁往 2025-02)中断 -> 中文采集真实入口 merge_and_save 新增 C(也在 2025-02) -> 两次恢复 -> A、C 全部保留
    dir_cn = tmp_path / "cn_handoff"
    storage.save_monthly_data(
        {"2025-01": [_paper("A", "2025-01-01"), _paper("stay-a", "2025-01-18")]},
        str(dir_cn),
        rebuild_index=True,
    )
    real_wmj = storage.write_month_json
    step = 0

    def crash_on_second(path, rows):
        nonlocal step
        step += 1
        if step == 2:
            raise _SimulatedCrash("simulated crash mid-migration")
        return real_wmj(path, rows)

    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            storage.commit_monthly_buckets_transactional(
                dir_cn,
                {"2025-01": [_paper("stay-a", "2025-01-18")], "2025-02": [_paper("A", "2025-02-11")]},
                remove_empty=True,
            )

    assert (dir_cn / storage.MIGRATION_JOURNAL_NAME).is_file()

    cand_c = _paper(
        "C-cn",
        "2025-02-20",
        title="物理信息神经网络求解多相流界面动力学",
        abstract="基于物理信息神经网络的多相流数值模拟求解器研究。",
        source="official_chinese_journals",
        doi="10.1000/cn.c",
    )
    chinese_pipeline.merge_and_save([], [cand_c], dir_cn, cfg)

    # 即使之后再显式执行恢复（甚至调用两次），后续写入的 C 绝不可被旧日志抹掉
    assert storage.recover_pending_migration(dir_cn) is False
    assert storage.recover_pending_migration(dir_cn) is False

    disk_cn = storage.load_monthly_data(str(dir_cn))
    assert [r["id"] for r in disk_cn["2025-01"]] == ["stay-a"]
    assert sorted(r["id"] for r in disk_cn["2025-02"]) == ["A", "C-cn"]
    idx_cn = json.loads((dir_cn / "index.json").read_text(encoding="utf-8"))
    assert {e["month"]: e["count"] for e in idx_cn} == {"2025-01": 1, "2025-02": 2}

    # Case B1: 主采集真实入口 PaperFetcher.save_collected_papers 接力崩溃事务时，若旧日志重放第2桶中断 -> 未提前写 latest_run.json，再重跑可完整恢复
    dir_main_b1 = tmp_path / "main_handoff_replay_crash"
    storage.save_monthly_data(
        {"2026-01": [_paper("A-main", "2026-01-01"), _paper("stay-m", "2026-01-19")]},
        str(dir_main_b1),
        rebuild_index=True,
    )
    step = 0
    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            storage.commit_monthly_buckets_transactional(
                dir_main_b1,
                {"2026-01": [_paper("stay-m", "2026-01-19")], "2026-02": [_paper("A-main", "2026-02-15")]},
                remove_empty=True,
            )

    fetcher_b1 = fetch_papers.PaperFetcher(str(ROOT / "config.yaml"))
    fetcher_b1.config["output"]["data_dir"] = str(dir_main_b1)
    fetcher_b1.config["pdf_enrich"] = {"enabled": False}
    fetcher_b1.set_run_mode("daily")
    cand_d = _paper("D-main", "2026-02-22", doi="10.1016/j.jcp.2026.9991")
    cand_e = _paper("E-main", "2026-03-04", doi="10.1016/j.jcp.2026.9992")

    step = 0
    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            fetcher_b1.save_collected_papers([cand_d, cand_e])
    assert not (dir_main_b1 / "latest_run.json").exists()
    assert (dir_main_b1 / storage.MIGRATION_JOURNAL_NAME).is_file()

    fetcher_b1.save_collected_papers([cand_d, cand_e])
    assert storage.recover_pending_migration(dir_main_b1) is False
    assert storage.recover_pending_migration(dir_main_b1) is False
    disk_b1 = storage.load_monthly_data(str(dir_main_b1))
    assert {r["id"] for rows in disk_b1.values() for r in rows} == {"A-main", "stay-m", "D-main", "E-main"}
    assert "A-main" in {r["id"] for r in disk_b1["2026-02"]}
    assert (dir_main_b1 / "latest_run.json").is_file()

    # Case B2: 独立覆盖“旧日志先恢复完成 -> 主采集自身第2桶写盘中断 -> 显式两次 recover_pending_migration 完整收口”
    dir_main_b2 = tmp_path / "main_handoff_commit_crash"
    storage.save_monthly_data(
        {"2026-01": [_paper("A-main", "2026-01-01"), _paper("stay-m", "2026-01-19")]},
        str(dir_main_b2),
        rebuild_index=True,
    )
    step = 0
    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            storage.commit_monthly_buckets_transactional(
                dir_main_b2,
                {"2026-01": [_paper("stay-m", "2026-01-19")], "2026-02": [_paper("A-main", "2026-02-15")]},
                remove_empty=True,
            )

    fetcher_b2 = fetch_papers.PaperFetcher(str(ROOT / "config.yaml"))
    fetcher_b2.config["output"]["data_dir"] = str(dir_main_b2)
    fetcher_b2.config["pdf_enrich"] = {"enabled": False}
    fetcher_b2.set_run_mode("daily")

    # 让前置 recover_pending_migration 正常执行，仅在 PaperFetcher 自身 commit_monthly_buckets_transactional 的第2桶写盘时崩溃
    orig_commit = storage.commit_monthly_buckets_transactional

    def crash_on_second_bucket_during_main_commit(*args, **kwargs):
        nonlocal step
        step = 0
        with patch.object(storage, "write_month_json", side_effect=crash_on_second):
            return orig_commit(*args, **kwargs)

    with patch.object(fetch_papers, "commit_monthly_buckets_transactional", side_effect=crash_on_second_bucket_during_main_commit):
        with pytest.raises(_SimulatedCrash):
            fetcher_b2.save_collected_papers([cand_d, cand_e])

    assert not (dir_main_b2 / "latest_run.json").exists()
    assert (dir_main_b2 / storage.MIGRATION_JOURNAL_NAME).is_file()
    assert storage.recover_pending_migration(dir_main_b2) is True
    assert storage.recover_pending_migration(dir_main_b2) is False
    disk_main = storage.load_monthly_data(str(dir_main_b2))
    assert {r["id"] for rows in disk_main.values() for r in rows} == {"A-main", "stay-m", "D-main", "E-main"}
    assert "A-main" in {r["id"] for r in disk_main["2026-02"]}
    assert "D-main" in {r["id"] for r in disk_main["2026-02"]}
    assert "E-main" in {r["id"] for r in disk_main["2026-03"]}
    idx_b2 = json.loads((dir_main_b2 / "index.json").read_text(encoding="utf-8"))
    assert {e["month"]: e["count"] for e in idx_b2} == {"2026-01": 1, "2026-02": 2, "2026-03": 1}


# ═══════════════════════════════════════════════════════════
# #3 & 日志校验: apply_delta_bundle 原子提交 + 非法日志防护
# ═══════════════════════════════════════════════════════════

def test_post_3_apply_delta_does_not_leak_latest_run_before_commit_and_recovers(tmp_path):
    delta = {
        "delta_records": [
            {"op": "insert", "record": _paper("p1", "2026-12-09")},
        ],
        "latest_run": {
            "date": "2026-12-10",
            "last_daily_date": "2026-12-10",
            "updated_at": "2026-12-10 12:00:00 UTC",
            "classifier_version": "ver-ok",
            "run_mode": "daily",
        },
        "pipeline_health": {
            "max_days": 14,
            "history": [{"date": "2026-12-10", "elapsed_seconds": 50.0, "s2_queries_total": 5, "s2_queries_succeeded": 5}],
        },
    }

    # Crash point 1: failure before writing journal
    d1 = tmp_path / "fail_before_journal"
    real_wjc = storage.write_json_if_changed

    def fail_on_journal(path, obj):
        if Path(path).name == storage.MIGRATION_JOURNAL_NAME:
            raise _SimulatedCrash("journal write failed")
        return real_wjc(path, obj)

    with patch.object(storage, "write_json_if_changed", side_effect=fail_on_journal):
        with pytest.raises(_SimulatedCrash):
            archive_guard.apply_delta_bundle(delta, d1)
    assert not (d1 / "latest_run.json").exists()
    assert not (d1 / "index.json").exists()
    assert not (d1 / "2026-12.json").exists()

    # Crash point 2: failure after bucket write, before index build -> NO latest_run.json yet, recovers cleanly
    d2 = tmp_path / "fail_before_index"
    with patch.object(storage, "build_month_index", side_effect=_SimulatedCrash("index failed")):
        with pytest.raises(_SimulatedCrash):
            archive_guard.apply_delta_bundle(delta, d2)
    assert (d2 / storage.MIGRATION_JOURNAL_NAME).is_file()
    assert not (d2 / "latest_run.json").exists()
    assert storage.recover_pending_migration(d2) is True
    assert [r["id"] for r in storage.load_monthly_data(str(d2))["2026-12"]] == ["p1"]
    assert json.loads((d2 / "latest_run.json").read_text("utf-8"))["date"] == "2026-12-10"
    assert json.loads((d2 / "index.json").read_text("utf-8"))[0]["count"] == 1

    # Crash point 3: failure after index build, right on latest_run.json -> recovers latest_run cleanly
    d3 = tmp_path / "fail_on_latest_run"

    def fail_on_lr(path, obj):
        if Path(path).name == "latest_run.json":
            raise _SimulatedCrash("latest_run write failed")
        return real_wjc(path, obj)

    with patch.object(storage, "write_json_if_changed", side_effect=fail_on_lr):
        with pytest.raises(_SimulatedCrash):
            archive_guard.apply_delta_bundle(delta, d3)
    assert not (d3 / "latest_run.json").exists()
    assert storage.recover_pending_migration(d3) is True
    assert json.loads((d3 / "latest_run.json").read_text("utf-8"))["classifier_version"] == "ver-ok"


@pytest.mark.parametrize(
    "bad_journal",
    [
        {"version": 2, "buckets": {"2026-12": []}},
        {"version": 1, "buckets": {"../evil": []}},
        {"version": 1, "buckets": {"2026-12": {"not": "a-list"}}},
        {"version": 1, "buckets": {"2026-12": ["not-a-dict"]}},
        {"version": 1, "buckets": {"2026-12": []}, "extra_files": {"evil.json": {}}},
    ],
)
def test_post_journal_validation_rejects_corrupted_journal_without_touching_disk(tmp_path, bad_journal):
    seed = _paper("keep-me", "2026-12-01")
    storage.save_monthly_data({"2026-12": [seed]}, str(tmp_path), rebuild_index=True)
    jpath = tmp_path / storage.MIGRATION_JOURNAL_NAME
    jpath.write_text(json.dumps(bad_journal), encoding="utf-8")

    with pytest.raises(ValueError):
        storage.recover_pending_migration(tmp_path)

    # Corrupt journal preserved untouched and existing 2026-12.json preserved intact!
    assert jpath.is_file()
    assert [r["id"] for r in storage.load_monthly_data(str(tmp_path))["2026-12"]] == ["keep-me"]


# ═══════════════════════════════════════════════════════════
# #4: OpenReview 旧论文导入日不能再被当成精确发表日
# ═══════════════════════════════════════════════════════════

def test_post_4_openreview_public_import_dates_and_legitimate_dec31_distinction():
    # 1) CoRR 2020 + ignored 2020-12-31 pdate + 2025-08-17 cdate -> year approximate 2020-01-01 + openreview_created_date
    pub, st, prec, raw, created = openreview_fetcher._resolve_note_published_date(
        {"pdate": _epoch_ms("2020-12-31"), "cdate": _epoch_ms("2025-08-17")},
        venue="CoRR 2020",
        venueid="OpenReview.net/Public_Article",
    )
    assert (pub, st, prec, raw, created) == ("2020-01-01", "approximate", "year", "2020", "2025-08-17")

    # 2) Old conference (ICML 2023) imported late without pdate, non-first-of-month cdate
    pub2, st2, prec2, raw2, created2 = openreview_fetcher._resolve_note_published_date(
        {"pdate": None, "cdate": _epoch_ms("2025-08-17")},
        venue="ICML 2023",
        venueid="ICML.cc/2023/Conference",
    )
    assert (pub2, st2, prec2, raw2, created2) == ("2023-01-01", "approximate", "year", "2023", "2025-08-17")

    # 3) Public_Article without year in venue & non-1st-of-month cdate -> NEVER reliable/day
    pub3, st3, prec3, raw3, created3 = openreview_fetcher._resolve_note_published_date(
        {"pdate": None, "cdate": _epoch_ms("2025-08-17")},
        venue="CoRR",
        venueid="OpenReview.net/Public_Article",
    )
    assert (pub3, st3, prec3, created3) == ("2025-08-17", "approximate", "unknown", "2025-08-17")

    # 4) Independently corroborated Dec-31 publication (native venue OR odate == pdate) stays reliable/day
    pub4, st4, prec4, _, _ = openreview_fetcher._resolve_note_published_date(
        {"pdate": _epoch_ms("2025-12-31"), "cdate": _epoch_ms("2025-09-01")},
        venue="TMLR 2025",
        venueid="TMLR",
    )
    assert (pub4, st4, prec4) == ("2025-12-31", "reliable", "day")

    pub5, st5, prec5, _, _ = openreview_fetcher._resolve_note_published_date(
        {"pdate": _epoch_ms("2025-12-31"), "odate": _epoch_ms("2025-12-31"), "cdate": _epoch_ms("2025-06-01")},
        venue="CoRR 2025",
        venueid="OpenReview.net/Public_Article",
    )
    assert (pub5, st5, prec5) == ("2025-12-31", "reliable", "day")


# ═══════════════════════════════════════════════════════════
# #5: 慢查询字段级冲突保护、期间迁桶定位、重分类最新正文重算
# ═══════════════════════════════════════════════════════════

def test_post_5_enrich_field_conflict_cross_bucket_move_and_reclassify_stale_text(tmp_path, monkeypatch):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))

    # Part A: enrich_metadata conflict protection & concurrent cross-bucket move
    p_conflict = {
        "id": "p-conflict",
        "title": "Navier-Stokes neural surrogate",
        "authors": "A. Author",
        "abstract": "",
        "published": "2025",
        "date_status": "year_only",
        "date_precision": "year",
        "doi": "10.1016/j.jcp.2025.200",
    }
    p_moved = {
        "id": "p-moved",
        "title": "Compressible shock solver",
        "authors": "B. Author",
        "abstract": "",
        "published": "2025",
        "date_status": "year_only",
        "date_precision": "year",
        "doi": "10.1016/j.jcp.2025.201",
    }
    storage.save_monthly_data({"2025-unk": [p_conflict, p_moved]}, str(tmp_path), rebuild_index=True)

    calls = 0

    def slow_date_fetcher(paper):
        nonlocal calls
        calls += 1
        if calls == 1:
            # While slow network lookup ran, another task updated p-conflict with reliable day date + abstract,
            # AND migrated p-moved into 2025-07!
            p_c_newer = dict(p_conflict)
            p_c_newer.update({
                "published": "2025-06-15",
                "date_status": "reliable",
                "date_precision": "day",
                "date_source": "crossref",
                "abstract": "Verified reliable abstract with sufficient scientific content length for computational fluid dynamics turbulence closure modeling.",
                "abstract_status": "complete",
            })
            p_m_newer = dict(p_moved)
            p_m_newer.update({"published": "2025-07-08", "date_status": "reliable", "date_precision": "day"})
            storage.commit_monthly_buckets_transactional(
                tmp_path,
                {"2025-unk": [], "2025-06": [p_c_newer], "2025-07": [p_m_newer]},
                remove_empty=True,
            )
        if paper["id"] == "p-conflict":
            # Stale approximate date must NOT overwrite concurrent reliable date!
            return ("2025-04-01", {"date_source": "openalex"})
        return None

    def slow_abs_fetcher(paper):
        if paper["id"] == "p-conflict":
            return ("Older approximate abstract fetched before conflict check.", {"abstract_source": "s2"})
        if paper["id"] == "p-moved":
            return ("Recovered abstract written to migrated destination bucket cleanly.", {"abstract_source": "crossref"})
        return None

    enricher = enrich_metadata.MetadataEnricher(data_dir=tmp_path, delay=0)
    monkeypatch.setattr(enrich_metadata, "DATE_FETCHERS", [slow_date_fetcher])
    monkeypatch.setattr(enrich_metadata, "ABSTRACT_FETCHERS", [slow_abs_fetcher])
    enricher.run(dry_run=False)

    assert enricher.stats["date_skipped_conflict"] == 1
    assert enricher.stats["abstract_skipped_conflict"] == 1
    assert enricher.stats["abstract_written"] == 1

    buckets = storage.load_monthly_data(str(tmp_path))
    rec_c = next(r for r in buckets["2025-06"] if r["id"] == "p-conflict")
    assert rec_c["published"] == "2025-06-15" and rec_c["date_status"] == "reliable"
    assert rec_c["abstract"].startswith("Verified reliable abstract")
    rec_m = next(r for r in buckets["2025-07"] if r["id"] == "p-moved")
    assert rec_m["abstract"].startswith("Recovered abstract written to migrated")

    # Part B: reclassify_papers recalculates from disk when title/abstract changed between Phase 1 and Phase 2
    r_dir = tmp_path / "recls"
    storage.save_monthly_data(
        {
            "2026-04": [
                {
                    "id": "rc-1",
                    "title": "Generic ML method",
                    "abstract": "",
                    "published": "2026-04-05",
                    "tags": [],
                }
            ]
        },
        str(r_dir),
        rebuild_index=True,
    )
    orig_classify = reclassify_papers.classify_paper
    injected = False

    def spy_classify(paper, c):
        nonlocal injected
        res = orig_classify(paper, c)
        if not injected and paper.get("id") == "rc-1":
            injected = True
            # Concurrent writer enriches rc-1 abstract with explicit Smart-CFD text before Phase 2 lock!
            storage.commit_monthly_buckets_transactional(
                r_dir,
                {
                    "2026-04": [
                        {
                            "id": "rc-1",
                            "title": "Physics-informed neural operator for compressible CFD turbulence",
                            "abstract": "Surrogate neural operator predicting Navier-Stokes turbulent flow fields.",
                            "published": "2026-04-05",
                            "tags": [],
                        }
                    ]
                },
                remove_empty=False,
            )
        return res

    monkeypatch.setattr(reclassify_papers, "classify_paper", spy_classify)
    reclassify_papers.reclassify(str(r_dir), cfg)
    rec_rc = storage.load_monthly_data(str(r_dir))["2026-04"][0]
    assert "流体力学 / 智能CFD" in rec_rc["tags"]


# ═══════════════════════════════════════════════════════════
# #6 & #7: 健康运行模式隔离 + 合并告警严格对齐项目配置
# ═══════════════════════════════════════════════════════════

def test_post_6_and_7_health_run_mode_isolation_and_config_aligned_merge(tmp_path):
    custom_cfg = {
        "health_alerts": {
            "history_days": 5,
            "s2_min_queries_succeeded": 3,
            "s2_low_streak_days": 3,
            "openalex_max_daily_credits": 2000,
            "backoff_growth_streak_days": 7,
            "max_elapsed_seconds": 100.0,
        }
    }

    # Pre-fill 6 prior daily entries + today daily failing S2 + exceeding custom 100s runtime
    for day in range(4, 10):
        health_monitor.record_and_check_pipeline_health(
            tmp_path,
            {"date": f"2026-12-{day:02d}", "run_mode": "daily", "elapsed_seconds": 60.0, "s2_queries_total": 10, "s2_queries_succeeded": 10},
            custom_cfg,
        )
    health_monitor.record_and_check_pipeline_health(
        tmp_path,
        {"date": "2026-12-10", "run_mode": "daily", "elapsed_seconds": 180.0, "s2_queries_total": 10, "s2_queries_succeeded": 0, "failed_enabled_sources": ["Semantic Scholar"]},
        custom_cfg,
    )
    # Now a local --only-sources subset run succeeds quickly -> MUST NOT overwrite 2026-12-10 daily row or clear alerts!
    health_monitor.record_and_check_pipeline_health(
        tmp_path,
        {"date": "2026-12-10", "run_mode": "subset", "elapsed_seconds": 20.0, "s2_queries_total": 0, "s2_queries_succeeded": 0, "failed_enabled_sources": []},
        custom_cfg,
    )

    ph_after_sub = json.loads((tmp_path / "pipeline_health.json").read_text("utf-8"))
    assert len(ph_after_sub["history"]) == 5  # history_days=5 honored
    assert ph_after_sub["history"][-1]["date"] == "2026-12-10"
    assert ph_after_sub["history"][-1]["s2_queries_succeeded"] == 0
    assert ph_after_sub["aux_history"][-1]["run_mode"] == "subset"
    alert_titles = {a["title"] for a in ph_after_sub["latest_alerts"]}
    assert "Pipeline Health: Enabled Source Zero Success" in alert_titles
    assert "Pipeline Health: Runtime Exceeded Threshold" in alert_titles

    # Reverse order: subset runs first on a clean day, then daily arrives
    rev_dir = tmp_path / "rev"
    rev_dir.mkdir()
    health_monitor.record_and_check_pipeline_health(
        rev_dir,
        {"date": "2026-12-10", "run_mode": "subset", "elapsed_seconds": 20.0, "s2_queries_total": 0, "s2_queries_succeeded": 0},
        custom_cfg,
    )
    health_monitor.record_and_check_pipeline_health(
        rev_dir,
        {"date": "2026-12-10", "run_mode": "daily", "elapsed_seconds": 180.0, "s2_queries_total": 10, "s2_queries_succeeded": 0},
        custom_cfg,
    )
    ph_rev = json.loads((rev_dir / "pipeline_health.json").read_text("utf-8"))
    assert len(ph_rev["history"]) == 1 and ph_rev["history"][0]["run_mode"] == "daily"
    assert len(ph_rev["aux_history"]) == 1 and ph_rev["aux_history"][0]["run_mode"] == "subset"

    # #7: archive_guard merge uses the exact same non-default config thresholds (100s & 5 days)
    merged_dir = tmp_path / "merged_delta"
    archive_guard.apply_delta_bundle(
        {"delta_records": [], "pipeline_health": ph_after_sub},
        merged_dir,
        config=custom_cfg,
    )
    ph_merged = json.loads((merged_dir / "pipeline_health.json").read_text("utf-8"))
    assert ph_merged["max_days"] == 5
    assert len(ph_merged["history"]) == 5
    assert {a["title"] for a in ph_merged["latest_alerts"]} == alert_titles
