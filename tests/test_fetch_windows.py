import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import fetch_papers
from fetch_papers import PaperFetcher, _month_window

from daily_paper.sources import crossref_fetcher, semantic_scholar
from daily_paper.storage import save_monthly_data


def test_month_window_uses_last_day():
    assert _month_window("2024-02") == ("2024-02-01", "2024-02-29")
    assert _month_window("2026-01") == ("2026-01-01", "2026-01-31")


def test_crossref_filters_results_to_configured_month(monkeypatch):
    def fake_request_json(_url, params=None, timeout=20):
        assert "from-pub-date:2026-01-01" in params["filter"]
        assert "until-pub-date:2026-01-31" in params["filter"]
        return {
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/march",
                        "title": ["March fluid paper"],
                        "published-online": {"date-parts": [[2026, 3, 31]]},
                        "container-title": ["Journal"],
                        "author": [],
                        "type": "journal-article",
                    },
                    {
                        "DOI": "10.1000/january",
                        "title": ["January fluid paper"],
                        "published-online": {"date-parts": [[2026, 1, 30]]},
                        "container-title": ["Journal"],
                        "author": [],
                        "type": "journal-article",
                    },
                ]
            }
        }

    monkeypatch.setattr(crossref_fetcher, "request_json", fake_request_json)
    config = {
        "sources": {
            "crossref": {
                "enabled": True,
                "queries": ["fluid"],
                "max_results_per_query": 2,
                "start_date": "2026-01-01",
                "end_date": "2026-01-31",
            }
        }
    }

    papers = crossref_fetcher.fetch_crossref_papers(config)

    assert [paper["doi"] for paper in papers] == ["10.1000/january"]
    assert papers[0]["published"] == "2026-01-30"


def test_crossref_paginates_and_stops_after_no_new_records(monkeypatch):
    calls = []

    def item(doi, title):
        return {
            "DOI": doi,
            "title": [title],
            "published-online": {"date-parts": [[2026, 1, 15]]},
            "container-title": ["Journal"],
            "author": [],
            "type": "journal-article",
        }

    def fake_request_json(_url, params=None, timeout=20):
        calls.append(params["offset"])
        pages = {
            0: [item("10.1000/a", "Fluid paper A"), item("10.1000/b", "Fluid paper B")],
            2: [item("10.1000/b", "Fluid paper B"), item("10.1000/c", "Fluid paper C")],
            4: [item("10.1000/c", "Fluid paper C"), item("10.1000/b", "Fluid paper B")],
        }
        return {"message": {"items": pages.get(params["offset"], [])}}

    monkeypatch.setattr(crossref_fetcher, "request_json", fake_request_json)
    config = {
        "sources": {
            "crossref": {
                "enabled": True,
                "queries": ["fluid"],
                "max_results_per_query": 2,
                "max_pages_per_query": 5,
                "stop_after_empty_pages": 1,
                "start_date": "2026-01-01",
                "end_date": "2026-01-31",
            }
        }
    }

    papers = crossref_fetcher.fetch_crossref_papers(config)

    assert [paper["doi"] for paper in papers] == ["10.1000/a", "10.1000/b", "10.1000/c"]
    assert calls == [0, 2, 4]


def test_semantic_scholar_disabled_reads_config_without_name_error():
    config = {"sources": {"semantic_scholar": {"enabled": False}}}

    assert semantic_scholar.fetch_semantic_scholar_papers(config) == []


@pytest.mark.parametrize("staged", [False, True])
def test_wos_formal_version_replaces_historical_arxiv_preprint(monkeypatch, tmp_path, staged):
    preprint = {
        "id": "2501.12345",
        "arxiv_id": "2501.12345",
        "title": "Neural operators for turbulent flow prediction",
        "authors": "Ada Lovelace, Grace Hopper",
        "published": "2025-01-10",
        "source": "arxiv",
        "publication_type": "preprint",
        "is_preprint": True,
        "arxiv_url": "https://arxiv.org/abs/2501.12345",
    }
    save_monthly_data({"2025-01": [preprint]}, str(tmp_path), docs_dir="")
    formal = {
        "id": "10.1234/formal",
        "doi": "10.1234/formal",
        "title": "Neural operators for turbulent-flow prediction",
        "authors": "Ada Lovelace, Grace Hopper",
        "published": "2026-02-15",
        "source": "webofscience",
        "venue": "Computers & Fluids",
        "paper_url": "https://www.webofscience.com/wos/woscc/full-record/WOS:1",
        "publication_types": ["journal-article"],
    }

    fetcher = PaperFetcher.__new__(PaperFetcher)
    fetcher.config = {"output": {"data_dir": str(tmp_path)}, "pdf_enrich": {"enabled": False}, "categories": {}}
    fetcher._source_health = []
    fetcher._dispatch_sources = lambda: [formal]
    fetcher._print_health_report = lambda: None
    monkeypatch.setattr(fetch_papers, "is_relevant_paper", lambda _paper: True)
    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(fetch_papers, "write_classification_report", lambda *_args, **_kwargs: None)

    if staged:
        candidates = tmp_path / "candidates.json"
        monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: fetcher)
        monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--month", "2026-02", "--collect-output", str(candidates)])
        fetch_papers.main()
        assert "2501.12345" in (tmp_path / "2025-01.json").read_text(encoding="utf-8")
        assert not (tmp_path / "2026-02.json").exists()
        monkeypatch.setattr(fetcher, "_dispatch_sources", lambda: pytest.fail("Apply must use the staged candidates"))
        monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--month", "2026-02", "--apply-input", str(candidates)])
        fetch_papers.main()
    else:
        fetcher.save_papers()

    assert (tmp_path / "2025-01.json").read_text(encoding="utf-8") == "[]\n"
    records = json.loads((tmp_path / "2026-02.json").read_text(encoding="utf-8"))
    assert len(records) == 1
    assert records[0]["source"] == "webofscience"
    assert records[0]["arxiv_id"] == "2501.12345"
    assert records[0]["version_status"] == "wos_formal_replaces_arxiv_preprint"


def test_daily_mode_prioritizes_newest_publications_across_openalex_crossref_s2_and_arxiv(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from daily_paper.http import reset_openalex_rate_limit_state, reset_s2_rate_limit_state
    from daily_paper.sources import arxiv_fetcher, openalex_fetcher

    # 1. OpenAlex daily mode (no end_date) uses sort=publication_date:desc so 0-citation today papers land on page 1
    reset_openalex_rate_limit_state()
    oa_calls = []
    monkeypatch.setattr(
        openalex_fetcher,
        "request_json",
        lambda _url, params=None, timeout=20: (oa_calls.append(dict(params or {})) or {"results": []}),
    )
    openalex_fetcher.fetch_openalex_papers(
        {
            "sources": {
                "openalex": {
                    "enabled": True,
                    "days_back": 30,
                    "queries": ["neural operator CFD"],
                    "chinese_country_queries": ["turbulence neural"],
                }
            }
        }
    )
    assert [c.get("sort") for c in oa_calls] == ["publication_date:desc", "publication_date:desc"]

    # 2. Crossref daily mode runs recent 4-day pass before 30-day pass
    cr_filters = []
    monkeypatch.setattr(crossref_fetcher.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        crossref_fetcher,
        "request_json",
        lambda _url, params=None, timeout=20, headers=None: (
            cr_filters.append((params or {}).get("filter", "")) or {"message": {"items": []}}
        ),
    )
    crossref_fetcher.fetch_crossref_papers(
        {"sources": {"crossref": {"enabled": True, "days_back": 30, "queries": ["PINN CFD"]}}}
    )
    assert len(cr_filters) == 2
    # First filter is recent 4-day window (strictly newer start date than second 30-day window)
    assert cr_filters[0] > cr_filters[1]

    # 3. Semantic Scholar bulk mode passes sort=publicationDate:desc
    reset_s2_rate_limit_state()
    s2_params = []

    class _FakeResp:
        status_code = 200

        @staticmethod
        def json():
            return {"total": 0, "data": []}

    monkeypatch.setattr(
        semantic_scholar,
        "_ss_request_with_retry",
        lambda _url, params, api_key="": (s2_params.append(dict(params)) or _FakeResp()),
    )
    semantic_scholar.fetch_semantic_scholar_papers(
        {"sources": {"semantic_scholar": {"enabled": True, "mode": "bulk", "days_back": 30, "bulk_queries": ['"CFD" "neural"']}}}
    )
    assert s2_params and s2_params[0]["sort"] == "publicationDate:desc"

    # 4. ArXiv pure physics.flu-dyn avoids over-filtering, scopes submittedDate, and breaks early after 25 consecutive older records
    _s, _e, arx_search, _m = arxiv_fetcher._build_arxiv_query(
        {"categories": ["physics.flu-dyn"], "days_back": 30, "max_results": 1000}
    )
    assert arx_search.query.startswith("cat:physics.flu-dyn AND submittedDate:[")
    assert "fluid dynamics" not in arx_search.query

    fetcher_instance = PaperFetcher()
    assert fetcher_instance.arxiv_client.page_size == 500

    now_utc = datetime.now(timezone.utc)
    start_dt = now_utc - timedelta(days=7)

    class _FakeArxivItem:
        def __init__(self, idx, dt):
            self.entry_id = f"http://arxiv.org/abs/2612.{10000 + idx}v1"
            self.title = "Neural operator turbulence simulation"
            self.authors = []
            self.summary = "Fluid dynamics CFD neural operator."
            self.published = dt
            self.pdf_url = f"http://arxiv.org/pdf/2612.{10000 + idx}v1"
            self.categories = ["physics.flu-dyn"]
            self.comment = ""

    yielded = 0

    class _FakeArxivClient:
        def results(self, _search):
            nonlocal yielded
            for i in range(100):
                yielded += 1
                dt = now_utc if i == 0 else (start_dt - timedelta(days=2))
                yield _FakeArxivItem(i, dt)

    arxiv_fetcher._filter_and_collect_arxiv(_FakeArxivClient(), arx_search, start_dt, None, {"categories": {}})
    assert yielded == 26  # 1 fresh + 25 older -> early break instead of paging all 100!

    # 5. Partial-page 429 retention: keeps page 1 results if page 2 raises HTTPError, but re-raises on empty first page
    class _Midway429Client:
        def results(self, _search):
            yield _FakeArxivItem(1, now_utc)
            raise RuntimeError("Page request resulted in HTTP 429")

    class _Immediate429Client:
        def results(self, _search):
            if False:
                yield None
            raise RuntimeError("Page request resulted in HTTP 429")

    high_if, other = arxiv_fetcher._filter_and_collect_arxiv(
        _Midway429Client(), arx_search, start_dt, None, fetcher_instance.config
    )
    assert len(high_if) + len(other) == 1

    with pytest.raises(RuntimeError, match="HTTP 429"):
        arxiv_fetcher._filter_and_collect_arxiv(
            _Immediate429Client(), arx_search, start_dt, None, fetcher_instance.config
        )

