"""Tests for Chinese core journal channels in OpenAlex and Crossref fetchers."""

from daily_paper.normalizer import IMPACT_FACTOR_TABLE, VENUE_TIERS, get_impact_factor, venue_key
from daily_paper.sources import crossref_fetcher, openalex_fetcher


def test_openalex_runs_chinese_issn_country_and_language_passes(monkeypatch):
    calls = []

    def fake_request_json(_url, params=None, timeout=20):
        calls.append(dict(params or {}))
        flt = (params or {}).get("filter", "")
        if "primary_location.source.issn:" in flt:
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W1",
                        "doi": "https://doi.org/10.7638/kqdlxxb-2026-001",
                        "title": "Flow field prediction based on neural network",
                        "publication_date": "2026-09-01",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Kongqi donglixue xuebao"}},
                        "authorships": [{"author": {"display_name": "Zhang San"}}],
                    }
                ]
            }
        if "country_code:CN" in flt:
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W1",
                        "doi": "https://doi.org/10.7638/kqdlxxb-2026-001",
                        "title": "Flow field prediction based on neural network",
                        "publication_date": "2026-09-01",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Kongqi donglixue xuebao"}},
                        "authorships": [],
                    },
                    {
                        "id": "https://openalex.org/W2",
                        "doi": "https://doi.org/10.1007/ams-2026-002",
                        "title": "Physics-informed neural network for turbulent flow",
                        "publication_date": "2026-09-10",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Acta Mechanica Sinica"}},
                        "authorships": [],
                    },
                ]
            }
        if "language:zh" in flt:
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W3",
                        "doi": "https://doi.org/10.7498/aps-2026-003",
                        "title": "基于物理信息神经网络的流场重构",
                        "publication_date": "2026-09-15",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Acta Physica Sinica"}},
                        "authorships": [],
                    }
                ]
            }
        return {"results": []}

    monkeypatch.setattr(openalex_fetcher, "request_json", fake_request_json)
    monkeypatch.setattr(openalex_fetcher.time, "sleep", lambda _s: None)

    config = {
        "sources": {
            "openalex": {
                "enabled": True,
                "queries": ["global fluid"],
                "start_date": "2026-09-01",
                "end_date": "2026-09-30",
                "chinese_journal_issns": ["0258-1825", "1000-3290"],
                "chinese_journal_queries": ["fluid neural"],
                "chinese_country_queries": ['"physics-informed" "flow"'],
                "chinese_language_queries": ['"流场" "神经网络"'],
                "chinese_max_results_per_query": 10,
                "chinese_max_pages_per_query": 1,
            }
        }
    }

    papers = openalex_fetcher.fetch_openalex_papers(config)

    assert [p["doi"] for p in papers] == [
        "10.7638/kqdlxxb-2026-001",
        "10.1007/ams-2026-002",
        "10.7498/aps-2026-003",
    ]
    assert len(calls) == 4
    assert calls[0]["sort"] == "cited_by_count:desc"
    assert "sort" not in calls[1]
    assert "primary_location.source.issn:0258-1825|1000-3290" in calls[1]["filter"]
    assert "primary_location.source.country_code:CN" in calls[2]["filter"]
    assert "language:zh" in calls[3]["filter"]


def test_crossref_runs_chinese_issn_pass_and_deduplicates(monkeypatch):
    calls = []

    def fake_request_json(_url, params=None, timeout=20):
        calls.append(dict(params or {}))
        flt = (params or {}).get("filter", "")
        if "issn:1000-3290" in flt:
            return {
                "message": {
                    "items": [
                        {
                            "DOI": "10.7498/aps.75.20260001",
                            "title": ["Parameterized physics-informed neural-network modeling for flow"],
                            "published-online": {"date-parts": [[2026, 9, 4]]},
                            "container-title": ["Acta Physica Sinica"],
                            "author": [],
                            "type": "journal-article",
                        }
                    ]
                }
            }
        return {"message": {"items": []}}

    monkeypatch.setattr(crossref_fetcher, "request_json", fake_request_json)
    monkeypatch.setattr(crossref_fetcher.time, "sleep", lambda _s: None)

    config = {
        "sources": {
            "crossref": {
                "enabled": True,
                "queries": ["global cfd"],
                "start_date": "2026-09-01",
                "end_date": "2026-09-30",
                "chinese_journal_issns": ["1000-3290", "0577-6686"],
                "chinese_journal_queries": ["physics-informed neural network flow"],
                "chinese_max_results_per_query": 10,
                "chinese_max_pages_per_query": 1,
            }
        }
    }

    papers = crossref_fetcher.fetch_crossref_papers(config)

    assert [p["doi"] for p in papers] == ["10.7498/aps.75.20260001"]
    assert len(calls) == 2
    assert "issn:1000-3290,issn:0577-6686" in calls[1]["filter"]
    assert "from-pub-date:2026-09-01,until-pub-date:2026-09-30" in calls[1]["filter"]


def test_pinyin_chinese_journal_alias_resolves_zh_tier_and_if():
    assert venue_key("Kongqi donglixue xuebao") == "空气动力学学报"
    assert VENUE_TIERS[venue_key("Kongqi donglixue xuebao")] == "zh"
    assert get_impact_factor({"conference": "Kongqi donglixue xuebao"}, IMPACT_FACTOR_TABLE) == 1.566
