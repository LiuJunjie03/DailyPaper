"""回归测试：2026-12-10 审查报告第一批核心修复（问题 #1、#2、#3、#7、#13、#19）。"""

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import archive_guard
import fetch_papers
from daily_paper import classify, enrich
from daily_paper.normalizer import normalize_dates
from daily_paper.storage import is_month_file, load_monthly_data, write_json_if_changed


# ═══════════════════════════════════════════════════════════
#  1. 出版页假摘要拦截 + 出站安全边界 (#1, #7)
# ═══════════════════════════════════════════════════════════

def test_outbound_url_validation_blocks_ssrf_and_redirects(monkeypatch):
    for bad_url in [
        "ftp://example.com/paper",
        "http://localhost:8080/paper",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.8/internal",
        "http://198.18.0.10/literal-fake-ip",
        "http://intranet.local/article",
        "http://singlelabel/article",
    ]:
        with pytest.raises(ValueError):
            enrich._validate_outbound_public_url(bad_url)

    # 公网域名重定向到内网回环地址时必须在跳转前阻断
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, type=0: [(2, 1, 0, "", ("93.184.216.34", port))]
        if host == "public.example.org"
        else [(2, 1, 0, "", ("127.0.0.1", port))],
    )

    class _FakeResp:
        def __init__(self, status_code, headers=None, body=b""):
            self.status_code = status_code
            self.headers = headers or {}
            self._body = body
            self.encoding = "utf-8"
            self.apparent_encoding = "utf-8"

        def iter_content(self, chunk_size=16384):
            yield self._body

        def close(self):
            pass

    calls = []

    def _fake_get(url, **kwargs):
        calls.append(url)
        return _FakeResp(302, headers={"Location": "http://127.0.0.1:9000/secret"})

    monkeypatch.setattr(enrich.requests, "get", _fake_get)
    with pytest.raises(ValueError, match="non-public IP|loopback|disallowed"):
        enrich._safe_fetch_publisher_html("https://public.example.org/doi/10.1000/x")
    assert calls == ["https://public.example.org/doi/10.1000/x"]


def test_publisher_enrichment_rejects_platform_boilerplate_and_verifies_identity(monkeypatch):
    # 1) SciEngine SPA 壳页面：只有通用平台 description，无匹配的论文标题/DOI → 必须拒绝
    sciengine_shell = """
    <html><head>
      <meta name="description" content="中国科技期刊国际传播和知识服务平台是一个以科技类学术期刊为主要传播经营对象的国际化数字出版传播和知识服务平台。平台借助中国科技出版传媒股份有限公司出版的丰富、优质、专业的学术期刊内容，经过整合服务全球学者。">
    </head><body></body></html>
    """
    monkeypatch.setattr(enrich, "_safe_fetch_publisher_html", lambda _url: sciengine_shell)
    p_cn = {
        "id": "10.3724/j.1007-6336.2025-0133",
        "doi": "10.3724/j.1007-6336.2025-0133",
        "title": "Application and prospects of machine learning in computational fluid dynamics",
        "authors": "Zhang San",
        "paper_url": "https://doi.org/10.3724/j.1007-6336.2025-0133",
    }
    assert enrich._enrich_from_publisher(p_cn) == {}

    # 2) 剑桥图书 Preface / 章节页带全书通用 og:description，标题不匹配章节 → 必须拒绝
    book_html = """
    <html><head>
      <meta name="citation_doi" content="10.1017/9781009275453.001">
      <meta property="og:title" content="Numerical Methods in Heat Transfer and Fluid Flow">
      <meta property="og:description" content="Dispersed multiphase flows are at the heart of many geophysical, environmental, industrial, and energy applications across modern engineering.">
    </head><body></body></html>
    """
    monkeypatch.setattr(enrich, "_safe_fetch_publisher_html", lambda _url: book_html)
    p_chap = {
        "id": "10.1017/9781009275453.001",
        "doi": "10.1017/9781009275453.001",
        "title": "Preface",
        "authors": "S. Author",
        "paper_url": "https://doi.org/10.1017/9781009275453.001",
    }
    assert enrich._enrich_from_publisher(p_chap) == {}

    # 3) 正规论文页面：DOI 与标题吻合且具备真实学术摘要 → 正常采纳
    valid_article_html = """
    <html><head>
      <meta name="citation_doi" content="10.1016/j.jcp.2026.113999">
      <meta name="citation_title" content="Solver-in-the-loop neural flux correction for two-phase compressible flows">
      <meta name="dc.description" content="We present a solver-in-the-loop neural flux correction framework for compressible two-phase Navier-Stokes simulations that preserves conservation and reduces interface smearing across shock-bubble interactions.">
    </head><body></body></html>
    """
    monkeypatch.setattr(enrich, "_safe_fetch_publisher_html", lambda _url: valid_article_html)
    p_valid = {
        "id": "10.1016/j.jcp.2026.113999",
        "doi": "10.1016/j.jcp.2026.113999",
        "title": "Solver-in-the-loop neural flux correction for two-phase compressible flows",
        "authors": "L. Researcher",
        "paper_url": "https://doi.org/10.1016/j.jcp.2026.113999",
    }
    patch = enrich._enrich_from_publisher(p_valid)
    assert patch.get("abstract_status") == "enriched"
    assert "solver-in-the-loop neural flux correction" in patch.get("abstract", "").lower()


# ═══════════════════════════════════════════════════════════
#  2. 采集层与发布守卫合并规则一致性 (#2)
# ═══════════════════════════════════════════════════════════

def test_archive_guard_preserves_distinct_records_sharing_arxiv_id_in_all_orders(tmp_path):
    preprint_2022 = {
        "id": "2209.10880v2",
        "arxiv_id": "2209.10880",
        "doi": "",
        "title": "Unified Mechanical Erosion Model for Multi-phase Mass Flows",
        "authors": "S. Shetty, A.ita",
        "published": "2022-09-22",
        "source": "arxiv",
        "publication_type": "preprint",
        "is_preprint": True,
    }
    formal_2025 = {
        "id": "10.1016/j.ijmultiphaseflow.2025.105328",
        "arxiv_id": "2209.10880",
        "doi": "10.1016/j.ijmultiphaseflow.2025.105328",
        "title": "A comprehensive, unified mechanical erosion model for multi-phase flows",
        "authors": "S. Shetty, A. Author",
        "published": "2025-10-01",
        "source": "crossref",
        "venue": "International Journal of Multiphase Flow",
        "publication_type": "journal",
        "is_preprint": False,
    }

    # 正向、逆向增量回放都必须保留 2 条，不能吞成 1 条
    for idx, (initial, target) in enumerate([
        ([preprint_2022], [preprint_2022, formal_2025]),
        ([formal_2025], [formal_2025, preprint_2022]),
    ]):
        tdir = tmp_path / f"case_{idx}"
        tdir.mkdir()
        for rec in initial:
            ym = rec["published"][:7]
            (tdir / f"{ym}.json").write_text(json.dumps([rec], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        delta = archive_guard.extract_delta_from_papers(initial, target)
        total, added, _updated, _files = archive_guard.apply_delta_bundle(delta, tdir)
        assert total == 2
        assert added == 1
        loaded = load_monthly_data(str(tdir))
        all_ids = {p["id"] for rows in loaded.values() for p in rows}
        assert all_ids == {"2209.10880v2", "10.1016/j.ijmultiphaseflow.2025.105328"}


# ═══════════════════════════════════════════════════════════
#  3. 未知/不完整日期落盘与原子替换 (#3, #19)
# ═══════════════════════════════════════════════════════════

def test_unknown_and_partial_dates_persist_exactly_once_without_silent_loss(monkeypatch, tmp_path):
    samples = [
        {
            "id": "10.1000/unknown-date",
            "doi": "10.1000/unknown-date",
            "title": "Turbulent multiphase flow simulation with neural operators",
            "authors": "A. Flow",
            "abstract": "Turbulent multiphase flow simulation with neural operators in computational fluid dynamics.",
            "published": "unknown",
            "source": "semantic_scholar",
            "tags": ["流体力学"],
        },
        {
            "id": "10.1000/year-only",
            "doi": "10.1000/year-only",
            "title": "Compressible Navier-Stokes solver acceleration via deep learning",
            "authors": "B. Flow",
            "abstract": "Compressible Navier-Stokes solver acceleration via deep learning for aerodynamics.",
            "published": "2026",
            "source": "openalex",
            "tags": ["流体力学"],
        },
        {
            "id": "10.1000/month-only",
            "doi": "10.1000/month-only",
            "title": "Large eddy simulation of boundary layer turbulence",
            "authors": "C. Flow",
            "abstract": "Large eddy simulation of boundary layer turbulence in fluid mechanics.",
            "published": "2026-12",
            "source": "crossref",
            "tags": ["流体力学"],
        },
        {
            "id": "10.1000/full-date",
            "doi": "10.1000/full-date",
            "title": "Volume of fluid boiling heat transfer simulation",
            "authors": "D. Flow",
            "abstract": "Volume of fluid boiling heat transfer simulation for rising bubble dynamics.",
            "published": "2026-12-08",
            "source": "crossref",
            "tags": ["流体力学"],
        },
    ]

    normalize_dates(samples)
    assert samples[0]["published"] == "unknown"  # 绝不能变成 "unknown-01"
    assert samples[2]["published"] == "2026-12-01"

    fetcher = fetch_papers.PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["pdf_enrich"] = {"enabled": False}
    fetcher._dispatch_sources = lambda: [dict(s, published=orig) for s, orig in zip(samples, ["unknown", "2026", "2026-12", "2026-12-08"])]
    fetcher._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", lambda *_a, **_kw: {})

    fetcher.save_papers()

    assert fetcher._last_run_stats["new_in_this_run"] == 4
    loaded = load_monthly_data(str(tmp_path))
    persisted_ids = [p["id"] for rows in loaded.values() for p in rows]
    assert sorted(persisted_ids) == sorted(s["id"] for s in samples)
    assert "unknown" in loaded and len(loaded["unknown"]) == 1
    assert loaded["unknown"][0]["published"] == "unknown"
    assert not list(tmp_path.glob("*.tmp"))
    for jf in tmp_path.glob("*.json"):
        if jf.name not in ("index.json", "latest_run.json", "classification_report.json", "pipeline_health.json"):
            assert is_month_file(jf.name)


# ═══════════════════════════════════════════════════════════
#  4. 跨学科术语共现门禁：拒绝医学/固体/存储器件，保留真实多相流 (#13)
# ═══════════════════════════════════════════════════════════

def test_cross_disciplinary_interface_terms_reject_non_fluid_and_keep_multiphase_cfd():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))

    negatives = [
        {
            "title": "Phase-field modeling of brittle fracture and crack propagation in elastic solids",
            "abstract": "A variational phase field formulation is developed for quasi-static brittle fracture in heterogeneous rock.",
        },
        {
            "title": "Sub-nanosecond switching in chalcogenide phase-change memory devices",
            "abstract": "Amorphous-to-crystalline phase change in Ge2Sb2Te5 enables high-density non-volatile memory arrays.",
        },
        {
            "title": "3D brain tumor segmentation in MRI scans using a variational level set method",
            "abstract": "An active contour level set framework improves medical image segmentation accuracy on glioma datasets.",
        },
    ]
    for neg in negatives:
        tags = classify.classify_paper(neg, cfg)
        neg["tags"] = tags
        assert tags == [], f"Expected non-fluid paper to get no tags, got {tags} for {neg['title']}"
        assert not classify.is_relevant_paper(neg), f"Expected irrelevant for {neg['title']}"

    positives = [
        {
            "title": "Sharp-interface level set method for incompressible two-phase flow with surface tension",
            "abstract": "Parasitic currents around a rising droplet are reduced by curvature correction in Navier-Stokes solvers.",
        },
        {
            "title": "Physics-informed neural network for film boiling heat transfer and bubble dynamics",
            "abstract": "A cusp-capturing PINN predicts vapor-liquid interface evolution during pool boiling.",
        },
        {
            "title": "Phase field simulation of droplet coalescence in convective liquid-vapor flows",
            "abstract": "Cahn-Hilliard Navier-Stokes equations are solved on adaptive meshes.",
        },
    ]
    for pos in positives:
        tags = classify.classify_paper(pos, cfg)
        pos["tags"] = tags
        assert "流体力学" in tags, f"Expected fluid tag for {pos['title']}, got {tags}"
        assert classify.is_relevant_paper(pos)
