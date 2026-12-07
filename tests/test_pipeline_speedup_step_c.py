"""Step C pipeline speedup tests: batch vs single-paper equivalence, normalized DOI mapping,
enrichment wall-clock deadline, Crossref adaptive rate-limit headers, S2 deferred retry, and workflow timeouts."""

import copy
import json
from pathlib import Path
from typing import Dict, List

import pytest
from requests import Response
import yaml

from daily_paper import enrich, http
from daily_paper.sources import semantic_scholar
from scripts.fetch_papers import PaperFetcher


def _json_resp(url: str, status: int, body: dict | list | bytes, headers: dict | None = None) -> Response:
    r = Response()
    r.url = url
    r.status_code = status
    r._content = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    if headers:
        r.headers.update(headers)
    return r


def _to_inverted_index(text: str) -> Dict[str, List[int]]:
    inv: Dict[str, List[int]] = {}
    for pos, word in enumerate(text.split()):
        inv.setdefault(word, []).append(pos)
    return inv


@pytest.fixture(autouse=True)
def _clean_step_c_state():
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()
    semantic_scholar.reset_last_s2_report()
    enrich._CASCADE_JSON_CACHE.clear()
    yield
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()
    semantic_scholar.reset_last_s2_report()
    enrich._CASCADE_JSON_CACHE.clear()


def _run_legacy_single_paper_cascade(papers: List[Dict], today_str: str = "2026-12-08") -> List[Dict]:
    """Reference single-paper enrichment pipeline preserving pre-Step-C per-paper behavior."""
    out = copy.deepcopy(papers)
    for paper in out:
        if paper.get("_skip_enrichment") or not enrich.paper_needs_enrichment_work(paper):
            continue
        patches = []
        calls = 0
        for check_fn, run_fn in (
            (enrich._needs_crossref_enrichment, enrich._enrich_from_crossref),
            (enrich._needs_openalex_enrichment, enrich._enrich_from_openalex),
            (enrich._needs_semantic_scholar_enrichment, enrich._enrich_from_semantic_scholar),
            (enrich._needs_publisher_enrichment, enrich._enrich_from_publisher),
        ):
            if check_fn(paper):
                p_dict, n_calls = enrich._safe_enrich_with_calls(run_fn, paper)
                patches.append(p_dict)
                calls += n_calls
        for p_dict in patches:
            enrich._merge_patch(paper, p_dict)
        if not enrich._has_reliable_abstract(paper) or not enrich._has_authors(paper):
            dc_patch, dc_calls = enrich._safe_enrich_with_calls(enrich._enrich_from_datacite, paper)
            calls += dc_calls
            if dc_patch:
                enrich._merge_patch(paper, dc_patch)
        if not enrich._has_reliable_abstract(paper) or not enrich._has_authors(paper):
            ax_patch, ax_calls = enrich._safe_enrich_with_calls(enrich._enrich_from_arxiv, paper)
            calls += ax_calls
            if ax_patch:
                enrich._merge_patch(paper, ax_patch)
        if calls > 0 and enrich.paper_needs_enrichment_work(paper):
            paper["enrich_attempts"] = int(paper.get("enrich_attempts") or 0) + 1
            paper["enrich_last_attempt"] = today_str
    return out


def test_batch_enrichment_matches_single_paper_results_and_normalizes_mixed_case_dois(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    monkeypatch.setattr(enrich.time, "sleep", lambda _s: None)

    abs_p1_oa = (
        "We propose a physics-informed neural operator coupled with finite-volume conservation constraints "
        "for three-dimensional compressible turbulent flow simulation across transonic wing configurations."
    )
    abs_p1_s2 = (
        "Alternative Semantic Scholar abstract text for physics-informed neural operator coupled with "
        "finite-volume conservation constraints in transonic compressible turbulent flow simulation."
    )
    abs_p2_s2 = (
        "A differentiable Reynolds-stress turbulence closure model trained with solver-in-the-loop rollouts "
        "accurately predicts separated boundary-layer flow across high Reynolds number regimes."
    )
    abs_p3_s2 = (
        "We introduce an entropy-stable neural Riemann solver for hyperbolic conservation laws and multiphase "
        "compressible shock-interface interactions on unstructured meshes."
    )
    abs_p4_twin = (
        "Using reduced-order graph neural surrogates and sparse pressure sensors, we reconstruct unsteady "
        "vortex-induced wake flow fields around bluff bodies with quantified uncertainty."
    )

    sample_papers = [
        # Paper 1: Uppercase + https://doi.org/ prefix; Crossref + OpenAlex + S2 all return overlapping fields -> tests _merge_patch priority!
        {
            "id": "p1",
            "doi": "HTTPS://DOI.ORG/10.1016/J.JCP.2026.114769",
            "title": "Physics-informed neural operator for compressible transonic wing turbulent flow",
            "authors": "",
            "abstract": "",
            "published": "2026",
            "date_status": "approximate",
            "venue": "",
            "citation_count": None,
            "source": "openalex",
        },
        # Paper 2: Mixed-case DOI; Crossref & OpenAlex lack abstract, S2 provides reliable abstract
        {
            "id": "p2",
            "doi": "10.1063/5.0212345",
            "title": "Differentiable Reynolds-stress turbulence closure with solver-in-the-loop training",
            "authors": "Lin Tao",
            "abstract": "",
            "published": "2026-11-12",
            "date_status": "reliable",
            "venue": "",
            "citation_count": None,
            "source": "crossref",
        },
        # Paper 3: Versioned ArXiv preprint without DOI -> S2 batch resolves via ArXiv:2612.01234 and fills formal DOI + abstract
        {
            "id": "2612.01234",
            "doi": "",
            "arxiv_id": "2612.01234v2",
            "title": "Entropy-stable neural Riemann solver for multiphase shock-interface interactions",
            "authors": "",
            "abstract": "",
            "published": "2026-12-02",
            "date_status": "reliable",
            "is_preprint": True,
            "venue": "",
            "citation_count": None,
            "source": "arxiv",
        },
        # Paper 4: Paywalled journal DOI where Crossref, OpenAlex DOI, and S2 all lack abstract, falling back to OpenAlex twin-title search
        {
            "id": "p4",
            "doi": "10.1007/s00162-026-00700-1",
            "title": "Graph neural wake flow reconstruction around bluff bodies from sparse sensors",
            "authors": "Maria Gomez, David Park",
            "abstract": "",
            "published": "2026-11-18",
            "date_status": "reliable",
            "venue": "Theoretical and Computational Fluid Dynamics",
            "citation_count": 2,
            "source": "crossref",
        },
    ]

    cr_works = {
        "10.1016/j.jcp.2026.114769": {
            "DOI": "10.1016/J.JCP.2026.114769",
            "title": [sample_papers[0]["title"]],
            "author": [{"given": "Alice", "family": "Wang"}, {"given": "Bob", "family": "Chen"}],
            "published-online": {"date-parts": [[2026, 11, 28]]},
            "container-title": ["Journal of Computational Physics"],
            "is-referenced-by-count": 7,
        },
        "10.1063/5.0212345": {
            "DOI": "10.1063/5.0212345",
            "title": [sample_papers[1]["title"]],
            "container-title": ["Physics of Fluids"],
        },
        "10.1007/s00162-026-00700-1": {
            "DOI": "10.1007/s00162-026-00700-1",
            "title": [sample_papers[3]["title"]],
            "container-title": ["Theoretical and Computational Fluid Dynamics"],
        },
    }

    # OpenAlex returns mixed-case / dx.doi.org prefixed DOIs to verify normalization in batch mapping
    oa_works = {
        "10.1016/j.jcp.2026.114769": {
            "id": "https://openalex.org/W101",
            "doi": "https://doi.org/10.1016/J.JCP.2026.114769",
            "title": sample_papers[0]["title"],
            "publication_date": "2026-11-20",
            "authorships": [{"author": {"display_name": "OA Override Should Not Win"}}],
            "abstract_inverted_index": _to_inverted_index(abs_p1_oa),
            "primary_location": {"source": {"display_name": "OA Venue Should Not Win"}},
            "cited_by_count": 9,
            "ids": {"arxiv": "https://arxiv.org/abs/2610.09999"},
        },
        "10.1063/5.0212345": {
            "id": "https://openalex.org/W102",
            "doi": "http://dx.doi.org/10.1063/5.0212345",
            "title": sample_papers[1]["title"],
            "publication_date": "2026-11-12",
            "authorships": [{"author": {"display_name": "Lin Tao"}}],
            "abstract_inverted_index": None,
            "cited_by_count": 4,
        },
        "10.1007/s00162-026-00700-1": {
            "id": "https://openalex.org/W104",
            "doi": "https://doi.org/10.1007/S00162-026-00700-1",
            "title": sample_papers[3]["title"],
            "authorships": [
                {"author": {"display_name": "Maria Gomez"}},
                {"author": {"display_name": "David Park"}},
            ],
            "abstract_inverted_index": None,
            "cited_by_count": 2,
        },
    }

    oa_twin_for_p4 = {
        "id": "https://openalex.org/W104_arxiv",
        "doi": "https://doi.org/10.48550/arXiv.2609.07777",
        "title": sample_papers[3]["title"],
        "authorships": [
            {"author": {"display_name": "Maria Gomez"}},
            {"author": {"display_name": "David Park"}},
        ],
        "abstract_inverted_index": _to_inverted_index(abs_p4_twin),
    }

    s2_works = {
        "doi:10.1016/j.jcp.2026.114769": {
            "paperId": "s2-id-p1",
            "title": sample_papers[0]["title"],
            "authors": [{"name": "S2 Author"}],
            "abstract": abs_p1_s2,
            "externalIds": {"DOI": "10.1016/J.JCP.2026.114769", "ArXiv": "2610.09999"},
            "publicationDate": "2026-11-19",
            "citationCount": 15,
            "venue": "S2 Venue",
        },
        "doi:10.1063/5.0212345": {
            "paperId": "s2-id-p2",
            "title": sample_papers[1]["title"],
            "authors": [{"name": "Lin Tao"}],
            "abstract": abs_p2_s2,
            "externalIds": {"DOI": "10.1063/5.0212345"},
            "publicationDate": "2026-11-12",
            "citationCount": 6,
            "venue": "Physics of Fluids",
        },
        "arxiv:2612.01234": {
            "paperId": "s2-id-p3",
            "title": sample_papers[2]["title"],
            "authors": [{"name": "Elena Rossi"}, {"name": "Kenji Sato"}],
            "abstract": abs_p3_s2,
            "externalIds": {"ArXiv": "2612.01234", "DOI": "10.1016/J.CMA.2026.117000"},
            "publicationDate": "2026-12-02",
            "citationCount": 3,
            "venue": "Computer Methods in Applied Mechanics and Engineering",
        },
        "doi:10.1007/s00162-026-00700-1": {
            "paperId": "s2-id-p4",
            "title": sample_papers[3]["title"],
            "authors": [{"name": "Maria Gomez"}, {"name": "David Park"}],
            "abstract": "",
            "externalIds": {"DOI": "10.1007/S00162-026-00700-1"},
            "publicationDate": "2026-11-18",
            "citationCount": 2,
            "venue": "Theoretical and Computational Fluid Dynamics",
        },
    }

    call_log: List[tuple] = []

    def fake_get(url: str, params=None, timeout=20, headers=None):
        p = dict(params or {})
        call_log.append(("GET", url, p))
        if "api.crossref.org/works/" in url:
            key = enrich._norm_doi(url.split("api.crossref.org/works/", 1)[1].replace("%2F", "/").replace("%2f", "/"))
            msg = cr_works.get(key)
            return _json_resp(
                url,
                200 if msg else 404,
                {"message": msg} if msg else {},
                headers={"X-Rate-Limit-Limit": "50", "X-Rate-Limit-Interval": "1s"},
            )
        if url == "https://api.openalex.org/works/https://doi.org/10.1016%2Fj.jcp.2026.114769" or "/works/https://doi.org/" in url:
            from urllib.parse import unquote
            key = enrich._norm_doi(unquote(url.split("/works/https://doi.org/", 1)[1]))
            item = oa_works.get(key)
            return _json_resp(url, 200 if item else 404, item or {})
        if url == "https://api.openalex.org/works":
            if "filter" in p and str(p["filter"]).startswith("doi:"):
                dois = str(p["filter"])[4:].split("|")
                res = [oa_works[enrich._norm_doi(d)] for d in dois if enrich._norm_doi(d) in oa_works]
                return _json_resp(url, 200, {"results": res})
            if "search" in p:
                q_low = str(p["search"]).lower()
                if "bluff bodies" in q_low:
                    return _json_resp(url, 200, {"results": [oa_twin_for_p4]})
                return _json_resp(url, 200, {"results": []})
        if "api.semanticscholar.org/graph/v1/paper/DOI:" in url:
            from urllib.parse import unquote
            key = "doi:" + enrich._norm_doi(unquote(url.split("/paper/DOI:", 1)[1]))
            item = s2_works.get(key)
            return _json_resp(url, 200 if item else 404, item or {})
        if "api.semanticscholar.org/graph/v1/paper/ArXiv:" in url:
            from urllib.parse import unquote
            key = "arxiv:" + enrich._norm_arxiv(unquote(url.split("/paper/ArXiv:", 1)[1]))
            item = s2_works.get(key)
            return _json_resp(url, 200 if item else 404, item or {})
        if "api.semanticscholar.org/graph/v1/paper/search" in url:
            return _json_resp(url, 200, {"data": []})
        return _json_resp(url, 404, {})

    def fake_post(url: str, params=None, json=None, headers=None, timeout=30):
        ids = list((json or {}).get("ids") or [])
        call_log.append(("POST", url, ids))
        # Deliberately reverse response order to prove normalized externalIds mapping works even out-of-order
        out = []
        for qid in reversed(ids):
            if qid.startswith("DOI:"):
                out.append(s2_works.get("doi:" + enrich._norm_doi(qid[4:])))
            elif qid.startswith("ArXiv:"):
                out.append(s2_works.get("arxiv:" + enrich._norm_arxiv(qid[6:])))
            else:
                out.append(None)
        return _json_resp(url, 200, out)

    monkeypatch.setattr(http.requests, "get", fake_get)
    monkeypatch.setattr(http.requests, "post", fake_post)
    monkeypatch.setattr(enrich.requests, "get", fake_get)

    # 1. Run legacy single-paper path
    expected_single = _run_legacy_single_paper_cascade(sample_papers, today_str="2026-12-08")

    # Reset caches & counters before running new Step C batch path
    call_log.clear()
    enrich._CASCADE_JSON_CACHE.clear()
    http.reset_openalex_rate_limit_state()
    http.reset_s2_rate_limit_state()
    http.reset_domain_rate_limiters()

    # 2. Run new Step C batch cascade_enrich_papers
    actual_batch = copy.deepcopy(sample_papers)
    stats = enrich.cascade_enrich_papers(actual_batch, {"sources": {"openalex": {"enrich_doi_batch_size": 50}}}, delay=0, today_str="2026-12-08")

    # Every enriched field on all 4 sample papers MUST be 100% identical!
    assert actual_batch == expected_single

    # Spot-check _merge_patch priority on Paper 1: Crossref reliable date/authors/venue/citations beat OpenAlex & S2;
    # OpenAlex abstract beats S2 abstract; S2 fills semantic_scholar_id!
    p1 = actual_batch[0]
    assert p1["authors"] == "Alice Wang, Bob Chen"
    assert p1["published"] == "2026-11-28"
    assert p1["date_status"] == "reliable"
    assert p1["venue"] == "Journal of Computational Physics"
    assert p1["citation_count"] == 7
    assert p1["abstract"] == abs_p1_oa
    assert p1["abstract_source"] == "openalex"
    assert p1["arxiv_id"] == "2610.09999"
    assert p1["semantic_scholar_id"] == "s2-id-p1"

    # Spot-check batch compression & provider telemetry
    provs = stats["providers"]
    assert provs["OpenAlex-Batch"]["requests"] == 1
    assert provs["OpenAlex-Batch"]["candidates"] == 3
    assert provs["S2-Batch"]["requests"] == 1
    assert provs["S2-Batch"]["candidates"] == 4
    # Only Paper 4 needed Stage 2 OpenAlex twin-title search! (Paper 1 & 2 skipped 10-credit search!)
    assert provs["OpenAlex-Search"]["requests"] == 1
    assert provs["OpenAlex-Search"]["hits"] == 1


def test_enrichment_wall_clock_deadline_does_not_increment_attempts_on_timed_out_papers(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(enrich.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(enrich.time, "sleep", lambda _s: None)
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)

    papers = [
        # Paper 0: has DOI, gets Stage 1 batch + finishes Stage 2 within deadline (still missing abstract -> attempts=1)
        {
            "id": "p0",
            "doi": "10.1000/finish-ok",
            "title": "Turbulent boundary layer CFD simulation alpha",
            "authors": "Author Zero",
            "abstract": "",
            "published": "2026-12-01",
            "date_status": "reliable",
            "venue": "JFM",
            "citation_count": 1,
            "semantic_scholar_id": "s2-0",
            "source": "crossref",
        },
        # Paper 1: has DOI, gets Stage 1 batch (still missing abstract), THEN deadline expires before its Stage 2 fallback -> MUST NOT increment enrich_attempts!
        {
            "id": "p1",
            "doi": "10.1000/cutoff-midway",
            "title": "Turbulent boundary layer CFD simulation beta",
            "authors": "Author One",
            "abstract": "",
            "published": "2026-12-01",
            "date_status": "reliable",
            "venue": "JFM",
            "citation_count": 1,
            "semantic_scholar_id": "s2-1",
            "source": "crossref",
            "enrich_attempts": 2,
            "enrich_last_attempt": "2026-12-01",
        },
        # Paper 2: no DOI, untouched before deadline expires -> MUST NOT increment enrich_attempts!
        {
            "id": "p2",
            "doi": "",
            "title": "Turbulent boundary layer CFD simulation gamma",
            "authors": "Author Two",
            "abstract": "",
            "published": "2026-12-01",
            "date_status": "reliable",
            "venue": "JFM",
            "source": "openalex",
        },
    ]

    def fake_get(url: str, params=None, timeout=20, headers=None):
        p = dict(params or {})
        if "filter" in p:
            return _json_resp(url, 200, {"results": []})
        if "search" in p and "alpha" in str(p["search"]).lower():
            # Paper 0's Stage 2 runs within deadline, then DataCite/ArXiv pushes clock over 60s limit
            return _json_resp(url, 200, {"results": []})
        if "api.datacite.org" in url:
            return _json_resp(url, 200, {"data": []})
        return _json_resp(url, 200, {})

    # Advance clock ONLY after Paper 0 completes all of Stage 2 (including ArXiv)!
    def fake_arxiv_enrich(paper: Dict) -> Dict:
        clock["now"] += 75.0  # Paper 0 finishes ArXiv, then clock is at 1075.0 > deadline (1060.0)!
        http.note_thread_outbound_request(1)
        return {}

    monkeypatch.setattr(http.requests, "get", fake_get)
    monkeypatch.setattr(enrich.requests, "get", fake_get)
    monkeypatch.setattr(enrich, "_enrich_from_arxiv", fake_arxiv_enrich)

    stats = enrich.cascade_enrich_papers(
        papers,
        {"enrich": {"wall_clock_limit_seconds": 60}},
        delay=0,
        today_str="2026-12-08",
    )

    # Paper 0 completed all stages and stayed incomplete -> enrich_attempts incremented to 1
    assert papers[0]["enrich_attempts"] == 1
    assert papers[0]["enrich_last_attempt"] == "2026-12-08"

    # Paper 1 & Paper 2 were cut off by deadline -> enrich_attempts & enrich_last_attempt MUST stay untouched!
    assert stats["deadline_skipped"] == 2
    assert papers[1]["enrich_attempts"] == 2
    assert papers[1]["enrich_last_attempt"] == "2026-12-01"
    assert "enrich_attempts" not in papers[2]
    assert "enrich_last_attempt" not in papers[2]


def test_crossref_adaptive_rate_limit_header_parsing():
    # Startup conservative default: 2 workers, 0.25s spacing
    init = http.get_crossref_rate_limit_summary()
    assert init["recommended_concurrency"] == 2
    assert init["effective_spacing_s"] == 0.25

    # Polite pool headers (50 requests / 1s) -> modest concurrency 4, spacing floor 0.05s
    st_polite = http.update_crossref_rate_limit_from_headers(
        {"X-Rate-Limit-Limit": "50", "X-Rate-Limit-Interval": "1s"},
        status_code=200,
    )
    assert st_polite["headers_seen"] is True
    assert st_polite["limit"] == 50
    assert st_polite["interval_s"] == 1.0
    assert st_polite["recommended_concurrency"] == 4
    assert st_polite["effective_spacing_s"] == 0.05
    assert http._DOMAIN_INTERVALS["api.crossref.org"] == 0.05

    # Throttled pool headers (4 requests / 2s = 2 RPS) -> scales down to 1 worker, 0.75s spacing
    st_tight = http.update_crossref_rate_limit_from_headers(
        {"X-Rate-Limit-Limit": "4", "X-Rate-Limit-Interval": "2s"},
        status_code=200,
    )
    assert st_tight["recommended_concurrency"] == 1
    assert st_tight["effective_spacing_s"] == 0.75
    assert http._DOMAIN_INTERVALS["api.crossref.org"] == 0.75

    # HTTP 429 backs off spacing and forces 1 worker
    st_429 = http.update_crossref_rate_limit_from_headers({}, status_code=429)
    assert st_429["recommended_concurrency"] == 1
    assert st_429["effective_spacing_s"] == 1.5
    assert st_429["status_429"] == 1


def test_s2_deferred_retry_recovers_429_queries_gives_up_fast_if_still_429_and_skips_403(monkeypatch, tmp_path):
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    monkeypatch.setattr(semantic_scholar.time, "sleep", lambda _s: None)

    phase = {"recovered": False}
    s2_calls: List[str] = []

    def fake_s2_get(url: str, params=None, headers=None, timeout=25):
        q = (params or {}).get("query", "")
        s2_calls.append(q)
        if q == "q1":
            return _json_resp(
                url,
                200,
                {
                    "total": 1,
                    "data": [
                        {
                            "paperId": "s2-q1",
                            "title": "Physics informed neural network for turbulent flow alpha",
                            "abstract": (
                                "We develop a physics informed neural network for compressible turbulent flow "
                                "field prediction around airfoils with high accuracy across Mach regimes."
                            ),
                            "publicationDate": "2026-12-01",
                            "venue": "Journal of Fluid Mechanics",
                            "externalIds": {"DOI": "10.1017/jfm.2026.501"},
                            "authors": [{"name": "Alice"}],
                            "citationCount": 2,
                        }
                    ],
                },
            )
        if not phase["recovered"]:
            # During initial _dispatch_sources(), q2 hits long Retry-After 429 and immediately trips breaker!
            return _json_resp(url, 429, {"message": "Too Many Requests"}, headers={"Retry-After": "120"})
        # During deferred retry after enrichment, S2 quota has recovered!
        idx_num = "502" if q == "q2" else "503"
        return _json_resp(
            url,
            200,
            {
                "total": 1,
                "data": [
                    {
                        "paperId": f"s2-{q}",
                        "title": f"Fourier neural operator for turbulent CFD flow {q}",
                        "abstract": (
                            f"We present a Fourier neural operator surrogate model for three-dimensional "
                            f"turbulent CFD flow simulation ({q}) with strong generalization."
                        ),
                        "publicationDate": "2026-12-02",
                        "venue": "Computers & Fluids",
                        "externalIds": {"DOI": f"10.1016/j.compfluid.2026.{idx_num}"},
                        "authors": [{"name": "Bob"}],
                        "citationCount": 1,
                    }
                ],
            },
        )

    monkeypatch.setattr(semantic_scholar.requests, "get", fake_s2_get)

    fetcher = PaperFetcher()
    fetcher.ss_api_key = "valid-s2-key"
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["sources"] = {
        "semantic_scholar": {
            "enabled": True,
            "mode": "bulk",
            "rotation_offset": 0,
            "bulk_queries": ["q1", "q2", "q3"],
            "start_date": "2026-11-15",
            "end_date": "2026-12-08",
            "max_pages_per_query": 1,
        }
    }

    orig_enrich = fetch_papers_enrich = enrich.cascade_enrich_papers

    def enrich_and_flip_quota(*args, **kwargs):
        res = orig_enrich(*args, **kwargs)
        phase["recovered"] = True
        return res

    monkeypatch.setattr("scripts.fetch_papers.cascade_enrich_papers", enrich_and_flip_quota)

    collected = fetcher.collect_papers()
    dois = sorted(p["doi"] for p in collected)
    assert dois == [
        "10.1016/j.compfluid.2026.502",
        "10.1016/j.compfluid.2026.503",
        "10.1017/jfm.2026.501",
    ]
    rep = semantic_scholar.get_last_s2_report()
    assert rep["deferred_retry_attempted"] is True
    assert rep["deferred_retry_succeeded"] == 2
    assert rep["queries_succeeded"] == 3
    assert rep["degraded"] is False
    assert fetcher._source_health[0]["status"] == "ok"
    assert fetcher._source_health[0]["exclusive_new"] == 3

    # Subcase B: If S2 is STILL 429 during deferred retry, gives up after 1 probe with 0 retries
    http.reset_s2_rate_limit_state()
    semantic_scholar.reset_last_s2_report()
    still_429_calls = []
    monkeypatch.setattr(
        semantic_scholar.requests,
        "get",
        lambda url, params=None, **kw: (
            still_429_calls.append((params or {}).get("query")),
            _json_resp(url, 429, {"message": "Still rate limited"}),
        )[1],
    )
    with pytest.raises(RuntimeError):
        semantic_scholar.fetch_semantic_scholar_papers(fetcher.config, ss_api_key="valid-s2-key")
    calls_before_deferred = len(still_429_calls)
    assert semantic_scholar.retry_failed_semantic_scholar_queries(fetcher.config, ss_api_key="valid-s2-key") == []
    # Strictly 1 single-shot probe during deferred retry before immediately stopping!
    assert len(still_429_calls) == calls_before_deferred + 1

    # Subcase C: 403 auth_failed NEVER performs deferred retry
    http.reset_s2_rate_limit_state()
    semantic_scholar.reset_last_s2_report()
    auth_calls = []
    monkeypatch.setattr(
        semantic_scholar.requests,
        "get",
        lambda url, **kw: (auth_calls.append(url), _json_resp(url, 403, {"message": "Forbidden"}))[1],
    )
    with pytest.raises(RuntimeError):
        semantic_scholar.fetch_semantic_scholar_papers(fetcher.config, ss_api_key="bad-key")
    assert len(auth_calls) == 1
    assert semantic_scholar.retry_failed_semantic_scholar_queries(fetcher.config, ss_api_key="bad-key") == []
    assert len(auth_calls) == 1


def test_workflow_timeouts_tightened_to_60_and_120_minutes():
    wf_path = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "update-papers.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert wf["jobs"]["update-papers"]["timeout-minutes"] == 60
    assert wf["jobs"]["collect-backfill"]["timeout-minutes"] == 120
