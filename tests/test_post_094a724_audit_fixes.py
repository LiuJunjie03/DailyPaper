"""Regression tests covering all 21 findings from the 094a724 audit (P101-P321)."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import chinese_pipeline, dates, http, pdf_enrich
from daily_paper.http import PartialSourceError
from daily_paper.sources import browser, chinese_html, journal_sites, manual_chinese
import collect_chinese_papers
import export_to_zotero
import fetch_papers
import generate_html
from tests.test_reaudit_fixes import _SignatureFaithfulFakeZotero


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _ChunkedUrllibResponse:
    def __init__(self, chunks: list[bytes], headers: dict[str, str] | None = None, status: int = 200):
        self._buf = io.BytesIO(b"".join(chunks))
        self._chunks = list(chunks)
        self.headers = headers or {}
        self.status = status
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def close(self) -> None:
        self.closed = True


# ═══════════════════════════════════════════════════════════
# P101 + P207 + P217: CNKI / GS standalone Zotero exporters
# ═══════════════════════════════════════════════════════════

def test_p101_p207_p217_cnki_and_gs_zotero_skills():
    cnki = _load_module("cnki_push", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    gs = _load_module("gs_push", ".claude/skills/gs-export/scripts/push_to_zotero.py")

    public_dns = lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))]
    private_dns = lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 443))]

    # P101: refuse sending CNKI cookies to non-CNKI domain & block private IPs
    called_urls: list[str] = []

    class _RecordingOpener:
        def open(self, req, timeout=60):
            called_urls.append(req.full_url)
            raise AssertionError("Should not open off-domain URL with cookies")

    res_bad_dom, err_dom = cnki.download_pdf(
        "https://evil.example.org/paper.pdf",
        cookies="SID=secret-session",
        getaddrinfo_fn=public_dns,
        opener=_RecordingOpener(),
    )
    assert res_bad_dom is None and "Cookie" in err_dom
    assert called_urls == []

    res_ssrf, err_ssrf = cnki.download_pdf(
        "https://kns.cnki.net/file.pdf",
        cookies="SID=secret",
        getaddrinfo_fn=private_dns,
    )
    assert res_ssrf is None and "disallowed" in err_ssrf

    # P101: redirect leaving CNKI domain strips Cookie & Referer before contacting target
    hop_headers: list[dict[str, str]] = []

    class _RedirectOpener:
        def __init__(self):
            self.step = 0

        def open(self, req, timeout=60):
            hop_headers.append({k.lower(): v for k, v in req.header_items()})
            if self.step == 0:
                self.step += 1
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found", {"Location": "https://cdn.example.org/open.pdf"}, None
                )
            return _ChunkedUrllibResponse(
                [b"%PDF-1.6\n" + b"0" * 2048],
                headers={"Content-Type": "application/pdf"},
            )

    pdf_ok, _ = cnki.download_pdf(
        "https://kns.cnki.net/kcms/download",
        cookies="SID=cnki-cookie",
        getaddrinfo_fn=public_dns,
        opener=_RedirectOpener(),
    )
    assert pdf_ok is not None and len(hop_headers) == 2
    assert hop_headers[0].get("cookie") == "SID=cnki-cookie"
    assert "cookie" not in hop_headers[1]
    assert "referer" not in hop_headers[1]

    # P207: both CNKI & GS reject text/html and enforce max_bytes before exhausting memory
    class _HtmlOrOversizeOpener:
        def __init__(self, ctype: str, clen: str, payload: bytes):
            self.ctype = ctype
            self.clen = clen
            self.payload = payload

        def open(self, req, timeout=60):
            return _ChunkedUrllibResponse([self.payload], headers={"Content-Type": self.ctype, "Content-Length": self.clen})

    for mod, url in ((cnki, "https://kns.cnki.net/p.pdf"), (gs, "https://arxiv.org/pdf/2601.00001.pdf")):
        bad_html, msg_html = mod.download_pdf(
            url,
            getaddrinfo_fn=public_dns,
            opener=_HtmlOrOversizeOpener("text/html; charset=utf-8", "2000", b"<html>login</html>" * 100),
        )
        assert bad_html is None and ("HTML" in msg_html or "Not a PDF" in msg_html or "非 PDF" in msg_html)

        bad_big, msg_big = mod.download_pdf(
            url,
            max_bytes=2048,
            getaddrinfo_fn=public_dns,
            opener=_HtmlOrOversizeOpener("application/pdf", "9999999", b"%PDF-1.5\n"),
        )
        assert bad_big is None and ("超过" in msg_big or "exceeds" in msg_big)

    # P217: CNKI save_items fails (207) on PDF download failure, and 409 retry attaches PDF cleanly
    state = {"calls": 0, "download_ok": False, "attached": 0}

    def fake_zot_req(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            state["calls"] += 1
            return (201 if state["calls"] == 1 else 409), {}
        return 200, {}

    def fake_dl(pdf_url, cookies=""):
        if not state["download_ok"]:
            return None, "network timeout"
        return b"%PDF-1.6\n" + b"A" * 2048, "application/pdf"

    def fake_save_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        state["attached"] += 1
        return 201, None

    items = [{"itemType": "journalArticle", "title": "CNKI Solver", "creators": []}]
    atts = [{"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/a.pdf", "title": "Full Text PDF"}]
    with patch.object(cnki, "zotero_request", side_effect=fake_zot_req):
        with patch.object(cnki, "download_pdf", side_effect=fake_dl):
            with patch.object(cnki, "save_attachment", side_effect=fake_save_att):
                st1, _ = cnki.save_items(items, attachments=atts, cookies="SID=1")
                assert st1 == 207
                assert state["attached"] == 0

                state["download_ok"] = True
                st2, _ = cnki.save_items(items, attachments=atts, cookies="SID=1")
                assert st2 == 201
                assert state["attached"] == 1


# ═══════════════════════════════════════════════════════════
# P102 + P103 + P205 + P206: Outbound & Archive Protection
# ═══════════════════════════════════════════════════════════

def test_p102_chinese_html_uses_controlled_outbound(monkeypatch):
    def blocked_get(*a, **kw):
        raise AssertionError("unsafe target should never be requested")

    monkeypatch.setattr(chinese_html.requests, "get", blocked_get)
    assert chinese_html.request_html("http://127.0.0.1:8080/admin") is None
    assert chinese_html.request_html("file:///etc/passwd") is None

    seen_calls: list[tuple[str, dict]] = []

    class _MockResp:
        status_code = 200
        headers = {"Content-Type": "text/html; charset=utf-8"}
        encoding = "utf-8"

        def iter_content(self, chunk_size=16384):
            yield "<html><body><title>力学学报</title></body></html>".encode("utf-8")

        def close(self):
            pass

    def fake_public_get(url, **kwargs):
        seen_calls.append((url, kwargs))
        return _MockResp()

    with patch("daily_paper.outbound.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
        monkeypatch.setattr(chinese_html.requests, "get", fake_public_get)
        html = chinese_html.request_html("https://lxxb.cstam.org.cn/cn/article/current")
    assert html is not None and "力学学报" in html
    assert seen_calls and seen_calls[0][1]["allow_redirects"] is False


def test_p103_generate_html_refuses_overlapping_source_and_output_dir(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sample = data_dir / "2026-12.json"
    sample.write_text("[]", encoding="utf-8")

    # output_dir == tmp_path makes output_dir / "data" == data_dir!
    with pytest.raises(ValueError, match="Unsafe output_dir"):
        generate_html.HTMLGenerator(data_dir=str(data_dir), output_dir=str(tmp_path))
    with pytest.raises(ValueError, match="Unsafe output_dir"):
        generate_html.HTMLGenerator(data_dir=str(data_dir), output_dir=str(data_dir))
    assert sample.exists()


def test_p205_p206_api_key_url_checks_and_pdf_enrich_domain_allowlist():
    # P205: strict scheme + hostname parsing instead of substring match
    assert http.is_openalex_url("https://api.openalex.org/works?search=cfd") is True
    assert http.is_openalex_url("https://evil.example/proxy?u=https://api.openalex.org/works") is False
    assert http.is_openalex_url("http://api.openalex.org/works") is False
    assert http.is_openalex_singleton_url("https://api.openalex.org/works/W123456") is True
    assert http.is_openalex_singleton_url("https://evil.example/api.openalex.org/works/W123456") is False
    assert http.is_s2_url("https://api.semanticscholar.org/graph/v1/paper/search") is True
    assert http.is_s2_url("https://attacker.tld/?next=https://api.semanticscholar.org") is False

    # P206: untrusted or internal URLs never go to authenticated browser
    assert pdf_enrich._target_url({"paper_url": "http://127.0.0.1:8080/internal", "doi": ""}) is None
    assert pdf_enrich._target_url({"paper_url": "https://random-phish.example.net/login", "doi": ""}) is None
    assert (
        pdf_enrich._target_url({"paper_url": "https://random-phish.example.net/login", "doi": "10.1016/j.jcp.2026.1"})
        == "https://doi.org/10.1016/j.jcp.2026.1"
    )
    assert (
        pdf_enrich._target_url({"paper_url": "https://www.sciencedirect.com/science/article/pii/S1"})
        == "https://www.sciencedirect.com/science/article/pii/S1"
    )


# ═══════════════════════════════════════════════════════════
# P104 + P319: Zotero qmode="everything", pagination & author split
# ═══════════════════════════════════════════════════════════

def test_p104_p319_zotero_dedup_qmode_and_author_splitting():
    zot = _SignatureFaithfulFakeZotero()
    paper = {
        "title": "Physics-Informed Navier-Stokes Solver",
        "authors": "Alice Smith; Bob Jones; 张三",
        "doi": "10.1016/j.jcp.2026.54321",
        "arxiv_id": "2601.12345",
        "published": "2026-01-15",
        "venue": "Journal of Computational Physics",
        "tags": [],
    }
    item = export_to_zotero.paper_to_zotero_item(paper)
    # P319: semicolon-separated authors become separate creators
    assert len(item["creators"]) == 3
    assert item["creators"][0] == {"creatorType": "author", "firstName": "Alice", "lastName": "Smith"}
    assert item["creators"][1] == {"creatorType": "author", "firstName": "Bob", "lastName": "Jones"}
    assert item["creators"][2] == {"creatorType": "author", "name": "张三"}

    # Pre-seed an attachment matching the DOI plus a real parent item beyond default limit
    zot.items_store.append({"key": "ATT001", "version": 1, "data": {"key": "ATT001", "itemType": "attachment", "url": "https://doi.org/10.1016/j.jcp.2026.54321"}})
    for idx in range(5):
        zot.create_items([{"itemType": "journalArticle", "title": f"Unrelated {idx}", "DOI": "10.1016/j.jcp.2026.54321" if idx == 4 else ""}])
    # Wait: make idx < 4 not match our target DOI while still testing pagination if page_size is small; set target on last item
    zot.items_store[-1]["data"]["title"] = "Completely Different Displayed Title"
    zot.items_store[1]["data"]["DOI"] = ""

    # Confirm default fake qmode="titleCreatorYear" would NOT return the match on DOI alone,
    # while find_existing_zotero_item uses qmode="everything" + skips attachment + finds it!
    assert zot.items(q="10.1016/j.jcp.2026.54321") == []
    found = export_to_zotero.find_existing_zotero_item(zot, paper)
    assert found is not None and found["data"]["itemType"] == "journalArticle"

    # Also verify arXiv dedup works via qmode="everything"
    paper_ax = {"title": "New Title", "doi": "", "arxiv_id": "2609.99999"}
    zot.create_items([{"itemType": "preprint", "title": "Old Preprint", "archiveID": "arXiv:2609.99999"}])
    assert export_to_zotero.find_existing_zotero_item(zot, paper_ax) is not None


# ═══════════════════════════════════════════════════════════
# P208 + P209 + P210 + P212 + P213 + P320 + P321
# ═══════════════════════════════════════════════════════════

def test_p208_p209_manual_and_html_url_sanitization_and_doi_ids():
    cfg = {"categories": {"机器学习": {"keywords": ["神经网络"]}, "流体力学": {"keywords": ["流场", "CFD"]}}}

    rec_a = manual_chinese._record_to_paper(
        {
            "title": "基于神经网络的流场预测研究",
            "authors": "张三; 李四",
            "doi": "10.1234/fluid.2026.001",
            "paper_url": "https://webvpn.univ.edu.cn/kcms/detail.aspx;jsessionid=ABC?dbcode=CJFD&ticket=SECRET",
            "pdf_url": "https://bar.cnki.net/bar/download/order?token=TOK123&v=LONG_SIGNED_TOKEN_XYZ",
            "published": "2026-07",
            "abstract": "基于神经网络代理模型的流场预测。",
        },
        cfg,
        source="manual_ris",
        origin="test.ris",
    )
    rec_b = manual_chinese._record_to_paper(
        {
            "title": "基于神经网络的流场预测研究",
            "authors": "王五",
            "doi": "10.1234/fluid.2026.002",
            "paper_url": "https://journal.example.org/article?id=99&jsessionid=LEAK&token=TOK",
            "published": "2026-08",
            "abstract": "不同DOI的同名流体力学神经网络文章。",
        },
        cfg,
        source="manual_ris",
        origin="test.ris",
    )
    assert rec_a is not None and rec_b is not None
    # P209: identical titles with distinct DOIs MUST produce distinct IDs
    assert rec_a["id"] != rec_b["id"]
    # P208: proxy + tokenised PDF link stripped cleanly, non-proxy paper_url stripped of token/jsessionid
    assert rec_a["pdf_url"] == ""
    assert rec_a["fulltext_status"] == "institution_lookup"
    assert "webvpn" not in rec_a["paper_url"] and rec_a["paper_url"] == "https://doi.org/10.1234/fluid.2026.001"
    assert rec_b["paper_url"] == "https://journal.example.org/article?id=99"
    # P214: month-only Chinese date preserves month precision instead of inventing day 01
    assert rec_a["published_raw"] == "2026-07"
    assert rec_a["date_precision"] == "month"


def test_p210_p213_journal_sites_query_params_and_reachability(monkeypatch):
    # P213: keep identifying query params while dropping tracking/viewType
    html = """
    <a href="/article?id=101&utm_source=feed#top">基于机器学习的湍流壁面模型研究进展</a>
    <a href="/article?id=102&viewType=HTML">基于物理信息神经网络的多相流界面捕捉</a>
    """
    links = journal_sites.parse_issue_links(
        html,
        "https://journal.example.cn/cn/current",
        {"article_link_pattern": r"/article\?id=\d+", "exclude_link_pattern": r"javascript:"},
    )
    assert [row["paper_url"] for row in links] == [
        "https://journal.example.cn/article?id=101",
        "https://journal.example.cn/article?id=102",
    ]

    # P210: all journals unreachable -> RuntimeError & fetch_papers marks error (never ok/empty)
    cfg = {
        "categories": {},
        "sources": {
            "official_chinese_journals": {
                "enabled": True,
                "days_back": 30,
                "journals": [
                    {"name": "J1", "enabled": True, "mode": "official_page", "current_url": "https://j1.cn/cur"},
                    {"name": "J2", "enabled": True, "mode": "official_page", "current_url": "https://j2.cn/cur"},
                ],
            }
        },
    }
    monkeypatch.setattr(journal_sites, "request_html", lambda *a, **kw: None)
    with pytest.raises(RuntimeError, match="unreachable"):
        journal_sites.fetch_official_journal_papers(cfg)
    rep = journal_sites.get_last_journal_sites_report()
    assert rep["journals_planned"] == 2 and rep["journals_succeeded"] == 0 and rep["journals_failed"] == 2

    # Partial failure raises PartialSourceError and reports accurate planned/succeeded counts in fetch_papers
    monkeypatch.setattr(
        journal_sites,
        "request_html",
        lambda url, **kw: "<html></html>" if "j1.cn" in url else None,
    )
    with pytest.raises(PartialSourceError):
        journal_sites.fetch_official_journal_papers(cfg)
    rep_part = journal_sites.get_last_journal_sites_report()
    assert rep_part["journals_planned"] == 2 and rep_part["journals_succeeded"] == 1

    f = fetch_papers.PaperFetcher.__new__(fetch_papers.PaperFetcher)
    f.config = cfg
    f.ss_api_key = ""
    f._source_health = []
    f._raw_by_source = {}
    f.fetch_official_chinese_journals_papers = lambda: journal_sites.fetch_official_journal_papers(cfg)
    monkeypatch.setattr(fetch_papers, "_SOURCE_SPECS", [("Official Chinese Journals", "official_chinese_journals", "fetch_official_chinese_journals_papers")])
    monkeypatch.setattr(fetch_papers, "load_monthly_data", lambda *a, **kw: {})
    f._emit_ci_warning = lambda *a, **kw: None
    f._dispatch_sources()
    assert f._source_health[0]["status"] == "partial"
    assert f._source_health[0]["queries_planned"] == 2
    assert f._source_health[0]["queries_succeeded"] == 1


def test_p212_p320_chinese_rerun_keeps_day_discoveries_and_passes_custom_data_dir(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    custom_data_dir = tmp_path / "custom_data"
    custom_out_dir = tmp_path / "custom_docs"
    import_dir = tmp_path / "imports"
    import_dir.mkdir()
    (import_dir / "batch.ris").write_text(
        """TY  - JOUR
TI  - 物理信息神经网络流场重构研究
AU  - 张三
JO  - 力学学报
PY  - 2026/12/01
DO  - 10.6052/lxxb.2026.001
AB  - 利用物理信息神经网络开展计算流体力学流场重构。
ER  -
""",
        encoding="utf-8",
    )
    cfg = {
        "categories": {
            "机器学习": {"keywords": ["神经网络", "物理信息神经网络"]},
            "流体力学": {"keywords": ["计算流体力学", "流场"]},
            "流体力学 / 智能CFD": {"keywords": ["物理信息神经网络", "流场重构"]},
        },
        "output": {"data_dir": str(custom_data_dir), "docs_dir": str(custom_out_dir)},
        "chinese_pipeline": {"import_paths": [str(import_dir)]},
        "sources": {"official_chinese_journals": {"enabled": False}},
    }
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    run_cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        run_cmds.append(list(cmd))
        return type("Res", (), {"returncode": 0})()

    fixed_day = "2026-12-12"
    fixed_ts = "2026-12-12T10:00:00+08:00"
    monkeypatch.setattr(collect_chinese_papers, "ROOT", tmp_path)
    monkeypatch.setattr(collect_chinese_papers.subprocess, "run", fake_run)
    monkeypatch.setattr(chinese_pipeline, "discovery_now", lambda: (fixed_day, fixed_ts))
    monkeypatch.setattr(collect_chinese_papers, "discovery_now", lambda: (fixed_day, fixed_ts))
    monkeypatch.setattr(sys, "argv", ["collect_chinese_papers.py", "--config", str(cfg_path), "--no-official"])
    assert collect_chinese_papers.main() == 0

    run_json = custom_data_dir / "chinese_runs" / f"{fixed_day}.json"
    first_run = json.loads(run_json.read_text(encoding="utf-8"))
    assert first_run["new_count"] == 1 and len(first_run["new_ids"]) == 1

    # P320: generate_html.py was invoked with explicit --data-dir and --output-dir
    assert "--data-dir" in run_cmds[0] and str(custom_data_dir) in run_cmds[0]
    assert "--output-dir" in run_cmds[0] and str(custom_out_dir) in run_cmds[0]

    # P212: same-day rerun sees 0 net new candidates, yet preserves confirmed day total = 1!
    assert collect_chinese_papers.main() == 0
    second_run = json.loads(run_json.read_text(encoding="utf-8"))
    assert second_run["new_count"] == 1
    assert second_run["run_new_count"] == 0
    assert second_run["new_ids"] == first_run["new_ids"]
    report_md = (tmp_path / "reports" / "chinese" / f"{fixed_day}.md").read_text(encoding="utf-8")
    assert "首次发现：1 篇" in report_md
    assert "物理信息神经网络流场重构研究" in report_md


def test_p321_browser_detects_nested_cdp_exception_details(monkeypatch):
    import types

    class _FakeWS:
        def __init__(self):
            self._step = 0

        def send(self, _raw):
            return None

        def recv(self):
            self._step += 1
            if self._step == 1:
                return json.dumps({"id": 1, "result": {}})
            if self._step == 2:
                return json.dumps({"method": "Page.loadEventFired"})
            return json.dumps({
                "id": 3,
                "result": {
                    "result": {"type": "object", "subtype": "error"},
                    "exceptionDetails": {
                        "text": "Uncaught",
                        "exception": {"className": "TypeError", "description": "TypeError: boom"},
                    },
                },
            })

        def close(self):
            pass

    monkeypatch.setattr(
        browser.requests,
        "put",
        lambda url, **kw: type("R", (), {"status_code": 200, "json": lambda self: {"id": "t1", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/t1"}})(),
    )
    monkeypatch.setattr(browser.requests, "get", lambda *a, **kw: type("R", (), {"status_code": 200})())
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=lambda *a, **kw: _FakeWS()))
    res = browser.evaluate_in_chrome("https://example.org", "() => ({})", "Test", {}, {"cdp_port": 9222})
    assert res == {"error": "TypeError: boom", "error_type": "TypeError", "results": []}


def test_p211_deploy_workflow_scopes_archive_prune_per_commit():
    for workflow in ("deploy.yml", "update-papers.yml"):
        yml = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert "python scripts/verify_site_archive.py" in yml
    gate = (ROOT / "scripts" / "verify_site_archive.py").read_text(encoding="utf-8")
    assert '"rev-list", "--first-parent", "--reverse"' in gate
    assert 'allow_prune="[allow-archive-prune]" in message' in gate
    assert 'git("archive",' in gate


# ═══════════════════════════════════════════════════════════
# P214 + P215 + P216 + P218: Dates & Frontend RIS Export
# ═══════════════════════════════════════════════════════════

def test_p214_p215_p216_p218_dates_and_ris_export():
    # P214: month-only dates retain YYYY-MM without fabricating -01
    assert dates.parse_date("2026-07") == "2026-07"
    assert dates.parse_date("2026年7月") == "2026-07"
    assert dates.parse_date("2026年7月19日") == "2026-07-19"

    # P215: known out-of-window years and months are rejected
    assert dates.in_date_window("2024", "2026-01-01", "2026-12-31") is False
    assert dates.in_date_window("2027", "2026-01-01", "2026-12-31") is False
    assert dates.in_date_window("2026", "2026-01-01", "2026-12-31") is True
    assert dates.in_date_window("2025-11", "2026-01-01", "2026-12-31") is False
    assert dates.in_date_window("unknown", "2026-01-01", "2026-12-31") is True

    # P216: RIS DA line strictly reflects precision and status
    utils_url = (ROOT / "scripts" / "templates" / "utils.js").as_uri()
    sample_papers = [
        {"id": "p-day", "title": "Exact Day", "authors": "Alice Smith", "published": "2026-12-05", "date_precision": "day", "date_status": "reliable"},
        {"id": "p-month", "title": "Month Only", "authors": "Bob Jones", "published": "2026-07-01", "published_raw": "2026-07", "date_precision": "month", "date_status": "approximate"},
        {"id": "p-year", "title": "Year Only", "authors": "Carl Lin", "published": "2026-01-01", "published_raw": "2026", "date_precision": "year", "date_status": "year_only"},
        {"id": "p-meta", "title": "Meta Created", "authors": "Dana Yu", "published": "2026-12-05", "date_precision": "metadata", "date_status": "metadata_created"},
    ]
    js = (
        f"import {{ makeRIS }} from {json.dumps(utils_url)};"
        f"const rows = {json.dumps(sample_papers)};"
        "console.log(JSON.stringify(rows.map(r => makeRIS([r]))));"
    )
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=True)
    ris_list = json.loads(proc.stdout.strip())
    assert "PY  - 2026" in ris_list[0] and "DA  - 2026/12/05" in ris_list[0]
    assert "PY  - 2026" in ris_list[1] and "DA  - 2026/07/" in ris_list[1] and "2026/07/01" not in ris_list[1]
    assert "PY  - 2026" in ris_list[2] and "DA  - " not in ris_list[2]
    assert "PY  - 2026" in ris_list[3] and "DA  - " not in ris_list[3]

    # P218: main.js #exportRis hydrates lazy abstracts via ensureMonthAbstracts before makeRIS
    main_js_text = (ROOT / "scripts" / "templates" / "main.js").read_text(encoding="utf-8")
    idx_ris = main_js_text.index("document.getElementById('exportRis')")
    ris_block = main_js_text[idx_ris : idx_ris + 1400]
    assert "async () =>" in ris_block
    assert "ensureMonthAbstracts" in ris_block
    assert ris_block.index("ensureMonthAbstracts") < ris_block.index("makeRIS(papers)")
