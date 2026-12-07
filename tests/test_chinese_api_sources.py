"""Tests for Chinese core journal channels, rate-limit circuit breaker, and Bearer auth in OpenAlex/Crossref."""

import pytest
from requests import HTTPError, Response

from daily_paper import enrich, http
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, VENUE_TIERS, get_impact_factor, venue_key
from daily_paper.sources import crossref_fetcher, openalex_fetcher
from scripts.fetch_papers import PaperFetcher


def _make_response(url: str, status_code: int, body: bytes = b"{}", headers: dict | None = None) -> Response:
    resp = Response()
    resp.url = url
    resp.status_code = status_code
    resp._content = body
    if headers:
        resp.headers.update(headers)
    return resp


def test_openalex_runs_chinese_issn_filter_first_then_cn_zh_and_global(monkeypatch):
    http.reset_openalex_rate_limit_state()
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
                "chinese_issn_per_page": 200,
                "chinese_issn_max_pages": 2,
                "chinese_country_queries": ['"physics-informed" "flow"'],
                "chinese_language_queries": ['"流场" "神经网络"'],
                "chinese_max_results_per_query": 100,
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
    # 1. CN-ISSN runs FIRST as filter-only (no search= and no mailto=)
    assert "search" not in calls[0]
    assert "mailto" not in calls[0]
    assert "primary_location.source.issn:0258-1825|1000-3290" in calls[0]["filter"]
    assert calls[0]["sort"] == "publication_date:desc"
    assert calls[0]["per_page"] == 200
    # 2. CN-journal runs second
    assert "primary_location.source.country_code:CN" in calls[1]["filter"]
    assert "sort" not in calls[1]
    # 3. ZH-journal runs third
    assert "language:zh" in calls[2]["filter"]
    assert "sort" not in calls[2]
    # 4. global-search runs LAST
    assert calls[3]["search"] == "global fluid"
    assert calls[3]["sort"] == "cited_by_count:desc"

    report = openalex_fetcher.get_last_openalex_report()
    assert [p["channel"] for p in report["passes"]] == ["CN-ISSN", "CN-journal", "ZH-journal", "global-search"]
    assert report["degraded"] is False


def test_openalex_daily_quota_429_trips_shared_breaker_marks_skipped_and_skips_enrich(
    monkeypatch, tmp_path, capsys
):
    summary_file = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)

    sleeps = []
    monkeypatch.setattr(http.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(openalex_fetcher.time, "sleep", lambda _s: None)
    enrich._CASCADE_JSON_CACHE.clear()

    http_calls = []

    def fake_get(url, params=None, timeout=20, headers=None):
        http_calls.append((url, dict(params or {}), dict(headers or {})))
        flt = (params or {}).get("filter", "")
        if "primary_location.source.issn:" in flt:
            return _make_response(
                url,
                200,
                b'{"results":[{"id":"https://openalex.org/W10","doi":"https://doi.org/10.7638/kqdlxxb-2026-010",'
                b'"title":"Neural operator aerodynamic flow prediction","publication_date":"2026-09-12","type":"article"}]}',
                headers={
                    "X-RateLimit-Limit": "1000",
                    "X-RateLimit-Remaining": "9",
                    "X-RateLimit-Credits-Used": "1",
                    "X-RateLimit-Cost-USD": "0.0001",
                    "X-RateLimit-Reset": "48000",
                },
            )
        # First query of CN-journal hits daily budget exhaustion (Remaining=0)
        return _make_response(
            url,
            429,
            b'{"error":"Daily budget exceeded"}',
            headers={
                "X-RateLimit-Limit": "1000",
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Remaining-USD": "0",
                "X-RateLimit-Reset": "47999",
            },
        )

    monkeypatch.setattr(http.requests, "get", fake_get)

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {
        "openalex": {
            "enabled": True,
            "queries": ["global cfd 1", "global cfd 2"],
            "chinese_journal_issns": ["0258-1825"],
            "chinese_country_queries": ["cn query 1", "cn query 2"],
            "chinese_language_queries": ["zh query 1"],
        }
    }

    papers = fetcher._dispatch_sources()

    # 1. Retained paper from CN-ISSN; zero wasted retry sleeps on daily quota 429
    assert [p["doi"] for p in papers] == ["10.7638/kqdlxxb-2026-010"]
    assert sleeps == []
    assert len(http_calls) == 2  # 1 CN-ISSN + 1 CN-journal query 1 (no retries, no subsequent queries/passes)

    # 2. Provider status is 'partial', sub-channels record skipped passes, CI warning emitted
    assert fetcher._source_health[0]["status"] == "partial"
    report = openalex_fetcher.get_last_openalex_report()
    by_channel = {p["channel"]: p for p in report["passes"]}
    assert by_channel["CN-ISSN"]["status"] == "ok"
    assert by_channel["CN-journal"]["queries_ran"] == 1
    assert by_channel["CN-journal"]["queries_skipped"] == 1
    assert by_channel["ZH-journal"]["status"] == "skipped"
    assert by_channel["global-search"]["status"] == "skipped"

    stdout_out = capsys.readouterr().out
    assert "::warning title=OpenAlex Partial or Skipped Channels::" in stdout_out
    summary_md = summary_file.read_text(encoding="utf-8")
    assert "| OpenAlex | partial | 1 |" in summary_md
    assert "| ZH-journal | search | skipped | 0 | 0 |" in summary_md
    assert "X-RateLimit-Remaining: 9 -> 0 / 1000" in summary_md

    # 3. Free singleton DOI lookup (/works/<doi>) is allowed through, while paid twin search (?search=) is skipped
    assert http.is_openalex_rate_limited() is True

    def fake_get_after_quota(url, params=None, timeout=20, headers=None):
        http_calls.append((url, dict(params or {}), dict(headers or {})))
        if "/works/https://doi.org/" in url:
            return _make_response(
                url,
                200,
                b'{"id":"https://openalex.org/W10","doi":"https://doi.org/10.7638/kqdlxxb-2026-010",'
                b'"authorships":[{"author":{"display_name":"Li Si"}}]}',
                headers={"X-RateLimit-Credits-Used": "0", "X-RateLimit-Remaining": "0"},
            )
        raise AssertionError("Paid search endpoint should have been blocked by circuit breaker!")

    monkeypatch.setattr(http.requests, "get", fake_get_after_quota)
    patch = enrich._enrich_from_openalex(
        {"title": "Neural operator aerodynamic flow prediction", "doi": "10.7638/kqdlxxb-2026-010"}
    )
    assert patch.get("authors") == "Li Si"
    assert len(http_calls) == 3  # +1 free singleton DOI call, 0 paid twin-title search calls
    assert http.get_openalex_rate_limit_summary()["skipped_calls"] >= 1


def test_openalex_single_query_500_logs_and_continues_remaining_queries_and_passes(monkeypatch):
    calls = []

    def fake_request_json(url, params=None, timeout=20):
        p = dict(params or {})
        calls.append(p)
        if p.get("search") == "bad-cn-query":
            resp = _make_response(url, 500, b"Internal Server Error")
            raise HTTPError("500 Server Error", response=resp)
        idx = len(calls)
        return {
            "results": [
                {
                    "id": f"https://openalex.org/W{idx}",
                    "doi": f"https://doi.org/10.1000/test-{idx}",
                    "title": f"Physics-informed neural network fluid dynamics paper {idx}",
                    "publication_date": "2026-09-10",
                    "type": "article",
                }
            ]
        }

    monkeypatch.setattr(openalex_fetcher, "request_json", fake_request_json)
    monkeypatch.setattr(openalex_fetcher.time, "sleep", lambda _s: None)

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {
        "openalex": {
            "enabled": True,
            "queries": ["global-ok"],
            "chinese_journal_issns": ["0258-1825"],
            "chinese_country_queries": ["bad-cn-query", "good-cn-query"],
            "chinese_language_queries": ["good-zh-query"],
        }
    }

    papers = fetcher._dispatch_sources()
    # 5 total queries attempted; 4 succeeded (CN-ISSN, good-cn-query, good-zh-query, global-ok)
    assert len(calls) == 5
    assert len(papers) == 4
    assert http.is_openalex_rate_limited() is False
    assert fetcher._source_health[0]["status"] == "partial"

    report = openalex_fetcher.get_last_openalex_report()
    by_channel = {p["channel"]: p for p in report["passes"]}
    assert by_channel["CN-ISSN"]["status"] == "ok"
    assert by_channel["CN-journal"]["status"] == "partial"
    assert by_channel["CN-journal"]["queries_failed"] == 1
    assert by_channel["CN-journal"]["queries_succeeded"] == 1
    assert by_channel["ZH-journal"]["status"] == "ok"
    assert by_channel["global-search"]["status"] == "ok"


def test_openalex_retry_after_and_ratelimit_reset_classification(monkeypatch):
    http.reset_openalex_rate_limit_state()
    sleeps = []
    monkeypatch.setattr(http.time, "sleep", lambda s: sleeps.append(s))

    # Case A: Transient per-second burst 429 (Retry-After=2.5s, Remaining=850) -> sleeps 2.5s and succeeds
    seq = [
        _make_response(
            "https://api.openalex.org/works",
            429,
            b"{}",
            headers={"Retry-After": "2.5", "X-RateLimit-Remaining": "850", "X-RateLimit-Limit": "1000"},
        ),
        _make_response(
            "https://api.openalex.org/works",
            200,
            b'{"results":[]}',
            headers={"X-RateLimit-Remaining": "849", "X-RateLimit-Limit": "1000"},
        ),
    ]
    monkeypatch.setattr(http.requests, "get", lambda *a, **kw: seq.pop(0))
    data = http.request_json("https://api.openalex.org/works", params={"filter": "type:article"})
    assert data == {"results": []}
    assert sleeps == [2.5]
    assert http.is_openalex_rate_limited() is False
    rl = http.get_openalex_rate_limit_summary()
    assert rl["start_remaining"] == 850
    assert rl["end_remaining"] == 849

    # Case B: Large X-RateLimit-Reset (>60s) without Remaining/Retry-After -> immediate breaker trip, 0 sleeps
    http.reset_openalex_rate_limit_state()
    sleeps.clear()
    monkeypatch.setattr(
        http.requests,
        "get",
        lambda *a, **kw: _make_response(
            "https://api.openalex.org/works",
            429,
            b"{}",
            headers={"X-RateLimit-Reset": "36000"},
        ),
    )
    with pytest.raises(http.OpenAlexRateLimitError) as exc_info:
        http.request_json("https://api.openalex.org/works", params={"filter": "type:article"})
    assert exc_info.value.is_daily_quota is True
    assert sleeps == []
    assert http.is_openalex_rate_limited() is True


def test_openalex_api_key_sent_via_bearer_header_only_and_never_leaked(monkeypatch):
    secret = "oa-super-secret-key-do-not-leak-778899"
    monkeypatch.setenv("OPENALEX_API_KEY", secret)
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    http.reset_openalex_rate_limit_state()
    enrich._CASCADE_JSON_CACHE.clear()

    observed = []

    def fake_get(url, params=None, timeout=20, headers=None):
        observed.append((url, dict(params or {}), dict(headers or {})))
        if (params or {}).get("trigger") == "429":
            return _make_response(url, 429, b"{}", headers={"X-RateLimit-Remaining": "0"})
        if (params or {}).get("trigger") == "500":
            return _make_response(url, 500, b"boom")
        return _make_response(url, 200, b'{"id":"https://openalex.org/W99","results":[]}')

    monkeypatch.setattr(http.requests, "get", fake_get)

    # 1. Even if api_key were accidentally passed in params, it is stripped from URL params and sent via Bearer header
    http.request_json("https://api.openalex.org/works", params={"search": "PINN", "api_key": secret})
    url0, params0, headers0 = observed[0]
    assert "api_key" not in params0
    assert secret not in url0
    assert secret not in str(params0)
    assert headers0.get("Authorization") == f"Bearer {secret}"

    # 2. enrich._enrich_from_openalex also sends Authorization: Bearer header
    enrich._enrich_from_openalex({"title": "PINN flow simulation", "doi": "10.1000/xyz"})
    assert all("api_key" not in p and secret not in u for u, p, _ in observed)
    assert all(h.get("Authorization") == f"Bearer {secret}" for _, _, h in observed)

    # 3. 500 HTTPError and 429 OpenAlexRateLimitError exception strings NEVER contain the secret
    with pytest.raises(HTTPError) as err_500:
        http.request_json("https://api.openalex.org/works", params={"trigger": "500"})
    assert secret not in str(err_500.value)
    assert secret not in repr(err_500.value)

    http.reset_openalex_rate_limit_state()
    with pytest.raises(http.OpenAlexRateLimitError) as err_429:
        http.request_json("https://api.openalex.org/works", params={"trigger": "429"})
    assert secret not in str(err_429.value)
    assert secret not in repr(err_429.value)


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


def test_cn_issn_secondary_intelligent_cfd_gate_and_retained_column_stripping(monkeypatch):
    def fake_request_json(_url, params=None, timeout=20):
        flt = (params or {}).get("filter", "")
        if "primary_location.source.issn:" in flt:
            return {
                "results": [
                    {
                        "id": "https://openalex.org/W101",
                        "doi": "https://doi.org/10.7498/aps-battery-101",
                        "title": "Heat generation characteristics analysis of semi-solid-state lithium-ion battery",
                        "publication_date": "2026-11-10",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Acta Physica Sinica"}},
                    },
                    {
                        "id": "https://openalex.org/W102",
                        "doi": "https://doi.org/10.1007/ams-windtunnel-102",
                        "title": "Experimental investigation on wake turbulence in a wind tunnel",
                        "publication_date": "2026-11-11",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Acta Mechanica Sinica"}},
                    },
                    {
                        "id": "https://openalex.org/W103",
                        "doi": "https://doi.org/10.1007/ams-reto-103",
                        "title": "RETO: a rotary-enhanced Transformer operator for high-fidelity flow field prediction",
                        "publication_date": "2026-11-12",
                        "type": "article",
                        "primary_location": {"source": {"display_name": "Acta Mechanica Sinica"}},
                    },
                ]
            }
        return {"results": []}

    monkeypatch.setattr(openalex_fetcher, "request_json", fake_request_json)
    monkeypatch.setattr(openalex_fetcher.time, "sleep", lambda _s: None)

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {
        "openalex": {
            "enabled": True,
            "queries": [],
            "chinese_journal_issns": ["1000-3290", "0567-7718"],
            "chinese_country_queries": [],
            "chinese_language_queries": [],
        }
    }
    monkeypatch.setattr("scripts.fetch_papers.cascade_enrich_papers", lambda *_a, **_kw: None)

    collected = fetcher.collect_papers()
    assert [p["doi"] for p in collected] == ["10.1007/ams-reto-103"]
    assert all("_openalex_channel" not in p for p in collected)

    report = openalex_fetcher.get_last_openalex_report()
    cn_issn = report["passes"][0]
    assert cn_issn["raw_fetched"] == 3
    assert cn_issn["added"] == 1
    assert cn_issn["retained"] == 1


def test_openalex_401_trips_auth_breaker_immediately_and_4xx_does_not_retry(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("OPENALEX_API_KEY", "expired-oa-key")
    sleeps = []
    monkeypatch.setattr(http.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(openalex_fetcher.time, "sleep", lambda _s: None)

    calls = []

    def fake_get_401(url, params=None, timeout=20, headers=None):
        calls.append(url)
        return _make_response(url, 401, b'{"error":"Invalid API key"}')

    monkeypatch.setattr(http.requests, "get", fake_get_401)

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {
        "openalex": {
            "enabled": True,
            "queries": ["q1", "q2"],
            "chinese_journal_issns": ["0258-1825"],
            "chinese_country_queries": ["cn1"],
            "chinese_language_queries": ["zh1"],
        },
        "crossref": {"enabled": True, "queries": []},
    }
    monkeypatch.setattr(fetcher, "fetch_crossref_papers", lambda: [{"id": "cr-1", "title": "CFD flow"}])

    fetcher._dispatch_sources()
    # Only 1 HTTP call made (0 retries on 401, and all subsequent OpenAlex passes & singleton calls skipped)
    assert len(calls) == 1
    assert sleeps == []
    assert http.get_openalex_rate_limit_summary()["auth_failed"] is True
    assert "OPENALEX_API_KEY 无效或已过期" in capsys.readouterr().out

    # Auth failure also blocks singleton DOI enrichment calls
    enrich._CASCADE_JSON_CACHE.clear()
    assert enrich._enrich_from_openalex({"title": "CFD flow", "doi": "10.1000/test"}) == {}
    assert len(calls) == 1

    # Non-429 4xx (e.g. 400 / 404) fails fast in 1 call with 0 retries
    http.reset_openalex_rate_limit_state()
    calls.clear()
    monkeypatch.setattr(http.requests, "get", lambda url, **kw: (calls.append(url), _make_response(url, 404, b"{}"))[1])
    with pytest.raises(HTTPError):
        http.request_json("https://api.openalex.org/works/https://doi.org/10.1000/missing")
    assert len(calls) == 1
    assert sleeps == []


def test_fetch_openalex_papers_preserves_prior_rate_limit_telemetry(monkeypatch):
    http.reset_openalex_rate_limit_state()
    http._record_openalex_response(
        {"X-RateLimit-Remaining": "950", "X-RateLimit-Limit": "1000", "X-RateLimit-Credits-Used": "5"},
        auth_mode="api_key",
    )
    monkeypatch.setattr(openalex_fetcher, "request_json", lambda *_a, **_kw: {"results": []})
    monkeypatch.setattr(openalex_fetcher.time, "sleep", lambda _s: None)

    openalex_fetcher.fetch_openalex_papers({"sources": {"openalex": {"enabled": True, "queries": ["cfd"]}}})
    rl = http.get_openalex_rate_limit_summary()
    assert rl["start_remaining"] == 950
    assert rl["credits_used"] == 5
