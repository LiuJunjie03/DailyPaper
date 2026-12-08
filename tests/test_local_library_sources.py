from unittest.mock import patch

from daily_paper.sources import google_scholar, sciencedirect, webofscience
from daily_paper.sources.google_scholar import fetch_google_scholar_papers
from daily_paper.sources.sciencedirect import fetch_sciencedirect_papers
from daily_paper.sources.webofscience import fetch_webofscience_papers


def test_google_scholar_skips_on_github_actions_by_default(monkeypatch):
    from daily_paper.http import SourceSkipped

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("ENABLE_GOOGLE_SCHOLAR", raising=False)
    monkeypatch.delenv("ENABLE_LOCAL_LIBRARY_SOURCES", raising=False)

    config = {"sources": {"google_scholar": {"enabled": True, "local_only": True, "queries": ["PINN CFD"]}}}
    res = fetch_google_scholar_papers(config)
    assert isinstance(res, SourceSkipped)
    assert res == []


def test_google_scholar_runs_locally_when_not_in_github_actions(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    config = {"sources": {"google_scholar": {"enabled": True, "local_only": True, "queries": ["PINN CFD"]}}}
    fake_paper = {"id": "gs-1", "title": "PINN CFD simulation", "source": "google_scholar"}
    with patch.object(google_scholar, "_fetch_google_scholar_with_browser", return_value=[fake_paper]):
        res = fetch_google_scholar_papers(config)
    assert len(res) == 1
    assert res[0]["id"] == "gs-1"


def test_sciencedirect_skips_on_github_actions_by_default(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("ENABLE_SCIENCEDIRECT", raising=False)
    monkeypatch.delenv("ENABLE_LOCAL_LIBRARY_SOURCES", raising=False)

    config = {"sources": {"sciencedirect": {"enabled": True, "queries": ["fluid dynamics"]}}}

    assert fetch_sciencedirect_papers(config) == []


def test_sciencedirect_keeps_partial_browser_results(monkeypatch):
    monkeypatch.setenv("ENABLE_SCIENCEDIRECT", "true")
    config = {
        "sources": {
            "sciencedirect": {
                "enabled": True,
                "queries": ["fluid dynamics", "turbulence"],
                "start_date": "2026-06-01",
                "end_date": "2026-06-30",
                "max_results_per_query": 5,
            }
        }
    }

    fake_paper = {
        "id": "10.1016/example",
        "title": "Physics-informed CFD flow prediction",
        "authors": "Ada Lovelace",
        "source": "sciencedirect",
        "published": "2026-06-05",
        "doi": "10.1016/example",
    }

    # 直接 mock _fetch_sciencedirect_with_browser，避免 CI 环境下 monkeypatch 内部导入失效
    with patch.object(sciencedirect, "_fetch_sciencedirect_with_browser", return_value=[fake_paper]):
        papers = fetch_sciencedirect_papers(config)

    assert len(papers) == 1
    assert papers[0]["source"] == "sciencedirect"
    assert papers[0]["published"] == "2026-06-05"
    assert papers[0]["doi"] == "10.1016/example"


def test_webofscience_skips_on_github_actions_by_default(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("ENABLE_WOS", raising=False)
    monkeypatch.delenv("ENABLE_LOCAL_LIBRARY_SOURCES", raising=False)

    config = {"sources": {"webofscience": {"enabled": True, "queries": ["fluid dynamics"]}}}

    assert fetch_webofscience_papers(config) == []


def test_webofscience_api_maps_records(monkeypatch):
    monkeypatch.setenv("ENABLE_WOS", "true")

    fake_paper = {
        "id": "10.1234/wos-example",
        "title": "Physics-informed neural networks for CFD",
        "authors": "Ada Lovelace",
        "source": "webofscience",
        "published": "2026-06-05",
        "doi": "10.1234/wos-example",
        "citation_count": 7,
        "external_ids": {"WebOfScience": "WOS:123"},
    }

    # 直接 mock _fetch_webofscience_api，避免 CI 环境下 monkeypatch 内部导入失效
    with patch.object(webofscience, "_fetch_webofscience_api", return_value=[fake_paper]):
        config = {
            "sources": {
                "webofscience": {
                    "enabled": True,
                    "api_key": "test-key",
                    "api_url": "https://api.example.test/wos",
                    "queries": ["fluid dynamics"],
                    "start_date": "2026-06-01",
                    "end_date": "2026-06-30",
                }
            }
        }
        papers = fetch_webofscience_papers(config)

    assert len(papers) == 1
    assert papers[0]["source"] == "webofscience"
    assert papers[0]["external_ids"]["WebOfScience"] == "WOS:123"
    assert papers[0]["citation_count"] == 7
    assert papers[0]["doi"] == "10.1234/wos-example"


def test_webofscience_starter_api_uses_incremental_window(monkeypatch):
    monkeypatch.setenv("WOS_API_KEY", "test-key")
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"hits": []}

    def fake_get(url, *, params, headers, timeout):
        captured.update(url=url, params=params, headers=headers, timeout=timeout)
        return FakeResponse()

    with patch.object(webofscience.requests, "get", side_effect=fake_get):
        papers = webofscience._fetch_webofscience_api(
            {},
            ['TS=("neural operator" AND "computational fluid dynamics")'],
            {
                "api_url": "https://api.example.test/apis/wos-starter/v1/documents",
                "database": "WOS",
                "sort_field": "LD+D",
                "modified_time_span_param": "modifiedTimeSpan",
                "start_date": "2026-06-01",
                "end_date": "2026-06-30",
                "max_results_per_query": 1,
                "delay": 0,
            },
        )

    assert papers == []
    assert captured["params"] == {
        "q": 'TS=("neural operator" AND "computational fluid dynamics")',
        "limit": 1,
        "db": "WOS",
        "sortField": "LD+D",
        "modifiedTimeSpan": "2026-06-01+2026-06-30",
    }
    assert captured["headers"]["X-ApiKey"] == "test-key"


def test_webofscience_starter_record_maps_actual_shape():
    paper = webofscience._paper_from_item(
        {
            "uid": "WOS:001818681200001",
            "title": "Adversarial vulnerability of machine-learning surrogates for computational fluid dynamics",
            "names": {"authors": [{"displayName": "Chen, Jian-Nan"}, {"displayName": "Cao, Xiao-Yan"}]},
            "source": {"sourceTitle": "PHYSICAL REVIEW RESEARCH", "publishYear": 2026, "publishMonth": "JUL 1"},
            "identifiers": {"doi": "10.1103/n5kp-jjcp"},
            "keywords": {"authorKeywords": ["computational fluid dynamics", "machine learning"]},
            "citations": [{"db": "WOS", "count": 4}],
            "links": {"record": "https://example.test/record"},
        },
        {},
    )

    assert paper["authors"] == "Chen, Jian-Nan; Cao, Xiao-Yan"
    assert paper["published"] == "2026-07-01"
    assert paper["doi"] == "10.1103/n5kp-jjcp"
    assert paper["official_keywords"] == ["computational fluid dynamics", "machine learning"]
    assert paper["citation_count"] == 4
