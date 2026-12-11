"""Regression tests for all 1 P1 and 8 P2 findings from the 2177f0e audit."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import collect_chinese_papers
from daily_paper import chinese_pipeline, outbound, pdf_enrich
from daily_paper.sources import journal_sites


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_2177f0e_p1_metadata_only_restart_clears_ledger_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_2177_p1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_2177_p1", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    # (a) CNKI: 201+PDF -> Zotero restart (201 metadata-only, attachments=[]) -> 409+PDF MUST upload again!
    cnki_ledger = tmp_path / "cnki_p1.json"
    save_statuses = iter([201, 201, 409])
    cnki_uploads: list[tuple[str, bytes]] = []

    def cnki_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            return next(save_statuses), {}
        return 200, {}

    def cnki_dl(pdf_url, cookies=""):
        return b"%PDF-1.6\n" + pdf_url.encode() + b"x" * 2048, "application/pdf"

    def cnki_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        cnki_uploads.append((item_id, pdf_bytes))
        return 201, None

    item = {"itemType": "journalArticle", "title": "Restart Metadata First", "DOI": "10.1/meta-first"}
    att = [{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/meta.pdf"}]

    with patch.object(cnki, "zotero_request", side_effect=cnki_zot):
        with patch.object(cnki, "download_pdf", side_effect=cnki_dl):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                assert cnki.save_items([dict(item)], attachments=att, state_file=cnki_ledger)[0] == 201
                assert len(cnki_uploads) == 1
                # Restart happens; user first imports metadata-only without attachments
                assert cnki.save_items([dict(item)], attachments=[], state_file=cnki_ledger)[0] == 201
                assert len(cnki_uploads) == 1
                # Follow-up in same restarted session attaches PDF (saveItems returns 409)
                assert cnki.save_items([dict(item)], attachments=att, state_file=cnki_ledger)[0] == 201
                assert len(cnki_uploads) == 2

    # (b) GS: 201+PDF -> restart -> save_items 201 metadata-only -> 409 + attach_pdfs_for_items MUST upload again!
    gs_ledger = tmp_path / "gs_p1.json"
    gs_statuses = iter([201, 201, 409])
    gs_uploads: list[tuple[str, bytes]] = []

    def gs_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            return next(gs_statuses), {}
        return 200, {}

    def gs_dl(pdf_url, **_kw):
        return b"%PDF-1.6\n" + pdf_url.encode() + b"y" * 2048, None

    def gs_att(session_id, parent_item_id, pdf_bytes, pdf_url, **_kw):
        gs_uploads.append((parent_item_id, pdf_bytes))
        return 201, "ok"

    paper = {"title": "GS Restart Paper", "authors": "Lin X", "pubDate": "2026", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/gs_meta.pdf"}
    with patch.object(gs, "zotero_request", side_effect=gs_zot):
        with patch.object(gs, "download_pdf", side_effect=gs_dl):
            with patch.object(gs, "save_attachment", side_effect=gs_att):
                i1 = gs.build_zotero_item(paper)
                st1, _, sid1 = gs.save_items([i1], state_file=gs_ledger)
                assert st1 == 201
                assert gs.attach_pdfs_for_items([paper], [i1], sid1, already_saved=False, state_file=gs_ledger) == (1, 0)
                assert len(gs_uploads) == 1

                # Restarted session saves metadata-only first
                i2 = gs.build_zotero_item(paper)
                st2, _, sid2 = gs.save_items([i2], state_file=gs_ledger)
                assert st2 == 201 and sid2 == sid1

                # Subsequent retry in same session gets 409 and calls attach_pdfs_for_items(already_saved=True)
                i3 = gs.build_zotero_item(paper)
                st3, _, sid3 = gs.save_items([i3], state_file=gs_ledger)
                assert st3 == 409
                assert gs.attach_pdfs_for_items([paper], [i3], sid3, already_saved=True, state_file=gs_ledger) == (1, 0)
                assert len(gs_uploads) == 2


def test_2177f0e_p2_concurrent_attachment_retry_uploads_once_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_2177_conc", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_2177_conc", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    # (a) CNKI concurrent 409 retries
    cnki_ledger = tmp_path / "cnki_conc.json"
    cnki_count = 0
    cnki_guard = threading.Lock()
    cnki_barrier = threading.Barrier(2)

    def cnki_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            return 409, {}
        return 200, {}

    def cnki_dl(pdf_url, cookies=""):
        data = b"%PDF-1.6\n" + pdf_url.encode() + b"x" * 2048
        cnki_barrier.wait(timeout=5)
        return data, "application/pdf"

    def cnki_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        nonlocal cnki_count
        time.sleep(0.05)
        with cnki_guard:
            cnki_count += 1
        return 201, None

    item = {"itemType": "journalArticle", "title": "Concurrent Paper", "DOI": "10.1/conc"}
    att = [{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/conc.pdf"}]

    with patch.object(cnki, "zotero_request", side_effect=cnki_zot):
        with patch.object(cnki, "download_pdf", side_effect=cnki_dl):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    res = list(pool.map(lambda _: cnki.save_items([dict(item)], attachments=att, state_file=cnki_ledger)[0], range(2)))
    assert res == [201, 201]
    assert cnki_count == 1

    # (b) GS concurrent already_saved=True retries
    gs_ledger = tmp_path / "gs_conc.json"
    gs_count = 0
    gs_guard = threading.Lock()
    gs_barrier = threading.Barrier(2)
    paper = {"title": "GS Conc", "authors": "Wang L", "pubDate": "2026", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/conc.pdf"}
    built = gs.build_zotero_item(paper)
    built["id"] = "gs_conc_1"

    def gs_dl(pdf_url, **_kw):
        data = b"%PDF-1.6\n" + pdf_url.encode() + b"y" * 2048
        gs_barrier.wait(timeout=5)
        return data, None

    def gs_att(session_id, parent_item_id, pdf_bytes, pdf_url, **_kw):
        nonlocal gs_count
        time.sleep(0.05)
        with gs_guard:
            gs_count += 1
        return 201, "ok"

    with patch.object(gs, "get_selected_collection", return_value={"name": "CFD", "filesEditable": True}):
        with patch.object(gs, "download_pdf", side_effect=gs_dl):
            with patch.object(gs, "save_attachment", side_effect=gs_att):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    res_gs = list(
                        pool.map(
                            lambda _: gs.attach_pdfs_for_items([paper], [dict(built)], "sess_conc", already_saved=True, state_file=gs_ledger),
                            range(2),
                        )
                    )
    assert res_gs == [(1, 0), (1, 0)]
    assert gs_count == 1


def test_2177f0e_p2_save_attachment_409_rejected_and_content_sha256_ledger(tmp_path):
    cnki = _load_module("cnki_2177_sha", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_2177_sha", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    # (a) 409 on save_attachment MUST NOT succeed or write ledger; mirror URL with identical bytes skips; same URL new bytes uploads!
    cnki_ledger = tmp_path / "cnki_sha.json"
    blob_v1 = b"%PDF-1.6\nVERSION_ONE" + b"a" * 2048
    blob_v2 = b"%PDF-1.6\nVERSION_TWO" + b"b" * 2048
    att_responses = iter([(409, "conflict"), (201, None), (201, None)])
    pdf_blobs = iter([blob_v1, blob_v1, blob_v1, blob_v2])
    cnki_uploads: list[tuple[str, bytes]] = []
    save_status_seq = iter([201, 409, 409, 409])

    def cnki_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            return next(save_status_seq), {}
        return 200, {}

    def cnki_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        cnki_uploads.append((pdf_url, pdf_bytes))
        return next(att_responses)

    item = {"itemType": "journalArticle", "title": "Content Hash Paper", "DOI": "10.1/sha"}
    with patch.object(cnki, "zotero_request", side_effect=cnki_zot):
        with patch.object(cnki, "download_pdf", side_effect=lambda *_a, **_kw: (next(pdf_blobs), "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                # 1st attempt: save_attachment returns 409 -> MUST fail (207) and NOT write ledger
                st1, _ = cnki.save_items([dict(item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/p1.pdf"}], state_file=cnki_ledger)
                assert st1 == 207
                assert not cnki_ledger.exists() or json.loads(cnki_ledger.read_text("utf-8")) == {}

                # 2nd attempt: returns 201 -> uploads blob_v1 and records sha256 token
                st2, _ = cnki.save_items([dict(item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/p1.pdf"}], state_file=cnki_ledger)
                assert st2 == 201
                assert len(cnki_uploads) == 2

                # 3rd attempt: different mirror URL, SAME blob_v1 -> skipped by sha256 ledger!
                st3, _ = cnki.save_items([dict(item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://mirror.cnki.net/alt.pdf"}], state_file=cnki_ledger)
                assert st3 == 201
                assert len(cnki_uploads) == 2

                # 4th attempt: SAME original URL, DIFFERENT blob_v2 -> MUST upload blob_v2!
                st4, _ = cnki.save_items([dict(item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/p1.pdf"}], state_file=cnki_ledger)
                assert st4 == 201
                assert len(cnki_uploads) == 3 and cnki_uploads[-1][1] == blob_v2

    # (b) GS rejects save_attachment 409 and checks content sha256
    gs_ledger = tmp_path / "gs_sha.json"
    gs_blobs = iter([blob_v1, blob_v1, blob_v1, blob_v2])
    gs_att_statuses = iter([(409, "exists"), (201, "ok"), (201, "ok")])
    gs_uploads: list[tuple[str, bytes]] = []
    paper_a = {"title": "GS Hash", "authors": "Wu J", "pubDate": "2026", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/v1.pdf"}
    paper_mirror = {"title": "GS Hash", "authors": "Wu J", "pubDate": "2026", "pdfUrl": "https://pmc.ncbi.nlm.nih.gov/mirror.pdf"}
    built_gs = {"id": "gs_sha_1", "title": "GS Hash"}

    def gs_att(session_id, parent_item_id, pdf_bytes, pdf_url, **_kw):
        gs_uploads.append((pdf_url, pdf_bytes))
        return next(gs_att_statuses)

    with patch.object(gs, "get_selected_collection", return_value={"name": "CFD", "filesEditable": True}):
        with patch.object(gs, "download_pdf", side_effect=lambda *_a, **_kw: (next(gs_blobs), None)):
            with patch.object(gs, "save_attachment", side_effect=gs_att):
                assert gs.attach_pdfs_for_items([paper_a], [built_gs], "s1", already_saved=True, state_file=gs_ledger) == (0, 1)
                assert not gs_ledger.exists() or json.loads(gs_ledger.read_text("utf-8")) == {}
                assert gs.attach_pdfs_for_items([paper_a], [built_gs], "s1", already_saved=True, state_file=gs_ledger) == (1, 0)
                assert gs.attach_pdfs_for_items([paper_mirror], [built_gs], "s1", already_saved=True, state_file=gs_ledger) == (1, 0)
                assert len(gs_uploads) == 2  # mirror was skipped!
                assert gs.attach_pdfs_for_items([paper_a], [built_gs], "s1", already_saved=True, state_file=gs_ledger) == (1, 0)
                assert len(gs_uploads) == 3 and gs_uploads[-1][1] == blob_v2


def test_2177f0e_p2_concurrent_chinese_run_new_count_and_prev_id_isolation(tmp_path):
    cfg = {
        "categories": {
            "机器学习": {"keywords": ["深度学习", "神经网络"]},
            "流体力学": {"keywords": ["计算流体力学", "流场"]},
        }
    }

    # (a) Two concurrent workers start from empty snapshot preparing same paper -> run_new_count MUST be [1, 0] (sum == 1)
    conc_dir = tmp_path / "conc_cn" / "data"
    conc_dir.mkdir(parents=True)
    run_json = conc_dir / "chinese_runs" / "2026-12-11.json"
    md_path = tmp_path / "conc_cn" / "2026-12-11.md"
    raw = {
        "id": "journal-conc-new",
        "doi": "10.8888/cn.conc.1",
        "title": "物理信息神经网络计算流体研究",
        "authors": "张三",
        "abstract": "深度学习用于计算流体力学流场模拟。",
        "official_keywords": ["计算流体力学", "神经网络"],
        "source": "official_journal",
        "published": "2026-12-11",
    }
    c1, n1 = chinese_pipeline.prepare_candidates([dict(raw)], [], cfg, day="2026-12-11", timestamp="2026-12-11T10:00:00+08:00")
    c2, n2 = chinese_pipeline.prepare_candidates([dict(raw)], [], cfg, day="2026-12-11", timestamp="2026-12-11T10:00:01+08:00")
    assert len(n1) == 1 and len(n2) == 1

    # Serialize prepare snapshot -> merge_and_save_returning_new -> finalize_daily_outputs_with_stats in parallel
    def _worker(args):
        cands, ts = args
        _all_recs, inserted = chinese_pipeline.merge_and_save_returning_new([], cands, conc_dir, cfg)
        _day_new, actual_run = chinese_pipeline.finalize_daily_outputs_with_stats(
            data_dir=conc_dir,
            day="2026-12-11",
            timestamp=ts,
            run_new_papers=inserted,
            all_candidates=cands,
            source_counts={"official_journal": 1},
            report_path=md_path,
            run_json_path=run_json,
            authoritative_run_new=True,
        )
        return len(actual_run)

    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(_worker, [(c1, "2026-12-11T10:00:00+08:00"), (c2, "2026-12-11T10:00:01+08:00")]))
    assert sorted(counts) == [0, 1]
    assert sum(counts) == 1
    assert json.loads(run_json.read_text("utf-8"))["new_count"] == 1
    assert len(json.loads((conc_dir / "2026-12.json").read_text("utf-8"))) == 1

    # Inverted interleaving: Worker 1 wins merge ([] -> [P]), Worker 2 gets [], Worker 2 finalizes FIRST (-> 0),
    # then Worker 1 finalizes SECOND (-> 1) so sum STILL == 1!
    inv_dir = tmp_path / "inv_cn" / "data"
    inv_dir.mkdir(parents=True)
    inv_rj = inv_dir / "chinese_runs" / "2026-12-11.json"
    inv_md = tmp_path / "inv_cn" / "2026-12-11.md"
    _, ins1 = chinese_pipeline.merge_and_save_returning_new([], c1, inv_dir, cfg)
    _, ins2 = chinese_pipeline.merge_and_save_returning_new([], c2, inv_dir, cfg)
    assert len(ins1) == 1 and ins2 == []
    _, run2_inv = chinese_pipeline.finalize_daily_outputs_with_stats(
        data_dir=inv_dir, day="2026-12-11", timestamp="2026-12-11T10:00:01+08:00",
        run_new_papers=ins2, all_candidates=c2, source_counts={"official_journal": 1},
        report_path=inv_md, run_json_path=inv_rj, authoritative_run_new=True,
    )
    _, run1_inv = chinese_pipeline.finalize_daily_outputs_with_stats(
        data_dir=inv_dir, day="2026-12-11", timestamp="2026-12-11T10:00:02+08:00",
        run_new_papers=ins1, all_candidates=c1, source_counts={"official_journal": 1},
        report_path=inv_md, run_json_path=inv_rj, authoritative_run_new=True,
    )
    assert (len(run2_inv), len(run1_inv)) == (0, 1)

    # Also test direct finalize_daily_outputs calls when two callers both pass run_new_papers=[same_rec]
    conc_dir2 = tmp_path / "conc_cn2" / "data"
    conc_dir2.mkdir(parents=True)
    chinese_pipeline.merge_and_save([], c1, conc_dir2, cfg)
    rj2 = conc_dir2 / "chinese_runs" / "2026-12-11.json"
    md2 = tmp_path / "conc_cn2" / "2026-12-11.md"
    observed_run_counts: list[int] = []
    orig_write = chinese_pipeline.write_run_json

    def spy_write(*args, **kwargs):
        observed_run_counts.append(int(kwargs["run_new_count"]))
        return orig_write(*args, **kwargs)

    with patch.object(chinese_pipeline, "write_run_json", side_effect=spy_write):
        chinese_pipeline.finalize_daily_outputs(
            data_dir=conc_dir2, day="2026-12-11", timestamp="2026-12-11T10:00:00+08:00",
            run_new_papers=n1, all_candidates=c1, source_counts={"official_journal": 1}, report_path=md2, run_json_path=rj2,
        )
        chinese_pipeline.finalize_daily_outputs(
            data_dir=conc_dir2, day="2026-12-11", timestamp="2026-12-11T10:00:01+08:00",
            run_new_papers=n2, all_candidates=c2, source_counts={"official_journal": 1}, report_path=md2, run_json_path=rj2,
        )
    assert observed_run_counts == [1, 0]

    # (b) Crossref-first record that later merged a journal-* record (so previous_ids contains journal-...) MUST NOT count
    global_first = {
        "id": "10.1016/j.jcp.2026.9999",
        "doi": "10.1016/j.jcp.2026.9999",
        "title": "Global First With Alias",
        "source": "crossref",
        "sources": ["crossref", "official_journal"],
        "previous_ids": ["journal-late-alias-123"],
        "first_seen": "2026-12-11",
        "published": "2026-12-11",
    }
    assert chinese_pipeline._is_chinese_first_discovery(global_first, "2026-12-11") is False
    assert chinese_pipeline.collect_day_discovered_papers([global_first], "2026-12-11", [], run_json_path=tmp_path / "no.json") == []

    # Legacy 2026-07-17 with repo's 2026-06.json + 2026-07-17.json still preserves 2 papers across repeated runs
    july_dir = tmp_path / "july_keep" / "data"
    (july_dir / "chinese_runs").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "2026-06.json", july_dir / "2026-06.json")
    rj_717 = july_dir / "chinese_runs" / "2026-07-17.json"
    shutil.copy(ROOT / "data" / "chinese_runs" / "2026-07-17.json", rj_717)
    md_717 = tmp_path / "july_keep" / "2026-07-17.md"
    for ts in ("2026-07-17T20:00:00+08:00", "2026-07-17T21:00:00+08:00"):
        out_717 = chinese_pipeline.finalize_daily_outputs(
            data_dir=july_dir, day="2026-07-17", timestamp=ts, run_new_papers=[], all_candidates=[],
            source_counts={"official_journal": 0}, report_path=md_717, run_json_path=rj_717,
        )
        assert len(out_717) == 2


def test_2177f0e_p2_empty_ris_does_not_mask_online_failure(tmp_path, monkeypatch):
    root = tmp_path / "empty_ris_proj"
    (root / "data").mkdir(parents=True)
    imp_dir = root / "imports" / "chinese"
    imp_dir.mkdir(parents=True)
    (imp_dir / "empty.ris").write_text("", encoding="utf-8")
    cfg_path = root / "config.yaml"
    cfg_path.write_text(
        json.dumps({
            "output": {"data_dir": str(root / "data")},
            "categories": {"流体力学": {"keywords": ["流场", "CFD"]}},
            "sources": {"official_chinese_journals": {"enabled": True, "journals": [{"name": "J1", "current_url": "https://j1.example.cn/c"}]}},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(collect_chinese_papers, "ROOT", root)
    monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg_path), "--import-path", str(imp_dir), "--no-html"])
    with patch.object(collect_chinese_papers, "fetch_official_journal_papers", side_effect=RuntimeError("network down")):
        rc = collect_chinese_papers.main()
    assert rc == 1

    # With a valid paper inside sample.ris, manual import STILL succeeds cleanly (exit 0)
    (imp_dir / "sample.ris").write_text(
        "TY  - JOUR\nTI  - 计算流体力学网格自适应\nAU  - 张三\nJO  - 力学学报\nPY  - 2026\nAB  - 流场仿真研究。\nER  -\n",
        encoding="utf-8",
    )
    with patch.object(collect_chinese_papers, "fetch_official_journal_papers", side_effect=RuntimeError("network down")):
        rc_ok = collect_chinese_papers.main()
    assert rc_ok == 0


def test_2177f0e_p2_journal_sites_login_url_with_links_and_waf_detail_fail():
    # (a) Final URL is a login redirect whose HTML still contains stray footer article-looking links -> blocked!
    stray_records = [{"title": "Footer link", "paper_url": "https://j.example.cn/article/view/1"}]
    assert journal_sites._is_login_or_blocked_toc("<html><body><a href='/1'>link</a></body></html>", stray_records, final_url="https://passport.j.example.cn/login?next=/toc") is True

    cfg_login = {
        "sources": {
            "official_chinese_journals": {
                "enabled": True,
                "max_per_journal": 10,
                "journals": [{"name": "力学学报", "current_url": "https://lx.example.cn/toc"}],
            }
        }
    }
    with patch.object(journal_sites, "request_html_with_final_url", return_value=("<html><a href='/article/1'>关于本刊投稿须知说明论文</a></html>", "https://lx.example.cn/login")):
        with patch.object(journal_sites, "parse_issue_links", return_value=stray_records):
            with pytest.raises(RuntimeError):
                journal_sites.fetch_official_journal_papers(cfg_login)

    # (b) Valid TOC links, but detail page triggers _waf_blocked before any paper succeeds -> counted as failed!
    toc_records = [{"title": "基于神经网络的计算流体力学方法", "paper_url": "https://lx.example.cn/art/1"}]
    with patch.object(journal_sites, "request_html_with_final_url", return_value=("<html><title>力学学报</title></html>", "https://lx.example.cn/toc")):
        with patch.object(journal_sites, "parse_issue_links", return_value=toc_records):
            with patch.object(journal_sites, "build_paper", return_value={"_waf_blocked": True}):
                with pytest.raises(RuntimeError):
                    journal_sites.fetch_official_journal_papers(cfg_login)
    rep = journal_sites.get_last_journal_sites_report()
    assert rep["journals_succeeded"] == 0 and rep["journals_failed"] == 1


def test_2177f0e_p2_pdf_enrich_pins_resolved_ip_across_hops():
    observed_pins: list[dict] = []
    seen_targets: list[str] = []

    class FakeResp:
        def __init__(self, status_code: int, location: str = ""):
            self.status_code = status_code
            self.headers = {"Location": location} if location else {}

        def close(self):
            pass

    def fake_dns(host, port, *_a, **_kw):
        return [(2, 1, 6, "", ("93.184.216.34", port or 443))]

    def fake_get(url, **_kw):
        seen_targets.append(url)
        active = getattr(outbound._PINNED_TLS, "active", None)
        assert isinstance(active, dict)
        observed_pins.append({"host": active["host"], "port": active["port"], "ip": active["infos"][0][4][0]})
        if "doi.org" in url:
            return FakeResp(302, "https://www.sciencedirect.com/science/article/pii/S002199912600001X")
        return FakeResp(200)

    out = pdf_enrich._resolve_safe_browser_destination(
        "https://doi.org/10.1016/j.jcp.2026.00001",
        pdf_enrich.DEFAULT_ALLOWED_BROWSER_DOMAINS,
        http_get=fake_get,
        getaddrinfo_fn=fake_dns,
    )
    assert out == "https://www.sciencedirect.com/science/article/pii/S002199912600001X"
    assert len(seen_targets) == 2
    assert observed_pins == [
        {"host": "doi.org", "port": 443, "ip": "93.184.216.34"},
        {"host": "www.sciencedirect.com", "port": 443, "ip": "93.184.216.34"},
    ]
    assert getattr(outbound._PINNED_TLS, "active", None) is None
