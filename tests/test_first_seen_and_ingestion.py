import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import fetch_papers
from daily_paper import enrich, merge, storage
from generate_html import HTMLGenerator, compute_ingestion_stats, is_daily_ingested_paper


def _make_fetcher(data_dir: Path) -> fetch_papers.PaperFetcher:
    fetcher = fetch_papers.PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(data_dir)
    fetcher.config["pdf_enrich"]["enabled"] = False
    return fetcher


def test_same_paper_fetched_twice_keeps_original_first_seen_and_omits_new_count(tmp_path: Path, monkeypatch):
    """Running ingestion twice across different days must never overwrite first_seen, and latest_run.json must omit new_count."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    fetcher = _make_fetcher(data_dir)

    paper_day1 = {
        "id": "10.1016/j.jcp.2026.115777",
        "doi": "10.1016/j.jcp.2026.115777",
        "title": "Physics-Constrained Neural Operator for Compressible Turbulent Flows",
        "authors": "Alice Wang, Bob Chen",
        "abstract": (
            "We present a physics-constrained neural operator coupled with high-order finite-volume schemes "
            "for three-dimensional compressible turbulent flow simulation with strict conservation guarantees."
        ),
        "published": "2026-11-28",
        "venue": "Journal of Computational Physics",
        "conference": "Journal of Computational Physics",
        "is_preprint": False,
        "source": "openalex",
    }

    # Day 1: 2026-12-01
    class _Day1Datetime(fetch_papers.datetime):
        @classmethod
        def now(cls, tz=None):
            return fetch_papers.datetime(2026, 12, 1, 12, 20, 0, tzinfo=tz)

    monkeypatch.setattr(fetch_papers, "datetime", _Day1Datetime)
    fetcher.save_collected_papers([dict(paper_day1)])

    loaded_1 = storage.load_monthly_data(str(data_dir))
    assert len(loaded_1["2026-11"]) == 1
    assert loaded_1["2026-11"][0]["first_seen"] == "2026-12-01"

    lr_1 = json.loads((data_dir / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_1["date"] == "2026-12-01"
    assert "new_count" not in lr_1

    # Day 2: 2026-12-08 (even if incoming candidate has updated citation_count or a newer accidental first_seen)
    class _Day2Datetime(fetch_papers.datetime):
        @classmethod
        def now(cls, tz=None):
            return fetch_papers.datetime(2026, 12, 8, 12, 20, 0, tzinfo=tz)

    monkeypatch.setattr(fetch_papers, "datetime", _Day2Datetime)
    refetched = dict(paper_day1, citation_count=4, first_seen="2026-12-08")
    fetcher.save_collected_papers([refetched])

    loaded_2 = storage.load_monthly_data(str(data_dir))
    assert len(loaded_2["2026-11"]) == 1
    assert loaded_2["2026-11"][0]["first_seen"] == "2026-12-01"
    assert loaded_2["2026-11"][0]["citation_count"] == 4

    lr_2 = json.loads((data_dir / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_2["date"] == "2026-12-08"
    assert "new_count" not in lr_2


def test_first_seen_immutability_across_inherit_merge_and_legacy_records(tmp_path: Path):
    # 1. inherit_missing_from_historical keeps earlier historical first_seen even if candidate has newer date
    cand = {"id": "10.1016/j.jcp.2026.1", "doi": "10.1016/j.jcp.2026.1", "first_seen": "2026-12-08"}
    hist = {"id": "10.1016/j.jcp.2026.1", "doi": "10.1016/j.jcp.2026.1", "first_seen": "2026-10-15"}
    enrich.inherit_missing_from_historical(cand, hist)
    assert cand["first_seen"] == "2026-10-15"

    # 2. merge_two_papers keeps earlier preprint first_seen when formal journal version arrives later
    preprint = {
        "id": "2610.12345v1",
        "arxiv_id": "2610.12345",
        "title": "Differentiable WENO Solver for Shock-Turbulence Interaction",
        "authors": "Li Ming, Zhao Qiang",
        "published": "2026-10-10",
        "is_preprint": True,
        "source": "arxiv",
        "first_seen": "2026-10-11",
    }
    formal = {
        "id": "10.1016/j.jcp.2026.115999",
        "doi": "10.1016/j.jcp.2026.115999",
        "arxiv_id": "2610.12345",
        "title": "Differentiable WENO Solver for Shock-Turbulence Interaction",
        "authors": "Li Ming, Zhao Qiang",
        "published": "2026-12-07",
        "venue": "Journal of Computational Physics",
        "is_preprint": False,
        "source": "crossref",
        "first_seen": "2026-12-08",
    }
    merged = merge.merge_two_papers(preprint, formal)
    assert merged["first_seen"] == "2026-10-11"
    assert merged["is_preprint"] is False

    # 3. Re-fetching a pre-first_seen legacy record must NOT stamp today's date onto it
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    legacy_paper = {
        "id": "10.1017/jfm.2024.100",
        "doi": "10.1017/jfm.2024.100",
        "title": "Machine learning wall-modeled LES of high-Reynolds-number channel flow",
        "authors": "Grace Hopper",
        "abstract": "Detailed wall-modeled LES investigation with neural closure for turbulent channel flow.",
        "published": "2024-05-12",
        "venue": "Journal of Fluid Mechanics",
        "is_preprint": False,
        "source": "crossref",
        "tags": ["流体力学", "流体力学 / 智能CFD", "机器学习"],
    }
    (data_dir / "2024-05.json").write_text(json.dumps([legacy_paper], ensure_ascii=False), encoding="utf-8")
    storage.build_month_index(str(data_dir))

    fetcher = _make_fetcher(data_dir)
    fetcher.save_collected_papers([dict(legacy_paper, citation_count=12)])
    reloaded = storage.load_monthly_data(str(data_dir))["2024-05"][0]
    assert not reloaded.get("first_seen")
    assert reloaded["citation_count"] == 12


def test_compute_ingestion_stats_excludes_backfills_and_derives_from_data(tmp_path: Path):
    papers = [
        # Daily newly ingested on 2026-12-08 (published within 30 days)
        {"id": "d1", "title": "Daily 1", "published": "2026-12-07", "first_seen": "2026-12-08", "tags": ["流体力学", "机器学习"]},
        {"id": "d2", "title": "Daily boundary 30d", "published": "2026-11-08", "first_seen": "2026-12-08", "tags": ["流体力学", "机器学习"]},
        # Early-access paper discovered on 2026-12-08 with upcoming cover date -> counted!
        {"id": "d3", "title": "Daily Early Access", "published": "2027-01-15", "first_seen": "2026-12-08", "is_early_access": True, "tags": ["流体力学", "机器学习"]},
        # Historical backfills ingested on 2026-12-08 (published > 30 days ago) -> excluded!
        {"id": "bf1", "title": "Backfill 31d", "published": "2026-11-07", "first_seen": "2026-12-08", "tags": ["流体力学", "机器学习"]},
        {"id": "bf2", "title": "Backfill March", "published": "2026-03-15", "first_seen": "2026-12-08", "tags": ["流体力学", "机器学习"]},
        # Year-only incomplete publication date -> excluded!
        {"id": "inc", "title": "Year only", "published": "2026", "first_seen": "2026-12-08", "tags": ["流体力学", "机器学习"]},
        # Previous day daily ingestion (within 7d window of 2026-12-08)
        {"id": "p1", "title": "Prev day", "published": "2026-12-05", "first_seen": "2026-12-07", "tags": ["流体力学", "机器学习"]},
        # Older recorded seen date (sets min_seen_date)
        {"id": "old_seen", "title": "August daily", "published": "2026-07-28", "first_seen": "2026-07-30", "tags": ["流体力学", "机器学习"]},
    ]

    assert is_daily_ingested_paper(papers[0], "2026-12-08") is True
    assert is_daily_ingested_paper(papers[1], "2026-12-08") is True
    assert is_daily_ingested_paper(papers[2], "2026-12-08") is True
    assert is_daily_ingested_paper(papers[3], "2026-12-08") is False
    assert is_daily_ingested_paper(papers[4], "2026-12-08") is False
    assert is_daily_ingested_paper(papers[5], "2026-12-08") is False

    stats = compute_ingestion_stats(papers, reference_today="2026-12-09")
    # Even when reference_today is 2026-12-09 (e.g. before 12:17 daily build), latest_seen_date picks 2026-12-08!
    assert stats["latest_seen_date"] == "2026-12-08"
    assert stats["latest_seen_short"] == "12-08"
    assert stats["latest_seen_count"] == 3
    assert stats["seen_7d_count"] == 4  # 3 on 12-08 + 1 on 12-07
    assert stats["prev_seen_date"] == "2026-12-07"
    assert stats["min_seen_date"] == "2026-07-30"

    # Also verify HTMLGenerator ignores any bogus new_count in latest_run.json and computes from data/
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "docs"
    data_dir.mkdir()
    (data_dir / "2026-12.json").write_text(
        json.dumps(
            [
                {
                    "id": "2612.00001",
                    "title": "Neural CFD solver for compressible flow",
                    "authors": ["Ada Lovelace"],
                    "abstract": "A differentiable neural CFD solver for compressible turbulent flow.",
                    "published": "2026-12-07",
                    "first_seen": "2026-12-08",
                    "tags": ["流体力学", "流体力学 / 智能CFD", "机器学习"],
                    "source": "arxiv",
                },
                {
                    "id": "2602.00002",
                    "title": "Backfilled February neural CFD paper",
                    "authors": ["Qian Xuesen"],
                    "abstract": "A backfilled February neural CFD paper for hypersonic boundary layers.",
                    "published": "2026-02-10",
                    "first_seen": "2026-12-08",
                    "tags": ["流体力学", "流体力学 / 智能CFD", "机器学习"],
                    "source": "openalex",
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (data_dir / "latest_run.json").write_text(
        json.dumps({"date": "2026-12-08", "new_count": 9999}),
        encoding="utf-8",
    )
    gen = HTMLGenerator(data_dir=str(data_dir), output_dir=str(out_dir))
    gen.load_papers()
    built = compute_ingestion_stats(gen.papers, reference_today="2026-12-08")
    assert built["latest_seen_count"] == 1
