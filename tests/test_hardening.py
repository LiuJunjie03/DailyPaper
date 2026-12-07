import json

from daily_paper.dates import parse_date
from daily_paper.enrich import _cascade_title_matches
from daily_paper.merge import merge_paper_list
from daily_paper.normalizer import IMPACT_FACTOR_TABLE, get_impact_factor
from scripts.fetch_papers import PaperFetcher


def test_year_bucket_retry_and_distant_doi(tmp_path):
    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    old = dict(id="old", title="Old paper", published="2026")
    new = dict(id="new", title="New paper", published="2026")
    path = tmp_path / "2026-unk.json"
    path.write_text(json.dumps([old]))
    for _ in range(2):
        fetcher.save_collected_papers([new.copy()])
    assert [(p["id"], p["published"]) for p in json.loads(path.read_text("utf8"))] == [("new", "2026"), ("old", "2026")]
    old.update(doi="10.1234/example", published="2022-01-15")
    (tmp_path / "2022-01.json").write_text(json.dumps([old]))
    fetcher.save_collected_papers([dict(old, published="2022-09-10")])
    assert not (tmp_path / "2022-08.json").exists()
    assert sum(len(json.loads(p.read_text("utf8"))) for p in tmp_path.glob("2022-*.json")) == 1


def test_identity_conflicts_and_citations():
    a = dict(id="one", title="Editorial", authors="张三", doi="10.1234/one", citation_count=120)
    for author in ("", "张三"):
        assert len(merge_paper_list([dict(a, authors=author), dict(a, authors=author, doi="10.1234/two")])) == 2
    assert len(merge_paper_list([dict(a, doi=""), dict(a, doi="", authors="李四")])) == 2
    assert merge_paper_list([a, dict(a, citation_count=0)])[0]["citation_count"] == 120


def test_date_title_and_journal_matches():
    assert parse_date("2024-99-40") in ("", "2024")
    assert not _cascade_title_matches("Editorial", "Editorial: Advances in CFD")
    for name in ("Applied Sciences", "Journal of Marine Science and Engineering", "Nature Communications"):
        assert get_impact_factor({"venue":name}, IMPACT_FACTOR_TABLE) not in (63.8, 64.8)
    for name in ("Science", "Nature"):
        assert get_impact_factor({"venue":name}, IMPACT_FACTOR_TABLE) == IMPACT_FACTOR_TABLE[name]


def test_cli_source_health(tmp_path, monkeypatch):
    import sys
    import pytest
    from scripts import fetch_papers

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {"arxiv": {"enabled": True}}
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: fetcher)

    def fail():
        raise ConnectionError("offline")

    for args in ([], ["--collect-output", str(tmp_path / "batch.json")]):
        monkeypatch.setattr(sys, "argv", ["fetch_papers.py", *args])
        monkeypatch.setattr(fetcher, "fetch_arxiv_papers", fail)
        with pytest.raises(SystemExit) as exc:
            fetch_papers.main()
        assert exc.value.code == 1
        monkeypatch.setattr(fetcher, "fetch_arxiv_papers", lambda: [])
        fetch_papers.main()
        assert fetcher._source_health[0]["status"] == "empty"


def test_validate_cli_severity(tmp_path, monkeypatch, capsys):
    import sys
    from scripts import validate_data

    monkeypatch.setattr(sys, "argv", ["validate", "--data-dir", str(tmp_path)])
    for record, code in [(None, 1), ({}, 1), ({"id": "a", "title": "Title"}, 0)]:
        (tmp_path / "2026-01.json").write_text(json.dumps([record]))
        assert validate_data.main() == code
    assert "缺少摘要" in capsys.readouterr().out


def test_early_access_expires():
    from daily_paper.normalizer import ensure_early_access

    paper = {"published": "2001-01-01", "is_early_access": True, "doi": "10.1234/example"}
    ensure_early_access([paper])
    assert paper["is_early_access"] is False


def test_null_abstract_without_latin_title(monkeypatch):
    from daily_paper import enrich

    requests = []
    monkeypatch.setattr(enrich, "_cascade_request_json", lambda *args, **kwargs: requests.append(args))
    enrich.cascade_enrich_papers([{"title": "流体计算", "abstract": None}], {}, delay=0)
    assert not requests


def test_invalid_urls_cleaned_before_fallback():
    from daily_paper.normalizer import finalize_paper

    paper = finalize_paper(dict(title="CFD", doi="10.1234/example", paper_url="relative",
                                pdf_url="javascript:void(0)", access_url="ftp://host/file",
                                code_link="https://example.org/code"), {})
    assert paper["pdf_url"] == paper["access_url"] == ""
    assert paper["paper_url"] == "https://doi.org/10.1234/example"
    assert paper["code_link"] == "https://example.org/code"


def test_openalex_rate_limit_preserves_earlier_pages(monkeypatch):
    from requests import Response
    from daily_paper import http
    import pytest

    fetcher = PaperFetcher()
    fetcher.config["sources"] = {"openalex": {"enabled": True, "queries": ["CFD"],
                                 "max_results_per_query": 1, "max_pages_per_query": 2}}
    monkeypatch.setattr(http.time, "sleep", lambda _: None)
    calls = []

    def get(url, params, **kwargs):
        calls.append(params["page"])
        response = Response()
        response.url = url
        response.status_code = 429
        if len(calls) == 1:
            response.status_code = 200
            response._content = b'{"results":[{"id":"https://openalex.org/W1","title":"CFD"}]}'
        return response

    monkeypatch.setattr(http.requests, "get", get)
    assert [p["id"] for p in fetcher._dispatch_sources()] == ["oa-W1"]
    assert calls == [1, 2, 2, 2]
    health, = fetcher._source_health
    assert health["status"] == "partial" and health["count"] == 1 and "429" in health["error"]
    with pytest.raises(RuntimeError, match="OpenAlex"):
        fetcher._dispatch_sources()
