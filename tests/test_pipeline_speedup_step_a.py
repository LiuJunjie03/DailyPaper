"""Step A pipeline speedup tests: unified S2 client, bulk Boolean search, batch_size=500, deadlines, and 3-column exclusivity."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from requests import Response
import yaml

from daily_paper import enrich, http
from daily_paper.sources import _citation_batch, crossref_fetcher, semantic_scholar
from scripts.fetch_papers import PaperFetcher


def _resp(url: str, status: int, payload: dict | list | bytes, headers: dict | None = None) -> Response:
    r = Response()
    r.url = url
    r.status_code = status
    if isinstance(payload, bytes):
        r._content = payload
    else:
        r._content = json.dumps(payload).encode("utf-8")
    if headers:
        r.headers.update(headers)
    return r


@pytest.fixture(autouse=True)
def _reset_http_breakers():
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()
    enrich._CASCADE_JSON_CACHE.clear()
    yield
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()
    enrich._CASCADE_JSON_CACHE.clear()


def test_config_s2_bulk_queries_have_no_hyphenated_words_and_explicit_fields():
    cfg_path = Path(__file__).resolve().parent.parent / "config.yaml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    s2_cfg = cfg["sources"]["semantic_scholar"]
    assert s2_cfg["mode"] == "bulk"
    bulk_queries = s2_cfg.get("bulk_queries") or []
    assert len(bulk_queries) >= 8
    for q in bulk_queries:
        assert "-" not in q, f"Hyphen in S2 bulk_query breaks S2 Lucene tokenization: {q!r}"

    for required_field in ("abstract", "externalIds", "publicationDate", "venue", "openAccessPdf"):
        assert required_field in semantic_scholar.S2_FIELDS.split(",")


def test_citation_batch_defaults_to_500_per_request(monkeypatch):
    calls = []
    monkeypatch.setattr(_citation_batch.time, "sleep", lambda _s: None)

    def fake_post(url, params=None, json=None, headers=None, timeout=30):
        ids = (json or {}).get("ids") or []
        calls.append((url, len(ids), dict(headers or {})))
        return _resp(url, 200, [{"citationCount": idx, "externalIds": {"ArXiv": aid.split(":", 1)[1]}}
                                for idx, aid in enumerate(ids)])

    monkeypatch.setattr(_citation_batch.requests, "post", fake_post)
    papers = [{"id": f"2612.{i:05d}", "arxiv_id": f"2612.{i:05d}"} for i in range(450)]
    res = _citation_batch.batch_get_citation_counts(papers, ss_api_key="  s2-test-key  ")

    # 450 papers fit into a SINGLE batch of 500 (instead of 23 batches of 20)
    assert len(calls) == 1
    assert calls[0][1] == 450
    assert calls[0][2].get("x-api-key") == "s2-test-key"
    assert len(res) == 450
    assert res["2612.00010"] == 10


def test_s2_bulk_search_token_pagination_and_zero_hit_warning(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    observed = []

    def fake_get(url, params=None, headers=None, timeout=25):
        p = dict(params or {})
        observed.append((url, p, dict(headers or {})))
        if p.get("query") == "empty query":
            return _resp(url, 200, {"total": 0, "data": []})
        if not p.get("token"):
            return _resp(
                url,
                200,
                {
                    "total": 2,
                    "token": "next-page-tok",
                    "data": [
                        {
                            "paperId": "s2-1",
                            "title": "Physics informed neural network for turbulent flow",
                            "abstract": "A complete abstract on physics informed neural network for turbulent flow simulation.",
                            "publicationDate": "2026-11-20",
                            "venue": "Journal of Fluid Mechanics",
                            "externalIds": {"DOI": "10.1017/jfm.2026.1"},
                            "openAccessPdf": {"url": "https://example.org/p1.pdf"},
                            "authors": [{"name": "Alice"}],
                            "citationCount": 3,
                        }
                    ],
                },
            )
        return _resp(
            url,
            200,
            {
                "total": 2,
                "data": [
                    {
                        "paperId": "s2-2",
                        "title": "Neural operator for CFD flow field prediction",
                        "publicationDate": "2026-11-22",
                        "externalIds": {"ArXiv": "2611.12345"},
                        "authors": [{"name": "Bob"}],
                    }
                ],
            },
        )

    monkeypatch.setattr(semantic_scholar.requests, "get", fake_get)

    fetcher = PaperFetcher()
    fetcher.ss_api_key = "s2-valid-key"
    fetcher.config["sources"] = {
        "semantic_scholar": {
            "enabled": True,
            "mode": "bulk",
            "rotation_offset": 0,
            "bulk_queries": ['("physics informed" | PINN) + (fluid | turbulence)', "empty query"],
            "start_date": "2026-11-07",
            "end_date": "2026-12-07",
            "max_pages_per_query": 2,
        }
    }

    papers = fetcher._dispatch_sources()
    assert len(papers) == 2
    assert all("/paper/search/bulk" in u for u, _, _ in observed)
    assert observed[0][1]["publicationDateOrYear"] == "2026-11-07:2026-12-07"
    assert observed[1][1]["token"] == "next-page-tok"
    assert all(h.get("x-api-key") == "s2-valid-key" for _, _, h in observed)

    out = capsys.readouterr().out
    assert "Semantic Scholar Bulk Query Zero Hits" in out


def test_s2_403_trips_breaker_immediately_without_keyless_fallback_and_skips_enrich(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "  bad-s2-key\n")
    sleeps = []
    monkeypatch.setattr(http.time, "sleep", lambda s: sleeps.append(s))
    calls = []

    def fake_get(url, params=None, headers=None, timeout=25):
        calls.append((url, dict(headers or {})))
        return _resp(url, 403, {"message": "Forbidden"})

    monkeypatch.setattr(semantic_scholar.requests, "get", fake_get)
    monkeypatch.setattr(http.requests, "get", fake_get)

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {
        "semantic_scholar": {
            "enabled": True,
            "mode": "bulk",
            "bulk_queries": ["q1", "q2", "q3"],
        },
        "openalex": {"enabled": True, "queries": []},
    }
    monkeypatch.setattr(fetcher, "fetch_openalex_papers", lambda: [{"id": "oa-1", "title": "CFD flow simulation"}])

    fetcher._dispatch_sources()
    # Strictly 1 call, 0 retries, 0 fallback without x-api-key
    assert len(calls) == 1
    assert calls[0][1].get("x-api-key") == "bad-s2-key"
    assert sleeps == []
    assert http.get_s2_rate_limit_summary()["auth_failed"] is True
    assert "SEMANTIC_SCHOLAR_API_KEY 无效或被拒绝" in capsys.readouterr().out

    # Enrich and citation batch also immediately skip S2 without making network calls
    assert enrich._enrich_from_semantic_scholar({"title": "CFD flow simulation", "doi": "10.1000/x"}) == {}
    assert _citation_batch.batch_get_citation_counts([{"id": "2612.00001", "arxiv_id": "2612.00001"}]) == {"2612.00001": None}
    assert len(calls) == 1


def test_enrich_s2_sends_api_key_and_trips_after_consecutive_429(monkeypatch):
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "s2-enrich-key")
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    calls = []

    def fake_get(url, params=None, headers=None, timeout=25):
        calls.append((url, dict(headers or {})))
        return _resp(url, 429, {"message": "Too Many Requests"}, headers={"Retry-After": "1"})

    monkeypatch.setattr(http.requests, "get", fake_get)

    # 3 consecutive 429-exhausted calls (each 1 initial + 1 retry = 2 HTTP calls -> 6 calls total) trip breaker
    for i in range(6):
        enrich._enrich_from_semantic_scholar({"title": f"Turbulent CFD flow {i}", "doi": f"10.1000/d{i}"})

    assert http.is_s2_rate_limited() is True
    assert all(h.get("x-api-key") == "s2-enrich-key" for _, h in calls)
    count_at_trip = len(calls)
    assert count_at_trip == 6

    # Subsequent papers make ZERO S2 HTTP requests
    for i in range(10, 20):
        enrich._enrich_from_semantic_scholar({"title": f"Turbulent CFD flow {i}", "doi": f"10.1000/d{i}"})
    assert len(calls) == count_at_trip


def test_source_wall_clock_deadline_returns_partial_without_killing_threads(monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(crossref_fetcher.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(crossref_fetcher.time, "sleep", lambda _s: None)

    def fake_req(url, params=None, timeout=20, headers=None):
        clock["now"] += 25.0  # Exceeds 15s deadline after first query
        return {
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/cr-1",
                        "title": ["Physics-informed neural network for CFD flow"],
                        "published-online": {"date-parts": [[2026, 11, 20]]},
                        "container-title": ["JCP"],
                        "author": [],
                        "type": "journal-article",
                    }
                ]
            }
        }

    monkeypatch.setattr(crossref_fetcher, "request_json", fake_req)

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {
        "crossref": {
            "enabled": True,
            "queries": ["q1", "q2", "q3"],
            "start_date": "2026-11-01",
            "end_date": "2026-12-07",
            "wall_clock_limit_seconds": 15,
            "mailto": "polite@example.org",
        }
    }

    papers = fetcher._dispatch_sources()
    assert [p["doi"] for p in papers] == ["10.1000/cr-1"]
    assert fetcher._source_health[0]["status"] == "partial"


def test_pre_merge_three_column_exclusive_contribution_ignores_source_rank(monkeypatch, tmp_path):
    # Historical data already contains doi:10.1000/known-s2
    hist_file = tmp_path / "2026-11.json"
    hist_file.write_text(
        json.dumps([{"id": "10.1000/known-s2", "doi": "10.1000/known-s2", "title": "Known CFD paper", "published": "2026-11-10"}]),
        encoding="utf-8",
    )

    shared_doi = "10.1000/shared-cfd"
    cr_papers = [
        {"id": shared_doi, "doi": shared_doi, "title": "Turbulence modeling with neural network", "published": "2026-12-01", "source": "crossref"},
        {"id": "10.1000/cr-only-new", "doi": "10.1000/cr-only-new", "title": "Aerodynamic flow simulation with PINN", "published": "2026-12-02", "source": "crossref"},
        {"id": "10.1000/cr-irrelevant", "doi": "10.1000/cr-irrelevant", "title": "Pure quantum gravity algebra", "published": "2026-12-02", "source": "crossref"},
    ]
    s2_papers = [
        # Shared with Crossref (S2 has higher source_rank=30 > Crossref=25, so after merge S2 wins 'source',
        # yet pre-merge exclusivity MUST report 0 for this shared paper on both sources!)
        {"id": shared_doi, "doi": shared_doi, "title": "Turbulence modeling with neural network", "published": "2026-12-01", "source": "semantic_scholar"},
        # Exclusive to S2, relevant, but already in historical archive -> exclusive_new must be 0!
        {"id": "10.1000/known-s2", "doi": "10.1000/known-s2", "title": "Known CFD flow simulation", "published": "2026-11-10", "source": "semantic_scholar"},
    ]

    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["sources"] = {
        "crossref": {"enabled": True},
        "semantic_scholar": {"enabled": True},
    }
    monkeypatch.setattr(fetcher, "fetch_crossref_papers", lambda: list(cr_papers))
    monkeypatch.setattr(fetcher, "fetch_semantic_scholar_papers", lambda: list(s2_papers))

    fetcher._dispatch_sources()
    by_src = {h["source"]: h for h in fetcher._source_health}

    # Crossref: 3 total -> 1 shared, 2 exclusive raw -> 1 exclusive relevant -> 1 exclusive new
    assert by_src["Crossref"]["exclusive_raw"] == 2
    assert by_src["Crossref"]["exclusive_relevant"] == 1
    assert by_src["Crossref"]["exclusive_new"] == 1

    # Semantic Scholar: 2 total -> 1 shared, 1 exclusive raw (known-s2) -> 1 exclusive relevant -> 0 exclusive new!
    assert by_src["Semantic Scholar"]["exclusive_raw"] == 1
    assert by_src["Semantic Scholar"]["exclusive_relevant"] == 1
    assert by_src["Semantic Scholar"]["exclusive_new"] == 0


def test_crossref_mailto_populates_user_agent(monkeypatch):
    monkeypatch.setenv("CROSSREF_MAILTO", "2280594276@qq.com")
    assert "mailto:2280594276@qq.com" in http.get_user_agent()
