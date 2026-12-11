"""End-to-end regression tests for all 2 P1, 4 P2, and 1 P3 findings from the 1838584 audit."""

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

from daily_paper import chinese_pipeline


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_1838584_p1_cnki_cli_raw_page_url_creates_distinct_parents(tmp_path, monkeypatch):
    cnki = _load_module("cnki_18_p1a", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    ledger = tmp_path / "cnki_pageurl.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))

    pdf_a = b"%PDF-1.6\nPAPER_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nPAPER_B" + b"b" * 2048

    sessions: dict[str, dict[str, dict]] = {}
    attached_by_parent: dict[str, list[bytes]] = {}

    def zot_req(ep, data=None, timeout=15):
        if ep == "ping":
            return 200, {}
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            sid = data["sessionID"]
            if sid in sessions:
                return 409, {}
            sessions[sid] = {it["id"]: dict(it) for it in data["items"]}
            return 201, {}
        return 200, {}

    def zot_att(sid, item_id, pdf_bytes, pdf_url, **kw):
        assert sid in sessions and item_id in sessions[sid]
        attached_by_parent.setdefault(item_id, []).append(pdf_bytes)
        return 201, None

    p_a = tmp_path / "paper_a.json"
    p_b = tmp_path / "paper_b.json"
    p_a.write_text(json.dumps({
        "title": "无DOI同题论文",
        "authors": [],
        "year": "2026",
        "pageUrl": "https://kns.cnki.net/kcms2/article/abstract?v=AAA",
        "pdfUrl": "https://kns.cnki.net/a.pdf",
    }, ensure_ascii=False), encoding="utf-8")
    p_b.write_text(json.dumps({
        "title": "无DOI同题论文",
        "authors": [],
        "year": "2026",
        "pageUrl": "https://kns.cnki.net/kcms2/article/abstract?v=BBB",
        "pdfUrl": "https://kns.cnki.net/b.pdf",
    }, ensure_ascii=False), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(p_a)])
                cnki.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(p_b)])
                cnki.main()

    assert len(sessions) == 2
    all_parents = {pid: item for s in sessions.values() for pid, item in s.items()}
    assert len(all_parents) == 2
    by_url = {item["url"]: pid for pid, item in all_parents.items()}
    assert attached_by_parent[by_url["https://kns.cnki.net/kcms2/article/abstract?v=AAA"]] == [pdf_a]
    assert attached_by_parent[by_url["https://kns.cnki.net/kcms2/article/abstract?v=BBB"]] == [pdf_b]


def test_1838584_p1_force_one_item_keeps_sibling_unverified_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_18_p1b", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_18_p1b", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nITEM_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nITEM_B" + b"b" * 2048

    # (a) CNKI: old generation receipts for A & B -> restart + saveItems -1 -> force ONLY A -> retry B MUST NOT succeed or skip!
    c_ledger = tmp_path / "cnki_sibling.json"
    c_a = {"itemType": "journalArticle", "title": "Sibling Paper A", "DOI": "10.1/sib-a"}
    c_b = {"itemType": "journalArticle", "title": "Sibling Paper B", "DOI": "10.1/sib-b"}
    c_sid = cnki.make_session_id([dict(c_a), dict(c_b)])
    c_id_a = cnki.make_item_id(c_sid, dict(c_a), 0)
    c_id_b = cnki.make_item_id(c_sid, dict(c_b), 0)
    cnki._record_ledger_attachment(str(c_ledger), cnki._make_ledger_key(c_sid, c_id_a), cnki._pdf_content_token(pdf_a))
    cnki._record_ledger_attachment(str(c_ledger), cnki._make_ledger_key(c_sid, c_id_b), cnki._pdf_content_token(pdf_b))

    c_save_seq = iter([-1, 409, 409, 409])
    c_uploads: dict[str, list[bytes]] = {}
    atts_ab = [
        {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/sib_a.pdf"},
        {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/sib_b.pdf"},
    ]

    with patch.object(cnki, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (next(c_save_seq), {})):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "sib_a" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=lambda _s, iid, b, _u, **_kw: (c_uploads.setdefault(iid, []).append(b) or (201, None))):
                # 1. Create times out
                assert cnki.save_items([dict(c_a), dict(c_b)], attachments=[], state_file=c_ledger)[0] == -1
                # 2. Force ONLY item A (B still unverified -> returns 207 overall, ONLY A uploaded!)
                st_force_a, msg_force_a = cnki.save_items([dict(c_a), dict(c_b)], attachments=atts_ab, state_file=c_ledger, force_items=[c_id_a])
                assert st_force_a == 207
                assert "待确认" in msg_force_a
                assert c_uploads == {c_id_a: [pdf_a]}
                # 3. Subsequent normal retry (no force) on [A, B]: A skips cleanly, B STILL blocked (returns 207, NOT 201)!
                st_norm, msg_norm = cnki.save_items([dict(c_a), dict(c_b)], attachments=atts_ab, state_file=c_ledger)
                assert st_norm == 207
                assert "待确认" in msg_norm
                assert c_uploads == {c_id_a: [pdf_a]}
                # 4. Now explicitly force B -> B uploads cleanly and batch returns 201!
                st_force_b, _ = cnki.save_items([dict(c_a), dict(c_b)], attachments=atts_ab, state_file=c_ledger, force_items=[c_id_b])
                assert st_force_b == 201
                assert c_uploads == {c_id_a: [pdf_a], c_id_b: [pdf_b]}

    # (b) GS identical sibling demotion behavior
    g_ledger = tmp_path / "gs_sibling.json"
    g_pa = {"title": "GS Sib A", "authors": "Lin X", "pubDate": "2026", "doi": "10.1/gs-sib-a", "pdfUrl": "https://pub.example.org/sib_a.pdf"}
    g_pb = {"title": "GS Sib B", "authors": "Lin Y", "pubDate": "2026", "doi": "10.1/gs-sib-b", "pdfUrl": "https://pub.example.org/sib_b.pdf"}
    g_ia0, g_ib0 = gs.build_zotero_item(g_pa), gs.build_zotero_item(g_pb)
    g_sid = gs.make_session_id([dict(g_ia0), dict(g_ib0)])
    g_id_a = gs.make_item_id(g_sid, dict(g_ia0), 0)
    g_id_b = gs.make_item_id(g_sid, dict(g_ib0), 0)
    gs._record_ledger_attachment(str(g_ledger), gs._make_ledger_key(g_sid, g_id_a), gs._pdf_content_token(pdf_a))
    gs._record_ledger_attachment(str(g_ledger), gs._make_ledger_key(g_sid, g_id_b), gs._pdf_content_token(pdf_b))

    g_save_seq = iter([-1, 409])
    g_uploads: dict[str, list[bytes]] = {}
    with patch.object(gs, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (next(g_save_seq), {})):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "sib_a" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=lambda _s, iid, b, _u, **_kw: (g_uploads.setdefault(iid, []).append(b) or (201, "ok"))):
                ia1, ib1 = gs.build_zotero_item(g_pa), gs.build_zotero_item(g_pb)
                assert gs.save_items([ia1, ib1], state_file=g_ledger)[0] == -1
                ia2, ib2 = gs.build_zotero_item(g_pa), gs.build_zotero_item(g_pb)
                st_g2, _, sid_g2 = gs.save_items([ia2, ib2], state_file=g_ledger)
                assert st_g2 == 409
                # Force ONLY A
                assert gs.attach_pdfs_for_items([g_pa, g_pb], [ia2, ib2], sid_g2, already_saved=True, state_file=g_ledger, force_items=[g_id_a]) == (1, 1)
                assert g_uploads == {g_id_a: [pdf_a]}
                # Normal retry on B alone STILL fails (0, 1) instead of trusting old receipt!
                assert gs.attach_pdfs_for_items([g_pb], [ib2], sid_g2, already_saved=True, state_file=g_ledger) == (0, 1)
                assert g_uploads == {g_id_a: [pdf_a]}
                # Normal retry on [A, B] -> (1, 1) (A skips, B blocked)
                assert gs.attach_pdfs_for_items([g_pa, g_pb], [ia2, ib2], sid_g2, already_saved=True, state_file=g_ledger) == (1, 1)


def test_1838584_p2_cnki_cli_raw_doi_shares_parent_with_gs_cli(tmp_path, monkeypatch):
    cnki = _load_module("cnki_18_doi", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_18_doi", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    shared_ledger = tmp_path / "shared_cli.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(shared_ledger))
    pdf_blob = b"%PDF-1.6\nCLI_CROSS" + b"c" * 2048

    connector_sessions: dict[str, set[str]] = {}
    connector_atts: dict[str, list[bytes]] = {}

    def shared_zot(ep, data=None, timeout=15):
        if ep == "ping":
            return 200, {}
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            sid = data["sessionID"]
            if sid in connector_sessions:
                return 409, {}
            connector_sessions[sid] = {it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def shared_att(sid, item_id, b, _u, **_kw):
        assert sid in connector_sessions and item_id in connector_sessions[sid]
        connector_atts.setdefault(item_id, []).append(b)
        return 201, "ok"

    cnki_in = tmp_path / "cnki_raw_doi.json"
    cnki_in.write_text(json.dumps({
        "title": "Cross Exporter Raw CLI Paper",
        "authors": ["张三"],
        "year": "2026",
        "doi": "10.1016/j.jcp.2026.55555",
        "pageUrl": "https://kns.cnki.net/kcms2/article/abstract?v=xyz",
    }, ensure_ascii=False), encoding="utf-8")

    gs_in = tmp_path / "gs_raw_doi.json"
    gs_in.write_text(json.dumps({
        "title": "Cross Exporter Raw CLI Paper",
        "authors": "Zhang S",
        "pubDate": "2026",
        "doi": "10.1016/j.jcp.2026.55555",
        "pdfUrl": "https://pub.example.org/cross_cli.pdf",
    }, ensure_ascii=False), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=shared_zot):
        monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(cnki_in)])
        cnki.main()

    with patch.object(gs, "zotero_request", side_effect=shared_zot):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=shared_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(gs_in)])
                gs.main()

    assert len(connector_sessions) == 1
    parent_ids = next(iter(connector_sessions.values()))
    assert len(parent_ids) == 1
    assert connector_atts == {next(iter(parent_ids)): [pdf_blob]}


def test_1838584_p2_atomic_201_commit_failure_blocks_blind_reupload_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_18_atom", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_18_atom", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_blob = b"%PDF-1.6\nATOMIC_201" + b"d" * 2048

    # (a) CNKI: local commit OSError after HTTP 201 keeps __pending__ and prevents duplicate upload on normal retry!
    c_ledger = tmp_path / "cnki_atom.json"
    c_stored: list[bytes] = []
    c_zot_seq = iter([201, 409])
    c_item = {"itemType": "journalArticle", "title": "Atomic Commit", "DOI": "10.1/atom-c"}
    orig_c_save = cnki._save_attachment_ledger
    fail_commit = {"active": False}

    def faulty_c_save(path, data):
        # Fail ONLY on the confirmed commit (where ledger_key is being added), letting __pending__ write succeed!
        if fail_commit["active"] and any(not str(k).startswith("__") for k in data):
            raise OSError("disk full on commit")
        return orig_c_save(path, data)

    with patch.object(cnki, "_save_attachment_ledger", side_effect=faulty_c_save):
        with patch.object(cnki, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"filesEditable": True}) if ep == "getSelectedCollection" else (next(c_zot_seq), {})):
            with patch.object(cnki, "download_pdf", return_value=(pdf_blob, "application/pdf")):
                with patch.object(cnki, "save_attachment", side_effect=lambda _s, _i, b, _u, **_kw: (c_stored.append(b) or (201, None))):
                    fail_commit["active"] = True
                    st1, msg1 = cnki.save_items([dict(c_item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/at.pdf"}], state_file=c_ledger)
                    assert st1 == 207 and "待核对" in msg1 and len(c_stored) == 1
                    fail_commit["active"] = False
                    st2, msg2 = cnki.save_items([dict(c_item)], attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/at.pdf"}], state_file=c_ledger)
                    assert st2 == 207 and "待核对" in msg2 and len(c_stored) == 1

    # (b) GS identical atomic commit failure protection
    g_ledger = tmp_path / "gs_atom.json"
    g_stored: list[bytes] = []
    g_paper = {"title": "GS Atomic", "authors": "Hu Q", "pubDate": "2026", "doi": "10.1/atom-g", "pdfUrl": "https://pub.example.org/atg.pdf"}
    g_item = gs.build_zotero_item(g_paper)
    g_item["id"] = gs.make_item_id("sess_atg", g_item, 0)
    orig_g_save = gs._save_attachment_ledger
    fail_g = {"active": False}

    def faulty_g_save(path, data):
        if fail_g["active"] and any(not str(k).startswith("__") for k in data):
            raise OSError("disk full on commit")
        return orig_g_save(path, data)

    with patch.object(gs, "_save_attachment_ledger", side_effect=faulty_g_save):
        with patch.object(gs, "get_selected_collection", return_value={"filesEditable": True}):
            with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
                with patch.object(gs, "save_attachment", side_effect=lambda _s, _i, b, _u, **_kw: (g_stored.append(b) or (201, "ok"))):
                    fail_g["active"] = True
                    assert gs.attach_pdfs_for_items([g_paper], [dict(g_item)], "sess_atg", state_file=g_ledger) == (0, 1)
                    assert len(g_stored) == 1
                    fail_g["active"] = False
                    assert gs.attach_pdfs_for_items([g_paper], [dict(g_item)], "sess_atg", already_saved=True, state_file=g_ledger) == (0, 1)
                    assert len(g_stored) == 1


def test_1838584_p2_upgrade_attaches_to_live_legacy_cnki_and_pm_session(tmp_path, monkeypatch):
    cnki = _load_module("cnki_18_leg", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_18_leg", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    c_ledger = tmp_path / "cnki_legacy_live.json"
    c_paper = {"title": "Legacy Live CNKI", "authors": ["王五"], "year": "2026", "doi": "10.1/live-cnki", "pdfUrl": "https://kns.cnki.net/lc.pdf"}
    c_proto = cnki.build_zotero_item(c_paper)
    c_sid = cnki.make_session_id([c_proto])
    c_zot_id = cnki.make_item_id(c_sid, c_proto, 0)
    assert c_zot_id.startswith("zot_")
    c_legacy_id = "cnki_" + c_zot_id[4:]
    c_live_parents = {c_sid: {c_legacy_id}}
    c_attached: dict[str, list[bytes]] = {}
    pdf_c = b"%PDF-1.6\nLEG_CNKI" + b"e" * 2048

    def c_zot(ep, data=None, timeout=15):
        if ep == "ping":
            return 200, {}
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            return (409 if data["sessionID"] in c_live_parents else 201), {}
        return 200, {}

    def c_att(sid, iid, b, _u, **_kw):
        if iid not in c_live_parents.get(sid, set()):
            return 404, "Parent item not found"
        c_attached.setdefault(iid, []).append(b)
        return 201, None

    c_in = tmp_path / "legacy_cnki.json"
    c_in.write_text(json.dumps(c_paper, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(c_ledger))
    with patch.object(cnki, "zotero_request", side_effect=c_zot):
        with patch.object(cnki, "download_pdf", return_value=(pdf_c, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=c_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_in)])
                cnki.main()
                # Second CLI invocation uses canonical ledger receipt and skips duplicate upload!
                cnki.main()
    assert c_attached == {c_legacy_id: [pdf_c]}

    # GS live `pm_` parent session created by 1cd7b6a
    g_ledger = tmp_path / "gs_legacy_live.json"
    g_paper = {"title": "Legacy Live GS", "authors": "Sun Z", "pubDate": "2026", "doi": "10.1/live-gs", "pdfUrl": "https://pub.example.org/lg.pdf"}
    g_proto = gs.build_zotero_item(g_paper)
    g_sid = gs.make_session_id([g_proto])
    g_zot_id = gs.make_item_id(g_sid, g_proto, 0)
    g_legacy_id = "pm_" + g_zot_id[4:]
    g_live_parents = {g_sid: {g_legacy_id}}
    g_attached: dict[str, list[bytes]] = {}
    pdf_g = b"%PDF-1.6\nLEG_GS" + b"f" * 2048

    def g_att(sid, iid, b, _u, **_kw):
        if iid not in g_live_parents.get(sid, set()):
            return 404, "Parent item not found"
        g_attached.setdefault(iid, []).append(b)
        return 201, "ok"

    g_in = tmp_path / "legacy_gs.json"
    g_in.write_text(json.dumps(g_paper, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(g_ledger))
    with patch.object(gs, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"name": "CFD", "filesEditable": True}) if ep in ("ping", "getSelectedCollection") else (409, {})):
        with patch.object(gs, "download_pdf", return_value=(pdf_g, None)):
            with patch.object(gs, "save_attachment", side_effect=g_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(g_in)])
                gs.main()
                gs.main()
    assert g_attached == {g_legacy_id: [pdf_g]}


def test_1838584_p2_chinese_first_seen_at_mixed_record_rejected_and_july17_migrated(tmp_path):
    # Counterexample: OpenAlex-first paper WITH same-day `first_seen_at` + late-merged `cnki-*` previous_ids
    # and old run_json holding only OpenAlex primary ID MUST scrub to 0 -> 0!
    mix_dir = tmp_path / "mixed_fsat" / "data"
    (mix_dir / "chinese_runs").mkdir(parents=True)
    mixed_rec = {
        "id": "10.1234/oa-first",
        "doi": "10.1234/oa-first",
        "title": "OpenAlex First With Timestamp",
        "source": "openalex",
        "sources": ["openalex", "cnki"],
        "previous_ids": ["cnki-late-merge-999"],
        "first_seen": "2026-12-10",
        "first_seen_at": "2026-12-10T09:00:00+08:00",
        "published": "2026-12-10",
    }
    (mix_dir / "2026-12.json").write_text(json.dumps([mixed_rec], ensure_ascii=False), encoding="utf-8")
    rj = mix_dir / "chinese_runs" / "2026-12-10.json"
    rj.write_text(json.dumps({"run_date": "2026-12-10", "new_count": 1, "new_ids": ["10.1234/oa-first"]}), encoding="utf-8")
    md = tmp_path / "mixed_fsat" / "2026-12-10.md"

    for ts in ("2026-12-10T20:00:00+08:00", "2026-12-10T21:00:00+08:00"):
        out = chinese_pipeline.finalize_daily_outputs(
            data_dir=mix_dir, day="2026-12-10", timestamp=ts, run_new_papers=[], all_candidates=[],
            source_counts={"official_journal": 0}, report_path=md, run_json_path=rj,
        )
        assert out == []
        saved = json.loads(rj.read_text("utf-8"))
        assert saved["new_count"] == 0 and saved["new_ids"] == []
        assert "verified_legacy_aliases" not in saved

    # Positive check: repo real 2026-06.json upgraded from 9c43cc7-style 2026-07-17.json stays 2 -> 2 -> 2
    up_dir = tmp_path / "july17_ok" / "data"
    (up_dir / "chinese_runs").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "2026-06.json", up_dir / "2026-06.json")
    rj_717 = up_dir / "chinese_runs" / "2026-07-17.json"
    rj_717.write_text(json.dumps({
        "run_date": "2026-07-17",
        "run_at": "2026-07-17T21:00:00+08:00",
        "new_count": 2,
        "new_ids": ["10.7638/kqdlxxb-2025.0049", "10.7638/kqdlxxb-2026.0057"],
    }), encoding="utf-8")
    md_717 = tmp_path / "july17_ok" / "2026-07-17.md"
    for ts in ("2026-07-17T22:00:00+08:00", "2026-07-17T23:00:00+08:00", "2026-07-17T23:30:00+08:00"):
        res_717 = chinese_pipeline.finalize_daily_outputs(
            data_dir=up_dir, day="2026-07-17", timestamp=ts, run_new_papers=[], all_candidates=[],
            source_counts={"official_journal": 0}, report_path=md_717, run_json_path=rj_717,
        )
        assert [r["id"] for r in res_717] == ["10.7638/kqdlxxb-2025.0049", "10.7638/kqdlxxb-2026.0057"]


def test_1838584_p3_cli_force_item_and_force_attachments_recovery(tmp_path, monkeypatch):
    cnki = _load_module("cnki_18_cli", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_18_cli", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_blob = b"%PDF-1.6\nCLI_RECOVER" + b"r" * 2048

    # (a) CNKI CLI: upload fails with connection lost (exit 1), normal retry exits 1 without duplicate upload,
    # --force-item <id> exits 0 and uploads!
    c_ledger = tmp_path / "cnki_cli_rec.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(c_ledger))
    c_paper = {"title": "CLI Recover CNKI", "authors": ["刘六"], "year": "2026", "doi": "10.1/cli-rec-c", "pdfUrl": "https://kns.cnki.net/cr.pdf"}
    c_in = tmp_path / "cnki_rec.json"
    c_in.write_text(json.dumps(c_paper, ensure_ascii=False), encoding="utf-8")
    c_sid = cnki.make_session_id([cnki.build_zotero_item(c_paper)])
    c_iid = cnki.make_item_id(c_sid, cnki.build_zotero_item(c_paper), 0)

    c_zot_seq = iter([201, 409, 409])
    c_att_seq = iter([(-1, "timeout"), (201, None)])
    c_stored: list[bytes] = []

    def c_att_fn(_s, _i, b, _u, **_kw):
        c_stored.append(b)
        return next(c_att_seq)

    with patch.object(cnki, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"name": "CFD", "filesEditable": True}) if ep in ("ping", "getSelectedCollection") else (next(c_zot_seq), {})):
        with patch.object(cnki, "download_pdf", return_value=(pdf_blob, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=c_att_fn):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_in)])
                with pytest.raises(SystemExit) as exc1:
                    cnki.main()
                assert exc1.value.code == 1 and len(c_stored) == 1

                # Normal retry exits 1 without blind duplicate
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_in)])
                with pytest.raises(SystemExit) as exc2:
                    cnki.main()
                assert exc2.value.code == 1 and len(c_stored) == 1

                # Targeted CLI recovery via --force-item succeeds!
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_in), "--force-item", c_iid])
                cnki.main()
                assert len(c_stored) == 2

    # (b) GS CLI: pending upload exits 1, --force-attachments exits 0!
    g_ledger = tmp_path / "gs_cli_rec.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(g_ledger))
    g_paper = {"title": "CLI Recover GS", "authors": "Ma R", "pubDate": "2026", "doi": "10.1/cli-rec-g", "pdfUrl": "https://pub.example.org/gr.pdf"}
    g_in = tmp_path / "gs_rec.json"
    g_in.write_text(json.dumps(g_paper, ensure_ascii=False), encoding="utf-8")

    g_zot_seq = iter([201, 409, 409])
    g_att_seq = iter([(0, "reset"), (201, "ok")])
    g_stored: list[bytes] = []

    def g_att_fn(_s, _i, b, _u, **_kw):
        g_stored.append(b)
        return next(g_att_seq)

    with patch.object(gs, "zotero_request", side_effect=lambda ep, data=None, timeout=15: (200, {"name": "CFD", "filesEditable": True}) if ep in ("ping", "getSelectedCollection") else (next(g_zot_seq), {})):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=g_att_fn):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(g_in)])
                with pytest.raises(SystemExit) as g_exc1:
                    gs.main()
                assert g_exc1.value.code == 1 and len(g_stored) == 1

                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(g_in)])
                with pytest.raises(SystemExit) as g_exc2:
                    gs.main()
                assert g_exc2.value.code == 1 and len(g_stored) == 1

                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(g_in), "--force-attachments"])
                gs.main()
                assert len(g_stored) == 2
