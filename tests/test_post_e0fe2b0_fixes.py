"""Regression tests for 2026-12-10 post-e0fe2b0 review (Items #1-#6)."""

from __future__ import annotations

import concurrent.futures
import copy
import datetime as dt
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

from daily_paper import chinese_pipeline, health_monitor, normalizer, storage
from daily_paper.classify import classify_paper
import clean_historical_data
import deduplicate_archive
import enrich_abstracts
import enrich_metadata
import fetch_papers
import migrate_categories
import reclassify_papers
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
# #1: update_venue 与四个离线维护脚本统一归档锁 + 事务协议
# ═══════════════════════════════════════════════════════════

def test_e0fe2b0_1_update_venue_and_maintenance_writers_preserve_concurrent_adds(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))

    # (a) update_venue 在锁外扫完目录与进入 archive_write_lock 之间，中文采集新增论文 C-cn -> 必须保留 C-cn
    d_uv = tmp_path / "uv_conc"
    paper_a = _paper(
        "2611.90001v1",
        "2026-11-10",
        comment="7 pages, 6 figures, accepted for publication in Physics of Fluids",
    )
    storage.save_monthly_data({"2026-11": [paper_a]}, str(d_uv), rebuild_index=True)

    cand_c = _paper(
        "C-cn",
        "2026-11-15",
        title="物理信息神经网络求解多相流界面动力学",
        abstract="基于物理信息神经网络的多相流数值模拟求解器研究。",
        source="official_chinese_journals",
        doi="10.1000/cn.uv.c",
        publication_type="journal",
        is_preprint=False,
    )
    real_lock = update_venue.archive_write_lock
    injected = False

    def lock_with_concurrent_writer(path, *args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            chinese_pipeline.merge_and_save([], [cand_c], d_uv, cfg)
        return real_lock(path, *args, **kwargs)

    with patch.object(update_venue, "archive_write_lock", side_effect=lock_with_concurrent_writer):
        res = update_venue.update_papers_with_venue(d_uv, cfg)

    assert res["updated"] == 1
    rows = storage.load_monthly_data(str(d_uv))["2026-11"]
    by_id = {r["id"]: r for r in rows}
    assert set(by_id.keys()) == {"2611.90001v1", "C-cn"}
    assert by_id["2611.90001v1"]["venue"] == "Physics of Fluids"
    assert by_id["2611.90001v1"]["is_preprint"] is False
    idx = json.loads((d_uv / "index.json").read_text(encoding="utf-8"))
    assert {e["month"]: e["count"] for e in idx} == {"2026-11": 2}

    # (b) deduplicate_archive 使用事务日志提交：2桶写入中断后可恢复且无丢失
    d_dedup = tmp_path / "dedup_tx"
    dup_pre = _paper(
        "2501.11111v1",
        "2025-01-10",
        arxiv_id="2501.11111",
        title="Neural operator for compressible turbulence modeling",
        authors="Ada Lovelace",
    )
    stay_pre = _paper(
        "2501.99999v1",
        "2025-01-18",
        arxiv_id="2501.99999",
        title="Lattice Boltzmann simulation of droplet impact",
        authors="B. Scientist",
    )
    dup_jour = _paper(
        "10.1016/j.jcp.2025.11111",
        "2025-02-10",
        doi="10.1016/j.jcp.2025.11111",
        arxiv_id="2501.11111",
        title="Neural operator for compressible turbulence modeling",
        authors="Ada Lovelace",
        source="crossref",
        publication_type="journal",
        is_preprint=False,
        venue="Journal of Computational Physics",
    )
    storage.save_monthly_data({"2025-01": [dup_pre, stay_pre], "2025-02": [dup_jour]}, str(d_dedup), rebuild_index=True)

    real_wmj = storage.write_month_json
    step = 0

    def crash_on_second(path, rws):
        nonlocal step
        step += 1
        if step == 2:
            raise _SimulatedCrash("crash during maintenance commit")
        return real_wmj(path, rws)

    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            deduplicate_archive.run_archive_dedup(d_dedup, cfg, dry_run=False)

    assert (d_dedup / storage.MIGRATION_JOURNAL_NAME).is_file()
    assert storage.recover_pending_migration(d_dedup) is True
    dedup_after = storage.load_monthly_data(str(d_dedup))
    assert [r["id"] for r in dedup_after["2025-01"]] == ["2501.99999v1"]
    assert "2501.11111v1" in dedup_after["2025-02"][0].get("previous_ids", [])

    # (c) clean_historical_data 通过事务日志提交且崩溃可恢复
    d_clean = tmp_path / "clean_tx"
    same_id_1 = _paper("dup-id-1", "2025-01-10", arxiv_id="2501.22222", title="Shock-capturing neural solver")
    stay_c = _paper("stay-c-1", "2025-01-19", arxiv_id="2501.33333", title="Multiphase interface tracking method")
    same_id_2 = _paper("dup-id-1", "2025-02-12", arxiv_id="2501.22222", title="Shock-capturing neural solver")
    storage.save_monthly_data({"2025-01": [same_id_1, stay_c], "2025-02": [same_id_2]}, str(d_clean), rebuild_index=True)
    step = 0
    with patch.object(storage, "write_month_json", side_effect=crash_on_second):
        with pytest.raises(_SimulatedCrash):
            clean_historical_data.apply_reconciliation(d_clean, apply=True)
    assert storage.recover_pending_migration(d_clean) is True
    cleaned = storage.load_monthly_data(str(d_clean))
    assert [r["id"] for r in cleaned["2025-01"]] == ["stay-c-1"]
    assert [r["id"] for r in cleaned["2025-02"]] == ["dup-id-1"]

    # (d) enrich_abstracts 锁外查完摘要 -> 锁内与并发写入合并提交，绝不回填旧脏字段也不丢并发新增
    d_ea = tmp_path / "ea_tx"
    target = _paper(
        "gs-target-1",
        "2026-10-05",
        title="PINN for incompressible cavity flow",
        abstract="short snippet...",
        abstract_status="unreliable_google_scholar_snippet",
        doi="10.9999/wrong-doi",
    )
    storage.save_monthly_data({"2026-10": [target]}, str(d_ea), rebuild_index=True)

    concurrent_rec = _paper("concurrent-ea", "2026-10-20", doi="10.1016/j.jcp.2026.7777", is_preprint=False, publication_type="journal")

    def fake_enrich_paper(paper, *args, **kwargs):
        # 模拟锁外期间并发任务清除了错误 doi，并新增了 concurrent_rec
        disk_rows = storage.load_monthly_data(str(d_ea))["2026-10"]
        disk_rows[0]["doi"] = ""
        disk_rows.append(concurrent_rec)
        storage.save_monthly_data({"2026-10": disk_rows}, str(d_ea), rebuild_index=True)
        paper["abstract"] = "A full reliable abstract exceeding ninety characters explaining Navier-Stokes physics-informed solver accuracy."
        paper["abstract_status"] = "enriched"
        paper["abstract_source"] = "crossref"
        return paper

    with patch.object(enrich_abstracts, "enrich_paper", side_effect=fake_enrich_paper):
        ea_res = enrich_abstracts.run_enrich_abstracts(d_ea, cfg, dry_run=False, delay=0, no_cnki=True)
    assert ea_res["enriched"] == 1
    ea_rows = {r["id"]: r for r in storage.load_monthly_data(str(d_ea))["2026-10"]}
    assert set(ea_rows.keys()) == {"gs-target-1", "concurrent-ea"}
    assert ea_rows["gs-target-1"]["abstract_status"] == "enriched"
    assert ea_rows["gs-target-1"]["doi"] == ""

    # (e) migrate_categories 委托至事务重分类入口
    d_mig = tmp_path / "mig_cat"
    rec_m = _paper("m-1", "2026-09-01", tags=["OLD_TAG"], primary_domain="OLD_TAG")
    storage.save_monthly_data({"2026-09": [rec_m]}, str(d_mig), rebuild_index=True)
    _, updated_cnt, _ = migrate_categories.main(data_dir=str(d_mig), config=cfg)
    assert updated_cnt == 1
    migrated_rec = storage.load_monthly_data(str(d_mig))["2026-09"][0]
    assert "OLD_TAG" not in migrated_rec["tags"]
    assert migrated_rec.get("classification_score")


# ═══════════════════════════════════════════════════════════
# #2: 空暂存输入或无来源回执不得伪造正式日更成功标记
# ═══════════════════════════════════════════════════════════

def test_e0fe2b0_2_apply_input_empty_or_unreceipted_never_fakes_daily_marker(tmp_path, monkeypatch):
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    real_fetcher_cls = fetch_papers.PaperFetcher

    def _run_cli(data_dir: Path, staged_file: Path, extra_args: list[str]) -> None:
        fetcher = real_fetcher_cls(str(ROOT / "config.yaml"))
        fetcher.config["output"]["data_dir"] = str(data_dir)
        fetcher.config["pdf_enrich"] = {"enabled": False}
        monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: fetcher)
        monkeypatch.setattr(sys, "argv", ["fetch_papers.py", *extra_args, "--apply-input", str(staged_file)])
        fetch_papers.main()

    # Case A: 默认 auto 模式接收空 JSON 数组 -> 既不创建冷启动 latest_run，也不推进昨日标记
    d_cold = tmp_path / "cold_empty"
    d_cold.mkdir()
    empty_json = tmp_path / "empty.json"
    empty_json.write_text("[]", encoding="utf-8")
    _run_cli(d_cold, empty_json, [])
    assert not (d_cold / "latest_run.json").exists()

    d_warm = tmp_path / "warm_empty"
    d_warm.mkdir()
    prev_lr = {
        "date": "2026-12-09",
        "last_daily_date": "2026-12-09",
        "updated_at": "2026-12-09 02:30:00 UTC",
        "run_mode": "daily",
    }
    (d_warm / "latest_run.json").write_text(json.dumps(prev_lr), encoding="utf-8")
    _run_cli(d_warm, empty_json, ["--run-mode", "daily"])
    lr_warm = json.loads((d_warm / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_warm["date"] == "2026-12-09"
    assert lr_warm["last_daily_date"] == "2026-12-09"

    # Case B: 非空纯数组（无来源回执）写入 --run-mode daily -> 数据合入成功，但不得推进今日日更完成标记
    d_list = tmp_path / "unreceipted_list"
    d_list.mkdir()
    (d_list / "latest_run.json").write_text(json.dumps(prev_lr), encoding="utf-8")
    cand_json = tmp_path / "cands.json"
    cand_json.write_text(json.dumps([_paper("staged-1", "2026-12-09", doi="10.1016/j.jcp.2026.8888")]), encoding="utf-8")
    _run_cli(d_list, cand_json, ["--run-mode", "daily"])
    assert len(storage.load_monthly_data(str(d_list))["2026-12"]) == 1
    lr_list = json.loads((d_list / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_list["last_daily_date"] == "2026-12-09"

    # Case C: 过期昨日回执信封不推进今日；当日完整合法回执信封可正常推进今日
    d_env = tmp_path / "envelope"
    d_env.mkdir()
    (d_env / "latest_run.json").write_text(json.dumps(prev_lr), encoding="utf-8")
    cfg_for_env = real_fetcher_cls(str(ROOT / "config.yaml")).config
    enabled_names = fetch_papers._enabled_source_names(cfg_for_env)
    full_empty_health = [{"source": name, "status": "empty", "count": 0} for name in enabled_names]

    stale_env = tmp_path / "stale_env.json"
    stale_env.write_text(
        json.dumps(
            fetch_papers.build_staged_payload(
                [],
                run_mode="daily",
                collected_date_bj="2026-12-09",
                source_health=full_empty_health,
                config=cfg_for_env,
            )
        ),
        encoding="utf-8",
    )
    _run_cli(d_env, stale_env, ["--run-mode", "daily"])
    assert json.loads((d_env / "latest_run.json").read_text(encoding="utf-8"))["last_daily_date"] == "2026-12-09"

    fresh_env = tmp_path / "fresh_env.json"
    fresh_env.write_text(
        json.dumps(
            fetch_papers.build_staged_payload(
                [],
                run_mode="daily",
                collected_date_bj=beijing_today,
                source_health=full_empty_health,
                config=cfg_for_env,
            )
        ),
        encoding="utf-8",
    )
    _run_cli(d_env, fresh_env, ["--run-mode", "daily"])
    assert json.loads((d_env / "latest_run.json").read_text(encoding="utf-8"))["last_daily_date"] == beijing_today


# ═══════════════════════════════════════════════════════════
# #3: 投稿/审稿意向严禁升级为正式发表，真实接收可提取
# ═══════════════════════════════════════════════════════════

def test_e0fe2b0_3_submission_intent_never_promoted_and_repair_works(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    all_venues = cfg["venues"]["conferences"] + cfg["venues"]["journals"]

    false_comments = [
        "68 pages, 16 figures, 12 tables, to be submitted to Journal of Computational Physics",
        "36 pages, 10 figures, 3 tables. Submitted to AIAA Journal. An earlier version was presented as AIAA Paper 2022-1857 at the AIAA SciTech 2022 Forum.",
        "40 pages. Submitted to SIAM Journal on Applied Dynamical Systems. A companion paper is submitted to AIAA Journal",
        "Submitted to Journal of Fluid Mechanics. Currently under review",
        "Rejected by Physics of Fluids; revised manuscript under revision",
        "Accepted for publication in Communications in Applied Mathematics and Computational Science (CAMCoS)",
    ]
    for comment in false_comments:
        assert update_venue.extract_venue_from_comment(comment, all_venues) is None, comment

    assert update_venue.extract_venue_from_comment(
        "7 pages, 6 figures, accepted for publication in Physics of Fluids", all_venues
    ) == "Physics of Fluids"
    assert update_venue.extract_venue_from_comment(
        "Accepted for publication in Journal of Fluid Mechanics. Author's accepted manuscript. 28 pages, 7 figures", all_venues
    ) == "Journal of Fluid Mechanics"
    assert update_venue.extract_venue_from_comment("Accepted by KDD 2027", all_venues) == "KDD 2027"

    # arXiv DOI (10.48550/arxiv.*) 不得在 normalizer 中被翻成 journal
    p_arxiv_doi = _paper(
        "2611.31834",
        "2026-11-11",
        doi="10.48550/arxiv.2611.31834",
        publication_types=["preprint"],
        comment="68 pages, 16 figures, 12 tables, to be submitted to Journal of Computational Physics",
    )
    assert normalizer.publication_type(p_arxiv_doi) == "preprint"
    finalized = normalizer.finalize_paper(copy.deepcopy(p_arxiv_doi), cfg)
    assert finalized["publication_type"] == "preprint"
    assert finalized["is_preprint"] is True

    # repair_false_formal=True 准确清洗历史误升级预印本，保留真接收记录与真正式期刊
    d_rep = tmp_path / "repair_false_formal"
    false_rec = _paper(
        "2611.31834",
        "2026-11-11",
        doi="10.48550/arxiv.2611.31834",
        publication_types=["preprint"],
        publication_type="journal",
        is_preprint=False,
        venue="Journal of Computational Physics",
        conference="Journal of Computational Physics",
        impact_factor=5.6,
        comment="68 pages, 16 figures, 12 tables, to be submitted to Journal of Computational Physics",
    )
    camcos_rec = _paper(
        "2611.31131v1",
        "2026-11-12",
        publication_types=["Preprint"],
        publication_type="journal",
        is_preprint=False,
        venue="Science",
        conference="Science",
        venue_candidate="Science",
        impact_factor=63.8,
        comment='Accepted for publication in Communications in Applied Mathematics and Computational Science (CAMCoS)',
    )
    accepted_rec = _paper(
        "2612.04130v1",
        "2026-12-03",
        publication_types=["Preprint"],
        publication_type="journal",
        is_preprint=False,
        venue="Physics of Fluids",
        conference="Physics of Fluids",
        comment="7 pages, 6 figures, accepted for publication in Physics of Fluids",
    )
    storage.save_monthly_data({"2026-11": [false_rec, camcos_rec], "2026-12": [accepted_rec]}, str(d_rep), rebuild_index=True)

    stats = update_venue.update_papers_with_venue(d_rep, cfg, repair_false_formal=True)
    assert stats["repaired_false_formal"] == 2
    buckets = storage.load_monthly_data(str(d_rep))
    by_id = {r["id"]: r for rows in buckets.values() for r in rows}
    for bad_id in ("2611.31834", "2611.31131v1"):
        assert by_id[bad_id]["is_preprint"] is True
        assert by_id[bad_id]["publication_type"] == "preprint"
        assert by_id[bad_id]["venue"] == ""
        assert by_id[bad_id]["impact_factor"] is None
    assert by_id["2611.31131v1"].get("venue_candidate") in (None, "")
    assert by_id["2612.04130v1"]["is_preprint"] is False
    assert by_id["2612.04130v1"]["venue"] == "Physics of Fluids"


# ═══════════════════════════════════════════════════════════
# #4: pipeline_health.json 并发写入锁保护 + 单调合并
# ═══════════════════════════════════════════════════════════

def test_e0fe2b0_4_health_monitor_concurrent_subset_preserves_daily_alerts(tmp_path):
    d_hp = tmp_path / "health_conc"
    d_hp.mkdir()
    daily_entry = {
        "date": "2026-12-10",
        "run_mode": "daily",
        "updated_at": "2026-12-10 09:30:00 UTC",
        "elapsed_seconds": 120.0,
        "s2_queries_total": 10,
        "s2_queries_succeeded": 0,
        "s2_deferred_recovered": 0,
        "openalex_credits_used": 100,
        "backoff_queue_size": 10,
    }

    def run_daily():
        return health_monitor.record_and_check_pipeline_health(d_hp, daily_entry)

    def run_subset(idx: int):
        return health_monitor.record_and_check_pipeline_health(
            d_hp,
            {
                "date": "2026-12-10",
                "run_mode": "subset",
                "updated_at": f"2026-12-10 09:30:{10 + idx:02d} UTC",
                "elapsed_seconds": 15.0,
                "s2_queries_total": 0,
                "s2_queries_succeeded": 0,
                "openalex_credits_used": 5,
            },
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(run_daily)] + [pool.submit(run_subset, i) for i in range(8)]
        for fut in futs:
            fut.result()

    # 再尝试用同日更早时间戳的 daily 覆盖，必须被单调比较拒绝
    health_monitor.record_and_check_pipeline_health(
        d_hp,
        {
            "date": "2026-12-10",
            "run_mode": "daily",
            "updated_at": "2026-12-10 08:00:00 UTC",
            "elapsed_seconds": 50.0,
            "s2_queries_total": 10,
            "s2_queries_succeeded": 10,
        },
    )

    payload = health_monitor.load_health_payload(d_hp)
    assert len(payload["history"]) == 1
    assert payload["history"][0]["s2_queries_succeeded"] == 0
    assert payload["history"][0]["updated_at"] == "2026-12-10 09:30:00 UTC"
    assert any("0/10" in a["message"] for a in payload.get("latest_alerts", []))
    assert len(payload.get("aux_history", [])) == 1


# ═══════════════════════════════════════════════════════════
# #5: enrich_metadata 绝不回填锁外期间已被并发任务清除的脏字段
# ═══════════════════════════════════════════════════════════

def test_e0fe2b0_5_enrich_metadata_never_restores_cleared_dirty_fields(tmp_path):
    d_em = tmp_path / "em_dirty"
    rec = _paper(
        "em-1",
        "2026-10-05",
        title="Neural operator for shock wave boundary layer interaction",
        abstract="",
        doi="10.9999/bad-dirty-doi",
        pdf_url="https://bad.example.org/broken.pdf",
        venue="Wrong Venue",
    )
    storage.save_monthly_data({"2026-10": [rec]}, str(d_em), rebuild_index=True)

    enricher = enrich_metadata.MetadataEnricher(data_dir=d_em, delay=0.0)

    def fake_enrich_abstract(work_paper):
        # 锁外请求期间，另一个任务清除了错误的 doi / pdf_url / venue
        disk_rows = storage.load_monthly_data(str(d_em))["2026-10"]
        disk_rows[0]["doi"] = ""
        disk_rows[0]["pdf_url"] = ""
        disk_rows[0]["venue"] = ""
        storage.save_monthly_data({"2026-10": disk_rows}, str(d_em), rebuild_index=True)

        work_paper["abstract"] = "Reliable Crossref abstract longer than ninety characters describing supersonic shock wave neural operator."
        work_paper["abstract_status"] = "enriched"
        work_paper["abstract_enriched_at"] = "2026-12-10T10:00:00Z"
        work_paper["abstract_source"] = "crossref"  # 本轮真实新发现的字段
        return True

    with patch.object(enricher, "needs_date_enrichment", return_value=False):
        with patch.object(enricher, "enrich_abstract", side_effect=fake_enrich_abstract):
            enricher.run(dry_run=False)

    after = storage.load_monthly_data(str(d_em))["2026-10"][0]
    assert after["abstract_status"] == "enriched"
    assert after["abstract_source"] == "crossref"
    assert after["doi"] == ""
    assert after["pdf_url"] == ""
    assert after["venue"] == ""


# ═══════════════════════════════════════════════════════════
# #6: reclassify_papers 与增量重分类在 tags 不变时仍同步 classification_score
# ═══════════════════════════════════════════════════════════

def test_e0fe2b0_6_reclassify_and_incremental_sync_classification_score(tmp_path):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    base_rec = _paper(
        "score-sync-1",
        "2026-10-10",
        title="Physics-informed neural network for turbulent Navier-Stokes flow",
        abstract="We propose a PINN surrogate model for turbulent CFD flow simulation.",
    )
    expected_copy = copy.deepcopy(base_rec)
    expected_tags = classify_paper(expected_copy, cfg)
    expected_score = copy.deepcopy(expected_copy["classification_score"])
    assert expected_tags and expected_score

    # (a) tags 保持正确，但缺少 classification_score / 分值陈旧 -> reclassify 必须同步更新
    d_rc = tmp_path / "rc_score"
    stale_rec1 = copy.deepcopy(base_rec)
    stale_rec1["tags"] = list(expected_tags)
    stale_rec1["primary_domain"] = expected_tags[-1]
    stale_rec1.pop("classification_score", None)

    stale_rec2 = copy.deepcopy(base_rec)
    stale_rec2["id"] = "score-sync-2"
    stale_rec2["tags"] = list(expected_tags)
    stale_rec2["primary_domain"] = expected_tags[-1]
    stale_rec2["classification_score"] = {"流体力学 / 智能CFD": {"score": 999, "strong_hits": ["stale"]}}

    storage.save_monthly_data({"2026-10": [stale_rec1, stale_rec2]}, str(d_rc), rebuild_index=True)
    _, reclassified_cnt, _ = reclassify_papers.reclassify(data_dir=str(d_rc), config=cfg)
    assert reclassified_cnt == 2
    rows_rc = {r["id"]: r for r in storage.load_monthly_data(str(d_rc))["2026-10"]}
    assert rows_rc["score-sync-1"]["classification_score"] == expected_score
    assert rows_rc["score-sync-2"]["classification_score"] == expected_score

    # (b) fetch_papers 版本变化增量重分类同样检测并同步陈旧 classification_score
    d_fp = tmp_path / "fp_score"
    storage.save_monthly_data({"2026-10": [copy.deepcopy(stale_rec2)]}, str(d_fp), classifier_version="stale_ver_x", rebuild_index=True)
    fetcher = fetch_papers.PaperFetcher(str(ROOT / "config.yaml"))
    fetcher.config["output"]["data_dir"] = str(d_fp)
    fetcher.config["pdf_enrich"] = {"enabled": False}
    fetcher._source_health = [{"source": "ArXiv", "status": "empty", "count": 0}]
    fetcher.save_collected_papers([])

    row_fp = storage.load_monthly_data(str(d_fp))["2026-10"][0]
    assert row_fp["classification_score"] == expected_score
