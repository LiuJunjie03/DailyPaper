"""Regression tests for the cloud writer, staged receipts and Chinese history."""
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from daily_paper import chinese_pipeline as cp, merge, storage
from scripts import fetch_papers as fp


@pytest.fixture
def fetcher(tmp_path, monkeypatch):
    instance = fp.PaperFetcher()
    instance.config["sources"] = {"arxiv": {"enabled": True}}
    instance.config["output"]["data_dir"] = str(tmp_path)
    instance.config["pdf_enrich"] = {"enabled": False}
    monkeypatch.setattr(fp, "PaperFetcher", lambda: instance)
    monkeypatch.setattr(fp, "cascade_enrich_papers", lambda *args, **kwargs: {})
    return instance


def seed(tmp_path, fetcher, paper):
    storage.write_month_json(tmp_path / "2026-01.json", [paper])
    storage.build_month_index(str(tmp_path), classifier_version=fp.compute_classifier_version(fetcher.config))


OLD = dict(id="journal-a", title="Neural operators for turbulent flow", authors="Alice Li",
           source="official_journal", published="2026-01-15", first_seen="2026-02-02",
           code_link="https://github.com/example/turbulence")


@pytest.mark.parametrize("retitled", [False, True])
@pytest.mark.parametrize("month", ["01", "06"])
def test_stable_id_correction_moves_once_and_preserves_history(tmp_path, fetcher, retitled, month):
    seed(tmp_path, fetcher, OLD)
    candidate = dict(OLD, published=f"2026-{month}-08")
    if retitled:
        candidate["title"] = "Updated neural operators for turbulent flow"
    del candidate["first_seen"], candidate["code_link"]
    for _ in range(2):
        fetcher.save_collected_papers([candidate.copy()], allow_daily_marker=False)
        saved = storage.load_monthly_data(str(tmp_path))
        paper, = [p for rows in saved.values() for p in rows]
        assert saved[f"2026-{month}"] == [paper]
        for field in ("id", "code_link", "first_seen"):
            assert paper[field] == OLD[field]
        assert paper["title"] == candidate["title"]
        assert paper["published"] == candidate["published"]
        assert fetcher._last_run_stats["new_in_this_run"] == 0


@pytest.mark.parametrize("left,right", [
    ({"doi": "10.1016/one"}, {"doi": "10.1016/two"}),
    ({"arxiv_id": "2601.10001"}, {"arxiv_id": "2601.10002"}),
    ({"authors": "Alice Lee"}, {"authors": "Brian Wang"}),
    ({"paper_url": "https://journal.example/a"}, {"paper_url": "https://journal.example/b"}),
])
def test_distant_same_title_with_conflicting_identifiers_stays_independent(tmp_path, fetcher, left, right):
    seed(tmp_path, fetcher, {**OLD, **left})
    candidate = {**OLD, "id": "journal-b", "published": "2026-06-01", **right}
    del candidate["first_seen"]
    fetcher.save_collected_papers([candidate], allow_daily_marker=False)
    saved = storage.load_monthly_data(str(tmp_path))
    assert saved["2026-01"] == [{**OLD, **left}]
    assert saved["2026-06"][0]["first_seen"] != OLD["first_seen"]
    assert fetcher._last_run_stats["new_in_this_run"] == 1


def test_reused_id_with_conflicting_formal_doi_aborts_before_writing(tmp_path, fetcher):
    old = dict(OLD, doi="10.1016/old")
    seed(tmp_path, fetcher, old)
    with pytest.raises((ValueError, RuntimeError), match="journal-a"):
        fetcher.save_collected_papers([dict(OLD, doi="10.1016/new", published="2026-06-01")])
    assert storage.load_monthly_data(str(tmp_path)) == {"2026-01": [old]}
    assert not (tmp_path / "latest_run.json").exists()


def test_collapsed_history_does_not_turn_new_source_ids_into_archive_keys(tmp_path, fetcher):
    first = dict(OLD, id="shared", title="First new paper", source="openalex")
    second = dict(OLD, id="shared", title="Second unrelated paper", source="semantic_scholar")
    history = [dict(OLD, doi="10.1016/old"), dict(OLD, id="old-2", doi="10.1016/old")]
    merged = merge.merge_paper_list([*history, first, second], prefinalized_prefix=2)
    assert len(merged) == 3
    assert {p["title"] for p in merged if p["id"] == "shared"} == {first["title"], second["title"]}
    storage.write_month_json(tmp_path / "2026-01.json", history)
    with pytest.raises(RuntimeError, match="shared"):
        fetcher.save_collected_papers([first, second])
    assert len(storage.load_monthly_data(str(tmp_path))["2026-01"]) == 2


def test_history_cannot_lend_its_slot_to_an_unrelated_new_source_id():
    previous = dict(OLD, id="old-id", doi="10.1016/shared")
    same_paper = dict(previous, id="local", source="semantic_scholar")
    other = dict(OLD, id="local", title="Other research", source="openalex")
    merged = merge.merge_paper_list([previous, same_paper, other], prefinalized_prefix=1)
    assert len(merged) == 2


def cross_midnight(monkeypatch):
    before = datetime(2026, 12, 11, 23, 59, 59, tzinfo=timezone(timedelta(hours=8)))

    class Crossing(datetime):
        entered = False

        @classmethod
        def now(cls, tz=None):
            result = before + timedelta(seconds=2 if cls.entered else 0)
            cls.entered = True
            return result.astimezone(tz)

    monkeypatch.setattr(fp, "datetime", Crossing)


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_cli_run_crossing_midnight_keeps_single_business_day(tmp_path, fetcher, monkeypatch, staged, empty):
    rows = [] if empty else [dict(OLD, first_seen="")]
    args = ["fetch_papers.py", "--run-mode", "daily"]
    if staged:
        stage = fp.build_staged_payload(
            rows, run_mode="daily", collected_date_bj="2026-12-11", config=fetcher.config,
            source_health=[{"source": "ArXiv", "status": "empty" if empty else "ok", "count": len(rows)}],
        )
        stage["meta"]["collected_at_utc"] = "2026-12-11 15:58:00 UTC"
        path = tmp_path / "staged.json"
        path.write_text(json.dumps(stage))
        args += ["--apply-input", str(path)]
    else:
        monkeypatch.setattr(fetcher, "fetch_arxiv_papers", lambda: rows)
        monkeypatch.setattr(fp, "is_relevant_paper", lambda _: True)
    cross_midnight(monkeypatch)
    monkeypatch.setattr(sys, "argv", args)
    fp.main()
    latest = json.loads((tmp_path / "latest_run.json").read_text())
    assert latest["date"] == latest["last_daily_date"] == "2026-12-11"
    assert latest["updated_at"] == "2026-12-11 16:00:01 UTC"
    if not empty:
        assert storage.load_monthly_data(str(tmp_path))["2026-01"][0]["first_seen"] == "2026-12-11"
    if not staged:
        entry, = json.loads((tmp_path / "pipeline_health.json").read_text())["history"]
        assert entry["date"] == "2026-12-11"
        assert entry["updated_at"] == latest["updated_at"]


def test_all_skipped_cannot_replace_real_daily_health(tmp_path, fetcher, monkeypatch):
    path = tmp_path / "pipeline_health.json"
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    previous = {"history": [{"date": today, "new_count": 17, "failed_enabled_sources": ["Crossref"]}]}
    path.write_text(json.dumps(previous))
    monkeypatch.setattr(fetcher, "fetch_arxiv_papers", lambda: fp.SourceSkipped())
    fetcher.save_papers()
    assert json.loads(path.read_text()) == previous
    assert not (tmp_path / "latest_run.json").exists()


def test_collect_before_midnight_does_not_issue_tomorrows_receipt(tmp_path, fetcher, monkeypatch):
    monkeypatch.setattr(fetcher, "fetch_arxiv_papers", lambda: [])
    cross_midnight(monkeypatch)
    path = tmp_path / "stage.json"
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--collect-output", str(path)])
    fp.main()
    meta = json.loads(path.read_text())["meta"]
    assert meta["collected_date_bj"] == "2026-12-11"
    assert meta["collected_at_utc"] == "2026-12-11 16:00:01 UTC"
    monkeypatch.setattr(sys, "argv", ["fetch_papers.py", "--apply-input", str(path)])
    fp.main()
    assert not (tmp_path / "latest_run.json").exists()


def test_shared_current_chinese_id_is_not_proof_of_channel(tmp_path):
    path = tmp_path / "run.json"
    day = OLD["first_seen"]
    path.write_text(json.dumps({"run_date": day, "new_ids": [OLD["id"]]}))
    mixed = dict(OLD, source="openalex", sources=["openalex", "official_journal"])
    claimant = dict(OLD, id="other", previous_ids=["JOURNAL-A"], source="openalex")
    assert cp.collect_day_discovered_papers([mixed, claimant], day, [], path) == []
    assert cp.collect_day_discovered_papers([mixed], day, []) == []


@pytest.mark.parametrize("external_only", [False, True])
def test_legacy_chinese_primary_receipt_survives_mixed_sources_only_with_channel_proof(tmp_path, external_only):
    path = tmp_path / "run.json"
    day = OLD["first_seen"]

    def replay(record):
        storage.write_month_json(tmp_path / "2026-01.json", [record])
        cp.finalize_daily_outputs_with_stats(
            data_dir=tmp_path, day=day, timestamp=day + "T12:00:00+08:00",
            run_new_papers=[], all_candidates=[], source_counts={},
            run_json_path=path, report_path=tmp_path / "day.md",
        )
        return json.loads(path.read_text())["new_ids"]

    assert replay(OLD) == ["journal-a"]
    sources = ["openalex"] if external_only else ["openalex", "official_journal"]
    for _ in range(2):
        assert replay(dict(OLD, source="openalex", sources=sources)) == ([] if external_only else ["journal-a"])
