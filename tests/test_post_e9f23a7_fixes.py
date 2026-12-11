"""Comprehensive regression tests for all P1 and P2 findings from the e9f23a7 audit."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import types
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
from daily_paper.dates import parse_english_or_iso_date
from daily_paper.sources import browser, chinese_html, journal_sites
import collect_chinese_papers
import export_to_zotero


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ═══════════════════════════════════════════════════════════
# P1 #1: Same-surname / multi-coauthor reversed retry MUST NEVER swap PDFs (CNKI & GS)
# ═══════════════════════════════════════════════════════════


def test_e9f23a7_p1_same_surname_different_authors_no_pdf_swap_cnki_and_gs(tmp_path):
    cnki = _load_module("cnki_e9_p1a", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_e9_p1a", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    # (a) CNKI: identical title/journal/date/DOI="", only co-author differs (张三; 李四 vs 张三; 王五)
    item_li = {
        "itemType": "journalArticle",
        "title": "物理信息神经网络计算流体研究",
        "publicationTitle": "力学学报",
        "date": "2026-06",
        "DOI": "",
        "creators": [
            {"name": "张三", "creatorType": "author"},
            {"name": "李四", "creatorType": "author"},
        ],
    }
    item_wang = {
        "itemType": "journalArticle",
        "title": "物理信息神经网络计算流体研究",
        "publicationTitle": "力学学报",
        "date": "2026-06",
        "DOI": "",
        "creators": [
            {"name": "张三", "creatorType": "author"},
            {"name": "王五", "creatorType": "author"},
        ],
    }

    saved_parents: dict[str, dict] = {}
    attached_urls: dict[str, list[str]] = {}
    fail_for = {"wang"}
    ledger = tmp_path / "cnki_coauthor.json"

    def cnki_zot_req(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            sid = data["sessionID"]
            if sid in saved_parents:
                return 409, {}
            # Key by full creators string inside fake parent store
            saved_parents[sid] = {it["creators"][1]["name"]: it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def cnki_dl(pdf_url, cookies=""):
        if any(tag in pdf_url for tag in fail_for):
            return None, "temp fail"
        return b"%PDF-1.6\n" + pdf_url.encode() + b"x" * 2048, "application/pdf"

    def cnki_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        attached_urls.setdefault(item_id, []).append(pdf_url)
        return 201, None

    with patch.object(cnki, "zotero_request", side_effect=cnki_zot_req):
        with patch.object(cnki, "download_pdf", side_effect=cnki_dl):
            with patch.object(cnki, "save_attachment", side_effect=cnki_att):
                st1, _ = cnki.save_items(
                    [dict(item_li), dict(item_wang)],
                    attachments=[
                        {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/li.pdf"},
                        {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/wang.pdf"},
                    ],
                    state_file=ledger,
                )
                assert st1 == 207

                # Retry in REVERSED order [王五, 李四]
                fail_for.clear()
                st2, _ = cnki.save_items(
                    [dict(item_wang), dict(item_li)],
                    attachments=[
                        {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/wang.pdf"},
                        {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/li.pdf"},
                    ],
                    state_file=ledger,
                )
                assert st2 == 201

    sid = next(iter(saved_parents))
    id_li = saved_parents[sid]["李四"]
    id_wang = saved_parents[sid]["王五"]
    assert id_li != id_wang
    assert attached_urls == {
        id_li: ["https://kns.cnki.net/li.pdf"],
        id_wang: ["https://kns.cnki.net/wang.pdf"],
    }

    # (b) GS: Smith, Alice vs Smith, Bob with identical title/date, reversed retry [Bob, Alice]
    gs_a = {"title": "Neural Turbulence Closure", "authors": "Smith A, Lin X", "pubDate": "2026", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/alice.pdf"}
    gs_b = {"title": "Neural Turbulence Closure", "authors": "Smith B, Lin X", "pubDate": "2026", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/bob.pdf"}
    item_a = gs.build_zotero_item(gs_a)
    item_b = gs.build_zotero_item(gs_b)
    assert gs._item_content_signature(item_a) != gs._item_content_signature(item_b)

    gs_parents: dict[str, dict] = {}
    gs_attached: dict[str, list[str]] = {}
    gs_fail = {"bob"}
    gs_ledger = tmp_path / "gs_surnames.json"

    def gs_zot_req(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            sid = data["sessionID"]
            if sid in gs_parents:
                return 409, {}
            gs_parents[sid] = {it["creators"][0]["firstName"]: it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def gs_dl(pdf_url, **_kw):
        if any(tag in pdf_url for tag in gs_fail):
            return None, "timeout"
        return b"%PDF-1.6\n" + pdf_url.encode() + b"x" * 2048, None

    def gs_att(session_id, parent_item_id, pdf_bytes, pdf_url, **_kw):
        gs_attached.setdefault(parent_item_id, []).append(pdf_url)
        return 201, "ok"

    with patch.object(gs, "zotero_request", side_effect=gs_zot_req):
        with patch.object(gs, "download_pdf", side_effect=gs_dl):
            with patch.object(gs, "save_attachment", side_effect=gs_att):
                i_a = gs.build_zotero_item(gs_a)
                i_b = gs.build_zotero_item(gs_b)
                st_g1, _msg, sid_g1 = gs.save_items([i_a, i_b])
                assert st_g1 == 201
                ok1, fail1 = gs.attach_pdfs_for_items([gs_a, gs_b], [i_a, i_b], sid_g1, already_saved=False, state_file=gs_ledger)
                assert (ok1, fail1) == (1, 1)

                gs_fail.clear()
                i_b2 = gs.build_zotero_item(gs_b)
                i_a2 = gs.build_zotero_item(gs_a)
                st_g2, _msg2, sid_g2 = gs.save_items([i_b2, i_a2])
                assert st_g2 == 409 and sid_g2 == sid_g1
                ok2, fail2 = gs.attach_pdfs_for_items([gs_b, gs_a], [i_b2, i_a2], sid_g2, already_saved=True, state_file=gs_ledger)
                assert (ok2, fail2) == (2, 0)

    id_alice = gs_parents[sid_g1]["A"]
    id_bob = gs_parents[sid_g1]["B"]
    assert gs_attached == {
        id_alice: ["https://pubmed.ncbi.nlm.nih.gov/alice.pdf"],
        id_bob: ["https://pubmed.ncbi.nlm.nih.gov/bob.pdf"],
    }


# ═══════════════════════════════════════════════════════════
# P1 #2 + P2 #1 + P2 #2: Connector restart, PDF replacement, concurrent ledger lock & filesEditable=False
# ═══════════════════════════════════════════════════════════


def test_e9f23a7_p1_restart_replacement_concurrent_ledger_and_readonly_files(tmp_path):
    cnki = _load_module("cnki_e9_p1b", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_e9_p1b", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    ledger = tmp_path / "restart_replace.json"
    connector_alive = True
    save_items_calls = 0
    att_uploads: list[tuple[str, str]] = []
    files_editable = True

    def zot_req(endpoint, data=None, timeout=15):
        nonlocal save_items_calls
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": files_editable}
        if endpoint == "saveItems":
            save_items_calls += 1
            return (201 if connector_alive else 409), {}
        return 200, {}

    def dl_ok(pdf_url, cookies=""):
        return b"%PDF-1.6\n" + pdf_url.encode() + b"z" * 2048, "application/pdf"

    def att_ok(session_id, item_id, pdf_bytes, pdf_url, **kw):
        att_uploads.append((item_id, pdf_url))
        return 201, None

    item = {"itemType": "journalArticle", "title": "Restart Test Paper", "DOI": "10.1/restart"}
    atts_v1 = [{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/v1.pdf"}]
    atts_v2 = [{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/v2.pdf"}]

    with patch.object(cnki, "zotero_request", side_effect=zot_req):
        with patch.object(cnki, "download_pdf", side_effect=dl_ok):
            with patch.object(cnki, "save_attachment", side_effect=att_ok):
                # Run 1: new session (201) -> v1.pdf uploaded
                assert cnki.save_items([dict(item)], attachments=atts_v1, state_file=ledger)[0] == 201
                assert len(att_uploads) == 1

                # Run 2: same Connector session (409), same URL -> skipped via ledger (still 1)
                connector_alive = False
                assert cnki.save_items([dict(item)], attachments=atts_v1, state_file=ledger)[0] == 201
                assert len(att_uploads) == 1

                # Run 3: same Connector session (409), REPLACED URL v2.pdf -> MUST upload v2.pdf!
                assert cnki.save_items([dict(item)], attachments=atts_v2, state_file=ledger)[0] == 201
                assert len(att_uploads) == 2 and att_uploads[-1][1] == "https://kns.cnki.net/v2.pdf"

                # Run 4: Connector restarted -> saveItems returns 201 again even with OLD ledger -> MUST re-upload v2.pdf!
                connector_alive = True
                assert cnki.save_items([dict(item)], attachments=atts_v2, state_file=ledger)[0] == 201
                assert len(att_uploads) == 3

                # Run 5 (P2 #2): filesEditable=False when PDFs requested -> MUST return 207 (not 201)!
                files_editable = False
                st_ro, msg_ro = cnki.save_items([dict(item)], attachments=atts_v1, state_file=ledger)
                assert st_ro == 207
                assert "不支持文件附件" in msg_ro

    # GS also fails on filesEditable=False when PDFs are requested
    with patch.object(gs, "get_selected_collection", return_value={"name": "Readonly", "filesEditable": False}):
        ok_ro, fail_ro = gs.attach_pdfs_for_items(
            [{"title": "RO", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/ro.pdf"}],
            [{"id": "pm_ro_1", "title": "RO"}],
            "sess_ro",
            state_file=tmp_path / "gs_ro.json",
        )
    assert (ok_ro, fail_ro) == (0, 1)

    # P2 #1: Concurrent ledger updates from 4 threads preserve ALL 4 receipts without lost writes
    conc_ledger = tmp_path / "conc_ledger.json"

    def _record_one(idx: int):
        cnki._record_ledger_attachment(str(conc_ledger), f"cnki|sess|{idx}", f"https://kns.cnki.net/{idx}.pdf")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_record_one, range(4)))
    saved_ledger = json.loads(conc_ledger.read_text(encoding="utf-8"))
    assert len(saved_ledger) == 4
    for i in range(4):
        assert saved_ledger[f"cnki|sess|{i}"] == [f"https://kns.cnki.net/{i}.pdf"]


# ═══════════════════════════════════════════════════════════
# P2 #3 & 21 & 15: Orphan IDs, polluted 110 IDs, OpenAlex-first mixed source, concurrent same paper & README.md
# ═══════════════════════════════════════════════════════════


def test_e9f23a7_chinese_orphan_polluted_mixed_source_and_concurrent_same_paper(tmp_path, monkeypatch):
    cfg = {
        "categories": {
            "机器学习": {"keywords": ["深度学习", "神经网络"]},
            "流体力学": {"keywords": ["计算流体力学", "流场"]},
        }
    }

    # (a) Repo 2026-07-17 replay with an extra ORPHAN ID in run_json -> Markdown=2, JSON=2 (exact parity!)
    data_dir = tmp_path / "july17" / "data"
    (data_dir / "chinese_runs").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "2026-06.json", data_dir / "2026-06.json")
    run_json_717 = data_dir / "chinese_runs" / "2026-07-17.json"
    orig_717 = json.loads((ROOT / "data" / "chinese_runs" / "2026-07-17.json").read_text(encoding="utf-8"))
    orig_717["new_ids"].append("ghost-orphan-99999")
    run_json_717.write_text(json.dumps(orig_717, ensure_ascii=False, indent=2), encoding="utf-8")
    md_717 = tmp_path / "july17" / "2026-07-17.md"

    day_717 = chinese_pipeline.finalize_daily_outputs(
        data_dir=data_dir,
        day="2026-07-17",
        timestamp="2026-07-17T20:00:00+08:00",
        run_new_papers=[],
        all_candidates=[],
        source_counts={"official_journal": 0},
        report_path=md_717,
        run_json_path=run_json_717,
    )
    assert len(day_717) == 2
    saved_717 = json.loads(run_json_717.read_text(encoding="utf-8"))
    assert saved_717["new_count"] == 2
    assert len(saved_717["new_ids"]) == 2
    assert "ghost-orphan-99999" not in saved_717["new_ids"]
    assert md_717.read_text(encoding="utf-8").count("### ") == 2

    # (b) 110 polluted external IDs in run_json + same-day OpenAlex-first record later enriched by Chinese source
    dec_dir = tmp_path / "dec10" / "data"
    (dec_dir / "chinese_runs").mkdir(parents=True)
    external_records = [
        {
            "id": f"oa-W{i:06d}",
            "title": f"External Fluid Paper {i}",
            "source": "openalex",
            "sources": ["openalex"],
            "first_seen": "2026-12-10",
            "published": "2026-12-10",
        }
        for i in range(110)
    ]
    # Add 1 mixed record first discovered by OpenAlex on 2026-12-10, then later merged with official_journal!
    mixed_oa_first = {
        "id": "10.1234/oa-first",
        "doi": "10.1234/oa-first",
        "title": "基于深度学习的计算流体力学流场预测",
        "authors": "张三",
        "abstract": "机器学习方法用于CFD流场预测。",
        "official_keywords": ["计算流体力学", "深度学习"],
        "source": "openalex",
        "sources": ["openalex"],
        "first_seen": "2026-12-10",
        "published": "2026-12-10",
    }
    (dec_dir / "2026-12.json").write_text(json.dumps(external_records + [mixed_oa_first], ensure_ascii=False), encoding="utf-8")
    polluted_run_json = dec_dir / "chinese_runs" / "2026-12-10.json"
    polluted_run_json.write_text(
        json.dumps({
            "run_date": "2026-12-10",
            "new_count": 110,
            "new_ids": [f"oa-W{i:06d}" for i in range(110)],
        }),
        encoding="utf-8",
    )
    chinese_candidate = {
        "id": "journal-same-day",
        "doi": "10.1234/oa-first",
        "title": "基于深度学习的计算流体力学流场预测",
        "authors": "张三",
        "abstract": "机器学习方法用于CFD流场预测。",
        "official_keywords": ["计算流体力学", "深度学习"],
        "source": "official_journal",
        "published": "2026-12-10",
    }
    # Simulate race where prepare_candidates ran BEFORE OpenAlex wrote or AFTER OpenAlex wrote:
    # Even if prepare_candidates returned new_papers=[chinese_candidate], merge_and_save matches OpenAlex on disk!
    prepped, _new_race = chinese_pipeline.prepare_candidates([chinese_candidate], external_records, cfg, day="2026-12-10", timestamp="2026-12-10T10:00:00+08:00")
    chinese_pipeline.merge_and_save([], prepped, dec_dir, cfg)
    md_dec10 = tmp_path / "dec10" / "2026-12-10.md"
    day_dec10 = chinese_pipeline.finalize_daily_outputs(
        data_dir=dec_dir,
        day="2026-12-10",
        timestamp="2026-12-10T10:05:00+08:00",
        run_new_papers=_new_race,
        all_candidates=prepped,
        source_counts={"official_journal": 1},
        report_path=md_dec10,
        run_json_path=polluted_run_json,
    )
    assert day_dec10 == []
    saved_dec10 = json.loads(polluted_run_json.read_text(encoding="utf-8"))
    assert saved_dec10["new_count"] == 0 and saved_dec10["new_ids"] == []
    assert "- 首次发现：0 篇" in md_dec10.read_text(encoding="utf-8")

    # (c) Concurrent workers ingesting the SAME Chinese paper -> archive=1, Markdown=1, JSON=1
    same_dir = tmp_path / "conc_same" / "data"
    same_dir.mkdir(parents=True)
    same_json = same_dir / "chinese_runs" / "2026-12-11.json"
    same_md = tmp_path / "conc_same" / "2026-12-11.md"
    same_raw = {
        "id": "journal-conc-same",
        "doi": "10.9999/conc.1",
        "title": "基于神经网络的多相流流体力学建模",
        "authors": "李四",
        "abstract": "深度学习用于计算流体力学流场仿真。",
        "official_keywords": ["计算流体力学", "神经网络"],
        "source": "official_journal",
        "published": "2026-12-11",
    }
    p_w1, n_w1 = chinese_pipeline.prepare_candidates([dict(same_raw)], [], cfg, day="2026-12-11", timestamp="2026-12-11T11:00:00+08:00")
    p_w2, n_w2 = chinese_pipeline.prepare_candidates([dict(same_raw)], [], cfg, day="2026-12-11", timestamp="2026-12-11T11:00:01+08:00")

    def _ingest_same(arg):
        p_l, n_l, ts = arg
        chinese_pipeline.merge_and_save([], p_l, same_dir, cfg)
        return chinese_pipeline.finalize_daily_outputs(
            data_dir=same_dir,
            day="2026-12-11",
            timestamp=ts,
            run_new_papers=n_l,
            all_candidates=p_l,
            source_counts={"official_journal": 1},
            report_path=same_md,
            run_json_path=same_json,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(_ingest_same, [(p_w1, n_w1, "2026-12-11T11:00:00+08:00"), (p_w2, n_w2, "2026-12-11T11:00:01+08:00")]))
    assert len(json.loads((same_dir / "2026-12.json").read_text(encoding="utf-8"))) == 1
    assert json.loads(same_json.read_text(encoding="utf-8"))["new_count"] == 1
    assert "- 首次发现：1 篇" in same_md.read_text(encoding="utf-8")

    # (d) CLI exit code 1 even when imports/chinese/README.md exists (unsupported .md ignored!)
    cli_root = tmp_path / "cli_readme"
    (cli_root / "data").mkdir(parents=True)
    imp_dir = cli_root / "imports" / "chinese"
    imp_dir.mkdir(parents=True)
    (imp_dir / "README.md").write_text("# Unsupported markdown readme", encoding="utf-8")
    cfg_file = cli_root / "config.yaml"
    cfg_file.write_text(
        json.dumps({
            "output": {"data_dir": str(cli_root / "data")},
            "categories": cfg["categories"],
            "sources": {"official_chinese_journals": {"enabled": True, "journals": [{"name": "J1", "current_url": "https://j1.example.cn/current"}]}},
            "chinese_pipeline": {"import_paths": ["imports/chinese"]},
        }),
        encoding="utf-8",
    )
    with patch.object(collect_chinese_papers, "ROOT", cli_root):
        with patch.object(collect_chinese_papers, "fetch_official_journal_papers", side_effect=RuntimeError("down")):
            monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg_file), "--no-html"])
            assert collect_chinese_papers.main() == 1


# ═══════════════════════════════════════════════════════════
# 04 / N4 / 06 / 16 / 18: Repeated full page errors, Fetch.enable ack, Login TOC, Yearless dates
# ═══════════════════════════════════════════════════════════


def test_e9f23a7_zotero_repeat_full_page_browser_ack_login_toc_and_dates(monkeypatch):
    # 04 & N4: repeating full 100-item page raises RuntimeError in BOTH top() and children()
    full_page = [{"key": f"K{i}", "data": {"key": f"K{i}", "itemType": "journalArticle"}} for i in range(100)]
    full_notes = [{"key": f"N{i}", "data": {"key": f"N{i}", "itemType": "note"}} for i in range(100)]

    class _StuckZot:
        def top(self, limit=100, start=0):
            return full_page

        def children(self, key, limit=100, start=0):
            return full_notes

    with pytest.raises(RuntimeError, match="repeated an identical full page"):
        list(export_to_zotero._iter_all_zotero_top_items(_StuckZot()))
    with pytest.raises(RuntimeError, match="repeated an identical full page"):
        export_to_zotero._item_has_pdf_attachment(_StuckZot(), "K0")

    # 06: Browser awaits Fetch.enable ack BEFORE sending Page.navigate, and aborts if Fetch.enable errors
    send_order: list[str] = []

    class _FetchErrWS:
        def send(self, raw):
            send_order.append(json.loads(raw)["method"])

        def recv(self):
            # Step 1: Page.enable -> ok; Step 2: Fetch.enable -> error!
            if len(send_order) == 1:
                return json.dumps({"id": 1, "result": {}})
            return json.dumps({"id": 2, "error": {"code": -32000, "message": "Fetch unsupported"}})

        def close(self):
            pass

    monkeypatch.setattr(browser.requests, "put", lambda *a, **kw: type("R", (), {"status_code": 200, "json": lambda self: {"id": "t1", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/t1"}})())
    monkeypatch.setattr(browser.requests, "get", lambda *a, **kw: type("R", (), {"status_code": 200})())
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=lambda *a, **kw: _FetchErrWS()))
    res = browser.evaluate_in_chrome(
        "https://www.sciencedirect.com/article/1",
        "() => ({})",
        "Test",
        {},
        {"allowed_domains": ["sciencedirect.com"]},
    )
    assert res is None
    assert send_order == ["Page.enable", "Fetch.enable"]  # NEVER reached Page.navigate!

    # 16: Bare <title>登录</title>, form action=/login, and final_url=.../sso/login all count as failed TOC
    assert journal_sites._is_login_or_blocked_toc("<html><head><title>登录</title></head><body></body></html>", []) is True
    assert journal_sites._is_login_or_blocked_toc("<html><head><title>Portal</title></head><body><form action='/auth/login'></form></body></html>", []) is True
    assert journal_sites._is_login_or_blocked_toc("<html><head><title>Redirecting</title></head><body></body></html>", [], final_url="https://sso.journal.cn/login?next=/current") is True

    # 18: CJK & yearless dates retain exact precision and never fabricate 1900
    assert parse_english_or_iso_date("2026年6月") == ("2026-06", "month")
    assert parse_english_or_iso_date("2026年6月15日") == ("2026-06-15", "day")
    assert parse_english_or_iso_date("June 15") == ("", "unknown")
    assert parse_english_or_iso_date("Volume 12") == ("", "unknown")
    assert parse_english_or_iso_date("2026-02-30") == ("2026", "year")
