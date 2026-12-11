"""Regression tests for all 1 P1 and 6 P2 findings from the 9c43cc7 audit."""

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
import export_to_zotero
from daily_paper import chinese_pipeline
from daily_paper.http import PartialSourceError
from daily_paper.sources import chinese_html, cnki as cnki_src, cqvip, journal_sites, wanfang


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_9c43cc7_p1_concurrent_restart_creator_and_retry_uploads_pdf(tmp_path):
    cnki = _load_module("cnki_9c_p1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_9c_p1", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_blob = b"%PDF-1.6\nP1_RESTART" + b"x" * 2048

    # (a) CNKI: stale receipt from prior Zotero run -> Zotero restarts -> Task A (metadata-only 201, slow saveItems)
    # races with Task B (attachment retry 409). New parent MUST receive 1 PDF upload, never 0!
    cnki_ledger = tmp_path / "cnki_p1_race.json"
    item = {"itemType": "journalArticle", "title": "Concurrent Restart P1", "DOI": "10.1/p1-race"}
    sid_cnki = cnki.make_session_id([dict(item)])
    iid_cnki = cnki.make_item_id(sid_cnki, dict(item), 0)
    cnki._record_ledger_attachment(str(cnki_ledger), cnki._make_ledger_key(sid_cnki, iid_cnki), cnki._pdf_content_token(pdf_blob))

    cnki_started = threading.Event()
    cnki_zot_lock = threading.Lock()
    cnki_state = {"calls": 0}
    cnki_uploads: list[bytes] = []

    def cnki_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            with cnki_zot_lock:
                cnki_state["calls"] += 1
                call_num = cnki_state["calls"]
            if call_num == 1:
                # Signal retry task to race while creator is still finishing saveItems + ledger invalidation
                cnki_started.set()
                time.sleep(0.12)
                return 201, {}
            return 409, {}
        return 200, {}

    def cnki_dl(pdf_url, cookies=""):
        return pdf_blob, "application/pdf"

    def cnki_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        cnki_uploads.append(pdf_bytes)
        return 201, None

    with patch.object(cnki, "zotero_request", side_effect=cnki_zot):
        with patch.object(cnki, "download_pdf", side_effect=cnki_dl):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_creator = pool.submit(
                        cnki.save_items, [dict(item)], attachments=[], state_file=cnki_ledger
                    )
                    assert cnki_started.wait(timeout=5)
                    fut_retry = pool.submit(
                        cnki.save_items,
                        [dict(item)],
                        attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/p1.pdf"}],
                        state_file=cnki_ledger,
                    )
                    assert fut_creator.result()[0] == 201
                    assert fut_retry.result()[0] == 201
    assert len(cnki_uploads) == 1

    # (b) GS: stale receipt from prior Zotero run -> Zotero restarts -> Task A metadata-only saveItems (201)
    # races with Task B saveItems (409) + attach_pdfs_for_items. New parent MUST receive 1 PDF upload!
    gs_ledger = tmp_path / "gs_p1_race.json"
    gs_paper = {"title": "GS Concurrent Restart P1", "authors": "Zhang W", "pubDate": "2026", "doi": "10.1/gs-p1-race", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/gs_p1.pdf"}
    gs_item_proto = gs.build_zotero_item(gs_paper)
    sid_gs = gs.make_session_id([dict(gs_item_proto)])
    iid_gs = gs.make_item_id(sid_gs, dict(gs_item_proto), 0)
    gs._record_ledger_attachment(str(gs_ledger), gs._make_ledger_key(sid_gs, iid_gs), gs._pdf_content_token(pdf_blob))

    gs_started = threading.Event()
    gs_zot_lock = threading.Lock()
    gs_state = {"calls": 0}
    gs_uploads: list[bytes] = []

    def gs_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            with gs_zot_lock:
                gs_state["calls"] += 1
                c = gs_state["calls"]
            if c == 1:
                gs_started.set()
                time.sleep(0.12)
                return 201, {}
            return 409, {}
        return 200, {}

    def gs_dl(pdf_url, **_kw):
        return pdf_blob, None

    def gs_att(session_id, parent_item_id, pdf_bytes, pdf_url, **_kw):
        gs_uploads.append(pdf_bytes)
        return 201, "ok"

    with patch.object(gs, "zotero_request", side_effect=gs_zot):
        with patch.object(gs, "download_pdf", side_effect=gs_dl):
            with patch.object(gs, "save_attachment", side_effect=gs_att):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    it_a = gs.build_zotero_item(gs_paper)
                    fut_gs_a = pool.submit(gs.save_items, [it_a], state_file=gs_ledger)
                    assert gs_started.wait(timeout=5)
                    it_b = gs.build_zotero_item(gs_paper)
                    st_b, _msg_b, sid_b = pool.submit(gs.save_items, [it_b], state_file=gs_ledger).result()
                    assert st_b == 409
                    ok_b, fail_b = gs.attach_pdfs_for_items([gs_paper], [it_b], sid_b, already_saved=True, state_file=gs_ledger)
                    assert (ok_b, fail_b) == (1, 0)
                    st_a, _msg_a, _sid_a = fut_gs_a.result()
                    assert st_a == 201
    assert len(gs_uploads) == 1


def test_9c43cc7_p2_same_session_creator_and_retry_no_double_upload(tmp_path):
    cnki = _load_module("cnki_9c_p2_dup", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_9c_p2_dup", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_blob = b"%PDF-1.6\nSAME_SESSION_DEDUP" + b"z" * 2048

    # (a) CNKI: Task A gets 201, stalls in download_pdf -> Task B gets 409, downloads & uploads & writes ledger ->
    # Task A resumes and enters _attachment_upload_lock -> MUST NOT upload a second time!
    cnki_ledger = tmp_path / "cnki_same_sess.json"
    cnki_statuses = iter([201, 409])
    cnki_creator_201_done = threading.Event()
    cnki_retry_finished = threading.Event()
    cnki_uploads: list[bytes] = []

    def cnki_zot(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            st = next(cnki_statuses)
            if st == 201:
                cnki_creator_201_done.set()
            return st, {}
        return 200, {}

    dl_seq_lock = threading.Lock()
    dl_calls = {"n": 0}

    def cnki_dl(pdf_url, cookies=""):
        with dl_seq_lock:
            dl_calls["n"] += 1
            idx = dl_calls["n"]
        if idx == 1:
            assert cnki_retry_finished.wait(timeout=5)
        return pdf_blob, "application/pdf"

    def cnki_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        cnki_uploads.append(pdf_bytes)
        return 201, None

    item = {"itemType": "journalArticle", "title": "Slow Creator Fast Retry", "DOI": "10.1/slow-creator"}
    att = [{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/slow.pdf"}]

    with patch.object(cnki, "zotero_request", side_effect=cnki_zot):
        with patch.object(cnki, "download_pdf", side_effect=cnki_dl):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_a = pool.submit(cnki.save_items, [dict(item)], attachments=att, state_file=cnki_ledger)
                    assert cnki_creator_201_done.wait(timeout=5)
                    # Wait briefly so creator enters slow download_pdf before retry runs
                    time.sleep(0.05)
                    assert cnki.save_items([dict(item)], attachments=att, state_file=cnki_ledger)[0] == 201
                    cnki_retry_finished.set()
                    assert fut_a.result()[0] == 201
    assert len(cnki_uploads) == 1

    # (b) GS: Task A runs save_items (201) -> Task B runs save_items (409) + attach_pdfs_for_items (uploads & records) ->
    # Task A runs attach_pdfs_for_items(already_saved=False): MUST neither clear Task B's receipt nor double-upload!
    gs_ledger = tmp_path / "gs_same_sess.json"
    gs_statuses = iter([201, 409])
    gs_uploads: list[bytes] = []
    paper = {"title": "GS Slow Creator", "authors": "Li Q", "pubDate": "2026", "doi": "10.1/gs-slow", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/gs_slow.pdf"}

    with patch.object(gs, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"name": "CFD", "filesEditable": True}) if ep == "getSelectedCollection" else (next(gs_statuses), {})):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=lambda *_a, **_kw: (gs_uploads.append(pdf_blob) or (201, "ok"))):
                it_a = gs.build_zotero_item(paper)
                st_a, _, sid_a = gs.save_items([it_a], state_file=gs_ledger)
                assert st_a == 201
                it_b = gs.build_zotero_item(paper)
                st_b, _, sid_b = gs.save_items([it_b], state_file=gs_ledger)
                assert st_b == 409 and sid_b == sid_a
                assert gs.attach_pdfs_for_items([paper], [it_b], sid_b, already_saved=True, state_file=gs_ledger) == (1, 0)
                assert gs.attach_pdfs_for_items([paper], [it_a], sid_a, already_saved=False, state_file=gs_ledger) == (1, 0)
    assert len(gs_uploads) == 1


def test_9c43cc7_p2_chinese_polluted_primary_id_scrubbed_and_july17_preserved(tmp_path):
    # (a) OpenAlex-first paper that later merged cnki-late-123, while polluted old 2026-12-10.json lists ONLY
    # its OpenAlex/DOI primary ID in new_ids (WITHOUT the Chinese alias) -> MUST scrub to 0!
    d_dir = tmp_path / "polluted_primary" / "data"
    (d_dir / "chinese_runs").mkdir(parents=True)
    mixed_rec = {
        "id": "10.1234/oa-first",
        "doi": "10.1234/oa-first",
        "title": "Mixed OpenAlex First",
        "source": "openalex",
        "sources": ["openalex", "cnki"],
        "previous_ids": ["cnki-late-alias-999"],
        "first_seen": "2026-12-10",
        "published": "2026-12-10",
    }
    (d_dir / "2026-12.json").write_text(json.dumps([mixed_rec], ensure_ascii=False), encoding="utf-8")
    rj = d_dir / "chinese_runs" / "2026-12-10.json"
    rj.write_text(json.dumps({"run_date": "2026-12-10", "new_count": 1, "new_ids": ["10.1234/oa-first"]}), encoding="utf-8")
    md = tmp_path / "polluted_primary" / "2026-12-10.md"

    res = chinese_pipeline.finalize_daily_outputs(
        data_dir=d_dir,
        day="2026-12-10",
        timestamp="2026-12-10T21:00:00+08:00",
        run_new_papers=[],
        all_candidates=[],
        source_counts={"official_journal": 0},
        report_path=md,
        run_json_path=rj,
    )
    assert res == []
    saved_rj = json.loads(rj.read_text("utf-8"))
    assert saved_rj["new_count"] == 0 and saved_rj["new_ids"] == []
    assert "- 首次发现：0 篇" in md.read_text("utf-8")

    # (b) Real 2026-07-17 legacy data with repo 2026-06.json keeps 2 papers across 3 consecutive runs!
    july_dir = tmp_path / "july17_persist" / "data"
    (july_dir / "chinese_runs").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "2026-06.json", july_dir / "2026-06.json")
    rj_717 = july_dir / "chinese_runs" / "2026-07-17.json"
    shutil.copy(ROOT / "data" / "chinese_runs" / "2026-07-17.json", rj_717)
    md_717 = tmp_path / "july17_persist" / "2026-07-17.md"
    for ts in ("2026-07-17T20:00:00+08:00", "2026-07-17T21:00:00+08:00", "2026-07-17T22:00:00+08:00"):
        out = chinese_pipeline.finalize_daily_outputs(
            data_dir=july_dir, day="2026-07-17", timestamp=ts, run_new_papers=[], all_candidates=[],
            source_counts={"official_journal": 0}, report_path=md_717, run_json_path=rj_717,
        )
        assert len(out) == 2
        payload_717 = json.loads(rj_717.read_text("utf-8"))
        assert payload_717["new_count"] == 2
        assert len(payload_717.get("verified_legacy_aliases") or {}) == 2


def test_9c43cc7_p2_web_zotero_extra_doi_dedup():
    class FakeZot:
        def __init__(self, items):
            self.items_list = list(items)
            self.created_batches = []

        def top(self, limit=100, start=0):
            return self.items_list[start : start + limit]

        def items(self, **kwargs):
            if kwargs.get("q"):
                return []
            start = kwargs.get("start", 0)
            limit = kwargs.get("limit", 100)
            return self.items_list[start : start + limit]

        def children(self, key, **_kw):
            return []

        def create_items(self, payload):
            self.created_batches.append(payload)
            return {"successful": {"0": {"key": "NEWKEY"}}}

        def addto_collection(self, col_key, entry):
            pass

    existing = {
        "key": "EXIST1",
        "data": {
            "key": "EXIST1",
            "itemType": "journalArticle",
            "title": "Existing Extra DOI Item",
            "DOI": "",
            "url": "",
            "extra": "PMID: 123456\nDOI: 10.1016/j.jcp.2026.0001\nNotes: saved earlier",
            "collections": [],
        },
    }
    zot = FakeZot([existing])
    paper = {"title": "Existing Extra DOI Item", "doi": "10.1016/j.jcp.2026.0001", "authors": ["A. Author"]}
    stats = export_to_zotero.export_papers_to_zotero([paper], zot, no_pdf=True, sleep_seconds=0)
    assert stats["created"] == 0
    assert stats["skipped"] == 1
    assert zot.created_batches == []


def test_9c43cc7_p2_journal_sites_partial_waf_reports_incomplete():
    cfg = {
        "sources": {
            "official_chinese_journals": {
                "enabled": True,
                "max_results_per_journal": 10,
                "journals": [{"name": "力学学报", "current_url": "https://lx.example.cn/toc"}],
            }
        }
    }
    toc = [
        {"title": "基于深度学习的计算流体力学流场建模", "paper_url": "https://lx.example.cn/1"},
        {"title": "物理信息神经网络湍流模拟", "paper_url": "https://lx.example.cn/2"},
    ]
    p1 = {
        "id": "journal-hit-1",
        "title": "基于深度学习的计算流体力学流场建模",
        "authors": "张三",
        "abstract": "深度学习用于计算流体力学流场模拟。",
        "published": "2026-12-10",
        "paper_url": "https://lx.example.cn/1",
    }
    details = iter([p1, {"_waf_blocked": True}])

    with patch.object(journal_sites, "request_html_with_final_url", return_value=("<html><title>力学学报</title></html>", "https://lx.example.cn/toc")):
        with patch.object(journal_sites, "parse_issue_links", return_value=toc):
            with patch.object(journal_sites, "build_paper", side_effect=lambda *_a, **_kw: next(details)):
                with pytest.raises(PartialSourceError) as exc_info:
                    journal_sites.fetch_official_journal_papers(cfg)

    assert [p["id"] for p in exc_info.value.papers] == ["journal-hit-1"]
    rep = journal_sites.get_last_journal_sites_report()
    assert rep["journals_planned"] == 1
    assert rep["journals_succeeded"] == 0
    assert rep["journals_failed"] == 1
    assert rep["journals_partial"] == 1


def test_9c43cc7_p2_portals_fail_with_official_disabled_exits_1(tmp_path, monkeypatch):
    root = tmp_path / "portals_fail"
    (root / "data").mkdir(parents=True)
    cfg_path = root / "config.yaml"
    cfg_path.write_text(
        json.dumps({
            "output": {"data_dir": str(root / "data")},
            "categories": {"流体力学": {"keywords": ["流场", "CFD"]}},
            "sources": {
                "official_chinese_journals": {"enabled": False},
                "cnki": {"enabled": True, "queries": ["CFD"]},
                "wanfang": {"enabled": True, "queries": ["CFD"]},
                "cqvip": {"enabled": True, "queries": ["CFD"]},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(collect_chinese_papers, "ROOT", root)
    monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg_path), "--portals", "--no-html"])

    with patch.object(cnki_src, "fetch_cnki_papers", side_effect=RuntimeError("cnki fail")):
        with patch.object(wanfang, "fetch_wanfang_papers", side_effect=RuntimeError("wanfang fail")):
            with patch.object(cqvip, "fetch_cqvip_papers", side_effect=RuntimeError("cqvip fail")):
                rc = collect_chinese_papers.main()
    assert rc == 1

    # When official is disabled, cnki/wanfang/cqvip are disabled too, OR an enabled source legitimately returns [] -> 0
    assert isinstance(journal_sites.fetch_official_journal_papers({"sources": {"official_chinese_journals": {"enabled": False}}}), list)
    cfg_genuine_empty = root / "config_empty_ok.yaml"
    cfg_genuine_empty.write_text(
        json.dumps({
            "output": {"data_dir": str(root / "data")},
            "categories": {"流体力学": {"keywords": ["流场", "CFD"]}},
            "sources": {
                "official_chinese_journals": {"enabled": False},
                "cnki": {"enabled": True, "queries": ["CFD"]},
                "wanfang": {"enabled": False},
                "cqvip": {"enabled": False},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg_genuine_empty), "--portals", "--no-html"])
    with patch.object(cnki_src, "fetch_cnki_papers", return_value=[]):
        rc_ok = collect_chinese_papers.main()
    assert rc_ok == 0


def test_9c43cc7_p2_desktop_stable_item_identity_across_metadata_enrichment():
    cnki = _load_module("cnki_9c_id", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_9c_id", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    # DOI paper before and after adding abstractNote / pages / volume / extra
    cnki_base = {
        "itemType": "journalArticle",
        "title": "Neural Operator CFD",
        "DOI": "10.1016/j.jcp.2026.7777",
        "creators": [{"name": "张三", "creatorType": "author"}],
        "date": "2026-12",
    }
    cnki_enriched = {
        **cnki_base,
        "abstractNote": "Added detailed abstract after enrichment.",
        "pages": "101-120",
        "volume": "500",
        "extra": "Citations: 12",
    }
    assert cnki.make_session_id([cnki_base]) == cnki.make_session_id([cnki_enriched])
    assert cnki.make_item_id(cnki.make_session_id([cnki_base]), cnki_base) == cnki.make_item_id(
        cnki.make_session_id([cnki_enriched]), cnki_enriched
    )

    gs_base = gs.build_zotero_item({"title": "GS Operator Paper", "authors": "Lin X, Wang Y", "pubDate": "2026", "doi": "10.1016/j.jcp.2026.8888"})
    gs_enriched = {**gs_base, "abstractNote": "Enriched abstract text.", "extra": "PMCID: PMC999999"}
    assert gs.make_session_id([gs_base]) == gs.make_session_id([gs_enriched])
    assert gs.make_item_id(gs.make_session_id([gs_base]), gs_base) == gs.make_item_id(
        gs.make_session_id([gs_enriched]), gs_enriched
    )

    # No-DOI paper preserves identity on abstractNote edit while keeping co-author disambiguation!
    nodoi_a = {
        "itemType": "journalArticle",
        "title": "物理信息神经网络计算流体研究",
        "publicationTitle": "力学学报",
        "date": "2026-06",
        "creators": [{"name": "张三", "creatorType": "author"}, {"name": "李四", "creatorType": "author"}],
    }
    nodoi_a_abs = {**nodoi_a, "abstractNote": "新增摘要文本"}
    nodoi_b = {
        **nodoi_a,
        "creators": [{"name": "张三", "creatorType": "author"}, {"name": "王五", "creatorType": "author"}],
    }
    assert cnki.make_session_id([nodoi_a]) == cnki.make_session_id([nodoi_a_abs])
    assert cnki._item_content_signature(nodoi_a) != cnki._item_content_signature(nodoi_b)
