"""Regression tests for the verified 9a38aef review findings (P101-P104, P205-P207, P210-P212, P323-P325)."""

from __future__ import annotations

import importlib.util
import io
import json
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

from daily_paper import chinese_pipeline, pdf_enrich
from daily_paper.sources import browser, chinese_html, cnki_detail, manual_chinese
import collect_chinese_papers
import export_to_zotero
import generate_html
from tests.test_reaudit_fixes import _SignatureFaithfulFakeZotero


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeUrllibResp:
    def __init__(self, data: bytes, headers: dict[str, str] | None = None, status: int = 200):
        self._buf = io.BytesIO(data)
        self.headers = headers or {}
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def close(self) -> None:
        pass


# ═══════════════════════════════════════════════════════════
# P102 + P211: 知网导出 HTTPS 强约束 + 乱序批量重试绑定原条目 ID
# ═══════════════════════════════════════════════════════════

def test_p102_p211_cnki_zotero_https_cookie_only_and_order_independent_retry(tmp_path):
    cnki = _load_module("cnki_push_9a", ".claude/skills/cnki-export/scripts/push_to_zotero.py")
    public_dns = lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))]

    # (a) P102: 明文 HTTP 即使在受信知网域名上也绝不发送 Cookie
    opened: list[str] = []

    class _NoOpen:
        def open(self, req, timeout=60):
            opened.append(req.full_url)
            raise AssertionError("Plaintext HTTP with CNKI cookie must not be opened")

    res_http, err_http = cnki.download_pdf(
        "http://kns.cnki.net/kcms/download?file=1",
        cookies="SID=secret",
        getaddrinfo_fn=public_dns,
        opener=_NoOpen(),
    )
    assert res_http is None and "HTTP" in err_http
    assert opened == []

    # (b) P102: HTTPS 知网链接若被 302 降级重定向到 http://kns.cnki.net，后续跳必须剥离 Cookie 与 Referer
    hop_hdrs: list[dict[str, str]] = []

    class _DowngradeOpener:
        def __init__(self):
            self.hop = 0

        def open(self, req, timeout=60):
            hop_hdrs.append({k.lower(): v for k, v in req.header_items()})
            if self.hop == 0:
                self.hop += 1
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found", {"Location": "http://kns.cnki.net/plain.pdf"}, None
                )
            return _FakeUrllibResp(b"%PDF-1.6\n" + b"0" * 2048, headers={"Content-Type": "application/pdf"})

    ok_bytes, _ = cnki.download_pdf(
        "https://kns.cnki.net/secure.pdf",
        cookies="SID=secret",
        getaddrinfo_fn=public_dns,
        opener=_DowngradeOpener(),
    )
    assert ok_bytes is not None and len(hop_hdrs) == 2
    assert hop_hdrs[0].get("cookie") == "SID=secret"
    assert "cookie" not in hop_hdrs[1] and "referer" not in hop_hdrs[1]

    # (c) P211 + N2: 初次按 [A, B] 提交（B 的 PDF 失败），重试按逆序 [B, A] 提交 ->
    # B 的 PDF 精确补挂到 B 原 ID 下，且 A 绝不被重复上传第二份附件
    item_a = {"itemType": "journalArticle", "title": "Paper Alpha", "DOI": "10.1/a"}
    item_b = {"itemType": "journalArticle", "title": "Paper Beta", "DOI": "10.1/b"}

    saved_parents: dict[str, dict] = {}
    attached_uploads: dict[str, list[str]] = {}
    fail_for = {"beta"}
    state_file = tmp_path / "cnki_att_ledger.json"

    def fake_zot_req(endpoint, data=None, timeout=15):
        if endpoint == "getSelectedCollection":
            return 200, {"name": "CFD", "filesEditable": True}
        if endpoint == "saveItems":
            sid = data["sessionID"]
            if sid in saved_parents:
                return 409, {}
            saved_parents[sid] = {it["title"]: it["id"] for it in data["items"]}
            return 201, {}
        return 200, {}

    def fake_dl(pdf_url, cookies=""):
        if "beta" in pdf_url and "beta" in fail_for:
            return None, "temp failure"
        return (b"%PDF-1.6\n" + pdf_url.encode() + b"x" * 2048), "application/pdf"

    def fake_save_att(session_id, item_id, pdf_bytes, pdf_url, **kw):
        attached_uploads.setdefault(item_id, []).append(pdf_url)
        return 201, None

    with patch.object(cnki, "zotero_request", side_effect=fake_zot_req):
        with patch.object(cnki, "download_pdf", side_effect=fake_dl):
            with patch.object(cnki, "save_attachment", side_effect=fake_save_att):
                st1, _ = cnki.save_items(
                    [dict(item_a), dict(item_b)],
                    attachments=[
                        {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/alpha.pdf"},
                        {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/beta.pdf"},
                    ],
                    cookies="SID=1",
                    state_file=state_file,
                )
                assert st1 == 207
                only_sid = next(iter(saved_parents))
                id_alpha = saved_parents[only_sid]["Paper Alpha"]
                id_beta = saved_parents[only_sid]["Paper Beta"]
                assert attached_uploads == {id_alpha: ["https://kns.cnki.net/alpha.pdf"]}

                # Retry with reversed order [B, A]
                fail_for.clear()
                st2, _ = cnki.save_items(
                    [dict(item_b), dict(item_a)],
                    attachments=[
                        {"itemIndex": 0, "pdfUrl": "https://kns.cnki.net/beta.pdf"},
                        {"itemIndex": 1, "pdfUrl": "https://kns.cnki.net/alpha.pdf"},
                    ],
                    cookies="SID=1",
                    state_file=state_file,
                )
                assert st2 == 201
                assert attached_uploads[id_beta] == ["https://kns.cnki.net/beta.pdf"]
                assert attached_uploads[id_alpha] == ["https://kns.cnki.net/alpha.pdf"]


# ═══════════════════════════════════════════════════════════
# P103 + P325: 双向包含构建保护 & 自定义 --config 透传给站点生成器
# ═══════════════════════════════════════════════════════════

def test_p103_p325_generate_html_bidirectional_overlap_and_custom_config(tmp_path):
    # P103: 反向包含（data_dir 在 output_dir 下）也必须在初始化前拒绝，绝不覆盖/删空源归档
    docs_dir = tmp_path / "docs"
    nested_lite = docs_dir / "data" / "lite"
    nested_lite.mkdir(parents=True)
    seed_file = nested_lite / "2026-12.json"
    seed_file.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="Unsafe output_dir"):
        generate_html.HTMLGenerator(data_dir=str(nested_lite), output_dir=str(docs_dir))
    assert seed_file.exists()

    # 子目录反向包含（如 --data-dir docs/sub --output-dir docs）同样拒绝
    nested_sub = docs_dir / "sub"
    nested_sub.mkdir()
    with pytest.raises(ValueError, match="Unsafe output_dir"):
        generate_html.HTMLGenerator(data_dir=str(nested_sub), output_dir=str(docs_dir))

    # P325: 自定义 --config 里的分类必须传入站点生成器并生效
    custom_data = tmp_path / "custom_data"
    custom_data.mkdir()
    (custom_data / "2026-12.json").write_text(
        json.dumps([
            {
                "id": "custom-cat-1",
                "title": "Custom Vortex Widget Solver",
                "authors": "Alice",
                "abstract": "Custom vortex widget computational method.",
                "published": "2026-12-10",
                "source": "crossref",
                "tags": [],
            }
        ]),
        encoding="utf-8",
    )
    custom_cfg = tmp_path / "custom_config.yaml"
    custom_cfg.write_text(
        json.dumps({
            "categories": {
                "机器学习": {"keywords": ["custom vortex widget"]},
                "流体力学": {"keywords": ["custom vortex widget"]},
                "自定义测试分类": {"keywords": ["custom vortex widget"]},
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    custom_out = tmp_path / "custom_site"
    generate_html.main([
        "--data-dir", str(custom_data),
        "--output-dir", str(custom_out),
        "--config", str(custom_cfg),
    ])
    html = (custom_out / "index.html").read_text(encoding="utf-8")
    assert "自定义测试分类" in html


# ═══════════════════════════════════════════════════════════
# P104 + P323: 忠实 Zotero Items.inc.php 服务端搜索行为下的批查重 & 作者解析
# ═══════════════════════════════════════════════════════════

def test_p104_p323_zotero_real_api_dedup_reversed_batch_and_creator_parsing():
    # P323: 单个西文 "Last, First" 不被拆成两位；中文逗号/顿号/分号列表正确拆分；不把中文名拆姓/名
    c_single_west = export_to_zotero._parse_zotero_creators("Smith, John")
    assert c_single_west == [{"creatorType": "author", "firstName": "John", "lastName": "Smith"}]

    c_cn_comma = export_to_zotero._parse_zotero_creators("张三, 李四, 王五")
    assert c_cn_comma == [
        {"creatorType": "author", "name": "张三"},
        {"creatorType": "author", "name": "李四"},
        {"creatorType": "author", "name": "王五"},
    ]
    c_two_cn = export_to_zotero._parse_zotero_creators("张三, 李四")
    assert c_two_cn == [
        {"creatorType": "author", "name": "张三"},
        {"creatorType": "author", "name": "李四"},
    ]

    # P104: 使用忠实模拟 Zotero Items.inc.php (?q= 不搜 DOI/archiveID) 的测试替身做批量查重与逆序重导
    zot = _SignatureFaithfulFakeZotero()
    papers = [
        {
            "title": "Paper One Original Preprint",
            "authors": "Smith, John",
            "doi": "10.1016/j.jcp.2026.10001",
            "published": "2026-10-01",
            "venue": "JCP",
        },
        {
            "title": "Paper Two Renamed Journal Version",
            "authors": "张三; 李四",
            "doi": "10.1016/j.jcp.2026.10002",
            "published": "2026-10-02",
            "venue": "CMAME",
        },
    ]
    # 校验测试替身确实不在 ?q=<DOI> 返回条目（证明不是靠假 ?q 查重）
    res1 = export_to_zotero.export_papers_to_zotero(papers, zot, no_pdf=True, sleep_seconds=0)
    assert res1["created"] == 2 and res1["skipped"] == 0
    assert zot.items(q="10.1016/j.jcp.2026.10001", qmode="everything") == []

    # 改名后逆序重复导入 -> 必须 0 新建、2 跳过，并能单独通过 find_existing_zotero_item 命中
    renamed_reversed = [
        {"title": "Completely Renamed Title Two", "authors": "张三; 李四", "doi": "10.1016/j.jcp.2026.10002"},
        {"title": "Completely Renamed Title One", "authors": "Smith, John", "doi": "10.1016/j.jcp.2026.10001"},
    ]
    res2 = export_to_zotero.export_papers_to_zotero(renamed_reversed, zot, no_pdf=True, sleep_seconds=0)
    assert res2["created"] == 0 and res2["skipped"] == 2
    assert len(zot.items_store) == 2
    assert export_to_zotero.find_existing_zotero_item(zot, renamed_reversed[0]) is not None


# ═══════════════════════════════════════════════════════════
# P205 + P206 + P207: 临时签名全文过滤、DOI 跳转后域名检验 & 知网详情受控出站
# ═══════════════════════════════════════════════════════════

def test_p205_p206_p207_pdf_enrich_and_cnki_detail_security(monkeypatch):
    # P205: 临时带签名/授权 PDF 链接（md5/pid/sciencedirectassets）绝不写入 pdf_url
    with patch(
        "daily_paper.pdf_enrich.evaluate_in_chrome",
        return_value={
            "url": "https://www.sciencedirect.com/science/article/pii/S002199912600001X",
            "results": [
                {"href": "https://pdf.sciencedirectassets.com/123/main.pdf?md5=abc&pid=1-s2.0.pdf", "type": "link"},
                {"href": "https://www.sciencedirect.com/science/article/pii/S002199912600001X/pdfft?token=SECRET", "type": "link"},
                {"href": "https://www.sciencedirect.com/science/article/pii/S002199912600001X/article.pdf", "type": "link"},
            ],
        },
    ):
        paper = {"paper_url": "https://www.sciencedirect.com/science/article/pii/S002199912600001X"}
        assert pdf_enrich._browser_fetch_pdf(paper, {}, {}) is True
        assert paper["pdf_url"] == "https://www.sciencedirect.com/science/article/pii/S002199912600001X/article.pdf"

    # 仅返回临时签名 PDF 时返回 False，绝不存入公开归档
    with patch(
        "daily_paper.pdf_enrich.evaluate_in_chrome",
        return_value={
            "url": "https://www.sciencedirect.com/science/article/pii/S002199912600001X",
            "results": [{"href": "https://pdf.sciencedirectassets.com/123/main.pdf?md5=abc&pid=1", "type": "link"}],
        },
    ):
        paper_temp_only = {"paper_url": "https://www.sciencedirect.com/science/article/pii/S002199912600001X"}
        assert pdf_enrich._browser_fetch_pdf(paper_temp_only, {}, {}) is False
        assert "pdf_url" not in paper_temp_only

    # P206: doi.org 跳转到白名单外域名 -> 在启动机构浏览器前就拦截；浏览结果落点越权同样拒收
    class _RedirectToEvil:
        status_code = 302
        headers = {"Location": "https://evil-phish.example.net/harvest"}

        def close(self):
            pass

    monkeypatch.setattr(pdf_enrich.requests, "get", lambda *a, **kw: _RedirectToEvil())
    with patch("daily_paper.pdf_enrich.validate_and_resolve_public_url", side_effect=lambda u, **kw: (u, "doi.org", 443, [])):
        with patch("daily_paper.pdf_enrich.evaluate_in_chrome") as mock_chrome:
            assert pdf_enrich._browser_fetch_pdf({"doi": "10.1016/j.jcp.2026.1"}, {}, {}) is False
            mock_chrome.assert_not_called()

    # 若发生页内 JS 跳转到非白名单站点（data.url 越界），即使返回了链接也必须拒收
    with patch(
        "daily_paper.pdf_enrich.evaluate_in_chrome",
        return_value={
            "url": "https://untrusted-site.example.net/fake",
            "results": [{"href": "https://untrusted-site.example.net/fake.pdf", "type": "link"}],
        },
    ):
        p_js_redir = {"paper_url": "https://www.sciencedirect.com/science/article/pii/S002199912600001X"}
        assert pdf_enrich._browser_fetch_pdf(p_js_redir, {}, {}) is False
        assert "pdf_url" not in p_js_redir

    # P206 browser.py: CDP Page.frameNavigated 若主 frame 跳到白名单外，阻止执行提取脚本
    import types

    class _NavOffAllowlistWS:
        def __init__(self):
            self.step = 0
            self.sent_eval = False

        def send(self, raw):
            if "Runtime.evaluate" in raw:
                self.sent_eval = True

        def recv(self):
            self.step += 1
            if self.step == 1:
                return json.dumps({"id": 1, "result": {}})
            return json.dumps({
                "method": "Page.frameNavigated",
                "params": {"frame": {"url": "https://evil.example.org/login"}},
            })

        def close(self):
            pass

    ws_inst = _NavOffAllowlistWS()
    monkeypatch.setattr(browser.requests, "put", lambda *a, **kw: type("R", (), {"status_code": 200, "json": lambda self: {"id": "t1", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/t1"}})())
    monkeypatch.setattr(browser.requests, "get", lambda *a, **kw: type("R", (), {"status_code": 200})())
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=lambda *a, **kw: ws_inst))
    assert browser.evaluate_in_chrome("https://doi.org/10.1/x", "() => ({})", "Test", {}, {"allowed_domains": ["sciencedirect.com"]}) is None
    assert ws_inst.sent_eval is False

    # P207: cnki_detail 拒绝内网/非知网目标，且静态请求经受控出站层执行
    assert cnki_detail.fetch_cnki_detail_with_requests("http://127.0.0.1:8080/internal") is None
    assert cnki_detail.fetch_cnki_detail_with_requests("https://evil.example.org/cnki") is None
    assert cnki_detail.fetch_cnki_detail_with_browser({}, "https://evil.example.org/cnki", {}) is None

    with patch("daily_paper.sources.cnki_detail.safe_fetch_outbound_response", return_value=None) as mock_safe:
        assert cnki_detail.fetch_cnki_detail_with_requests("https://kns.cnki.net/kcms/detail/123.html") is None
        mock_safe.assert_called_once()


# ═══════════════════════════════════════════════════════════
# P210 + P212 + P324: 中文日报渠道隔离、无 DOI 同题消歧与 import_origin 脱敏
# ═══════════════════════════════════════════════════════════

def test_p210_p212_p324_chinese_channel_isolation_id_disambiguation_and_safe_origin(tmp_path, monkeypatch):
    # P210: 归档中存在大量当天首次入库的非中文通道记录时，中文通道 0 候选绝不能混入日报计数
    saved_all = [
        {"id": f"2612.{i:05d}", "title": f"arXiv CFD {i}", "source": "arxiv", "first_seen": "2026-12-12"}
        for i in range(110)
    ]
    day_items = chinese_pipeline.collect_day_discovered_papers(saved_all, "2026-12-12", [], run_json_path=tmp_path / "missing.json")
    assert day_items == []

    # 真实中文通道记录则保留
    saved_all.append({"id": "official_journal-abc", "title": "力学学报论文", "source": "official_journal", "first_seen": "2026-12-12"})
    day_items2 = chinese_pipeline.collect_day_discovered_papers(saved_all, "2026-12-12", [], run_json_path=tmp_path / "missing.json")
    assert [r["id"] for r in day_items2] == ["official_journal-abc"]

    # P212: 无 DOI 且标题相同，但作者/刊名/年份不同 -> manual_chinese 与 chinese_html 均生成不同 ID
    cfg = {"categories": {"机器学习": {"keywords": ["神经网络"]}, "流体力学": {"keywords": ["流场", "CFD"]}}}
    m1 = manual_chinese._record_to_paper(
        {"title": "基于神经网络的流体力学方法研究", "authors": "张三", "venue": "力学学报", "published": "2025", "doi": "", "abstract": "神经网络流体力学流场模拟。"},
        cfg,
        "manual_tagged",
        "batch.ris",
    )
    m2 = manual_chinese._record_to_paper(
        {"title": "基于神经网络的流体力学方法研究", "authors": "李四", "venue": "航空学报", "published": "2026", "doi": "", "abstract": "神经网络流体力学流场模拟。"},
        cfg,
        "manual_tagged",
        "batch.ris",
    )
    assert m1 is not None and m2 is not None and m1["id"] != m2["id"]

    monkeypatch.setattr(chinese_html, "parse_detail_page", lambda *a, **kw: {"authors": "张三", "venue": "力学学报", "published": "2025-05-01"})
    h1 = chinese_html.build_paper({}, "official_journal", "力学学报", "journal", {"title": "同名流体论文", "paper_url": "https://j1.cn/a?id=1"}, {"detail_delay": 0})
    monkeypatch.setattr(chinese_html, "parse_detail_page", lambda *a, **kw: {"authors": "王五", "venue": "航空学报", "published": "2026-06-01"})
    h2 = chinese_html.build_paper({}, "official_journal", "航空学报", "journal", {"title": "同名流体论文", "paper_url": "https://j2.cn/a?id=2"}, {"detail_delay": 0})
    assert h1 is not None and h2 is not None and h1["id"] != h2["id"]

    # P324: 手工导入处于工作区外部的文件时，import_origin 仅记录文件名，绝不泄漏本机绝对路径
    ext_ris = tmp_path / "private_local_export.ris"
    ext_ris.write_text(
        """TY  - JOUR
TI  - 物理信息神经网络流场预测方法
AU  - 张三
JO  - 力学学报
PY  - 2026/07/01
AB  - 利用物理信息神经网络进行计算流体力学流场预测。
ER  -
""",
        encoding="utf-8",
    )
    imported = manual_chinese.import_file(ext_ris, cfg)
    assert len(imported) == 1
    assert imported[0]["import_origin"] == "private_local_export.ris"
    assert str(tmp_path) not in imported[0]["import_origin"]
