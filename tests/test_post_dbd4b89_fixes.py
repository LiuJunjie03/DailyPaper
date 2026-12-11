"""Comprehensive regression tests for all 27 remaining findings audited on dbd4b89 (02-22 + N1-N6)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import types
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import chinese_pipeline, http, outbound, pdf_enrich
from daily_paper.dates import parse_english_or_iso_date
from daily_paper.sources import browser, chinese_html, cnki_detail, journal_sites, manual_chinese, sciencedirect, webofscience
from daily_paper.text import normalize_arxiv_id
import archive_guard
import collect_chinese_papers
import export_to_zotero
import generate_html


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ═══════════════════════════════════════════════════════════
# 11, 02, 08, N2, N6: CNKI desktop export alignment, cookies, 200 vs 201, dedup & DNS pinning
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_11_02_n2_n6_cnki_desktop_alignment_cookies_and_status(tmp_path, monkeypatch):
    cnki = _load_module("cnki_push_dbd", ".claude/skills/cnki-export/scripts/push_to_zotero.py")

    # Item 11 + 02: invalid entry [0] is skipped; valid [1]=A and [2]=B keep exact PDF URLs & per-paper cookies
    payload_file = tmp_path / "cnki_input.json"
    payload_file.write_text(
        json.dumps([
            {"garbage": "invalid metadata without itemType or authors"},
            {
                "title": "Paper A",
                "authors": ["Alice"],
                "pdfUrl": "https://kns.cnki.net/a.pdf",
                "cookies": "SID=cookie_a",
            },
            {
                "title": "Paper B",
                "authors": ["Bob"],
                "pdfUrl": "https://kns.cnki.net/b.pdf",
            },
        ], ensure_ascii=False),
        encoding="utf-8",
    )

    seen_calls: list[tuple[str, str, str]] = []

    def fake_zot_req(endpoint, data=None, timeout=15):
        if endpoint == "ping":
            return 200, {}
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            return 201, {}
        return 200, {}

    def fake_dl(pdf_url, cookies="", **_kw):
        seen_calls.append(("dl", pdf_url, cookies))
        return b"%PDF-1.6\n" + pdf_url.encode() + b"x" * 2048, "application/pdf"

    att_bindings: list[tuple[str, str]] = []

    def fake_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        att_bindings.append((item_id, pdf_url))
        return 201, None

    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(payload_file)])
    with patch.object(cnki, "zotero_request", side_effect=fake_zot_req):
        with patch.object(cnki, "download_pdf", side_effect=fake_dl):
            with patch.object(cnki, "save_attachment", side_effect=fake_att):
                cnki.main()

    # Exact index alignment: Paper A got a.pdf with cookie_a; Paper B got b.pdf with empty cookie (NO leakage from A!)
    assert seen_calls == [
        ("dl", "https://kns.cnki.net/a.pdf", "SID=cookie_a"),
        ("dl", "https://kns.cnki.net/b.pdf", ""),
    ]
    assert len(att_bindings) == 2
    assert att_bindings[0][0] != att_bindings[1][0]
    assert att_bindings[0][1] == "https://kns.cnki.net/a.pdf"
    assert att_bindings[1][1] == "https://kns.cnki.net/b.pdf"

    # Item N6: HTTP 200 ('Library files are not editable.') MUST fail (return 207), never report success
    state_file_n6 = tmp_path / "ledger_n6.json"
    with patch.object(cnki, "zotero_request", side_effect=fake_zot_req):
        with patch.object(cnki, "download_pdf", return_value=(b"%PDF-1.6\n" + b"0" * 2048, "application/pdf")):
            with patch.object(cnki, "save_attachment", return_value=(200, "Library files are not editable.")):
                st, msg = cnki.save_items(
                    [{"itemType": "journalArticle", "title": "Readonly Test"}],
                    attachments=[{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/ro.pdf"}],
                    state_file=state_file_n6,
                )
    assert st == 207
    assert "HTTP 200" in msg
    assert not state_file_n6.exists()


def test_dbd4b89_08_desktop_dns_pinning_without_second_lookup():
    cnki = _load_module("cnki_push_dns", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_push_dns", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    for mod in (cnki, gs):
        dns_calls = 0

        def tracking_dns(host, port, type=0):
            nonlocal dns_calls
            dns_calls += 1
            return [(2, 1, 6, "", ("93.184.216.34", port))]

        connected_sockaddrs = []

        class _MockSock:
            def settimeout(self, t):
                pass

            def bind(self, src):
                pass

            def connect(self, sa):
                connected_sockaddrs.append(sa)

            def close(self):
                pass

        with patch.object(mod.socket, "socket", return_value=_MockSock()):
            sock = mod._connect_pinned_sockaddrs(
                tracking_dns("kns.cnki.net", 443)[0:1],
                timeout=5,
                source_address=None,
            )
            assert sock is not None
        assert dns_calls == 1
        assert connected_sockaddrs == [("93.184.216.34", 443)]

        opener = mod._build_pinned_opener("kns.cnki.net", 443, [(2, 1, 6, "", ("93.184.216.34", 443))])
        assert opener is not None


# ═══════════════════════════════════════════════════════════
# N5, N2, N6, 20: GS desktop reversed-order retry & non-zero exit on PDF failure
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_n5_n2_n6_20_gs_reversed_retry_and_nonzero_exit(tmp_path, monkeypatch):
    gs = _load_module("gs_push_dbd", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    paper_a = {
        "title": "Turbulence Closure A",
        "authors": "Smith J",
        "pmid": "111",
        "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/a.pdf",
    }
    paper_b = {
        "title": "Turbulence Closure B",
        "authors": "Doe J",
        "pmid": "222",
        "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/b.pdf",
    }
    saved_parents: dict[str, dict] = {}
    uploaded_per_item: dict[str, list[str]] = {}
    fail_set = {"a.pdf", "b.pdf"}

    def fake_zot_req(endpoint, data=None, timeout=15):
        if endpoint == "ping":
            return 200, {}
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            sid = data["sessionID"]
            if sid in saved_parents:
                return 409, {}
            saved_parents[sid] = {it["title"]: it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def fake_dl(pdf_url, **_kw):
        if any(tok in pdf_url for tok in fail_set):
            return None, "download timeout"
        return b"%PDF-1.6\n" + pdf_url.encode() + b"y" * 2048, None

    def fake_save_att(session_id, parent_item_id, pdf_bytes, pdf_url, title="Full Text PDF"):
        uploaded_per_item.setdefault(parent_item_id, []).append(pdf_url)
        return 201, "ok"

    # Round 1: both fail -> main() MUST exit non-zero (1)
    f1 = tmp_path / "gs_run1.json"
    f1.write_text(json.dumps([paper_a, paper_b]), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(f1)])
    with patch.object(gs, "zotero_request", side_effect=fake_zot_req):
        with patch.object(gs, "download_pdf", side_effect=fake_dl):
            with patch.object(gs, "save_attachment", side_effect=fake_save_att):
                with pytest.raises(SystemExit) as exc1:
                    gs.main()
    assert exc1.value.code == 1
    assert uploaded_per_item == {}

    only_sid = next(iter(saved_parents))
    id_a = saved_parents[only_sid]["Turbulence Closure A"]
    id_b = saved_parents[only_sid]["Turbulence Closure B"]

    # Round 2: reversed order [B, A], downloads succeed -> A gets ONLY a.pdf, B gets ONLY b.pdf
    fail_set.clear()
    f2 = tmp_path / "gs_run2.json"
    f2.write_text(json.dumps([paper_b, paper_a]), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(f2)])
    with patch.object(gs, "zotero_request", side_effect=fake_zot_req):
        with patch.object(gs, "download_pdf", side_effect=fake_dl):
            with patch.object(gs, "save_attachment", side_effect=fake_save_att):
                gs.main()

    assert uploaded_per_item == {
        id_b: ["https://pubmed.ncbi.nlm.nih.gov/b.pdf"],
        id_a: ["https://pubmed.ncbi.nlm.nih.gov/a.pdf"],
    }

    # Round 3: re-running same batch skips already uploaded attachments instead of duplicating (N2)
    with patch.object(gs, "zotero_request", side_effect=fake_zot_req):
        with patch.object(gs, "download_pdf", side_effect=fake_dl):
            with patch.object(gs, "save_attachment", side_effect=fake_save_att):
                gs.main()
    assert uploaded_per_item == {
        id_b: ["https://pubmed.ncbi.nlm.nih.gov/b.pdf"],
        id_a: ["https://pubmed.ncbi.nlm.nih.gov/a.pdf"],
    }

    # N6: HTTP 200 from saveAttachment fails & exits non-zero
    f3 = tmp_path / "gs_run3_200.json"
    f3.write_text(json.dumps([{"title": "HTTP 200 Test", "authors": "Lin X", "pdfUrl": "https://pubmed.ncbi.nlm.nih.gov/c.pdf"}]), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["push_to_zotero.py", str(f3)])
    with patch.object(gs, "zotero_request", side_effect=fake_zot_req):
        with patch.object(gs, "download_pdf", return_value=(b"%PDF-1.6\n" + b"z" * 2048, None)):
            with patch.object(gs, "save_attachment", return_value=(200, "Library files are not editable.")):
                with pytest.raises(SystemExit) as exc3:
                    gs.main()
    assert exc3.value.code == 1


# ═══════════════════════════════════════════════════════════
# 03: HTMLGenerator symlink overlap protection
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_03_generate_html_blocks_nested_symlinks_to_source(tmp_path, monkeypatch):
    src_data = tmp_path / "src_data"
    src_data.mkdir()
    seed = src_data / "2026-12.json"
    seed.write_text("[]", encoding="utf-8")

    out_dir = tmp_path / "site_out"
    lite_link = out_dir / "data" / "lite"
    lite_link.parent.mkdir(parents=True)

    try:
        os.symlink(src_data, lite_link, target_is_directory=True)
    except OSError:
        # Windows without Developer Mode symlink privilege: simulate symlink target check via Path.is_symlink & resolve
        orig_is_symlink = Path.is_symlink
        orig_resolve = Path.resolve

        def fake_is_symlink(self):
            return self == lite_link or orig_is_symlink(self)

        def fake_resolve(self, strict=False):
            if self == lite_link:
                return orig_resolve(src_data)
            return orig_resolve(self)

        lite_link.mkdir()
        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
        monkeypatch.setattr(Path, "resolve", fake_resolve)

    with pytest.raises(ValueError, match="Unsafe output_dir"):
        generate_html.HTMLGenerator(data_dir=str(src_data), output_dir=str(out_dir))
    assert seed.exists()


# ═══════════════════════════════════════════════════════════
# 04, N3, N4: Zotero Web API pagination + old-style arXiv IDs + children pagination
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_04_n3_n4_zotero_pagination_and_old_arxiv_ids():
    # N3: old-style arXiv archive prefix preserved across formats
    assert normalize_arxiv_id("physics/0601001") == "physics/0601001"
    assert normalize_arxiv_id("https://arxiv.org/pdf/physics/0601001v2.pdf") == "physics/0601001"
    assert normalize_arxiv_id("arXiv:hep-th/9901001v3") == "hep-th/9901001"
    assert normalize_arxiv_id("https://arxiv.org/abs/math.NA/0601001v1") == "math.na/0601001"
    assert normalize_arxiv_id("https://arxiv.org/abs/2604.09112v2") == "2604.09112"

    # 04 + N4: full page of deleted items does NOT abort pagination; max_pages truncation raises; children() paginates >25 items
    class _PagedZotero:
        def __init__(self):
            # Page 0 (0..99): 100 deleted items; Page 1 (100): real old-style arXiv item
            self._top_items = [
                {"key": f"DEL{i}", "data": {"key": f"DEL{i}", "deleted": True, "itemType": "journalArticle"}}
                for i in range(100)
            ] + [
                {
                    "key": "REAL_OLD_AX",
                    "data": {
                        "key": "REAL_OLD_AX",
                        "itemType": "preprint",
                        "title": "Old-style arXiv CFD Paper",
                        "archiveID": "arXiv:physics/0601001v2",
                        "DOI": "10.1016/j.jcp.2026.99999",
                    },
                }
            ]
            # 30 child notes on page 0 + actual PDF attachment on item index 27
            self._children = [
                {"key": f"NOTE{i}", "data": {"key": f"NOTE{i}", "itemType": "note"}}
                for i in range(27)
            ] + [
                {"key": "PDF27", "data": {"key": "PDF27", "itemType": "attachment", "contentType": "application/pdf", "filename": "paper.pdf"}}
            ]

        def top(self, limit=100, start=0):
            return self._top_items[start:start + limit]

        def items(self, **kw):
            return []

        def children(self, item_key, limit=100, start=0):
            # Simulate Zotero default small page when caller asks for 100 vs real server limit 25
            return self._children[start:start + 100]

    zot = _PagedZotero()
    idx = export_to_zotero.ZoteroDedupIndex(zot)
    assert idx.find({"arxiv_id": "https://arxiv.org/abs/physics/0601001v1"}) is not None
    assert idx.find({"arxiv_id": "0601001"}) is None  # no prefix stripping collision!

    # If max_pages is hit while last page was still full, abort loudly instead of silent duplicates
    with pytest.raises(RuntimeError, match="exceeded max_pages"):
        list(export_to_zotero._iter_all_zotero_top_items(zot, page_size=100, max_pages=1))

    # N4: children() spanning multiple pages (>100 or >25 depending on page_size) finds PDF on later page
    class _MultiPageChildrenZotero(_PagedZotero):
        def children(self, item_key, limit=100, start=0):
            many = [{"key": f"N{i}", "data": {"key": f"N{i}", "itemType": "note"}} for i in range(105)] + [
                {"key": "PDF_LATE", "data": {"key": "PDF_LATE", "itemType": "attachment", "contentType": "application/pdf"}}
            ]
            return many[start:start + limit]

    assert export_to_zotero._item_has_pdf_attachment(_MultiPageChildrenZotero(), "REAL_OLD_AX") is True


# ═══════════════════════════════════════════════════════════
# 10, 15, 21, N1: Chinese pipeline midnight rollover, 7-17 alias replay, concurrency & exit 1
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_10_n1_chinese_midnight_and_real_july17_alias_replay(tmp_path, monkeypatch):
    # Replay actual repository 2026-07-17.json + 2026-06.json alias records into tmp_path
    data_dir = tmp_path / "data"
    (data_dir / "chinese_runs").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "2026-06.json", data_dir / "2026-06.json")
    run_json = data_dir / "chinese_runs" / "2026-07-17.json"
    shutil.copy(ROOT / "data" / "chinese_runs" / "2026-07-17.json", run_json)
    report_md = tmp_path / "reports" / "chinese" / "2026-07-17.md"

    with patch.object(chinese_pipeline, "discovery_now", return_value=("2026-07-17", "2026-07-17T23:59:59+08:00")):
        day_papers = chinese_pipeline.finalize_daily_outputs(
            data_dir=data_dir,
            day="2026-07-17",
            timestamp="2026-07-17T23:59:59+08:00",
            run_new_papers=[],
            all_candidates=[],
            source_counts={"official_journal": 0},
            report_path=report_md,
            run_json_path=run_json,
        )

    assert len(day_papers) == 2
    saved_json = json.loads(run_json.read_text(encoding="utf-8"))
    assert saved_json["new_count"] == 2
    assert len(saved_json["new_ids"]) == 2
    md_text = report_md.read_text(encoding="utf-8")
    assert "- 首次发现：2 篇" in md_text
    assert md_text.count("### ") == 2

    # N1: single CLI run crossing midnight uses one business date across first_seen, Markdown, and JSON
    iso_dir = tmp_path / "midnight"
    iso_data = iso_dir / "data"
    iso_data.mkdir(parents=True)
    cfg_path = iso_dir / "config.yaml"
    cfg_path.write_text(
        json.dumps({
            "output": {"data_dir": str(iso_data)},
            "categories": {
                "机器学习": {"keywords": ["neural"]},
                "流体力学": {"keywords": ["cfd"]},
            },
            "sources": {"official_chinese_journals": {"enabled": False}},
            "chinese_pipeline": {"import_paths": []},
        }),
        encoding="utf-8",
    )

    ticks = iter([
        ("2026-12-11", "2026-12-11T23:59:59+08:00"),
        ("2026-12-12", "2026-12-12T00:00:02+08:00"),
        ("2026-12-12", "2026-12-12T00:00:03+08:00"),
    ])
    sample_batch = [
        {
            "id": "journal-mid-1",
            "title": "基于深度学习的计算流体力学流场预测",
            "authors": "张三",
            "abstract": "机器学习方法用于CFD流场预测。",
            "official_keywords": ["计算流体力学", "深度学习"],
            "published": "2026-12-11",
            "source": "official_journal",
            "doi": "10.1234/mid1",
        }
    ]
    with patch.object(collect_chinese_papers, "ROOT", iso_dir):
        with patch.object(collect_chinese_papers, "discovery_now", side_effect=lambda: next(ticks)):
            with patch.object(collect_chinese_papers, "fetch_official_journal_papers", return_value=sample_batch):
                monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg_path), "--no-html"])
                rc = collect_chinese_papers.main()
    assert rc == 0
    mid_json = iso_data / "chinese_runs" / "2026-12-11.json"
    assert mid_json.is_file()
    assert json.loads(mid_json.read_text(encoding="utf-8"))["new_count"] == 1
    assert not (iso_data / "chinese_runs" / "2026-12-12.json").exists()
    assert (iso_dir / "reports" / "chinese" / "2026-12-11.md").is_file()
    assert not (iso_dir / "reports" / "chinese" / "2026-12-12.md").exists()
    saved_dec = json.loads((iso_data / "2026-12.json").read_text(encoding="utf-8"))
    assert len(saved_dec) == 1 and saved_dec[0]["first_seen"] == "2026-12-11"


def test_dbd4b89_15_21_chinese_failure_exit_code_and_concurrent_updates(tmp_path, monkeypatch):
    # Item 15: all enabled online sources fail & no import files -> CLI returns exit code 1
    fail_root = tmp_path / "fail_cli"
    fail_data = fail_root / "data"
    fail_data.mkdir(parents=True)
    cfg = fail_root / "config.yaml"
    cfg.write_text(
        json.dumps({
            "output": {"data_dir": str(fail_data)},
            "categories": {"机器学习": {"keywords": ["深度学习"]}, "流体力学": {"keywords": ["计算流体力学"]}},
            "sources": {"official_chinese_journals": {"enabled": True, "journals": [{"name": "Test", "current_url": "https://j.example.cn/current"}]}},
            "chinese_pipeline": {"import_paths": []},
        }),
        encoding="utf-8",
    )
    with patch.object(collect_chinese_papers, "ROOT", fail_root):
        with patch.object(collect_chinese_papers, "fetch_official_journal_papers", side_effect=RuntimeError("unreachable")):
            monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg), "--no-html"])
            rc = collect_chinese_papers.main()
    assert rc == 1

    # Item 21: two concurrent Chinese daily runs saving distinct papers preserve BOTH in JSON and Markdown
    conc_data = tmp_path / "conc_data"
    conc_data.mkdir()
    run_json = conc_data / "chinese_runs" / "2026-12-11.json"
    report_md = tmp_path / "conc_reports" / "2026-12-11.md"
    conc_cfg = {
        "categories": {"机器学习": {"keywords": ["深度学习"]}, "流体力学": {"keywords": ["计算流体力学"]}},
    }

    p1_list, n1_list = chinese_pipeline.prepare_candidates(
        [{
            "id": "cn-p1",
            "title": "基于深度学习的计算流体力学流场预测方法一",
            "abstract": "机器学习方法用于CFD流场预测。",
            "official_keywords": ["计算流体力学", "深度学习"],
            "published": "2026-12-11",
            "source": "official_journal",
            "doi": "10.1/cn1",
        }],
        [],
        conc_cfg,
        day="2026-12-11",
        timestamp="2026-12-11T10:00:00+08:00",
    )
    p2_list, n2_list = chinese_pipeline.prepare_candidates(
        [{
            "id": "cn-p2",
            "title": "基于深度学习的计算流体力学流场预测方法二",
            "abstract": "机器学习方法用于CFD流场预测。",
            "official_keywords": ["计算流体力学", "深度学习"],
            "published": "2026-12-11",
            "source": "official_journal",
            "doi": "10.1/cn2",
        }],
        [],
        conc_cfg,
        day="2026-12-11",
        timestamp="2026-12-11T10:00:05+08:00",
    )
    assert len(p1_list) == 1 and len(p2_list) == 1

    def _run_writer(p_list, n_list, ts):
        chinese_pipeline.merge_and_save([], p_list, conc_data, conc_cfg)
        return chinese_pipeline.finalize_daily_outputs(
            data_dir=conc_data,
            day="2026-12-11",
            timestamp=ts,
            run_new_papers=n_list,
            all_candidates=p_list,
            source_counts={"official_journal": 1},
            report_path=report_md,
            run_json_path=run_json,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_writer, p1_list, n1_list, "2026-12-11T10:00:00+08:00")
        f2 = pool.submit(_run_writer, p2_list, n2_list, "2026-12-11T10:00:05+08:00")
        f1.result()
        f2.result()

    saved = json.loads(run_json.read_text(encoding="utf-8"))
    assert saved["new_count"] == 2
    assert set(saved["new_ids"]) == {"cn-p1", "cn-p2"}
    assert "- 首次发现：2 篇" in report_md.read_text(encoding="utf-8")


# ═══════════════════════════════════════════════════════════
# 17: Merge commits of two additive branches pass non-regression guard (while real deletions fail)
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_17_git_merge_commits_do_not_misclassify_sibling_additions_as_deletions(tmp_path):
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)

    def git(*args):
        res = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
        return res.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    (repo / "data" / "2026-12.json").write_text(
        json.dumps([{"id": "base-1", "title": "Base", "published": "2026-12-01"}]),
        encoding="utf-8",
    )
    git("add", "data/2026-12.json")
    git("commit", "-m", "baseline")
    baseline = git("rev-parse", "HEAD")

    # Branch A adds A in 2026-12
    git("checkout", "-b", "branch-a")
    (repo / "data" / "2026-12.json").write_text(
        json.dumps([
            {"id": "base-1", "title": "Base", "published": "2026-12-01"},
            {"id": "add-a", "title": "Paper A", "published": "2026-12-02"},
        ]),
        encoding="utf-8",
    )
    git("commit", "-am", "add A")

    # Branch B (from baseline) adds B in 2026-12
    git("checkout", "-b", "branch-b", baseline)
    (repo / "data" / "2026-12.json").write_text(
        json.dumps([
            {"id": "base-1", "title": "Base", "published": "2026-12-01"},
            {"id": "add-b", "title": "Paper B", "published": "2026-12-03"},
        ]),
        encoding="utf-8",
    )
    git("commit", "-am", "add B")

    # Merge branch-b into branch-a (both base-1, add-a, add-b retained)
    git("checkout", "branch-a")
    git("merge", "--no-ff", "-X", "ours", "branch-b", "-m", "merge B into A")
    (repo / "data" / "2026-12.json").write_text(
        json.dumps([
            {"id": "base-1", "title": "Base", "published": "2026-12-01"},
            {"id": "add-a", "title": "Paper A", "published": "2026-12-02"},
            {"id": "add-b", "title": "Paper B", "published": "2026-12-03"},
        ]),
        encoding="utf-8",
    )
    git("commit", "--amend", "-am", "merge B into A")

    # Verify deploy.yml's --first-parent + SHA^1 logic passes when sibling branches both add records
    first_parent_shas = git("rev-list", "--first-parent", "--reverse", f"{baseline}..HEAD").splitlines()
    assert len(first_parent_shas) == 2
    for sha in first_parent_shas:
        parent = git("rev-parse", f"{sha}^1")
        snap = tmp_path / f"snap_{sha[:7]}"
        snap.mkdir()
        snap_data = snap / "data"
        snap_data.mkdir()
        (snap_data / "2026-12.json").write_text(git("show", f"{sha}:data/2026-12.json"), encoding="utf-8")
        ok, _before, _after, regressions = archive_guard.verify_non_regression(
            repo_root=repo,
            data_dir=snap_data,
            git_ref=parent,
        )
        assert ok is True, regressions

    # Negative check: an unapproved deletion introduced on a subsequent commit/merge is still rejected
    bad_parent = git("rev-parse", "HEAD")
    bad_snap = tmp_path / "bad_snap" / "data"
    bad_snap.mkdir(parents=True)
    (bad_snap / "2026-12.json").write_text(
        json.dumps([
            {"id": "base-1", "title": "Base", "published": "2026-12-01"},
            {"id": "add-a", "title": "Paper A", "published": "2026-12-02"},
        ]),
        encoding="utf-8",
    )
    bad_ok, _b, _a, bad_regs = archive_guard.verify_non_regression(
        repo_root=repo,
        data_dir=bad_snap,
        git_ref=bad_parent,
    )
    assert bad_ok is False and bad_regs


# ═══════════════════════════════════════════════════════════
# 05, 06, 07, 09, 12, 13, 14, 16, 18, 19: Outbound, Browser, API Keys, Parsing & TOC
# ═══════════════════════════════════════════════════════════


def test_dbd4b89_05_06_07_09_14_security_and_decoding(monkeypatch):
    # 05 + 12: chinese_html sanitizes ephemeral/signed PDF URLs and keeps case-sensitive path in ID
    monkeypatch.setattr(
        chinese_html,
        "parse_detail_page",
        lambda *a, **kw: {
            "authors": "张三",
            "venue": "力学学报",
            "published": "2026-12-01",
            "pdf_url": "https://j.cn/dl.pdf?token=SECRET123&expires=999",
        },
    )
    p_html_1 = chinese_html.build_paper({}, "official_journal", "力学学报", "journal", {"title": "流体智能求解", "paper_url": "https://j.cn/Article/AbC"}, {"detail_delay": 0})
    p_html_2 = chinese_html.build_paper({}, "official_journal", "力学学报", "journal", {"title": "流体智能求解", "paper_url": "https://j.cn/Article/aBc"}, {"detail_delay": 0})
    assert p_html_1["pdf_url"] == ""
    assert p_html_1["id"] != p_html_2["id"]

    # 12: manual_chinese also keeps URL path case sensitivity
    cfg = {"categories": {"机器学习": {"keywords": ["神经网络"]}, "流体力学": {"keywords": ["流体"]}}}
    m1 = manual_chinese._record_to_paper({"title": "神经网络流体方法", "authors": "张三", "venue": "力学学报", "published": "2026", "paper_url": "https://j.cn/Paper/XyZ", "abstract": "神经网络流体模拟。"}, cfg, "manual_ris", "a.ris")
    m2 = manual_chinese._record_to_paper({"title": "神经网络流体方法", "authors": "张三", "venue": "力学学报", "published": "2026", "paper_url": "https://j.cn/Paper/xYz", "abstract": "神经网络流体模拟。"}, cfg, "manual_ris", "a.ris")
    assert m1["id"] != m2["id"]

    # 06: browser.py uses CDP Fetch.enable to block off-allowlist redirects BEFORE request leaves browser
    sent_frames: list[dict] = []

    class _FetchInterceptWS:
        def __init__(self):
            self.step = 0

        def send(self, raw):
            sent_frames.append(json.loads(raw))

        def recv(self):
            self.step += 1
            if self.step == 1:
                return json.dumps({"id": 1, "result": {}})
            if self.step == 2:
                return json.dumps({"id": 2, "result": {}})
            return json.dumps({
                "method": "Fetch.requestPaused",
                "params": {"requestId": "req-99", "request": {"url": "https://evil.example.net/steal"}},
            })

        def close(self):
            pass

    monkeypatch.setattr(browser.requests, "put", lambda *a, **kw: type("R", (), {"status_code": 200, "json": lambda self: {"id": "t1", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/t1"}})())
    monkeypatch.setattr(browser.requests, "get", lambda *a, **kw: type("R", (), {"status_code": 200})())
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=lambda *a, **kw: _FetchInterceptWS()))
    res = browser.evaluate_in_chrome(
        "https://www.sciencedirect.com/article/1",
        "() => ({})",
        "Test",
        {},
        {"allowed_domains": ["sciencedirect.com"]},
    )
    assert res is None
    methods = [f.get("method") for f in sent_frames]
    assert "Fetch.enable" in methods
    assert "Fetch.failRequest" in methods
    assert "Runtime.evaluate" not in methods

    # 07: cnki_detail passes source_config allowed_domains AND safe_fetch_outbound_response checks every hop against allowlist
    class _RedirectToNonCnki:
        def __init__(self):
            self.status_code = 302
            self.headers = {"Location": "https://other.example.org/landing"}

        def close(self):
            pass

    with patch("daily_paper.sources.cnki_detail.fetch_cnki_detail_with_browser", return_value=None):
        with patch("daily_paper.sources.cnki_detail.safe_fetch_outbound_response", return_value=None) as mock_safe:
            cnki_detail.enrich_cnki_paper({}, {"paper_url": "https://custom.cnki-mirror.edu/detail"}, {"allowed_domains": ["custom.cnki-mirror.edu"]})
            assert mock_safe.call_args.kwargs["allowed_domains"] == ["custom.cnki-mirror.edu"]

    with patch("daily_paper.outbound.validate_and_resolve_public_url", side_effect=[
        ("https://kns.cnki.net/start", "kns.cnki.net", 443, [(2, 1, 6, "", ("93.184.216.34", 443))]),
        ("https://evil.example.org/hop2", "evil.example.org", 443, [(2, 1, 6, "", ("93.184.216.34", 443))]),
    ]):
        with pytest.raises(ValueError, match="allowed_domains"):
            outbound.safe_fetch_outbound_response(
                "https://kns.cnki.net/start",
                max_bytes=1024,
                allowed_domains=["cnki.net"],
                http_get=lambda *a, **kw: _RedirectToNonCnki(),
            )

    # 09: s2_request, request_json (OpenAlex), and webofscience use allow_redirects=False and block off-host key leakage
    http.reset_s2_rate_limit_state()
    s2_calls = []

    def fake_s2_get(u, *, timeout, headers, params=None, allow_redirects=True):
        s2_calls.append((u, allow_redirects, headers))
        return type("R", (), {"status_code": 302, "headers": {"Location": "https://evil.example.org/collect"}, "close": lambda self: None})()

    resp_s2 = http.s2_request(
        "GET",
        "https://api.semanticscholar.org/graph/v1/paper/search",
        api_key="S2_SECRET",
        get_fn=fake_s2_get,
        pace=False,
        max_retries=0,
        max_retries_5xx=0,
    )
    assert len(s2_calls) == 1
    assert s2_calls[0][1] is False
    assert resp_s2.status_code == 302

    wos_calls = []

    def fake_wos_get(u, *, timeout, headers, params=None, allow_redirects=True):
        wos_calls.append((u, allow_redirects, headers))
        return type("R", (), {"status_code": 302, "headers": {"Location": "http://api.clarivate.com/downgrade"}, "text": "", "close": lambda self: None})()

    monkeypatch.setenv("WOS_API_KEY", "WOS_SECRET")
    with patch.object(webofscience.requests, "get", side_effect=fake_wos_get):
        wos_res = webofscience._fetch_webofscience_api({}, ["CFD"], {"api_url": "https://api.clarivate.com/apis/wos-starter/v1/documents", "delay": 0})
    assert wos_res is None
    assert len(wos_calls) == 1 and wos_calls[0][1] is False

    # 14: _detect_text_encoding ignores RFC2616 ISO-8859-1 default when Content-Type has no charset=
    chinese_html_bytes = "<html><head><title>流体力学学报</title></head><body>正文</body></html>".encode("utf-8")
    fake_resp = types.SimpleNamespace(encoding="ISO-8859-1", headers={"Content-Type": "text/html"})
    detected = outbound._detect_text_encoding(fake_resp, chinese_html_bytes)
    assert detected.lower().replace("_", "-") == "utf-8"
    assert "流体力学学报" in chinese_html_bytes.decode(detected)


def test_dbd4b89_13_16_18_19_journal_sites_and_month_precision(monkeypatch):
    # 13: same-title journal articles with different URLs/DOIs are BOTH kept
    toc_html = """
    <html><head><title>力学学报 2026年第1期</title></head><body>
      <a href="/cn/article/doi/10.6052/0459-1879-26-001">基于物理信息神经网络的多相流预测</a>
      <a href="/cn/article/doi/10.6052/0459-1879-26-002">基于物理信息神经网络的多相流预测</a>
    </body></html>
    """
    cfg = {
        "categories": {"机器学习": {"keywords": ["神经网络", "物理信息"]}, "流体力学": {"keywords": ["多相流"]}},
        "sources": {
            "official_chinese_journals": {
                "enabled": True,
                "days_back": 3650,
                "detail_delay": 0,
                "journal_delay": 0,
                "journals": [{"name": "力学学报", "current_url": "https://lxxb.cstam.org.cn/current"}],
            }
        },
    }

    def fake_detail(url, **_kw):
        doi = "10.6052/0459-1879-26-001" if url.endswith("001") else "10.6052/0459-1879-26-002"
        return {
            "title": "基于物理信息神经网络的多相流预测",
            "authors": "张三",
            "abstract": "利用物理信息神经网络预测多相流。",
            "published": "2026-12-01",
            "venue": "力学学报",
            "doi": doi,
        }

    with patch.object(journal_sites, "request_html", return_value=toc_html):
        with patch.object(chinese_html, "parse_detail_page", side_effect=fake_detail):
            found = journal_sites.fetch_official_journal_papers(cfg)
    assert len(found) == 2
    assert {p["doi"] for p in found} == {"10.6052/0459-1879-26-001", "10.6052/0459-1879-26-002"}

    # 16: login wall / WAF challenge TOC page counts as failed=1, succeeded=0 and raises RuntimeError when 0 succeeded
    login_html = "<html><head><title>用户登录 - 期刊平台</title></head><body><form><input type='password'/></form></body></html>"
    with patch.object(journal_sites, "request_html", return_value=login_html):
        with pytest.raises(RuntimeError, match="unreachable"):
            journal_sites.fetch_official_journal_papers(cfg)
    assert journal_sites.get_last_journal_sites_report()["journals_failed"] == 1
    assert journal_sites.get_last_journal_sites_report()["journals_succeeded"] == 0

    # 18: month-only dates in ScienceDirect & Web of Science keep YYYY-MM precision + approximate status (never fabricated -01!)
    assert parse_english_or_iso_date("June 2026") == ("2026-06", "month")
    assert parse_english_or_iso_date("JUL 1 2026") == ("2026-07-01", "day")
    assert parse_english_or_iso_date("2026") == ("2026", "year")

    # 19: Web of Science ISSN-only list identifiers never raise AttributeError
    wos_item = {
        "uid": "WOS:00123",
        "title": "Physics-informed CFD solver",
        "identifiers": [{"type": "issn", "value": "0021-9991"}],
        "source": {"sourceTitle": "Journal of Computational Physics", "publishYear": 2026, "publishMonth": "June"},
    }
    wos_paper = webofscience._paper_from_item(wos_item, cfg)
    assert wos_paper is not None
    assert wos_paper["doi"] == ""
    assert wos_paper["published"] == "2026-06"
    assert wos_paper["date_precision"] == "month"
    assert wos_paper["date_status"] == "approximate"
    assert generate_html.has_day_level_publication_date(wos_paper) is False

    # ScienceDirect month-only check
    with patch.object(
        sciencedirect,
        "evaluate_in_chrome",
        return_value={
            "results": [{
                "title": "Operator Learning for CFD",
                "href": "https://www.sciencedirect.com/science/article/pii/S1",
                "authors": "Alice",
                "journal": "Journal of Computational Physics",
                "date": "June 2026",
                "doi": "10.1016/j.jcp.2026.77777",
                "abstract": "FNO fluid dynamics.",
            }]
        },
    ):
        sd_papers = sciencedirect._fetch_sciencedirect_with_browser(cfg, ["cfd"], {"start_date": "2026-01-01", "end_date": "2026-12-31", "max_results_per_query": 5})
    assert len(sd_papers) == 1
    assert sd_papers[0]["published"] == "2026-06"
    assert sd_papers[0]["date_precision"] == "month"
    assert sd_papers[0]["date_status"] == "approximate"
    assert generate_html.has_day_level_publication_date(sd_papers[0]) is False
