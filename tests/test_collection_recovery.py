"""Exercise the CLI and the actual source dispatcher without accessing live APIs."""
import json
import sys
from unittest.mock import Mock

import pytest

from daily_paper.http import SourceSkipped
from daily_paper.sources import openalex_fetcher, semantic_scholar as s2
from scripts import fetch_papers


@pytest.fixture
def fetcher(tmp_path, monkeypatch):
    instance = fetch_papers.PaperFetcher()
    instance.config["output"]["data_dir"] = str(tmp_path)
    instance.config["sources"] = {
        "semantic_scholar": {
            "enabled": True, "mode": "bulk", "bulk_queries": ["q1", "q2"],
            "rotation_offset": 0, "max_pages_per_query": 1, "deferred_retry_cooldown_seconds": 0,
        }
    }
    monkeypatch.setattr(fetch_papers, "cascade_enrich_papers", lambda *a, **kw: {})
    monkeypatch.setattr(fetch_papers, "PaperFetcher", lambda: instance)
    return instance


def response(status=200, payload=None):
    result = Mock(status_code=status)
    if isinstance(payload, Exception):
        result.json.side_effect = payload
    else:
        result.json.return_value = payload if payload is not None else {"data": [], "total": 0}
    return result


@pytest.mark.parametrize("bad_page", [ValueError("truncated JSON"), [], {}, {"data": [None]}, {"data": "bad"}])
def test_bad_deferred_page_keeps_other_sources_and_pending_query(fetcher, monkeypatch, bad_page):
    fetcher.config["sources"]["arxiv"] = {"enabled": True}
    monkeypatch.setattr(fetcher, "fetch_arxiv_papers", lambda: [
        {"id": "kept", "title": "Turbulent flow simulation by neural operators", "published": "2026-01-10"}
    ])
    monkeypatch.setattr(fetch_papers, "is_relevant_paper", lambda p: True)
    monkeypatch.setattr(s2, "_ss_request_with_retry", Mock(side_effect=[response(), response(503)]))
    monkeypatch.setattr(s2, "s2_request", Mock(return_value=response(payload=bad_page)))
    assert [p["id"] for p in fetcher.collect_papers()] == ["kept"]
    report = s2.get_last_s2_report()
    assert report["pending_queries"] == ["q2"]
    assert report["degraded"] and report["deferred_retry_attempted"]
    assert fetcher._source_health[-1]["status"] == "partial"
    assert fetcher._source_health[-1]["queries_succeeded"] == 1


@pytest.mark.parametrize("first_success", [True, False])
def test_s2_deferred_empty_success_updates_staged_receipt(fetcher, monkeypatch, tmp_path, first_success):
    initial = [response(200 if first_success else 503), response(503)]
    monkeypatch.setattr(s2, "_ss_request_with_retry", Mock(side_effect=initial))
    retry = Mock(return_value=response())
    monkeypatch.setattr(s2, "s2_request", retry)
    out = tmp_path / "candidates.json"
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--collect-output", str(out)])
    fetch_papers.main()
    payload = json.loads(out.read_text())
    assert retry.call_count == (1 if first_success else 2)
    row, = payload["meta"]["source_health"]
    assert row["status"] == "empty"
    assert row["queries_succeeded"] == row["queries_planned"] == 2
    ok, _, _, why = fetch_papers.validate_staged_daily_receipt(
        payload, today_bj=payload["meta"]["collected_date_bj"],
        config=fetcher.config, effective_cli_mode="daily",
    )
    assert ok, why


def test_s2_no_usable_response_still_fails_after_one_retry(fetcher, monkeypatch):
    monkeypatch.setattr(s2, "_ss_request_with_retry", Mock(return_value=response(503)))
    retry = Mock(return_value=response(503))
    monkeypatch.setattr(s2, "s2_request", retry)
    with pytest.raises(RuntimeError, match="Semantic Scholar"):
        fetcher.collect_papers()
    assert retry.call_count == 1


@pytest.mark.parametrize("mode", ["backfill", "subset"])
def test_all_skipped_targeted_job_does_not_create_artifact_or_mark_success(fetcher, monkeypatch, tmp_path, mode):
    fetcher.config["sources"] = {"official_chinese_journals": {"enabled": True, "journals": []}}
    args = ["fetch_papers.py", "--run-mode", mode, "--only-sources", "official_chinese_journals"]
    out = tmp_path / "2022-07.json"
    if mode == "backfill":
        args += ["--month", "2022-07", "--collect-output", str(out)]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as exc:
        fetch_papers.main()
    assert exc.value.code == 1
    assert fetcher._source_health[0]["status"] == "skipped"
    assert not out.exists() and not (tmp_path / "latest_run.json").exists()


def test_backfill_cannot_mark_an_all_skipped_staged_job_successful(fetcher, monkeypatch, tmp_path):
    payload = fetch_papers.build_staged_payload(
        [], run_mode="backfill", collected_date_bj="2026-12-12",
        source_health=[{"source": "Semantic Scholar", "status": "skipped", "count": 0}],
        config=fetcher.config,
    )
    path = tmp_path / "candidates.json"
    path.write_text(json.dumps(payload))
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--month", "2022-07", "--apply-input", str(path)])
    with pytest.raises(SystemExit) as exc:
        fetch_papers.main()
    assert exc.value.code == 1
    assert not (tmp_path / "latest_run.json").exists()


def test_openalex_empty_issn_plan_is_skipped_without_http(monkeypatch):
    monkeypatch.setattr(openalex_fetcher, "request_json", lambda *a, **kw: pytest.fail("unexpected request"))
    cfg = {"sources": {"openalex": {"enabled": True, "issn_only_mode": True, "queries": ["CFD"]}}}
    assert isinstance(openalex_fetcher.fetch_openalex_papers(cfg), SourceSkipped)


@pytest.mark.parametrize("second_status", [200, 503])
def test_deferred_retry_continues_at_failed_page(fetcher, monkeypatch, second_status):
    source = fetcher.config["sources"]["semantic_scholar"]
    source.update(bulk_queries=["q1"], max_pages_per_query=2)
    first = response(payload={"data": [{"paperId": "A"}], "token": "second", "total": 2})
    second = response(second_status, {"data": [{"paperId": "B"}], "total": 2})
    monkeypatch.setattr(s2, "_ss_item_to_paper", lambda item, *_: {"id": item["paperId"]})
    monkeypatch.setattr(s2, "_ss_request_with_retry", Mock(side_effect=[first, response(503)]))
    retry = Mock(return_value=second)
    monkeypatch.setattr(s2, "s2_request", retry)
    with pytest.raises(s2.PartialSourceError) as failure:
        s2.fetch_semantic_scholar_papers(fetcher.config)
    assert failure.value.papers == [{"id": "A"}]
    assert s2.get_last_s2_report()["queries_succeeded"] == 0
    recovered = s2.retry_failed_semantic_scholar_queries(fetcher.config)
    assert retry.call_count == 1
    assert retry.call_args.kwargs["params"]["token"] == "second"
    assert recovered == ([{"id": "B"}] if second_status == 200 else [])
    report = s2.get_last_s2_report()
    assert report["queries_succeeded"] == int(second_status == 200)
    assert report["pending_queries"] == ([] if second_status == 200 else ["q1"])


def test_failed_second_page_of_deferred_attempt_is_not_counted_as_success(fetcher, monkeypatch):
    source = fetcher.config["sources"]["semantic_scholar"]
    source.update(bulk_queries=["q1"], max_pages_per_query=2)
    first = response(payload={"data": [{"paperId": "A"}], "token": "second", "total": 2})
    monkeypatch.setattr(s2, "_ss_item_to_paper", lambda item, *_: {"id": item["paperId"]})
    monkeypatch.setattr(s2, "_ss_request_with_retry", Mock(return_value=response(503)))
    monkeypatch.setattr(s2, "s2_request", Mock(side_effect=[first, response(503)]))
    with pytest.raises(RuntimeError):
        s2.fetch_semantic_scholar_papers(fetcher.config)
    assert s2.retry_failed_semantic_scholar_queries(fetcher.config) == [{"id": "A"}]
    report = s2.get_last_s2_report()
    assert report["queries_succeeded"] == report["deferred_retry_succeeded"] == 0
    assert report["pending_queries"] == ["q1"] and report["degraded"]
