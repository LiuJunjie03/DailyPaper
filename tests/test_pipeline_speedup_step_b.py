"""Step B pipeline speedup tests: historical alignment, 1-3-7-30d backoff, breaker-safe attempts, classifier_version, and S2 rotation/denoising."""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest
from requests import Response

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from daily_paper import classify, enrich, http, storage
from daily_paper.sources import semantic_scholar
from generate_html import HTMLGenerator
from scripts import fetch_papers
from scripts.fetch_papers import PaperFetcher


def _make_resp(url: str, status: int, body: dict | bytes) -> Response:
    r = Response()
    r.url = url
    r.status_code = status
    r._content = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    return r


@pytest.fixture(autouse=True)
def _clean_breakers():
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()
    enrich._CASCADE_JSON_CACHE.clear()
    yield
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()
    enrich._CASCADE_JSON_CACHE.clear()


def test_backoff_schedule_1_3_7_30_max_5_and_new_doi_override():
    base = {"title": "Turbulent CFD simulation with PINN", "authors": "Zhang San", "published": "2026-12-01"}
    # attempts=0 -> immediately due
    assert enrich.is_enrichment_due(dict(base), "2026-12-08") is True

    # attempts=1 -> 1 day
    p1 = dict(base, enrich_attempts=1, enrich_last_attempt="2026-12-08")
    assert enrich.is_enrichment_due(p1, "2026-12-08") is False
    assert enrich.is_enrichment_due(p1, "2026-12-09") is True

    # attempts=2 -> 3 days
    p2 = dict(base, enrich_attempts=2, enrich_last_attempt="2026-12-08")
    assert enrich.is_enrichment_due(p2, "2026-12-10") is False
    assert enrich.is_enrichment_due(p2, "2026-12-11") is True

    # attempts=3 -> 7 days
    p3 = dict(base, enrich_attempts=3, enrich_last_attempt="2026-12-08")
    assert enrich.is_enrichment_due(p3, "2026-12-14") is False
    assert enrich.is_enrichment_due(p3, "2026-12-15") is True

    # attempts=4 -> 30 days
    p4 = dict(base, enrich_attempts=4, enrich_last_attempt="2026-12-08")
    assert enrich.is_enrichment_due(p4, "2027-01-06") is False
    assert enrich.is_enrichment_due(p4, "2027-01-07") is True

    # attempts=5 -> capped, unless newly_gained_doi=True
    p5 = dict(base, enrich_attempts=5, enrich_last_attempt="2026-12-08")
    assert enrich.is_enrichment_due(p5, "2028-01-01") is False
    assert enrich.is_enrichment_due(p5, "2026-12-08", newly_gained_doi=True) is True


def test_historical_inheritance_fills_only_missing_fields_and_skips_complete_papers(monkeypatch, tmp_path):
    reliable_abs = (
        "We present a physics-informed neural operator framework for three-dimensional compressible turbulent "
        "flow field prediction across transonic airfoil regimes with strong shock-boundary-layer interaction."
    )
    hist_record = {
        "id": "10.1017/jfm.2026.999",
        "doi": "10.1017/jfm.2026.999",
        "title": "Physics-informed neural operator for transonic airfoil turbulent flow",
        "authors": "Alice Smith, Bob Lee",
        "abstract": reliable_abs,
        "abstract_status": "enriched",
        "abstract_source": "openalex",
        "published": "2026-11-20",
        "date_status": "reliable",
        "venue": "Old Early Venue",
        "pdf_url": "https://example.org/old.pdf",
        "citation_count": 5,
        "first_seen": "2026-11-21",
        "source": "openalex",
    }
    (tmp_path / "2026-11.json").write_text(json.dumps([hist_record]), encoding="utf-8")

    # Incoming candidate lacks abstract & authors, but has newer venue, newer PDF, and higher citation_count
    incoming = {
        "id": "10.1017/jfm.2026.999",
        "doi": "10.1017/jfm.2026.999",
        "title": "Physics-informed neural operator for transonic airfoil turbulent flow",
        "authors": "",
        "abstract": "",
        "published": "2026-11-20",
        "date_status": "reliable",
        "venue": "Journal of Fluid Mechanics",
        "conference": "Journal of Fluid Mechanics",
        "pdf_url": "https://example.org/new_final.pdf",
        "citation_count": 14,
        "source": "crossref",
    }

    http_calls = []
    monkeypatch.setattr(http.requests, "get", lambda *a, **kw: http_calls.append(a))
    monkeypatch.setattr(enrich.requests, "get", lambda *a, **kw: http_calls.append(a))

    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["sources"] = {"crossref": {"enabled": True}}
    monkeypatch.setattr(fetcher, "fetch_crossref_papers", lambda: [dict(incoming)])

    collected = fetcher.collect_papers()
    assert len(collected) == 1
    rec = collected[0]
    # Inherited missing fields from historical:
    assert rec["authors"] == "Alice Smith, Bob Lee"
    assert rec["abstract"] == reliable_abs
    assert rec["first_seen"] == "2026-11-21"
    # Preserved newer non-empty fields from incoming (NOT overwritten by historical):
    assert rec["venue"] == "Journal of Fluid Mechanics"
    assert rec["pdf_url"] == "https://example.org/new_final.pdf"
    assert rec["citation_count"] == 14
    # Zero outbound enrichment HTTP calls made because historical inheritance made it complete!
    assert http_calls == []


def test_breaker_skipped_does_not_increment_attempts_and_backoff_skip_causes_zero_disk_write(monkeypatch, tmp_path):
    incomplete = {
        "id": "oa-W777",
        "title": "Turbulence closure modeling via deep neural network",
        "authors": "Chen Wei",
        "abstract": "",
        "published": "2026-12-01",
        "date_status": "reliable",
        "venue": "Acta Mechanica Sinica",
        "source": "openalex",
    }

    # 1. When all applicable providers are circuit-breaker-tripped (0 outbound HTTP calls), attempts MUST stay 0
    http.trip_openalex_circuit_breaker("x_ratelimit_remaining_0")
    http.trip_s2_circuit_breaker("consecutive_429_x3")
    monkeypatch.setattr(enrich, "_needs_crossref_enrichment", lambda _p: False)
    monkeypatch.setattr(enrich, "_needs_publisher_enrichment", lambda _p: False)
    monkeypatch.setattr(enrich, "_enrich_from_datacite", lambda _p: {})
    monkeypatch.setattr(enrich, "_enrich_from_arxiv", lambda _p: {})

    p_breaker = dict(incomplete)
    stats_breaker = enrich.cascade_enrich_papers([p_breaker], {}, delay=0, today_str="2026-12-08")
    assert stats_breaker["attempted"] == 0
    assert stats_breaker["breaker_skipped"] == 1
    assert "enrich_attempts" not in p_breaker
    assert "enrich_last_attempt" not in p_breaker

    # 2. When a real HTTP request IS sent and abstract remains missing, attempts becomes 1 and frontend strips it
    today_bj = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    http.reset_openalex_rate_limit_state()
    monkeypatch.setattr(http.requests, "get", lambda url, **kw: _make_resp(url, 200, {"results": []}))

    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["pdf_enrich"]["enabled"] = False
    fetcher.config["sources"] = {"openalex": {"enabled": True}}
    monkeypatch.setattr(fetcher, "fetch_openalex_papers", lambda: [dict(incomplete)])

    first_collected = fetcher.collect_papers()
    assert first_collected[0]["enrich_attempts"] == 1
    assert first_collected[0]["enrich_last_attempt"] == today_bj

    fe = HTMLGenerator.frontend_paper(first_collected[0])
    assert "enrich_attempts" not in fe
    assert "enrich_last_attempt" not in fe

    # First save + steady-state merge normalization
    fetcher.save_collected_papers(first_collected)

    # 3. Re-collect & save on the same day -> backoff_skipped=1, 0 HTTP calls!
    extra_calls = []
    monkeypatch.setattr(http.requests, "get", lambda url, **kw: extra_calls.append(url))
    collected_second = fetcher.collect_papers()
    assert extra_calls == []
    assert collected_second[0]["enrich_attempts"] == 1
    fetcher.save_collected_papers(collected_second)

    # Subsequent run in steady state produces ZERO disk writes to 2026-12.json (zero git diff churn)
    month_path = tmp_path / "2026-12.json"
    saved_before = month_path.read_text(encoding="utf-8")
    write_calls = []
    orig_write = Path.write_text

    def spy_write(self_p, *a, **kw):
        if self_p == month_path:
            write_calls.append(self_p)
        return orig_write(self_p, *a, **kw)

    monkeypatch.setattr(Path, "write_text", spy_write)
    collected_third = fetcher.collect_papers()
    assert extra_calls == []
    fetcher.save_collected_papers(collected_third)
    assert write_calls == []
    assert month_path.read_text(encoding="utf-8") == saved_before


def test_classifier_version_skips_untouched_historical_finalize_and_reclassifies_on_version_change(monkeypatch, tmp_path):
    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["pdf_enrich"]["enabled"] = False

    hist_papers = [
        fetch_papers._finalize_paper(
            {
                "id": f"10.1000/hist-{i}",
                "doi": f"10.1000/hist-{i}",
                "title": f"Turbulent CFD flow simulation {i}",
                "authors": "Author A",
                "published": "2026-11-10",
                "source": "crossref",
            },
            fetcher.config,
        )
        for i in range(10)
    ]
    storage.save_monthly_data({"2026-11": hist_papers}, str(tmp_path), docs_dir="")
    cur_ver = classify.compute_classifier_version(fetcher.config)
    storage.build_month_index(str(tmp_path), classifier_version=cur_ver)

    index_json = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert isinstance(index_json, list)
    assert index_json[0]["classifier_version"] == cur_ver

    # 1. Matching classifier_version -> _finalize_paper is ONLY called for the 1 incoming candidate, NOT the 10 untouched historical records!
    finalize_calls = []
    real_finalize = fetch_papers._finalize_paper

    def counting_finalize(p, cfg):
        finalize_calls.append(p.get("id"))
        return real_finalize(p, cfg)

    monkeypatch.setattr(fetch_papers, "_finalize_paper", counting_finalize)
    new_cand = {
        "id": "10.1000/new-1",
        "doi": "10.1000/new-1",
        "title": "Physics-informed neural network for airfoil flow",
        "authors": "Author B",
        "published": "2026-11-25",
        "source": "crossref",
    }
    fetcher.save_collected_papers([new_cand])
    assert finalize_calls == ["10.1000/new-1"]

    # 2. Stale classifier_version -> automatically reclassifies tampered historical tags and updates index.json version
    tampered = json.loads((tmp_path / "2026-11.json").read_text(encoding="utf-8"))
    tampered[0]["tags"] = ["OUTDATED_TAG"]
    storage.write_month_json(tmp_path / "2026-11.json", tampered)
    storage.build_month_index(str(tmp_path), classifier_version="stale_ver_0000")

    fetcher.save_collected_papers([])
    repaired = json.loads((tmp_path / "2026-11.json").read_text(encoding="utf-8"))
    assert all("OUTDATED_TAG" not in (r.get("tags") or []) for r in repaired)
    assert storage.read_stored_classifier_version(str(tmp_path)) == cur_ver


def test_s2_daily_rotation_2_5s_interval_and_cash_flow_noise_filter():
    assert http._DOMAIN_INTERVALS["api.semanticscholar.org"] == 2.5

    base_day = date(2026, 12, 8)
    offsets = {semantic_scholar.compute_s2_rotation_offset(9, today_date=base_day + timedelta(days=d)) for d in range(9)}
    assert offsets == set(range(9))

    cash_flow_paper = {
        "title": "Institutional factor modeling of investment attractiveness and cash flow modeling",
        "abstract": "Corporate finance cash flow modeling for high-tech enterprises using machine learning.",
        "venue": "Journal of Monetary Economics",
        "tags": ["流体力学", "流体力学 / 其他"],
    }
    assert classify.is_relevant_paper(cash_flow_paper) is False

    real_cfd_paper = {
        "title": "Compressible airfoil flow modeling using physics-informed neural networks",
        "abstract": "High-fidelity Navier-Stokes flow modeling around a transonic airfoil.",
        "venue": "Physics of Fluids",
    }
    assert classify.is_relevant_paper(real_cfd_paper) is True
