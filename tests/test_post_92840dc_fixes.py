"""End-to-end offline regression tests for all 3 P1 + 8 P2 findings from the 92840dc review."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import chinese_pipeline
import export_to_zotero


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_connector_double():
    sessions: dict[str, dict[str, dict]] = {}
    attached: dict[tuple[str, str], list[bytes]] = {}
    lock = threading.Lock()

    def zot_req(ep, data=None, timeout=15):
        if ep == "ping":
            return 200, {}
        if ep == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if ep == "saveItems":
            sid = data["sessionID"]
            with lock:
                if sid in sessions:
                    return 409, {}
                sessions[sid] = {it["id"]: dict(it) for it in data["items"]}
                return 201, {}
        return 200, {}

    def zot_att(sid, item_id, pdf_bytes, pdf_url, **kw):
        with lock:
            assert sid in sessions and item_id in sessions[sid]
            attached.setdefault((sid, item_id), []).append(pdf_bytes)
        return 201, "ok"

    return sessions, attached, zot_req, zot_att


def test_92840dc_p1_1_gs_and_cnki_same_local_item_id_across_different_sessions(tmp_path, monkeypatch):
    cnki = _load_module("cnki_92_p1_1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_92_p1_1", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nLOC_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nLOC_B" + b"b" * 2048

    for label, mod in (("gs", gs), ("cnki", cnki)):
        ledger = tmp_path / f"{label}_same_local.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        sessions, attached, zot_req, zot_att = _make_connector_double()

        f_a = tmp_path / f"{label}_a.json"
        f_b = tmp_path / f"{label}_b.json"
        f_ab = tmp_path / f"{label}_ab.json"
        f_a.write_text(json.dumps({
            "items": [{"itemType": "journalArticle", "id": "local", "title": f"{label} A", "DOI": f"10.1000/{label}-la"}]
        }), encoding="utf-8")
        f_b.write_text(json.dumps({
            "items": [{"itemType": "journalArticle", "id": "local", "title": f"{label} B", "DOI": f"10.1000/{label}-lb"}]
        }), encoding="utf-8")
        f_ab.write_text(json.dumps({
            "items": [
                {"itemType": "journalArticle", "id": "local-ignored-a", "title": f"{label} A", "DOI": f"10.1000/{label}-la"},
                {"itemType": "journalArticle", "id": "local-ignored-b", "title": f"{label} B", "DOI": f"10.1000/{label}-lb"},
            ],
            "attachments": [
                {"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf"},
                {"itemIndex": 1, "pdfUrl": "https://example.org/b.pdf"},
            ],
        }), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(f_a)])
                    mod.main()
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(f_b)])
                    mod.main()
                    assert len(sessions) == 2
                    sid_a = next(sid for sid, items_map in sessions.items() if items_map["local"]["DOI"] == f"10.1000/{label}-la")
                    sid_b = next(sid for sid, items_map in sessions.items() if items_map["local"]["DOI"] == f"10.1000/{label}-lb")

                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(f_ab)])
                    mod.main()

        assert attached == {
            (sid_a, "local"): [pdf_a],
            (sid_b, "local"): [pdf_b],
        }


def test_92840dc_p1_2_unmapped_live_legacy_session_rejects_swapped_explicit_ids(tmp_path, monkeypatch):
    cnki = _load_module("cnki_92_p1_2", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_92_p1_2", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    pdf_a = b"%PDF-1.6\nLEG_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nLEG_B" + b"b" * 2048

    for label, mod in (("cnki", cnki), ("gs", gs)):
        ledger = tmp_path / f"{label}_unmapped_409.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        sessions, attached, zot_req, zot_att = _make_connector_double()

        # Pre-seed a live Connector session created by an older version (NO .sessions.json entry!)
        item_a = {"itemType": "journalArticle", "id": "1", "title": "Old A", "DOI": f"10.1000/{label}-oa"}
        item_b = {"itemType": "journalArticle", "id": "2", "title": "Old B", "DOI": f"10.1000/{label}-ob"}
        old_sid = mod.make_session_id([item_a, item_b])
        sessions[old_sid] = {"1": dict(item_a), "2": dict(item_b)}

        swapped_file = tmp_path / f"{label}_swapped.json"
        swapped_file.write_text(json.dumps({
            "items": [
                {"itemType": "journalArticle", "id": "2", "title": "Old A", "DOI": f"10.1000/{label}-oa"},
                {"itemType": "journalArticle", "id": "1", "title": "Old B", "DOI": f"10.1000/{label}-ob"},
            ],
            "attachments": [
                {"itemIndex": 0, "pdfUrl": "https://example.org/a.pdf"},
                {"itemIndex": 1, "pdfUrl": "https://example.org/b.pdf"},
            ],
        }), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", side_effect=lambda u, **_kw: (pdf_a if "a.pdf" in u else pdf_b, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(swapped_file)])
                    with pytest.raises(SystemExit) as exc:
                        mod.main()
                    assert exc.value.code == 1
        assert attached == {}


def test_92840dc_p1_3_shared_journal_issue_url_does_not_auto_adopt_legacy_session(tmp_path, monkeypatch):
    cnki = _load_module("cnki_92_p1_3", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_92_p1_3", ".claude/skills/gs-export/scripts/push_to_zotero.py")
    pdf_two = b"%PDF-1.6\nISSUE_TWO" + b"2" * 2048

    for label, mod, url_key in (("cnki", cnki, "link"), ("gs", gs, "url")):
        ledger = tmp_path / f"{label}_issue_legacy.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        shared_issue_url = "https://journal.example.org/issue"
        legacy_sig = f"bib|editorial||journal of cfd|2026|{shared_issue_url}"
        old_sid = hashlib.md5(legacy_sig.encode("utf-8")).hexdigest()[:12]
        old_id = f"zot_{old_sid}_{hashlib.sha256((legacy_sig + '|0').encode('utf-8')).hexdigest()[:12]}"
        kd = hashlib.sha256(f"zotero|{old_sid}".encode("utf-8")).hexdigest()[:16]
        Path(f"{ledger}.{kd}.session.lock").write_text("", encoding="utf-8")

        sessions, attached, zot_req, zot_att = _make_connector_double()
        sessions[old_sid] = {old_id: {"id": old_id, "title": "Editorial", "url": shared_issue_url}}

        new_paper = tmp_path / f"{label}_ed2.json"
        new_paper.write_text(json.dumps({
            "title": "Editorial",
            "authors": [],
            "journal": "Journal of CFD",
            "year": "2026",
            "pubDate": "2026",
            "doi": "10.1000/editorial-two",
            url_key: shared_issue_url,
            "pdfUrl": "https://journal.example.org/two.pdf",
        }), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=zot_req):
            with patch.object(mod, "download_pdf", return_value=(pdf_two, None if label == "gs" else "application/pdf")):
                with patch.object(mod, "save_attachment", side_effect=zot_att):
                    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(new_paper)])
                    with pytest.raises(SystemExit) as exc:
                        mod.main()
                    assert exc.value.code == 1
        assert attached == {} and len(sessions) == 1


def test_92840dc_p2_1_restart_warns_connector_and_web_api_preserves_original_parents(tmp_path, monkeypatch, capsys):
    cnki = _load_module("cnki_92_p2_1", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    pdf_a = b"%PDF-1.6\nWEB_A" + b"a" * 2048
    pdf_b = b"%PDF-1.6\nWEB_B" + b"b" * 2048

    # (a) Connector emits explicit reset warning when a previously known session returns 201 after restart
    ledger = tmp_path / "reset_warn.json"
    monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
    sessions, attached, zot_req, zot_att = _make_connector_double()
    p_file = tmp_path / "reset_p.json"
    p_file.write_text(json.dumps({"title": "Reset Warn", "doi": "10.1000/reset-w", "pdfUrl": "https://example.org/a.pdf"}), encoding="utf-8")

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", return_value=(pdf_a, "application/pdf")):
            with patch.object(cnki, "save_attachment", side_effect=zot_att):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(p_file)])
                cnki.main()
                sessions.clear()
                attached.clear()
                cnki.main()
    out = capsys.readouterr().out
    assert "重启" in out or "重置" in out

    # (b) Web API (export_to_zotero) across "restart": fresh ZoteroDedupIndex keeps 2 original parents and attaches PDFs cleanly
    class _PersistentWebZot:
        def __init__(self):
            self.items_store: list[dict] = []
            self.children_map: dict[str, list[dict]] = {}

        def top(self, limit=100, start=0):
            return self.items_store[start:start + limit]

        def items(self, **kw):
            return []

        def collection_items_top(self, *_a, **_kw):
            return []

        def create_items(self, payload):
            res = {}
            for idx, it in enumerate(payload):
                key = f"PERSIST_{len(self.items_store) + 1}"
                rec = {"key": key, "version": 1, "data": {"key": key, **copy.deepcopy(it)}}
                self.items_store.append(rec)
                self.children_map[key] = []
                res[str(idx)] = rec
            return {"successful": res, "failed": {}}

        def children(self, key, limit=100, start=0):
            return self.children_map.get(key, [])[start:start + limit]

        def addto_collection(self, *_a, **_kw):
            return {"ok": True}

        def attachment_simple(self, files, parentid=None):
            blob = Path(files[0]).read_bytes()
            self.children_map.setdefault(parentid, []).append({
                "key": f"ATT_{len(self.children_map[parentid]) + 1}",
                "data": {"itemType": "attachment", "linkMode": "imported_file", "contentType": "application/pdf", "filename": Path(files[0]).name, "uploaded_bytes": blob},
            })
            return {"success": [{"key": self.children_map[parentid][-1]["key"]}], "failure": []}

    zot = _PersistentWebZot()
    pa = {"id": "10.1/web-a", "doi": "10.1/web-a", "title": "Web A", "authors": ["Alice"], "published": "2026-12-10", "is_cfd": True, "pdf_url": "https://example.org/a.pdf"}
    pb = {"id": "10.1/web-b", "doi": "10.1/web-b", "title": "Web B", "authors": ["Bob"], "published": "2026-12-10", "is_cfd": True, "pdf_url": "https://example.org/b.pdf"}

    dl_fn = lambda p: (pdf_a, "a.pdf") if "a" in p["doi"] else (pdf_b, "b.pdf")
    # Run 1: metadata only
    export_to_zotero.export_papers_to_zotero([pa, pb], zot, collection_key="COL1", no_pdf=True, download_pdf_fn=dl_fn, sleep_seconds=0)
    assert [it["key"] for it in zot.items_store] == ["PERSIST_1", "PERSIST_2"]
    # Run 2 ("after restart"): recover [pb] -> attaches to PERSIST_2
    export_to_zotero.export_papers_to_zotero([pb], zot, collection_key="COL1", no_pdf=False, download_pdf_fn=dl_fn, sleep_seconds=0)
    # Run 3: replay [pa, pb] -> attaches only missing A to PERSIST_1, zero duplicates
    export_to_zotero.export_papers_to_zotero([pa, pb], zot, collection_key="COL1", no_pdf=False, download_pdf_fn=dl_fn, sleep_seconds=0)

    assert len(zot.items_store) == 2
    assert [c["data"]["uploaded_bytes"] for c in zot.children_map["PERSIST_1"]] == [pdf_a]
    assert [c["data"]["uploaded_bytes"] for c in zot.children_map["PERSIST_2"]] == [pdf_b]


def test_92840dc_p2_2_concurrent_overlapping_batches_never_duplicate_b(tmp_path):
    cnki = _load_module("cnki_92_p2_2", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_92_p2_2", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    for label, mod in (("cnki", cnki), ("gs", gs)):
        ledger = tmp_path / f"{label}_conc_ovl.json"
        sessions, _, raw_zot_req, _ = _make_connector_double()
        barrier = threading.Barrier(2, timeout=5)
        call_lock = threading.Lock()
        first_entered = {"val": False}

        def racing_zot_req(ep, data=None, timeout=15):
            if ep == "saveItems":
                should_wait = False
                with call_lock:
                    if not first_entered["val"]:
                        first_entered["val"] = True
                        should_wait = True
                if should_wait:
                    # Without sorted _item_create_locks, the 2nd thread would read an empty registry before 1st finishes.
                    import time
                    time.sleep(0.15)
            return raw_zot_req(ep, data, timeout=timeout)

        batch_ab = [
            {"itemType": "journalArticle", "title": "Conc A", "DOI": f"10.1000/{label}-ca"},
            {"itemType": "journalArticle", "title": "Conc B", "DOI": f"10.1000/{label}-cb"},
        ]
        batch_bc = [
            {"itemType": "journalArticle", "title": "Conc B", "DOI": f"10.1000/{label}-cb"},
            {"itemType": "journalArticle", "title": "Conc C", "DOI": f"10.1000/{label}-cc"},
        ]

        def run_one(items):
            barrier.wait()
            return mod.save_items(items, state_file=ledger)

        with patch.object(mod, "zotero_request", side_effect=racing_zot_req):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(run_one, batch_ab)
                f2 = pool.submit(run_one, batch_bc)
                f1.result()
                f2.result()

        all_parents = [it for s in sessions.values() for it in s.values()]
        b_parents = [it for it in all_parents if it["DOI"] == f"10.1000/{label}-cb"]
        assert len(all_parents) == 3 and len(b_parents) == 1


def test_92840dc_p2_3_chinese_pipeline_matches_by_stable_id_on_title_correction(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    cfg = {
        "categories": {
            "机器学习": {"keywords": ["深度学习", "神经网络"]},
            "流体力学": {"keywords": ["计算流体力学", "流场"]},
        }
    }
    initial = {
        "id": "cnki-paper-001",
        "title": "基于神经网络的多相流 flows",
        "published": "2026-12-10",
        "first_seen": "2026-12-10",
        "chinese_first_seen": "2026-12-10",
        "source": "cnki",
        "sources": ["cnki"],
        "is_cfd": True,
        "categories": ["流体力学"],
    }
    (data_dir / "2026-12.json").write_text(json.dumps([initial], ensure_ascii=False, indent=2), encoding="utf-8")

    # Revised title only ("flows" -> "flow") with NO DOI, same stable id cnki-paper-001
    revised = {
        "id": "cnki-paper-001",
        "title": "基于神经网络的多相流 flow",
        "published": "2026-12-10",
        "source": "cnki",
        "is_cfd": True,
        "categories": ["流体力学"],
    }
    prepared, new_papers = chinese_pipeline.prepare_candidates(
        [initial],
        [revised],
        cfg,
        day="2026-12-11",
        timestamp="2026-12-11T10:00:00+08:00",
    )
    assert len(prepared) == 1 and new_papers == []

    all_records, inserted = chinese_pipeline.merge_and_save_returning_new(
        [initial],
        [revised],
        data_dir,
        cfg,
    )
    assert len(all_records) == 1
    assert inserted == []
    saved_dec = json.loads((data_dir / "2026-12.json").read_text(encoding="utf-8"))
    assert len(saved_dec) == 1 and saved_dec[0]["id"] == "cnki-paper-001"
    assert saved_dec[0]["title"].endswith("flow")

    run_json = data_dir / "chinese_runs" / "2026-12-11.json"
    day_new, actual_new = chinese_pipeline.finalize_daily_outputs_with_stats(
        data_dir=data_dir,
        day="2026-12-11",
        timestamp="2026-12-11T10:00:00+08:00",
        run_new_papers=inserted,
        all_candidates=[revised],
        source_counts={"cnki": 1},
        report_path=tmp_path / "2026-12-11.md",
        run_json_path=run_json,
        authoritative_run_new=True,
    )
    assert day_new == [] and actual_new == []
    run_payload = json.loads(run_json.read_text(encoding="utf-8"))
    assert run_payload["run_new_count"] == 0 and run_payload["new_count"] == 0


def test_92840dc_p2_4_5_6_prebuilt_items_route_query_and_logs_strip_tokens(tmp_path, monkeypatch, capsys, caplog):
    cnki = _load_module("cnki_92_tok", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_92_tok", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    for label, mod in (("cnki", cnki), ("gs", gs)):
        ledger = tmp_path / f"{label}_tok.json"
        monkeypatch.setenv("ZOTERO_ATTACHMENT_STATE_FILE", str(ledger))
        saved_urls: list[str] = []

        def fake_zot(ep, data=None, timeout=15):
            if ep == "ping":
                return 200, {}
            if ep == "getSelectedCollection":
                return 200, {"name": "CFD", "filesEditable": True}
            if ep == "saveItems":
                for it in data["items"]:
                    saved_urls.append(it.get("url", ""))
                return 201, {}
            return 200, {}

        wrapper = tmp_path / f"{label}_pre_tok.json"
        wrapper.write_text(json.dumps({
            "items": [
                {
                    "itemType": "journalArticle",
                    "title": "Prebuilt Token",
                    "url": "https://journal.example.org/view?key=K1&access_token=TOK_PRE#/paper?id=2&access_token=TOK_FRAG",
                },
            ],
            "attachments": [
                {
                    "itemIndex": 0,
                    "pdfUrl": "https://cdn.example.org/paper.pdf?token=TOK_LOG&access_token=TOK_LOG2",
                }
            ],
        }), encoding="utf-8")

        with patch.object(mod, "zotero_request", side_effect=fake_zot):
            with patch.object(mod, "download_pdf", return_value=(None, "HTTP 403")):
                monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(wrapper)])
                with pytest.raises(SystemExit) as exc:
                    mod.main()
                assert exc.value.code == 1

        captured = capsys.readouterr()
        assert saved_urls == ["https://journal.example.org/view?key=K1#/paper?id=2"]
        assert "TOK_PRE" not in captured.out + captured.err
        assert "TOK_FRAG" not in captured.out + captured.err
        assert "TOK_LOG" not in captured.out + captured.err
        assert "TOK_LOG2" not in captured.out + captured.err

    # Also verify Web API download failure log strips tokens
    paper = {"title": "Web Log Paper", "pdf_url": "https://cdn.example.org/a.pdf?token=WEB_TOK1&access_token=WEB_TOK2"}
    with patch.object(export_to_zotero, "safe_fetch_outbound_response", side_effect=RuntimeError("fetch failed https://cdn.example.org/a.pdf?token=WEB_TOK1&access_token=WEB_TOK2")):
        with caplog.at_level("WARNING"):
            st, _payload, reason = export_to_zotero.try_download_pdf_for_paper(paper)
    assert st == "download_failed"
    assert "WEB_TOK1" not in reason and "WEB_TOK2" not in reason
    assert "WEB_TOK1" not in caplog.text and "WEB_TOK2" not in caplog.text


def test_92840dc_p2_7_web_api_linked_url_not_treated_as_pdf_file(tmp_path):
    pdf_blob = b"%PDF-1.6\nREAL_PDF" + b"r" * 2048

    class _LinkedUrlZot:
        def __init__(self):
            self.parent = {
                "key": "P_LINK",
                "data": {"key": "P_LINK", "itemType": "journalArticle", "DOI": "10.1000/link-only", "collections": ["COL1"]},
            }
            self.children_rows = [
                {
                    "key": "CHILD_URL",
                    "data": {
                        "key": "CHILD_URL",
                        "itemType": "attachment",
                        "linkMode": "linked_url",
                        "title": "paper.pdf",
                        "contentType": "application/pdf",
                        "url": "https://example.org/paper.pdf",
                    },
                }
            ]
            self.uploads = 0

        def top(self, limit=100, start=0):
            return [self.parent] if start == 0 else []

        def children(self, key, limit=100, start=0):
            return self.children_rows if start == 0 else []

        def attachment_simple(self, files, parentid=None):
            assert parentid == "P_LINK"
            self.uploads += 1
            return {"success": [{"key": "REAL_ATT"}], "failure": []}

    zot = _LinkedUrlZot()
    assert export_to_zotero._item_has_pdf_attachment(zot, "P_LINK") is False

    paper = {"id": "10.1000/link-only", "doi": "10.1000/link-only", "title": "Link Only", "authors": ["A"], "published": "2026-12-10", "is_cfd": True, "pdf_url": "https://example.org/p.pdf"}
    export_to_zotero.export_papers_to_zotero(
        [paper],
        zot,
        collection_key="COL1",
        no_pdf=False,
        download_pdf_fn=lambda _p: (pdf_blob, "p.pdf"),
        sleep_seconds=0,
    )
    assert zot.uploads == 1


def test_92840dc_p2_8_web_api_aborts_on_alternating_repeating_pages():
    page_a = [{"key": f"A{i}", "data": {"key": f"A{i}", "itemType": "journalArticle", "DOI": f"10.1/a{i}"}} for i in range(100)]
    page_b = [{"key": f"B{i}", "data": {"key": f"B{i}", "itemType": "journalArticle", "DOI": f"10.1/b{i}"}} for i in range(100)]

    class _AlternatingZot:
        def __init__(self):
            self.top_calls = 0
            self.child_calls = 0

        def top(self, limit=100, start=0):
            self.top_calls += 1
            if self.top_calls > 10:
                raise AssertionError("infinite loop not caught")
            return page_a if (self.top_calls % 2 == 1) else page_b

        def children(self, key, limit=100, start=0):
            self.child_calls += 1
            if self.child_calls > 10:
                raise AssertionError("infinite loop not caught")
            return page_a if (self.child_calls % 2 == 1) else page_b

    zot = _AlternatingZot()
    with pytest.raises(RuntimeError, match="repeated an identical full page"):
        export_to_zotero.ZoteroDedupIndex(zot)
    assert zot.top_calls == 3

    with pytest.raises(RuntimeError, match="repeated an identical full page"):
        export_to_zotero._item_has_pdf_attachment(zot, "PARENT_1")
    assert zot.child_calls == 3
