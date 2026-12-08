"""Unit tests for Flagship-ISSN channel, OpenReview API v2 source, and Official Chinese Journals hardening."""

from unittest.mock import patch

import yaml

from daily_paper import merge
from daily_paper.sources import chinese_html, journal_sites, openalex_fetcher, openreview_fetcher


def _load_cfg():
    with open("config.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_openalex_flagship_issn_pass_and_issn_only_mode(monkeypatch):
    from daily_paper.http import reset_openalex_rate_limit_state

    reset_openalex_rate_limit_state()
    cfg = _load_cfg()
    cfg["sources"]["openalex"]["issn_only_mode"] = True
    cfg["sources"]["openalex"]["start_date"] = "2026-05-01"
    cfg["sources"]["openalex"]["end_date"] = "2026-05-31"
    cfg["sources"]["openalex"]["flagship_issn_max_pages"] = 1
    cfg["sources"]["openalex"]["chinese_issn_max_pages"] = 1

    calls = []

    def fake_request_json(url, params=None, **kwargs):
        calls.append(params.get("filter", ""))
        if "0021-9991" in params.get("filter", ""):
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W1001",
                        "doi": "https://doi.org/10.1016/j.jcp.2026.199999",
                        "title": "Fourier neural operator for compressible Navier-Stokes turbulence simulation",
                        "publication_date": "2026-05-15",
                        "type": "article",
                        "authorships": [{"author": {"display_name": "Alice Wang"}}],
                        "primary_location": {"source": {"display_name": "Journal of Computational Physics"}},
                        "abstract_inverted_index": {
                            "Fourier": [0],
                            "neural": [1],
                            "operator": [2],
                            "for": [3],
                            "compressible": [4],
                            "Navier-Stokes": [5],
                            "turbulence": [6],
                            "CFD": [7],
                        },
                        "cited_by_count": 3,
                    },
                    {
                        "id": "https://openalex.org/W1002",
                        "doi": "https://doi.org/10.1016/j.jcp.2026.199998",
                        "title": "Quantum lattice gauge Monte Carlo in high energy physics",
                        "publication_date": "2026-05-15",
                        "type": "article",
                        "authorships": [{"author": {"display_name": "Bob Smith"}}],
                        "primary_location": {"source": {"display_name": "Journal of Computational Physics"}},
                        "abstract_inverted_index": {"Quantum": [0], "Monte": [1], "Carlo": [2]},
                        "cited_by_count": 1,
                    },
                ]
            }
        return {"results": []}

    monkeypatch.setattr(openalex_fetcher, "request_json", fake_request_json)
    papers = openalex_fetcher.fetch_openalex_papers(cfg)
    rep = openalex_fetcher.get_last_openalex_report()
    channels = [p["channel"] for p in rep["passes"]]
    # In issn_only_mode, only Flagship-ISSN and CN-ISSN run (no global-search / CN-journal / ZH-journal)
    assert channels == ["Flagship-ISSN", "CN-ISSN"]
    assert len(papers) == 1
    assert papers[0]["doi"] == "10.1016/j.jcp.2026.199999"
    assert "流体力学 / 智能CFD" in papers[0]["tags"]


def test_openreview_parses_v2_notes_filters_non_fluid_and_merges_with_formal_journal(monkeypatch):
    cfg = _load_cfg()
    cfg["sources"]["openreview"]["queries"] = ["neural operator fluid"]
    cfg["sources"]["openreview"]["start_date"] = "2026-01-01"
    cfg["sources"]["openreview"]["end_date"] = "2026-12-31"
    cfg["sources"]["openreview"]["delay"] = 0.0

    fake_payload = {
        "count": 4,
        "notes": [
            # 1. Valid ICML 2026 submission with relative PDF link
            {
                "id": "T3zBDurA4R",
                "forum": "T3zBDurA4R",
                "cdate": 1775000000000,  # 2026-03-31
                "content": {
                    "title": {"value": "MNO: Multiscale Neural Operator for 3D Computational Fluid Dynamics"},
                    "authors": {"value": ["Alice Zhang", "Bob Li"]},
                    "venue": {"value": "Submitted to ICML 2026"},
                    "venueid": {"value": "ICML.cc/2026/Conference/Submission"},
                    "pdf": {"value": "/pdf/2eb18110fa6b2e244a1b92bfc91d196fc0da6c58.pdf"},
                    "abstract": {"value": "We propose a multiscale neural operator for 3D Navier-Stokes turbulent flow simulation in CFD."},
                    "keywords": {"value": ["neural operator", "CFD"]},
                },
            },
            # 2. Withdrawn submission -> must be skipped
            {
                "id": "Withdrawn1",
                "forum": "Withdrawn1",
                "cdate": 1775000000000,
                "content": {
                    "title": {"value": "Withdrawn neural operator for fluid dynamics"},
                    "authors": {"value": ["Alice Zhang"]},
                    "venue": {"value": "ICLR 2026 Conference Withdrawn Submission"},
                    "abstract": {"value": "Neural operator for CFD turbulent flow."},
                },
            },
            # 3. Pure image generative flow matching -> must be rejected by intelligent CFD gate
            {
                "id": "ImageFM1",
                "forum": "ImageFM1",
                "cdate": 1775000000000,
                "content": {
                    "title": {"value": "Rectified Flow Matching for Text-to-Image Generation"},
                    "authors": {"value": ["Charlie Kim"]},
                    "venue": {"value": "ICLR 2026"},
                    "abstract": {"value": "We train a diffusion transformer with flow matching on LAION-5B images."},
                },
            },
            # 4. Old NeurIPS 2022 paper imported into OpenReview Archive in 2026 without pdate -> clamped to 2022 and skipped
            {
                "id": "Old2022",
                "forum": "Old2022",
                "cdate": 1775000000000,
                "pdate": None,
                "content": {
                    "title": {"value": "Physics-informed neural operator for turbulent channel flow"},
                    "authors": {"value": ["Dave Chen"]},
                    "venue": {"value": "NeurIPS 2022"},
                    "abstract": {"value": "Physics-informed neural operator for Navier-Stokes CFD."},
                },
            },
        ],
    }

    monkeypatch.setattr(openreview_fetcher, "request_json", lambda *a, **kw: fake_payload)
    papers = openreview_fetcher.fetch_openreview_papers(cfg)
    assert len(papers) == 1
    p = papers[0]
    assert p["id"] == "or-T3zBDurA4R"
    assert p["source"] == "openreview"
    assert p["pdf_url"] == "https://openreview.net/pdf/2eb18110fa6b2e244a1b92bfc91d196fc0da6c58.pdf"
    assert p["is_preprint"] is True
    assert "流体力学 / 智能CFD" in p["tags"]

    # Verify seamless upgrade when formal journal version with DOI later arrives
    formal = {
        "id": "10.1016/j.jcp.2026.555555",
        "doi": "10.1016/j.jcp.2026.555555",
        "title": p["title"],
        "authors": "Alice Zhang; Bob Li",
        "published": "2026-09-10",
        "venue": "Journal of Computational Physics",
        "is_preprint": False,
        "source": "crossref",
    }
    merged = merge.merge_paper_list([p, formal])
    assert len(merged) == 1
    assert merged[0]["doi"] == "10.1016/j.jcp.2026.555555"
    assert "or-T3zBDurA4R" in merged[0].get("previous_ids", [])
    assert merged[0]["pdf_url"] == "https://openreview.net/pdf/2eb18110fa6b2e244a1b92bfc91d196fc0da6c58.pdf"


def test_official_chinese_journal_waf_guard_and_relative_pdf_url(monkeypatch):
    waf_html = "<html><head><title>安全验证</title></head><body>请滑动完成验证</body></html>"
    monkeypatch.setattr(chinese_html, "request_html", lambda *a, **kw: waf_html)
    res = chinese_html.parse_detail_page("https://lxxb.cstam.org.cn/article/doi/10.6052/test")
    assert res == {"_waf_blocked": True}

    good_html = """
    <html><head>
      <meta name="citation_title" content="基于物理信息神经网络的可压缩湍流流场重构方法" />
      <meta name="citation_author" content="张三" />
      <meta name="citation_abstract" content="针对高超声速可压缩湍流计算流体力学流场重构问题，提出物理信息神经网络代理模型。" />
      <meta name="citation_publication_date" content="2026-11-20" />
      <meta name="citation_journal_title" content="空气动力学学报" />
      <meta name="citation_doi" content="10.7638/kqdlxxb-2026.0101" />
      <meta name="citation_pdf_url" content="/cn/article/pdf/preview/10.7638/kqdlxxb-2026.0101.pdf" />
    </head></html>
    """
    monkeypatch.setattr(chinese_html, "request_html", lambda *a, **kw: good_html)
    detail = chinese_html.parse_detail_page("https://kqdlxxb.xml-journal.net/cn/article/doi/10.7638/kqdlxxb-2026.0101")
    assert detail["pdf_url"] == "https://kqdlxxb.xml-journal.net/cn/article/pdf/preview/10.7638/kqdlxxb-2026.0101.pdf"
    assert journal_sites._toc_title_potentially_relevant("基于物理信息神经网络的可压缩湍流流场重构方法") is True
    assert journal_sites._toc_title_potentially_relevant("马氏体重定向机制对NiTi合金热膨胀性能调控") is False
