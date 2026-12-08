"""Commit 3 archive governance tests: cross-source cross-month preprint -> formal auto-merge
(Crossref / OpenAlex / Semantic Scholar / WOS), arXiv-ID-first then 3-gate title+author+year
matching, previous_ids preservation, and safety boundaries."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import merge, storage
from scripts.fetch_papers import PaperFetcher
import archive_guard


def test_cross_month_crossref_and_openalex_formal_auto_merges_historical_preprints_and_passes_archive_guard(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # Historical Month 1 (2025-09): arXiv preprint (no DOI) — will be matched via 3-gate title+author+year by Crossref JCP paper!
    hist_preprint_title_match = {
        "id": "2509.11111v1",
        "arxiv_id": "2509.11111",
        "arxiv_url": "https://arxiv.org/abs/2509.11111",
        "preprint_pdf_url": "https://arxiv.org/pdf/2509.11111",
        "title": "Entropy-stable neural flux limiters for compressible Navier-Stokes shock-turbulence interaction",
        "authors": "Marco Bellini, Claire Dupont",
        "abstract": (
            "We formulate an entropy-stable neural flux limiter embedded inside a finite-volume solver "
            "for compressible Navier-Stokes shock-turbulence interaction across high Mach numbers."
        ),
        "published": "2025-09-14",
        "first_seen": "2025-09-15",
        "is_preprint": True,
        "publication_type": "preprint",
        "source": "arxiv",
    }

    # Historical Month 2 (2025-11): OpenAlex preprint with 10.48550/arxiv.* DOI — will be matched via arXiv ID by S2 formal paper (even with slightly retitled journal title)!
    hist_preprint_arxiv_match = {
        "id": "10.48550/arxiv.2511.22222",
        "doi": "10.48550/arxiv.2511.22222",
        "arxiv_id": "",
        "title": "Learning-Based Adaptive Flow Control of Supersonic Cavity Oscillations",
        "authors": "Gohar Khokhar, Kyle Hanquist",
        "abstract": (
            "A deep reinforcement learning flow control strategy suppresses supersonic cavity pressure "
            "oscillations in unsteady RANS/LES simulations."
        ),
        "published": "2025-11-10",
        "first_seen": "2025-11-12",
        "preprint_pdf_url": "https://arxiv.org/pdf/2511.22222",
        "is_preprint": True,
        "source": "openalex",
    }

    # Historical Month 3 (2025-08): Unrelated paper by DIFFERENT authors with same title -> MUST NOT be merged!
    hist_same_title_diff_authors = {
        "id": "2508.33333v1",
        "arxiv_id": "2508.33333",
        "title": "Data-Driven Wall Modeling for Large-Eddy Simulation of Separated Flows",
        "authors": "Alice Smith, Bob Jones",
        "published": "2025-08-05",
        "is_preprint": True,
        "source": "arxiv",
    }

    storage.write_month_json(data_dir / "2025-08.json", [hist_same_title_diff_authors])
    storage.write_month_json(data_dir / "2025-09.json", [hist_preprint_title_match])
    storage.write_month_json(data_dir / "2025-11.json", [hist_preprint_arxiv_match])

    before_papers = archive_guard.load_dir_papers(data_dir)

    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(data_dir)
    fetcher.config["pdf_enrich"]["enabled"] = False

    # Incoming 2026-12 formal publications from Crossref & Semantic Scholar
    incoming_crossref_jcp = {
        "id": "10.1016/j.jcp.2026.115888",
        "doi": "10.1016/j.jcp.2026.115888",
        "title": "Entropy-stable neural flux limiters for compressible Navier–Stokes shock-turbulence interaction",
        "authors": "M. Bellini, C. Dupont",
        "abstract": "",
        "published": "2026-12-03",
        "venue": "Journal of Computational Physics",
        "conference": "Journal of Computational Physics",
        "is_preprint": False,
        "source": "crossref",
    }
    incoming_s2_aiaa = {
        "id": "10.2514/1.j069999",
        "doi": "10.2514/1.j069999",
        "arxiv_id": "2511.22222",
        "title": "Closed-Loop Reinforcement Learning Flow Control in Supersonic Cavity Flows",
        "authors": "Gohar Khokhar, Kyle Hanquist",
        "abstract": "",
        "published": "2026-12-05",
        "venue": "AIAA Journal",
        "conference": "AIAA Journal",
        "is_preprint": False,
        "source": "semantic_scholar",
    }
    incoming_diff_authors_formal = {
        "id": "10.1063/5.0399999",
        "doi": "10.1063/5.0399999",
        "title": "Data-Driven Wall Modeling for Large-Eddy Simulation of Separated Flows",
        "authors": "Chen Wei, Zhang Lei",
        "published": "2026-12-06",
        "venue": "Physics of Fluids",
        "conference": "Physics of Fluids",
        "is_preprint": False,
        "source": "openalex",
    }

    fetcher.save_collected_papers([incoming_crossref_jcp, incoming_s2_aiaa, incoming_diff_authors_formal])

    # 1. Old preprint months 2025-09 and 2025-11 were emptied/merged into 2026-12, while 2025-08 (different authors) stayed intact!
    loaded = storage.load_monthly_data(str(data_dir))
    assert len(loaded.get("2025-08", [])) == 1
    assert loaded.get("2025-09", []) == []
    assert loaded.get("2025-11", []) == []
    assert len(loaded["2026-12"]) == 3

    by_doi = {p["doi"]: p for p in loaded["2026-12"]}
    jcp = by_doi["10.1016/j.jcp.2026.115888"]
    assert jcp["is_preprint"] is False
    assert jcp["arxiv_id"] == "2509.11111"
    assert jcp["preprint_pdf_url"] == "https://arxiv.org/pdf/2509.11111"
    assert "entropy-stable neural flux limiter" in jcp["abstract"]
    assert jcp["first_seen"] == "2025-09-15"
    assert "2509.11111v1" in jcp["previous_ids"]

    aiaa = by_doi["10.2514/1.j069999"]
    assert aiaa["is_preprint"] is False
    assert aiaa["arxiv_id"] == "2511.22222"
    assert "10.48550/arxiv.2511.22222" in aiaa["previous_ids"]

    # 2. Only incoming_diff_authors_formal counted as newly_ingested (1 new paper; the 2 formal upgrades matched historical preprints!)
    # latest_run.json stores only run metadata (never new_count, which is derived directly from data/ first_seen at build time).
    assert fetcher._last_run_stats["new_in_this_run"] == 1
    latest_run = json.loads((data_dir / "latest_run.json").read_text(encoding="utf-8"))
    assert "new_count" not in latest_run
    assert latest_run["date"]

    # 3. archive_guard passes non-regression check with ZERO missing records (without --allow-prune)!
    after_papers = archive_guard.load_dir_papers(data_dir)
    regs = archive_guard.find_per_record_regressions(before_papers, after_papers)
    assert regs == {"missing_records": [], "lost_authors": [], "lost_abstracts": [], "lost_pdfs": []}
    assert archive_guard._count_absorbed_duplicates(before_papers, after_papers) == 2


def test_formal_preprint_replacement_rejects_comments_year_gaps_and_two_distinct_formal_dois():
    base_pre = {
        "id": "2301.11111v1",
        "arxiv_id": "2301.11111",
        "title": "Physics-informed neural operator for compressible turbulent channel flow",
        "authors": "Alice Wang, Bob Chen",
        "published": "2023-01-10",
        "is_preprint": True,
        "source": "arxiv",
    }
    # > 2 year gap (2023 -> 2026 = 3 years) -> held back!
    formal_3yr = {
        "id": "10.1016/j.jcp.2026.1",
        "doi": "10.1016/j.jcp.2026.1",
        "title": base_pre["title"],
        "authors": "Alice Wang, Bob Chen",
        "published": "2026-05-10",
        "venue": "JCP",
        "is_preprint": False,
        "source": "crossref",
    }
    assert merge.formal_preprint_replacement_reason(base_pre, formal_3yr) == ""

    # Comment / Reply title -> never title-merged!
    comment_pre = dict(base_pre, title="Comment on Physics-informed neural operator for turbulent flow", published="2025-05-01")
    comment_for = dict(formal_3yr, title="Comment on Physics-informed neural operator for turbulent flow", published="2026-01-01")
    assert merge.formal_preprint_replacement_reason(comment_pre, comment_for) == ""

    # Two distinct formal publisher DOIs (conference vs journal) -> never auto-merged!
    conf = dict(formal_3yr, id="10.1115/gt2025-1", doi="10.1115/gt2025-1", published="2025-06-01")
    jour = dict(formal_3yr, id="10.1115/1.4066919", doi="10.1115/1.4066919", published="2026-03-01")
    assert merge.formal_preprint_replacement_reason(conf, jour) == ""


def test_trailing_dot_doi_normalizes_and_merges_preserving_previous_ids():
    from daily_paper.text import normalize_doi

    assert normalize_doi("https://doi.org/10.4271/2026-01-5034.") == "10.4271/2026-01-5034"
    s2_rec = {
        "id": "10.4271/2026-01-5034.",
        "doi": "10.4271/2026-01-5034.",
        "arxiv_id": "2512.14467",
        "title": "Ensemble Parameter Estimation for Lumped Parameter Thermal Systems",
        "authors": "Alice Smith; Bob Lee",
        "published": "2025-12-16",
        "source": "semantic_scholar",
    }
    oa_rec = {
        "id": "10.4271/2026-01-5034",
        "doi": "10.4271/2026-01-5034",
        "arxiv_id": "2512.14467",
        "title": "Rapid Modeling of Transient Thermal Systems through Ensemble Estimation",
        "authors": "Alice Smith; Bob Lee",
        "published": "2026-05-19",
        "source": "openalex",
    }
    out = merge.merge_paper_list([s2_rec], prefinalized_prefix=1)
    out = merge.merge_paper_list(out + [oa_rec], prefinalized_prefix=1)
    assert len(out) == 1
    assert out[0]["doi"] == "10.4271/2026-01-5034"
    assert out[0]["id"] == "10.4271/2026-01-5034"
    assert "10.4271/2026-01-5034." in out[0].get("previous_ids", [])


def test_s2_deferred_retry_waits_for_last_429_even_without_breaker_trip(monkeypatch):
    from daily_paper import http
    from daily_paper.sources import semantic_scholar as s2

    http.reset_s2_rate_limit_state()
    now_t = 1000.0
    slept = []
    monkeypatch.setattr(s2.time, "monotonic", lambda: now_t)
    monkeypatch.setattr(s2.time, "sleep", lambda s: slept.append(s))

    # Simulate a single 429 during enrichment S2-Search 20s ago (breaker NOT tripped: tripped_at_monotonic is None)
    with http._S2_LOCK:
        http._S2_STATE["tripped"] = False
        http._S2_STATE["tripped_at_monotonic"] = None
        http._S2_STATE["last_429_monotonic"] = 980.0
        http._S2_STATE["last_request_monotonic"] = 995.0

    s2._LAST_S2_REPORT = {"pending_queries": ['"neural operator" + CFD'], "queries_succeeded": 8, "queries_total": 9}
    s2._LAST_S2_RETRY_CTX = {
        "active": True,
        "seen_ids": set(),
        "start_date": s2.datetime(2026, 5, 1, tzinfo=s2.timezone.utc),
        "end_date": s2.datetime(2026, 5, 31, tzinfo=s2.timezone.utc),
        "year_filter": "2026",
        "pub_date_range": "2026-05-01:2026-05-31",
        "mode": "bulk",
        "max_per_query": 100,
        "max_pages": 1,
        "stop_after_empty_pages": 1,
        "wall_clock_limit": 60,
        "endpoint": "https://api.semanticscholar.org/graph/v1/paper/search/bulk",
    }

    class DummyResp:
        status_code = 429
        headers = {}

    monkeypatch.setattr(s2, "s2_request", lambda *a, **kw: DummyResp())
    s2.retry_failed_semantic_scholar_queries({"sources": {"semantic_scholar": {}}}, min_cooldown_seconds=90.0)
    assert len(slept) == 1
    assert abs(slept[0] - 70.0) < 1e-6
