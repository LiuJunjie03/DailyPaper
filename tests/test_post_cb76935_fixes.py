"""End-to-end offline regression tests for all 3 P1 + 5 P2 findings from the cb76935 review."""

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


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_connector_double():
    sessions: dict[str, dict[str, dict]] = {}
    attached: dict[str, list[bytes]] = {}
    metadata_records: list[dict] = []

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
        metadata_records.append({"sid": sid, "item_id": item_id, "pdf_url": pdf_url})
        return 201, "ok"

    return sessions, attached, metadata_records, zot_req, zot_att


def test_cb76935_p1_1_swapped_explicit_ids_on_retry_do_not_swap_attachments(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p1_1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p1_1", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nSWAP_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nSWAP_B" + b"b" * 2048

    # 1. CNKI: Create A->id1, B->id2; then replay same DOIs with swapped A->id2, B->id1 + PDFs
    c_ledger = tmp_path / "c_swap.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(c_ledger))
    c_sess, c_att, _, c_req, c_att_fn = _make_connector_double()

    c_meta = tmp_path / "c_meta.json"
    c_meta.write_text(json.dumps({
        "items": [
            {"itemType": "journalArticle", "id": "id-1", "title": "Paper A", "DOI": "10.1000/swap-a"},
            {"itemType": "journalArticle", "id": "id-2", "title": "Paper B", "DOI": "10.1000/swap-b"},
        ]
    }), encoding="utf-8")
    c_retry = tmp_path / "c_retry.json"
    c_retry.write_text(json.dumps({
        "items": [
            {"itemType": "journalArticle", "id": "id-2", "title": "Paper A", "DOI": "10.1000/swap-a"},
            {"itemType": "journalArticle", "id": "id-1", "title": "Paper B", "DOI": "10.1000/swap-b"},
        ],
        "attachments": [
            {"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf"},
            {"itemIndex": 1, "pdfUrl": "https://example.org/b.pdf"},
        ],
    }), encoding="utf-8")
    c_single_a = tmp_path / "c_single_a.json"
    c_single_a.write_text(json.dumps({
        "title": "Paper A",
        "doi": "10.1000/swap-a",
        "pdfUrl": "https://example.org/a.pdf",
    }), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=c_req):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=c_att_fn):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_meta)])
                cnki.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_retry)])
                cnki.main()
                # Follow-up single paper A must still see id-1 (not corrupted id-2)
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(c_single_a)])
                cnki.main()

    assert len(c_sess) == 1
    assert c_att == {"id-1": [pdf_a], "id-2": [pdf_b]}

    # 2. GS: Same swapped explicit ID test
    g_ledger = tmp_path / "g_swap.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(g_ledger))
    g_sess, g_att, _, g_req, g_att_fn = _make_connector_double()

    g_meta = tmp_path / "g_meta.json"
    g_meta.write_text(json.dumps({
        "items": [
            {"itemType": "journalArticle", "id": "g-1", "title": "GS Paper A", "DOI": "10.1000/gswap-a"},
            {"itemType": "journalArticle", "id": "g-2", "title": "GS Paper B", "DOI": "10.1000/gswap-b"},
        ]
    }), encoding="utf-8")
    g_retry = tmp_path / "g_retry.json"
    g_retry.write_text(json.dumps({
        "items": [
            {"itemType": "journalArticle", "id": "g-2", "title": "GS Paper A", "DOI": "10.1000/gswap-a"},
            {"itemType": "journalArticle", "id": "g-1", "title": "GS Paper B", "DOI": "10.1000/gswap-b"},
        ],
        "attachments": [
            {"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf"},
            {"itemIndex": 1, "pdfUrl": "https://example.org/b.pdf"},
        ],
    }), encoding="utf-8")

    with patch.object(gs, "zotero_request", side_effect=g_req):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=g_att_fn):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(g_meta)])
                gs.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(g_retry)])
                gs.main()

    assert len(g_sess) == 1
    assert g_att == {"g-1": [pdf_a], "g-2": [pdf_b]}


def test_cb76935_p1_2_weak_legacy_session_rejects_different_paper_and_verifies_url_match(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p1_2", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p1_2", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_one = b"%PDF-1.6\nED_ONE" + b"1" * 2048
    pdf_two = b"%PDF-1.6\nED_TWO" + b"2" * 2048

    # Part A: Weak bib-only 1cd7b6a session ("Editorial", DOI dropped)
    ledger = tmp_path / "weak_legacy.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))

    bib_sig = "bib|editorial||journal of fluids|2026"
    old_sid = hashlib.md5(bib_sig.encode("utf-8")).hexdigest()[:12]
    old_item_id = f"cnki_{old_sid}_{hashlib.sha256((bib_sig + '|0').encode('utf-8')).hexdigest()[:12]}"
    key_digest = hashlib.sha256(f"cnki|{old_sid}".encode("utf-8")).hexdigest()[:16]
    Path(f"{ledger}.{key_digest}.session.lock").write_text("", encoding="utf-8")

    sessions, attached, _, zot_req, zot_att = _make_connector_double()
    sessions[old_sid] = {
        old_item_id: {
            "id": old_item_id,
            "itemType": "journalArticle",
            "title": "Editorial",
            "publicationTitle": "Journal of Fluids",
            "date": "2026",
        }
    }

    paper_two_cnki = tmp_path / "ed_two_cnki.json"
    paper_two_cnki.write_text(json.dumps({
        "title": "Editorial",
        "authors": [],
        "journal": "Journal of Fluids",
        "year": "2026",
        "doi": "10.1000/editorial-two",
        "pageUrl": "https://example.org/editorial-two",
        "pdfUrl": "https://example.org/two.pdf",
    }), encoding="utf-8")
    paper_two_gs = tmp_path / "ed_two_gs.json"
    paper_two_gs.write_text(json.dumps({
        "title": "Editorial",
        "authors": [],
        "journal": "Journal of Fluids",
        "pubDate": "2026",
        "doi": "10.1000/editorial-two",
        "url": "https://example.org/editorial-two",
        "pdfUrl": "https://example.org/two.pdf",
    }), encoding="utf-8")

    # 1. Without flags, both CNKI and GS MUST refuse silent merge into old_sid
    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", return_value=(pdf_two, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(paper_two_cnki)])
                with pytest.raises(SystemExit) as e1:
                    cnki.main()
                assert e1.value.code == 1
    with patch.object(gs, "zotero_request", side_effect=zot_req):
        with patch.object(gs, "download_pdf", return_value=(pdf_two, None)):
            with patch.object(gs, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(paper_two_gs)])
                with pytest.raises(SystemExit) as e2:
                    gs.main()
                assert e2.value.code == 1
    assert len(sessions) == 1 and attached == {}

    # 2. Explicitly adopting old_sid for paper ONE attaches one.pdf and claims old_sid for doi:.../one;
    # afterwards, paper TWO auto-creates its own 2nd parent without needing --new-session!
    paper_one = tmp_path / "ed_one_cnki.json"
    paper_one.write_text(json.dumps({
        "title": "Editorial",
        "authors": [],
        "journal": "Journal of Fluids",
        "year": "2026",
        "doi": "10.1000/editorial-one",
        "pageUrl": "https://example.org/editorial-one",
        "pdfUrl": "https://example.org/one.pdf",
    }), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_one if "one" in u else pdf_two, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", "--adopt-legacy-session", old_sid, str(paper_one)])
                cnki.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(paper_two_cnki)])
                cnki.main()

    assert len(sessions) == 2
    assert attached[old_item_id] == [pdf_one]
    new_sid = next(sid for sid in sessions if sid != old_sid)
    new_parent_id = next(iter(sessions[new_sid]))
    assert attached[new_parent_id] == [pdf_two]

    # Part B: URL-verified 1838584 legacy session auto-adopts SAME URL without flags, rejects DIFFERENT URL
    ledger_v = tmp_path / "url_verified_legacy.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger_v))
    sig_v = "bib|editorial|author:john smith::|journal of fluids|2026|https://kns.cnki.net/KCMS/detail/detail.aspx?dbcode=CJFD&dbname=CJFDLAST2026&filename=P1"
    old_sid_v = hashlib.md5(sig_v.encode("utf-8")).hexdigest()[:12]
    old_id_v = f"zot_{old_sid_v}_{hashlib.sha256((sig_v + '|0').encode('utf-8')).hexdigest()[:12]}"
    kd_v = hashlib.sha256(f"zotero|{old_sid_v}".encode("utf-8")).hexdigest()[:16]
    Path(f"{ledger_v}.{kd_v}.session.lock").write_text("", encoding="utf-8")

    sess_v, att_v, _, req_v, att_fn_v = _make_connector_double()
    sess_v[old_sid_v] = {old_id_v: {"id": old_id_v, "title": "Editorial"}}

    same_url_p = tmp_path / "same_url_p.json"
    same_url_p.write_text(json.dumps({
        "title": "Editorial",
        "authors": ["John Smith"],
        "journal": "Journal of Fluids",
        "year": "2026",
        "doi": "10.1000/verified-p1",
        "dbcode": "CJFD",
        "dbname": "CJFDLAST2026",
        "filename": "P1",
        "pdfUrl": "https://example.org/p1.pdf",
    }), encoding="utf-8")
    diff_url_p = tmp_path / "diff_url_p.json"
    diff_url_p.write_text(json.dumps({
        "title": "Editorial",
        "authors": ["John Smith"],
        "journal": "Journal of Fluids",
        "year": "2026",
        "doi": "10.1000/verified-p2",
        "dbcode": "CJFD",
        "dbname": "CJFDLAST2026",
        "filename": "P2",
        "pdfUrl": "https://example.org/p2.pdf",
    }), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=req_v):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_one if "p1" in u else pdf_two, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=att_fn_v):
                # Same CNKI detail URL auto-upgrades seamlessly without flags
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(same_url_p)])
                cnki.main()
                # Different paper with different CNKI detail URL creates its own 2nd session cleanly
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(diff_url_p)])
                cnki.main()

    assert len(sess_v) == 2
    assert att_v[old_id_v] == [pdf_one]
    other_sid = next(sid for sid in sess_v if sid != old_sid_v)
    other_pid = next(iter(sess_v[other_sid]))
    assert att_v[other_pid] == [pdf_two]


def test_cb76935_p1_3_hash_route_fragments_create_distinct_parents_and_preserve_routes(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p1_3", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p1_3", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nHASH_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nHASH_B" + b"b" * 2048

    # 1. CNKI separate runs with #/article/A and #/article/B
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "c_hash.json"))
    c_sess, c_att, _, c_req, c_att_fn = _make_connector_double()
    pa = tmp_path / "ha.json"
    pb = tmp_path / "hb.json"
    pa.write_text(json.dumps({
        "title": "SPA Same Title",
        "year": "2026",
        "pageUrl": "https://spa.example.org/view#/article/A",
        "pdfUrl": "https://spa.example.org/a.pdf",
    }), encoding="utf-8")
    pb.write_text(json.dumps({
        "title": "SPA Same Title",
        "year": "2026",
        "pageUrl": "https://spa.example.org/view#/article/B",
        "pdfUrl": "https://spa.example.org/b.pdf",
    }), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=c_req):
        with patch.object(cnki, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=c_att_fn):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(pa)])
                cnki.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(pb)])
                cnki.main()

    assert len(c_sess) == 2
    c_parents = {pid: it for s in c_sess.values() for pid, it in s.items()}
    c_urls = {it["url"]: pid for pid, it in c_parents.items()}
    assert c_att[c_urls["https://spa.example.org/view#/article/A"]] == [pdf_a]
    assert c_att[c_urls["https://spa.example.org/view#/article/B"]] == [pdf_b]

    # 2. GS separate runs with #/article/A and #/article/B
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / "g_hash.json"))
    g_sess, g_att, _, g_req, g_att_fn = _make_connector_double()
    gpa = tmp_path / "gha.json"
    gpb = tmp_path / "ghb.json"
    gpa.write_text(json.dumps({
        "title": "GS SPA Title",
        "pubDate": "2026",
        "url": "https://spa.example.org/view#/article/A",
        "pdfUrl": "https://spa.example.org/a.pdf",
    }), encoding="utf-8")
    gpb.write_text(json.dumps({
        "title": "GS SPA Title",
        "pubDate": "2026",
        "url": "https://spa.example.org/view#/article/B",
        "pdfUrl": "https://spa.example.org/b.pdf",
    }), encoding="utf-8")

    with patch.object(gs, "zotero_request", side_effect=g_req):
        with patch.object(gs, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None)):
            with patch.object(gs, "save_attachment", side_effect=g_att_fn):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(gpa)])
                gs.main()
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(gpb)])
                gs.main()

    assert len(g_sess) == 2
    g_parents = {pid: it for s in g_sess.values() for pid, it in s.items()}
    g_urls = {it["url"]: pid for pid, it in g_parents.items()}
    assert g_att[g_urls["https://spa.example.org/view#/article/A"]] == [pdf_a]
    assert g_att[g_urls["https://spa.example.org/view#/article/B"]] == [pdf_b]


def test_cb76935_p2_1_replay_full_batch_after_subset_restart_creates_missing_parent(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p2_1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p2_1", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nRPL_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nRPL_B" + b"b" * 2048

    for label, mod, url_key in (("cnki", cnki, "pdfUrl"), ("gs", gs, "pdfUrl")):
        ledger = tmp_path / f"{label}_replay.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        sessions, attached, _, zot_req, zot_att = _make_connector_double()

        batch_meta = tmp_path / f"{label}_ab_meta.json"
        batch_meta.write_text(json.dumps([
            {"title": "Replay A", "authors": ["Author A"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-ra"},
            {"title": "Replay B", "authors": ["Author B"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-rb"},
        ]), encoding="utf-8")
        single_b = tmp_path / f"{label}_b_pdf.json"
        single_b.write_text(json.dumps({
            "title": "Replay B",
            "authors": ["Author B"],
            "year": "2026",
            "pubDate": "2026",
            "doi": f"10.1000/{label}-rb",
            url_key: "https://example.org/b.pdf",
        }), encoding="utf-8")
        batch_full = tmp_path / f"{label}_ab_pdf.json"
        batch_full.write_text(json.dumps([
            {"title": "Replay A", "authors": ["Author A"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-ra", url_key: "https://example.org/a.pdf"},
            {"title": "Replay B", "authors": ["Author B"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-rb", url_key: "https://example.org/b.pdf"},
        ]), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    # Step 1: initial [A, B]
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(batch_meta)])
                    mod.main()
                    # Step 2: simulate Zotero restart
                    sessions.clear()
                    attached.clear()
                    # Step 3: recover subset [B]
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(single_b)])
                    mod.main()
                    # Step 4: replay full batch [A, B] -> MUST create missing A in new session and NOT duplicate B
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(batch_full)])
                    mod.main()

        parents = {pid: it for s in sessions.values() for pid, it in s.items()}
        assert len(parents) == 2
        by_doi = {it["DOI"]: pid for pid, it in parents.items()}
        assert attached[by_doi[f"10.1000/{label}-ra"]] == [pdf_a]
        assert attached[by_doi[f"10.1000/{label}-rb"]] == [pdf_b]


def test_cb76935_p2_2_overlapping_batch_reuses_existing_b_and_creates_only_c(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p2_2", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p2_2", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_b = b"%PDF-1.6\nOVL_B" + b"b" * 2048
    pdf_c = b"%PDF-1.6\nOVL_C" + b"c" * 2048

    for label, mod in (("cnki", cnki), ("gs", gs)):
        ledger = tmp_path / f"{label}_ovl.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        sessions, attached, _, zot_req, zot_att = _make_connector_double()

        ab_file = tmp_path / f"{label}_ab.json"
        ab_file.write_text(json.dumps([
            {"title": "Overlap A", "authors": ["Author A"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-oa"},
            {"title": "Overlap B", "authors": ["Author B"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-ob"},
        ]), encoding="utf-8")
        bc_file = tmp_path / f"{label}_bc.json"
        bc_file.write_text(json.dumps([
            {"title": "Overlap B", "authors": ["Author B"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-ob", "pdfUrl": "https://example.org/b.pdf"},
            {"title": "Overlap C", "authors": ["Author C"], "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-oc", "pdfUrl": "https://example.org/c.pdf"},
        ]), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", side_effect=lambda u, **_kw: (pdf_b if "b.pdf" in u else pdf_c, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(ab_file)])
                    mod.main()
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(bc_file)])
                    mod.main()

        parents = [it for s in sessions.values() for it in s.values()]
        assert len(parents) == 3  # A, B, C exactly once (no duplicate B!)
        by_doi = {it["DOI"]: it["id"] for it in parents}
        assert attached[by_doi[f"10.1000/{label}-ob"]] == [pdf_b]
        assert attached[by_doi[f"10.1000/{label}-oc"]] == [pdf_c]


def test_cb76935_p2_3_multi_item_wrapper_rejects_missing_item_index(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p2_3", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p2_3", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_blob = b"%PDF-1.6\nMISS_IDX" + b"m" * 2048

    for label, mod in (("cnki", cnki), ("gs", gs)):
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(tmp_path / f"{label}_miss_idx.json"))
        sessions, attached, _, zot_req, zot_att = _make_connector_double()

        multi_wrapper = tmp_path / f"{label}_multi_no_idx.json"
        multi_wrapper.write_text(json.dumps({
            "items": [
                {"itemType": "journalArticle", "title": "First", "DOI": f"10.1000/{label}-m1"},
                {"itemType": "journalArticle", "title": "Second", "DOI": f"10.1000/{label}-m2"},
            ],
            "attachments": [{"pdfUrl": "https://example.org/b.pdf", "title": "Paper B PDF"}],
        }), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", return_value=(pdf_blob, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(multi_wrapper)])
                    with pytest.raises(SystemExit) as exc:
                        mod.main()
                    assert exc.value.code == 1
        assert attached == {}

        # Single-item wrapper omitting itemIndex continues to default to index 0
        single_wrapper = tmp_path / f"{label}_single_no_idx.json"
        single_wrapper.write_text(json.dumps({
            "items": [{"itemType": "journalArticle", "title": "Only", "DOI": f"10.1000/{label}-s1"}],
            "attachments": [{"pdfUrl": "https://example.org/s.pdf", "title": "Only PDF"}],
        }), encoding="utf-8")
        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", return_value=(pdf_blob, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(single_wrapper)])
                    mod.main()
        s_parent = next(
            it["id"] for s in sessions.values() for it in s.values() if it["DOI"] == f"10.1000/{label}-s1"
        )
        assert attached[s_parent] == [pdf_blob]


def test_cb76935_p2_4_gs_and_cnki_preserve_raw_json_index_across_null_entries(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p2_4", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p2_4", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_b = b"%PDF-1.6\nNULL_B" + b"b" * 2048
    pdf_c = b"%PDF-1.6\nNULL_C" + b"c" * 2048

    for label, mod in (("cnki", cnki), ("gs", gs)):
        ledger = tmp_path / f"{label}_null.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        sessions, attached, _, zot_req, zot_att = _make_connector_double()

        null_list = tmp_path / f"{label}_null_list.json"
        null_list.write_text(json.dumps([
            None,
            {"title": "Real Index 1 (B)", "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-nb", "pdfUrl": "https://example.org/b.pdf"},
            {"title": "Real Index 2 (C)", "year": "2026", "pubDate": "2026", "doi": f"10.1000/{label}-nc", "pdfUrl": "https://example.org/c.pdf"},
        ]), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", side_effect=lambda u, **_kw: (pdf_b if "b.pdf" in u else pdf_c, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    # First run uploads both B and C cleanly
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(null_list)])
                    mod.main()
                    attached.clear()

                    # Second run with --force-item 1 MUST re-upload ONLY index 1 (B), NOT index 2 (C)
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", "--force-item", "1", str(null_list)])
                    mod.main()

        parents = {it["DOI"]: it["id"] for s in sessions.values() for it in s.values()}
        b_id = parents[f"10.1000/{label}-nb"]
        c_id = parents[f"10.1000/{label}-nc"]
        assert attached == {b_id: [pdf_b]}
        assert c_id not in attached


def test_cb76935_p2_5_volatile_auth_query_params_stripped_from_metadata_and_sessions_file(tmp_path, monkeypatch):
    cnki = _load_module("cnki_cb_p2_5", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_cb_p2_5", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_blob = b"%PDF-1.6\nSANITIZE" + b"s" * 2048

    for label, mod, url_field in (("cnki", cnki, "pageUrl"), ("gs", gs, "url")):
        ledger = tmp_path / f"{label}_san.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        seen_uris: list[str] = []
        seen_item_urls: list[str] = []
        seen_att_header_urls: list[str] = []

        def fake_zot(ep, data=None, timeout=15):
            if ep == "ping":
                return 200, {}
            if ep == "getSelectedCollection":
                return 200, {"name": "CFD", "filesEditable": True}
            if ep == "saveItems":
                seen_uris.append(data["uri"])
                for it in data["items"]:
                    seen_item_urls.append(it.get("url", ""))
                return 201, {}
            return 200, {}

        class _Resp:
            status = 201

            def read(self):
                return b"ok"

        def fake_urlopen(req, timeout=60):
            meta = json.loads(req.get_header("X-metadata"))
            seen_att_header_urls.append(meta.get("url", ""))
            return _Resp()

        in_file = tmp_path / f"{label}_secret.json"
        in_file.write_text(json.dumps({
            "title": "Sanitized No DOI Paper",
            "year": "2026",
            "pubDate": "2026",
            url_field: "https://journal.example.org/article?key=ART42&access_token=SECRET_AT&token=SECRET_TOK#sec2",
            "pdfUrl": "https://cdn.example.org/paper.pdf?key=ART42&token=SECRET_PDF_TOK&sig=SECRET_SIG",
        }), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=fake_zot):
            with patch.object(mod, "download_pdf", return_value=(pdf_blob, None if label == "gs" else "application/pdf")):
                with patch.object(mod.urllib.request, "urlopen", side_effect=fake_urlopen):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(in_file)])
                    mod.main()

        assert seen_uris == ["https://journal.example.org/article?key=ART42"]
        assert seen_item_urls == ["https://journal.example.org/article?key=ART42"]
        assert seen_att_header_urls == ["https://cdn.example.org/paper.pdf?key=ART42"]
        sess_file = Path(f"{ledger}.sessions.json")
        assert sess_file.is_file()
        sess_text = sess_file.read_text(encoding="utf-8")
        assert "SECRET_AT" not in sess_text
        assert "SECRET_TOK" not in sess_text
        assert "SECRET_PDF_TOK" not in sess_text
        assert "journal.example.org" not in sess_text
