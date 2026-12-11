"""End-to-end offline regression tests for all 2 P1 + 7 P2 findings from the ab375ed review."""

from __future__ import annotations

import hashlib
import importlib.util
import json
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


def test_ab375ed_p1_1_key_query_param_preserved_for_cnki_and_gs(tmp_path, monkeypatch):
    cnki = _load_module("cnki_ab_p1_1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_ab_p1_1", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nKEY_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nKEY_B" + b"b" * 2048

    # 1. CNKI separate single-paper CLI runs with ?key=A and ?key=B
    cnki_ledger = tmp_path / "cnki_key_ledger.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(cnki_ledger))
    sessions: dict[str, dict[str, dict]] = {}
    attached: dict[str, list[bytes]] = {}

    def make_req(sess_store):
        def _req(ep, data=None, timeout=15):
            if ep == "ping":
                return 200, {}
            if ep == "getSelectedCollection":
                return 200, {"name": "CFD", "filesEditable": True}
            if ep == "saveItems":
                sid = data["sessionID"]
                if sid in sess_store:
                    return 409, {}
                sess_store[sid] = {it["id"]: dict(it) for it in data["items"]}
                return 201, {}
            return 200, {}
        return _req

    def make_att(sess_store, att_store):
        def _att(sid, item_id, pdf_bytes, pdf_url, **kw):
            assert sid in sess_store and item_id in sess_store[sid]
            att_store.setdefault(item_id, []).append(pdf_bytes)
            return 201, None
        return _att

    p_a = tmp_path / "cnki_key_a.json"
    p_b = tmp_path / "cnki_key_b.json"
    p_a.write_text(json.dumps({
        "title": "Same Title Without DOI",
        "authors": [],
        "year": "2026",
        "pageUrl": "https://journal.example.org/article?key=A&utm_source=feed#sec1",
        "pdfUrl": "https://journal.example.org/a.pdf",
    }, ensure_ascii=False), encoding="utf-8")
    p_b.write_text(json.dumps({
        "title": "Same Title Without DOI",
        "authors": [],
        "year": "2026",
        "pageUrl": "https://journal.example.org/article?key=B#sec1",
        "pdfUrl": "https://journal.example.org/b.pdf",
    }, ensure_ascii=False), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=make_req(sessions)):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=make_att(sessions, attached)):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(p_a)])
                cnki.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(p_b)])
                cnki.main()

    assert len(sessions) == 2
    parents = {pid: item for s in sessions.values() for pid, item in s.items()}
    assert len(parents) == 2
    urls = {item["url"]: pid for pid, item in parents.items()}
    assert "https://journal.example.org/article?key=A" in urls
    assert "https://journal.example.org/article?key=B" in urls
    assert attached[urls["https://journal.example.org/article?key=A"]] == [pdf_a]
    assert attached[urls["https://journal.example.org/article?key=B"]] == [pdf_b]

    # 2. GS batch CLI run with ?key=A and ?key=B
    gs_ledger = tmp_path / "gs_key_ledger.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(gs_ledger))
    gs_sessions: dict[str, dict[str, dict]] = {}
    gs_attached: dict[str, list[bytes]] = {}
    gs_in = tmp_path / "gs_keys.json"
    gs_in.write_text(json.dumps([
        {
            "title": "Same GS Title Without DOI",
            "authors": [],
            "pubDate": "2026",
            "url": "https://journal.example.org/article?key=A",
            "pdfUrl": "https://journal.example.org/a.pdf",
        },
        {
            "title": "Same GS Title Without DOI",
            "authors": [],
            "pubDate": "2026",
            "url": "https://journal.example.org/article?key=B",
            "pdfUrl": "https://journal.example.org/b.pdf",
        },
    ], ensure_ascii=False), encoding="utf-8")

    with patch.object(gs, "zotero_request", side_effect=make_req(gs_sessions)):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=make_att(gs_sessions, gs_attached)):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(gs_in)])
                gs.main()

    gs_parents = {pid: item for s in gs_sessions.values() for pid, item in s.items()}
    assert len(gs_parents) == 2
    gs_urls = {item["url"]: pid for pid, item in gs_parents.items()}
    assert gs_attached[gs_urls["https://journal.example.org/article?key=A"]] == [pdf_a]
    assert gs_attached[gs_urls["https://journal.example.org/article?key=B"]] == [pdf_b]


def test_ab375ed_p1_2_duplicate_explicit_id_reassigned_or_blocked(tmp_path, monkeypatch):
    cnki = _load_module("cnki_ab_p1_2", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_ab_p1_2", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nEXP_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nEXP_B" + b"b" * 2048

    # (a) CNKI: distinct DOIs with colliding explicit id="local-1"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "c_exp.json"))
    c_sessions: dict[str, dict[str, dict]] = {}
    c_att: dict[str, list[bytes]] = {}

    def req_for(store):
        def _req(ep, data=None, timeout=15):
            if ep == "ping":
                return 200, {}
            if ep == "getSelectedCollection":
                return 200, {"name": "CFD", "filesEditable": True}
            if ep == "saveItems":
                sid = data["sessionID"]
                if sid in store:
                    return 409, {}
                store[sid] = {it["id"]: dict(it) for it in data["items"]}
                return 201, {}
            return 200, {}
        return _req

    def att_for(store, atts):
        def _att(sid, item_id, pdf_bytes, pdf_url, **kw):
            assert sid in store and item_id in store[sid]
            atts.setdefault(item_id, []).append(pdf_bytes)
            return 201, None
        return _att

    cnki_file = tmp_path / "cnki_dup_explicit.json"
    cnki_file.write_text(json.dumps([
        {
            "itemType": "journalArticle",
            "id": "local-1",
            "title": "Paper One",
            "DOI": "10.1000/dup-explicit-a",
            "pdfUrl": "https://example.org/a.pdf",
        },
        {
            "itemType": "journalArticle",
            "id": "local-1",
            "title": "Paper Two",
            "DOI": "10.1000/dup-explicit-b",
            "pdfUrl": "https://example.org/b.pdf",
        },
    ]), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=req_for(c_sessions)):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=att_for(c_sessions, c_att)):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(cnki_file)])
                cnki.main()

    c_parents = {pid: item for s in c_sessions.values() for pid, item in s.items()}
    assert len(c_parents) == 2
    by_doi = {item["DOI"]: pid for pid, item in c_parents.items()}
    assert c_att[by_doi["10.1000/dup-explicit-a"]] == [pdf_a]
    assert c_att[by_doi["10.1000/dup-explicit-b"]] == [pdf_b]

    # (b) GS: distinct DOIs with colliding explicit id="local-1"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "g_exp.json"))
    g_sessions: dict[str, dict[str, dict]] = {}
    g_att: dict[str, list[bytes]] = {}
    gs_file = tmp_path / "gs_dup_explicit.json"
    gs_file.write_text(json.dumps({
        "uri": "https://example.org/",
        "items": [
            {"itemType": "journalArticle", "id": "local-1", "title": "GS One", "DOI": "10.1000/gs-a"},
            {"itemType": "journalArticle", "id": "local-1", "title": "GS Two", "DOI": "10.1000/gs-b"},
        ],
        "attachments": [
            {"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf"},
            {"itemIndex": 1, "pdfUrl": "https://example.org/b.pdf"},
        ],
    }), encoding="utf-8")

    with patch.object(gs, "zotero_request", side_effect=req_for(g_sessions)):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=att_for(g_sessions, g_att)):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(gs_file)])
                gs.main()

    g_parents = {pid: item for s in g_sessions.values() for pid, item in s.items()}
    assert len(g_parents) == 2
    g_by_doi = {item["DOI"]: pid for pid, item in g_parents.items()}
    assert g_att[g_by_doi["10.1000/gs-a"]] == [pdf_a]
    assert g_att[g_by_doi["10.1000/gs-b"]] == [pdf_b]

    # (c) Identical bibliographic signatures with duplicate explicit id="local-1" MUST block auto-attach
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "g_ambig.json"))
    ambig_sessions: dict[str, dict[str, dict]] = {}
    ambig_att: dict[str, list[bytes]] = {}
    ambig_items = [
        {"itemType": "journalArticle", "id": "local-1", "title": "Identical No DOI", "date": "2026"},
        {"itemType": "journalArticle", "id": "local-1", "title": "Identical No DOI", "date": "2026"},
    ]
    with patch.object(gs, "zotero_request", side_effect=req_for(ambig_sessions)):
        status, _, sid = gs.save_items(ambig_items)
        assert status == 201
        with patch.object(gs, "download_pdf", return_value=(pdf_a, None)):
            with patch.object(gs, "save_attachment", side_effect=att_for(ambig_sessions, ambig_att)):
                ok, fail = gs.attach_explicit_attachments(
                    ambig_items,
                    [{"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf"}],
                    sid,
                )
    assert ok == 0 and fail == 1 and ambig_att == {}


def test_ab375ed_p2_3_recover_2026_07_17_after_wiped_run_json(tmp_path):
    real_june = ROOT / "data" / "2026-06.json"
    june_records = json.loads(real_june.read_text(encoding="utf-8"))
    target_ids = {"10.7638/kqdlxxb-2025.0049", "10.7638/kqdlxxb-2026.0057"}
    subset = [r for r in june_records if r.get("id") in target_ids]
    assert len(subset) == 2

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "2026-06.json").write_text(json.dumps(subset, ensure_ascii=False, indent=2), encoding="utf-8")

    # Simulate 1cd7b6a wiping new_ids to []
    run_json = data_dir / "chinese_runs" / "2026-07-17.json"
    run_json.parent.mkdir(parents=True)
    run_json.write_text(json.dumps({
        "run_date": "2026-07-17",
        "run_at": "2026-07-17T10:00:00+08:00",
        "new_count": 0,
        "run_new_count": 0,
        "candidate_count": 0,
        "source_counts": {},
        "new_ids": [],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = tmp_path / "2026-07-17.md"

    for _ in range(2):
        day_new, actual_new = chinese_pipeline.finalize_daily_outputs_with_stats(
            data_dir=data_dir,
            day="2026-07-17",
            timestamp="2026-07-17T12:00:00+08:00",
            run_new_papers=[],
            all_candidates=[],
            source_counts={"journal_site": 0},
            report_path=report_path,
            run_json_path=run_json,
        )
        assert {d["id"] for d in day_new} == target_ids
        assert actual_new == []
        saved = json.loads(run_json.read_text(encoding="utf-8"))
        assert saved["new_count"] == 2
        assert set(saved["new_ids"]) == target_ids
        assert saved.get("verified_legacy_aliases_version") == 2
        assert len(saved.get("verified_legacy_aliases") or {}) == 2


def test_ab375ed_p2_4_unversioned_corrupted_verified_legacy_aliases_scrubbed(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    # Record originally discovered by OpenAlex on 2026-07-18, later merged with a cnki alias
    oa_first_rec = {
        "id": "10.1234/oa-first-merged",
        "title": "OA First Merged Paper",
        "published": "2026-07-18",
        "first_seen": "2026-07-18",
        "source": "openalex",
        "sources": ["openalex", "cnki"],
        "previous_ids": ["oa-W111", "cnki-legacy-999"],
        "is_cfd": True,
    }
    (data_dir / "2026-07.json").write_text(json.dumps([oa_first_rec], ensure_ascii=False, indent=2), encoding="utf-8")

    # Corrupted 1838584 run_json without verified_legacy_aliases_version
    run_json = data_dir / "chinese_runs" / "2026-07-18.json"
    run_json.parent.mkdir(parents=True)
    run_json.write_text(json.dumps({
        "run_date": "2026-07-18",
        "run_at": "2026-07-18T10:00:00+08:00",
        "new_count": 1,
        "run_new_count": 0,
        "candidate_count": 0,
        "source_counts": {},
        "new_ids": ["10.1234/oa-first-merged"],
        "verified_legacy_aliases": {"10.1234/oa-first-merged": "cnki-legacy-999"},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = tmp_path / "2026-07-18.md"

    for _ in range(2):
        day_new, _ = chinese_pipeline.finalize_daily_outputs_with_stats(
            data_dir=data_dir,
            day="2026-07-18",
            timestamp="2026-07-18T12:00:00+08:00",
            run_new_papers=[],
            all_candidates=[],
            source_counts={},
            report_path=report_path,
            run_json_path=run_json,
        )
        assert day_new == []
        saved = json.loads(run_json.read_text(encoding="utf-8"))
        assert saved["new_count"] == 0
        assert saved["new_ids"] == []
        assert "verified_legacy_aliases" not in saved


def test_ab375ed_p2_5_cross_batch_subset_reuse_and_fresh_restart_eviction(tmp_path, monkeypatch):
    cnki = _load_module("cnki_ab_p2_5", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_ab_p2_5", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    ledger = tmp_path / "shared_sessions.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))

    sessions: dict[str, dict[str, dict]] = {}
    attached: dict[str, list[bytes]] = {}
    pdf_a = b"%PDF-1.6\nBATCH_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nBATCH_B" + b"b" * 2048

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
        attached.setdefault(item_id, []).append(pdf_bytes)
        return 201, None

    # 1. CNKI saves batch [A, B] metadata-only
    batch_file = tmp_path / "cnki_ab.json"
    batch_file.write_text(json.dumps([
        {"title": "Batch Paper A", "authors": ["Author A"], "year": "2026", "doi": "10.1000/batch-a"},
        {"title": "Batch Paper B", "authors": ["Author B"], "year": "2026", "doi": "10.1000/batch-b"},
    ]), encoding="utf-8")
    # 2. GS submits subset [B] with PDF
    single_b_file = tmp_path / "gs_b.json"
    single_b_file.write_text(json.dumps({
        "title": "Batch Paper B",
        "authors": ["Author B"],
        "pubDate": "2026",
        "doi": "10.1000/batch-b",
        "pdfUrl": "https://example.org/b.pdf",
    }), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(gs, "zotero_request", side_effect=zot_req):
            with patch.object(gs, "download_pdf", return_value=(pdf_b, None)):
                with patch.object(gs, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(batch_file)])
                    cnki.main()
                    assert len(sessions) == 1
                    orig_sid = next(iter(sessions))

                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(single_b_file)])
                    gs.main()

    assert len(sessions) == 1
    assert len(sessions[orig_sid]) == 2
    b_parent_id = next(pid for pid, it in sessions[orig_sid].items() if it.get("DOI") == "10.1000/batch-b")
    assert attached[b_parent_id] == [pdf_b]

    # 3. Simulate Zotero restart (sessions cleared). Re-saving [B] alone returns 201 under orig_sid
    # and MUST evict stale pointer for [A], so saving [A] later succeeds with a clean session.
    sessions.clear()
    attached.clear()
    single_a_file = tmp_path / "cnki_a.json"
    single_a_file.write_text(json.dumps({
        "title": "Batch Paper A",
        "authors": ["Author A"],
        "year": "2026",
        "doi": "10.1000/batch-a",
        "pdfUrl": "https://example.org/a.pdf",
    }), encoding="utf-8")

    with patch.object(gs, "zotero_request", side_effect=zot_req):
        with patch.object(gs, "download_pdf", return_value=(pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(single_b_file)])
                gs.main()
    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", return_value=(pdf_a, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(single_a_file)])
                cnki.main()

    all_parents = {pid: it for s in sessions.values() for pid, it in s.items()}
    assert len(all_parents) == 2
    a_parent_id = next(pid for pid, it in all_parents.items() if it.get("DOI") == "10.1000/batch-a")
    assert attached[a_parent_id] == [pdf_a]


def test_ab375ed_p2_6_upgrade_from_1cd7b6a_metadata_only_cnki_session(tmp_path, monkeypatch):
    cnki = _load_module("cnki_ab_p2_6", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_ab_p2_6", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    ledger = tmp_path / "legacy_upgrade_ledger.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))

    # Reconstruct the exact 1cd7b6a metadata-only CNKI session (DOI dropped, only bib sig) + session lock file
    bib_sig_1cd7 = "bib|legacy cnki doi upgrade|author:alice wang::|journal of cfd|2026"
    old_sid = hashlib.md5(bib_sig_1cd7.encode("utf-8")).hexdigest()[:12]
    old_item_id = f"cnki_{old_sid}_{hashlib.sha256((bib_sig_1cd7 + '|0').encode('utf-8')).hexdigest()[:12]}"
    key_digest = hashlib.sha256(f"cnki|{old_sid}".encode("utf-8")).hexdigest()[:16]
    Path(f"{ledger}.{key_digest}.session.lock").write_text("", encoding="utf-8")

    sessions = {
        old_sid: {
            old_item_id: {
                "id": old_item_id,
                "itemType": "journalArticle",
                "title": "Legacy CNKI DOI Upgrade",
                "publicationTitle": "Journal of CFD",
                "date": "2026",
            }
        }
    }
    attached: dict[str, list[bytes]] = {}
    pdf_blob = b"%PDF-1.6\nUPGRADE" + b"u" * 2048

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
        attached.setdefault(item_id, []).append(pdf_bytes)
        return 201, None

    cnki_in = tmp_path / "legacy_upgrade.json"
    cnki_in.write_text(json.dumps({
        "title": "Legacy CNKI DOI Upgrade",
        "authors": ["Alice Wang"],
        "journal": "Journal of CFD",
        "year": "2026",
        "doi": "10.7638/legacy-upgrade-1",
        "pdfUrl": "https://example.org/upgrade.pdf",
    }), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", return_value=(pdf_blob, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=zot_att):
                # Without explicit confirmation, weak bib-only candidate refuses auto-merge (no duplicate / no wrong upload)
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(cnki_in)])
                with pytest.raises(SystemExit) as exc:
                    cnki.main()
                assert exc.value.code == 1
                assert attached == {}

                # With --adopt-legacy-session <old_sid>, adopts legacy session and attaches PDF cleanly
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", "--adopt-legacy-session", old_sid, str(cnki_in)])
                cnki.main()

    assert list(sessions.keys()) == [old_sid]
    assert list(sessions[old_sid].keys()) == [old_item_id]
    assert attached == {old_item_id: [pdf_blob]}

    # Also verify GS CLI attach-only follow-up hits the same live legacy session
    gs_in = tmp_path / "legacy_upgrade_gs.json"
    gs_in.write_text(json.dumps({
        "title": "Legacy CNKI DOI Upgrade",
        "authors": ["Alice Wang"],
        "journal": "Journal of CFD",
        "pubDate": "2026",
        "doi": "10.7638/legacy-upgrade-1",
        "pdfUrl": "https://example.org/upgrade.pdf",
    }), encoding="utf-8")
    with patch.object(gs, "zotero_request", side_effect=zot_req):
        with patch.object(gs, "download_pdf", return_value=(pdf_blob, None)):
            with patch.object(gs, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(gs_in)])
                gs.main()
    assert list(sessions.keys()) == [old_sid]
    assert attached == {old_item_id: [pdf_blob]}


def test_ab375ed_p2_7_gs_force_item_numeric_index_ignores_missing_pdf_offset(tmp_path, monkeypatch):
    gs = _load_module("gs_ab_p2_7", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    ledger = tmp_path / "gs_idx_ledger.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))

    pdf_b = b"%PDF-1.6\nPDF_B" + b"b" * 2048
    pdf_c = b"%PDF-1.6\nPDF_C" + b"c" * 2048

    papers = [
        {"title": "Paper A (no PDF)", "doi": "10.1000/idx-a"},
        {"title": "Paper B (index 1)", "doi": "10.1000/idx-b", "pdfUrl": "https://example.org/b.pdf"},
        {"title": "Paper C (index 2)", "doi": "10.1000/idx-c", "pdfUrl": "https://example.org/c.pdf"},
    ]
    items = [gs.build_zotero_item(p) for p in papers]
    sid = gs.make_session_id(items)
    for occ, it in enumerate(items):
        it["id"] = gs.make_item_id(sid, it, 0)

    # Mark both B and C pending upload so only the forced index should upload
    for it, blob in ((items[1], pdf_b), (items[2], pdf_c)):
        gs._mark_pending_upload(str(ledger), gs._make_ledger_key(sid, it["id"]), gs._pdf_content_token(blob))

    uploaded: list[str] = []

    def fake_zot(ep, data=None, timeout=15):
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        return 200, {}

    def fake_dl(url, **_kw):
        return (pdf_b if "b.pdf" in url else pdf_c), None

    def fake_att(_sid, iid, _bytes, _url, **_kw):
        uploaded.append(iid)
        return 201, "ok"

    with patch.object(gs, "zotero_request", side_effect=fake_zot):
        with patch.object(gs, "download_pdf", side_effect=fake_dl):
            with patch.object(gs, "save_attachment", side_effect=fake_att):
                ok, fail = gs.attach_pdfs_for_items(
                    papers,
                    items,
                    sid,
                    state_file=str(ledger),
                    force_items=["1"],
                )

    assert uploaded == [items[1]["id"]]
    assert ok == 1 and fail == 1


def test_ab375ed_p2_8_gs_items_wrapper_uploads_attachments_and_honors_force_flags(tmp_path, monkeypatch):
    gs = _load_module("gs_ab_p2_8", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    ledger = tmp_path / "gs_wrapper.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))

    pdf_a = b"%PDF-1.6\nWRAP_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nWRAP_B" + b"b" * 2048
    sessions: dict[str, dict[str, dict]] = {}
    attached: dict[str, list[bytes]] = {}
    fail_b_first = True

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
        nonlocal fail_b_first
        if fail_b_first and pdf_bytes == pdf_b:
            fail_b_first = False
            return -1, "Timeout"
        attached.setdefault(item_id, []).append(pdf_bytes)
        return 201, "ok"

    wrapper_file = tmp_path / "wrapper.json"
    wrapper_file.write_text(json.dumps({
        "uri": "https://example.org/batch",
        "items": [
            {"itemType": "journalArticle", "title": "Wrap A", "DOI": "10.1000/wrap-a"},
            {"itemType": "journalArticle", "title": "Wrap B", "DOI": "10.1000/wrap-b"},
        ],
        "attachments": [
            {"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf", "title": "PDF A"},
            {"itemIndex": 1, "pdfUrl": "https://example.org/b.pdf", "title": "PDF B"},
        ],
    }), encoding="utf-8")

    with patch.object(gs, "zotero_request", side_effect=zot_req):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=zot_att):
                # 1st run: B times out -> exits 1 with pending verification retained
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(wrapper_file)])
                with pytest.raises(SystemExit) as exc1:
                    gs.main()
                assert exc1.value.code == 1

                # 2nd run with --force-item 1 succeeds and does NOT duplicate A
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(wrapper_file), "--force-item", "1"])
                gs.main()

    parents = {pid: it for s in sessions.values() for pid, it in s.items()}
    by_doi = {it["DOI"]: pid for pid, it in parents.items()}
    assert attached[by_doi["10.1000/wrap-a"]] == [pdf_a]
    assert attached[by_doi["10.1000/wrap-b"]] == [pdf_b]


def test_ab375ed_p2_9_cnki_elearning_not_shadowed_by_top_level_title(tmp_path, monkeypatch):
    cnki = _load_module("cnki_ab_p2_9", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "elearning_ledger.json"))

    captured_items: list[dict] = []

    def zot_req(ep, data=None, timeout=15):
        if ep == "ping":
            return 200, {}
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            captured_items.extend(data["items"])
            return 201, {}
        return 200, {}

    in_file = tmp_path / "elearning_and_title.json"
    in_file.write_text(json.dumps({
        "title": "页面覆盖标题",
        "ELEARNING": (
            "Title-题名: 知网原始题名\n"
            "Author-作者: 张三; 李四\n"
            "Source-刊名: 空气动力学学报\n"
            "Year-年: 2026\n"
            "Summary-摘要: 这是一段摘要。\n"
            "DOI-DOI: 10.7638/kqdlxxb-2026.9999\n"
        ),
        "dbcode": "CJFD",
        "dbname": "CJFDLAST2026",
        "filename": "KQDL202601001",
    }, ensure_ascii=False), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(in_file)])
        cnki.main()

    assert len(captured_items) == 1
    it = captured_items[0]
    assert it["title"] == "页面覆盖标题"
    assert it["DOI"] == "10.7638/kqdlxxb-2026.9999"
    assert it["publicationTitle"] == "空气动力学学报"
    assert [c["name"] for c in it["creators"]] == ["张三", "李四"]
