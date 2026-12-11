"""Regression tests for all 2 P1 and 5 P2 findings from the 1cd7b6a audit."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import export_to_zotero
from daily_paper import chinese_pipeline
from daily_paper.http import PartialSourceError
from daily_paper.sources import journal_sites
from daily_paper.text import normalize_doi


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_1cd7b6a_p1_nodoi_noauthor_url_disambiguation_and_collision_guard(tmp_path):
    cnki = _load_module("cnki_1c_p1a", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_1c_p1a", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    # (a) No-DOI, no-author, same title+date, distinct source URLs A vs B -> reversed retry MUST match parent->PDF!
    pdf_a = b"%PDF-1.6\nFILE_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nFILE_B" + b"b" * 2048

    cnki_a = {"itemType": "journalArticle", "title": "Shared Title No Author", "date": "2026-12", "url": "https://a.cnki.net/art/1"}
    cnki_b = {"itemType": "journalArticle", "title": "Shared Title No Author", "date": "2026-12", "url": "https://b.cnki.net/art/2"}
    cnki_parents: dict[str, dict[str, str]] = {}
    cnki_uploads: dict[str, bytes] = {}
    cnki_ledger = tmp_path / "cnki_p1_nodoi.json"

    def cnki_zot(ep, data=None, timeout=15):
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            sid = data["sessionID"]
            if sid in cnki_parents:
                return 409, {}
            cnki_parents[sid] = {it["url"]: it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def cnki_att(sid, item_id, pdf_bytes, pdf_url, **kw):
        cnki_uploads[item_id] = pdf_bytes
        return 201, None

    with patch.object(cnki, "zotero_request", side_effect=cnki_zot):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "pdf_a" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                assert cnki.save_items([dict(cnki_a), dict(cnki_b)], attachments=[], state_file=cnki_ledger)[0] == 201
                st, _ = cnki.save_items(
                    [dict(cnki_b), dict(cnki_a)],
                    attachments=[
                        {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/pdf_b.pdf"},
                        {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/pdf_a.pdf"},
                    ],
                    state_file=cnki_ledger,
                )
                assert st == 201

    sid_c = next(iter(cnki_parents))
    assert cnki_uploads[cnki_parents[sid_c]["https://a.cnki.net/art/1"]] == pdf_a
    assert cnki_uploads[cnki_parents[sid_c]["https://b.cnki.net/art/2"]] == pdf_b

    # GS identical reversed URL disambiguation
    gs_p_a = {"title": "Shared GS Title", "authors": "", "pubDate": "2026", "url": "https://pub.example.org/p/1", "pdfUrl": "https://pub.example.org/pdf_a.pdf"}
    gs_p_b = {"title": "Shared GS Title", "authors": "", "pubDate": "2026", "url": "https://pub.example.org/p/2", "pdfUrl": "https://pub.example.org/pdf_b.pdf"}
    gs_parents: dict[str, dict[str, str]] = {}
    gs_uploads: dict[str, bytes] = {}
    gs_ledger = tmp_path / "gs_p1_nodoi.json"

    def gs_zot(ep, data=None, timeout=15):
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            sid = data["sessionID"]
            if sid in gs_parents:
                return 409, {}
            gs_parents[sid] = {it["url"]: it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    with patch.object(gs, "zotero_request", side_effect=gs_zot):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "pdf_a" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=lambda _s, iid, b, _u, **_kw: (gs_uploads.__setitem__(iid, b) or (201, "ok"))):
                ia1, ib1 = gs.build_zotero_item(gs_p_a), gs.build_zotero_item(gs_p_b)
                st1, _, sid_g = gs.save_items([ia1, ib1], state_file=gs_ledger)
                assert st1 == 201
                ib2, ia2 = gs.build_zotero_item(gs_p_b), gs.build_zotero_item(gs_p_a)
                st2, _, sid_g2 = gs.save_items([ib2, ia2], state_file=gs_ledger)
                assert st2 == 409 and sid_g2 == sid_g
                assert gs.attach_pdfs_for_items([gs_p_b, gs_p_a], [ib2, ia2], sid_g2, already_saved=True, state_file=gs_ledger) == (2, 0)

    assert gs_uploads[gs_parents[sid_g]["https://pub.example.org/p/1"]] == pdf_a
    assert gs_uploads[gs_parents[sid_g]["https://pub.example.org/p/2"]] == pdf_b

    # (b) Truly indistinguishable collision (no DOI, no author, no URL) MUST refuse auto-attach instead of swapping!
    ident_1 = {"itemType": "journalArticle", "title": "Identical Title", "date": "2026-12"}
    ident_2 = {"itemType": "journalArticle", "title": "Identical Title", "date": "2026-12"}
    col_uploads: list[tuple[str, bytes]] = []
    with patch.object(cnki, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (201, {})):
        with patch.object(cnki, "save_attachment", side_effect=lambda _s, iid, b, _u, **_kw: (col_uploads.append((iid, b)) or (201, None))):
            st_col, msg_col = cnki.save_items(
                [dict(ident_1), dict(ident_2)],
                attachments=[
                    {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/pdf_a.pdf"},
                    {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/pdf_b.pdf"},
                ],
                state_file=tmp_path / "cnki_coll.json",
            )
    assert st_col == 207 and "待确认" in msg_col
    assert col_uploads == []

    gs_col_p1 = {"title": "Identical GS", "authors": "", "pubDate": "2026", "pdfUrl": "https://pub.example.org/a.pdf"}
    gs_col_p2 = {"title": "Identical GS", "authors": "", "pubDate": "2026", "pdfUrl": "https://pub.example.org/b.pdf"}
    with patch.object(gs, "zotero_request", return_value=(201, {})):
        ig1, ig2 = gs.build_zotero_item(gs_col_p1), gs.build_zotero_item(gs_col_p2)
        _st, _msg, sid_ig = gs.save_items([ig1, ig2], state_file=tmp_path / "gs_coll.json")
    with patch.object(gs, "get_selected_collection", return_value={"filesEditable": True}):
        with patch.object(gs, "save_attachment") as mock_gs_att:
            assert gs.attach_pdfs_for_items([gs_col_p1, gs_col_p2], [ig1, ig2], sid_ig, state_file=tmp_path / "gs_coll.json") == (0, 2)
            mock_gs_att.assert_not_called()


def test_1cd7b6a_p1_lost_create_201_keeps_uncertain_generation_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_1c_p1b", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_1c_p1b", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_blob = b"%PDF-1.6\nLOST_CREATE_201" + b"x" * 2048

    # (a) CNKI: old receipt exists -> Connector restarts -> Call 1 saveItems times out (-1) even though server created parent ->
    # Call 2 retry gets 409. Call 2 MUST NOT return 201 / skip upload! Retrying with force_attachments=True uploads 1 PDF and succeeds.
    c_ledger = tmp_path / "cnki_lost_201.json"
    c_item = {"itemType": "journalArticle", "title": "Lost 201 Timeout", "DOI": "10.1/lost-201"}
    c_sid = cnki.make_session_id([dict(c_item)])
    c_iid = cnki.make_item_id(c_sid, dict(c_item), 0)
    cnki._record_ledger_attachment(str(c_ledger), cnki._make_ledger_key(c_sid, c_iid), cnki._pdf_content_token(pdf_blob))

    c_save_seq = iter([-1, 409, 409])
    c_uploads: list[bytes] = []

    with patch.object(cnki, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (next(c_save_seq), {})):
        with patch.object(cnki, "download_pdf", return_value=(pdf_blob, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=lambda *_a, **_kw: (c_uploads.append(pdf_blob) or (201, None))):
                st1, _ = cnki.save_items([dict(c_item)], attachments=[], state_file=c_ledger)
                assert st1 == -1

                st2, msg2 = cnki.save_items([dict(c_item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/l.pdf"}], state_file=c_ledger)
                assert st2 == 207 and "待确认" in msg2
                assert c_uploads == []

                st3, _msg3 = cnki.save_items([dict(c_item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/l.pdf"}], state_file=c_ledger, force_attachments=True)
                assert st3 == 201 and len(c_uploads) == 1

    # (b) GS identical scenario
    g_ledger = tmp_path / "gs_lost_201.json"
    g_paper = {"title": "GS Lost 201", "authors": "Chen Q", "pubDate": "2026", "doi": "10.1/gs-lost-201", "pdfUrl": "https://pub.example.org/gl.pdf"}
    g_proto = gs.build_zotero_item(g_paper)
    g_sid = gs.make_session_id([dict(g_proto)])
    g_iid = gs.make_item_id(g_sid, dict(g_proto), 0)
    gs._record_ledger_attachment(str(g_ledger), gs._make_ledger_key(g_sid, g_iid), gs._pdf_content_token(pdf_blob))

    g_save_seq = iter([-1, 409, 409])
    g_uploads: list[bytes] = []

    with patch.object(gs, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (next(g_save_seq), {})):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=lambda *_a, **_kw: (g_uploads.append(pdf_blob) or (201, "ok"))):
                st_g1, _, _ = gs.save_items([gs.build_zotero_item(g_paper)], state_file=g_ledger)
                assert st_g1 == -1
                it_g2 = gs.build_zotero_item(g_paper)
                st_g2, _, sid_g2 = gs.save_items([it_g2], state_file=g_ledger)
                assert st_g2 == 409
                assert gs.attach_pdfs_for_items([g_paper], [it_g2], sid_g2, already_saved=True, state_file=g_ledger) == (0, 1)
                assert g_uploads == []
                assert gs.attach_pdfs_for_items([g_paper], [it_g2], sid_g2, already_saved=True, state_file=g_ledger, force_attachments=True) == (1, 0)
                assert len(g_uploads) == 1


def test_1cd7b6a_p2_chinese_upgrade_from_9c43cc7_canonical_run_json(tmp_path):
    # Upgrade path: 9c43cc7 wrote canonical DOIs without verified_legacy_aliases into 2026-07-17.json -> MUST stay 2 -> 2!
    up_dir = tmp_path / "upgrade_717" / "data"
    (up_dir / "chinese_runs").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "2026-06.json", up_dir / "2026-06.json")
    rj_717 = up_dir / "chinese_runs" / "2026-07-17.json"
    rj_717.write_text(
        json.dumps({
            "run_date": "2026-07-17",
            "run_at": "2026-07-17T21:00:00+08:00",
            "new_count": 2,
            "new_ids": [
                "10.7638/kqdlxxb-2025.0049",
                "10.7638/kqdlxxb-2026.0057",
            ],
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_717 = tmp_path / "upgrade_717" / "2026-07-17.md"

    for ts in ("2026-07-17T22:00:00+08:00", "2026-07-17T23:00:00+08:00"):
        out = chinese_pipeline.finalize_daily_outputs(
            data_dir=up_dir, day="2026-07-17", timestamp=ts, run_new_papers=[], all_candidates=[],
            source_counts={"official_journal": 0}, report_path=md_717, run_json_path=rj_717,
        )
        assert len(out) == 2
        saved = json.loads(rj_717.read_text("utf-8"))
        assert saved["new_count"] == 2
        assert len(saved.get("verified_legacy_aliases") or {}) == 2

    # Polluted OpenAlex-first record (NO chinese_first_seen, NO first_seen_at, old run_json only has OpenAlex primary ID) -> 0!
    pol_dir = tmp_path / "polluted_mix" / "data"
    (pol_dir / "chinese_runs").mkdir(parents=True)
    (pol_dir / "2026-12.json").write_text(
        json.dumps([{
            "id": "10.1234/oa-first",
            "doi": "10.1234/oa-first",
            "title": "Polluted External First",
            "source": "openalex",
            "sources": ["openalex", "cnki"],
            "previous_ids": ["cnki-late-123"],
            "first_seen": "2026-12-10",
            "published": "2026-12-10",
        }]),
        encoding="utf-8",
    )
    pol_rj = pol_dir / "chinese_runs" / "2026-12-10.json"
    pol_rj.write_text(json.dumps({"run_date": "2026-12-10", "new_count": 1, "new_ids": ["10.1234/oa-first"]}), encoding="utf-8")
    pol_md = tmp_path / "polluted_mix" / "2026-12-10.md"
    assert chinese_pipeline.finalize_daily_outputs(
        data_dir=pol_dir, day="2026-12-10", timestamp="2026-12-10T21:00:00+08:00",
        run_new_papers=[], all_candidates=[], source_counts={"official_journal": 0}, report_path=pol_md, run_json_path=pol_rj,
    ) == []
    assert json.loads(pol_rj.read_text("utf-8"))["new_count"] == 0


def test_1cd7b6a_p2_cnki_create_gs_retry_shared_parent_id(tmp_path):
    cnki = _load_module("cnki_1c_cross", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_1c_cross", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    shared_ledger = tmp_path / "shared_ledger.json"
    pdf_blob = b"%PDF-1.6\nCROSS_EXPORTER" + b"c" * 2048
    connector_parents: dict[str, set[str]] = {}
    connector_attachments: dict[str, list[bytes]] = {}

    def shared_zot(ep, data=None, timeout=15):
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            sid = data["sessionID"]
            if sid in connector_parents:
                return 409, {}
            connector_parents[sid] = {it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def shared_att(sid, item_id, pdf_bytes, pdf_url, **_kw):
        # Strictly require parentItemID to exist under the exact same sessionID created by CNKI!
        assert sid in connector_parents and item_id in connector_parents[sid]
        connector_attachments.setdefault(item_id, []).append(pdf_bytes)
        return 201, "ok"

    cnki_item = {
        "itemType": "journalArticle",
        "title": "Cross Tool DOI Paper",
        "DOI": "10.1016/j.jcp.2026.90001",
        "creators": [{"name": "张三", "creatorType": "author"}],
        "date": "2026-12",
    }
    gs_paper = {
        "title": "Cross Tool DOI Paper",
        "authors": "Zhang S",
        "pubDate": "2026",
        "doi": "10.1016/j.jcp.2026.90001",
        "pdfUrl": "https://pub.example.org/cross.pdf",
    }

    with patch.object(cnki, "zotero_request", side_effect=shared_zot):
        assert cnki.save_items([dict(cnki_item)], attachments=[], state_file=shared_ledger)[0] == 201

    with patch.object(gs, "zotero_request", side_effect=shared_zot):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=shared_att):
                gs_item = gs.build_zotero_item(gs_paper)
                st_g, _, sid_g = gs.save_items([gs_item], state_file=shared_ledger)
                assert st_g == 409
                assert gs.attach_pdfs_for_items([gs_paper], [gs_item], sid_g, already_saved=True, state_file=shared_ledger) == (1, 0)

    only_pid = next(iter(next(iter(connector_parents.values()))))
    assert connector_attachments == {only_pid: [pdf_blob]}


def test_1cd7b6a_p2_lost_attachment_response_prevents_blind_double_upload_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_1c_lostatt", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_1c_lostatt", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_blob = b"%PDF-1.6\nLOST_ATT_RESP" + b"d" * 2048

    # (a) CNKI: server stores PDF then drops HTTP response (returns 0) -> automatic retry MUST NOT double-store!
    c_ledger = tmp_path / "cnki_lost_att.json"
    c_stored: list[bytes] = []
    c_zot_seq = iter([201, 409])
    c_att_outcomes = iter([(0, "connection reset"), (201, None)])
    c_item = {"itemType": "journalArticle", "title": "Lost Att Resp", "DOI": "10.1/lost-att"}

    def c_att(_sid, _iid, b, _u, **_kw):
        c_stored.append(b)
        return next(c_att_outcomes)

    with patch.object(cnki, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (next(c_zot_seq), {})):
        with patch.object(cnki, "download_pdf", return_value=(pdf_blob, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=c_att):
                st1, msg1 = cnki.save_items([dict(c_item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/la.pdf"}], state_file=c_ledger)
                assert st1 == 207 and "待核对" in msg1 and len(c_stored) == 1

                # Retry without force_attachments refuses blind re-upload -> c_stored remains 1!
                st2, msg2 = cnki.save_items([dict(c_item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/la.pdf"}], state_file=c_ledger)
                assert st2 == 207 and "待核对" in msg2 and len(c_stored) == 1

    # (b) GS identical lost upload response protection
    g_ledger = tmp_path / "gs_lost_att.json"
    g_stored: list[bytes] = []
    g_att_outcomes = iter([(-1, "timeout"), (201, "ok")])
    g_paper = {"title": "GS Lost Att", "authors": "Zhao M", "pubDate": "2026", "doi": "10.1/gs-lost-att", "pdfUrl": "https://pub.example.org/gla.pdf"}
    g_item = gs.build_zotero_item(g_paper)
    g_item["id"] = gs.make_item_id("sess_lost", g_item, 0)

    def g_att(_sid, _iid, b, _u, **_kw):
        g_stored.append(b)
        return next(g_att_outcomes)

    with patch.object(gs, "get_selected_collection", return_value={"filesEditable": True}):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=g_att):
                assert gs.attach_pdfs_for_items([g_paper], [dict(g_item)], "sess_lost", state_file=g_ledger) == (0, 1)
                assert len(g_stored) == 1
                assert gs.attach_pdfs_for_items([g_paper], [dict(g_item)], "sess_lost", already_saved=True, state_file=g_ledger) == (0, 1)
                assert len(g_stored) == 1


def test_1cd7b6a_p2_balanced_paren_doi_preserved_in_archive_web_and_desktop():
    cnki = _load_module("cnki_1c_doi", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_1c_doi", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    doi_1 = "10.31891/dsim-2026-14(39)"
    doi_2 = "10.47981/j.mijst.12(02)2024.477(23-27)"
    for d in (doi_1, doi_2):
        assert normalize_doi(d) == d
        assert export_to_zotero._clean_zotero_doi(d) == d
        assert cnki._clean_doi_token(d) == d
        assert gs._clean_doi_token(d) == d

    # Unmatched trailing punctuation/paren still gets cleaned safely
    assert normalize_doi("https://doi.org/10.1016/j.jcp.2026.0001).") == "10.1016/j.jcp.2026.0001"
    assert cnki._clean_doi_token("DOI:10.31891/dsim-2026-14(39)).") == doi_1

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

        def children(self, *_a, **_kw):
            return []

        def create_items(self, payload):
            self.created_batches.append(payload)
            return {"successful": {"0": {"key": "NEW"}}}

        def addto_collection(self, *_a, **_kw):
            pass

    existing = [
        {"key": "K1", "data": {"key": "K1", "itemType": "journalArticle", "title": "P1", "DOI": doi_1, "url": "", "extra": "", "collections": []}},
        {"key": "K2", "data": {"key": "K2", "itemType": "journalArticle", "title": "P2", "DOI": "", "url": "", "extra": f"DOI: {doi_2}", "collections": []}},
    ]
    zot = FakeZot(existing)
    stats = export_to_zotero.export_papers_to_zotero(
        [
            {"doi": doi_1, "title": "P1", "authors": ["A"]},
            {"doi": doi_2, "title": "P2", "authors": ["B"]},
        ],
        zot,
        no_pdf=True,
        sleep_seconds=0,
    )
    assert stats["created"] == 0 and stats["skipped"] == 2
    assert zot.created_batches == []


def test_1cd7b6a_p2_journal_sites_deadline_timeout_never_reports_succeeded(monkeypatch):
    cfg = {
        "sources": {
            "official_chinese_journals": {
                "enabled": True,
                "wall_clock_limit_seconds": 15,
                "journals": [{"name": "力学学报", "current_url": "https://lx.example.cn/toc"}],
            }
        }
    }
    toc = [
        {"title": "基于深度学习的计算流体力学流场建模", "paper_url": "https://lx.example.cn/1"},
        {"title": "物理信息神经网络湍流模拟", "paper_url": "https://lx.example.cn/2"},
    ]

    # (a) Deadline already expired before processing record #1 -> MUST raise RuntimeError, journals_succeeded == 0!
    mono_a = iter([0.0, 0.5, 20.0])  # start -> journal_loop_check -> detail_loop_check (> deadline 15.0)
    monkeypatch.setattr(journal_sites.time, "monotonic", lambda: next(mono_a))
    with patch.object(journal_sites, "request_html_with_final_url", return_value=("<html><title>力学学报</title></html>", "https://lx.example.cn/toc")):
        with patch.object(journal_sites, "parse_issue_links", return_value=toc):
            with pytest.raises(RuntimeError):
                journal_sites.fetch_official_journal_papers(cfg)
    rep_a = journal_sites.get_last_journal_sites_report()
    assert rep_a == {"journals_planned": 1, "journals_attempted": 1, "journals_succeeded": 0, "journals_failed": 1, "journals_partial": 0}

    # (b) Record #1 succeeds before deadline expires on record #2 -> raises PartialSourceError preserving paper #1!
    p1 = {
        "id": "journal-hit-before-timeout",
        "title": "基于深度学习的计算流体力学流场建模",
        "authors": "张三",
        "abstract": "深度学习用于计算流体力学流场模拟。",
        "published": "2026-12-10",
        "paper_url": "https://lx.example.cn/1",
    }
    mono_b = iter([0.0, 0.5, 1.0, 20.0])  # start -> j_check -> r1 -> r2 (timeout!)
    monkeypatch.setattr(journal_sites.time, "monotonic", lambda: next(mono_b))
    with patch.object(journal_sites, "request_html_with_final_url", return_value=("<html><title>力学学报</title></html>", "https://lx.example.cn/toc")):
        with patch.object(journal_sites, "parse_issue_links", return_value=toc):
            with patch.object(journal_sites, "build_paper", return_value=p1):
                with pytest.raises(PartialSourceError) as exc_b:
                    journal_sites.fetch_official_journal_papers(cfg)
    assert [p["id"] for p in exc_b.value.papers] == ["journal-hit-before-timeout"]
    rep_b = journal_sites.get_last_journal_sites_report()
    assert rep_b == {"journals_planned": 1, "journals_attempted": 1, "journals_succeeded": 0, "journals_failed": 1, "journals_partial": 1}
