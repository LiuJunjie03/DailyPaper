"""Regression cases for identity, citation and publication metadata in the cloud pipeline."""
from types import SimpleNamespace

import pytest

from daily_paper import enrich
from daily_paper.normalizer import normalize_publication_status, refresh_site_metadata
from daily_paper.sources import _citation_batch as batch, crossref_fetcher as cr
from scripts.export_to_zotero import paper_to_zotero_item


def fetch(monkeypatch, rows):
    papers = [{"id": k, "arxiv_id": aid, "title": title} for k, aid, title in (
        ("A", "2201.10001v3", "Flow around a free surface"),
        ("B", "2201.10002", "Flow around a vertical wall"),
    )]

    def send(*args, **kwargs):
        assert "externalIds" in kwargs["params"]["fields"]
        return SimpleNamespace(status_code=200, json=lambda: rows)

    monkeypatch.setattr(batch.time, "sleep", lambda _: None)
    monkeypatch.setattr(batch, "s2_request", send)
    monkeypatch.setattr(batch, "is_s2_rate_limited", lambda: False)
    return batch.batch_get_citation_counts(papers)


A = {"externalIds": {"ArXiv": "2201.10001"}, "citationCount": 0}
B = {"externalIds": {"ArXiv": "2201.10002v1"}, "citationCount": 18}


@pytest.mark.parametrize("rows,expected", [
    ([B, A], {"A": 0, "B": 18}),
    ([B], {"A": None, "B": 18}),
    ([A, A], {"A": 0, "B": None}),
    ([B, {**B, "citationCount": 19}], {"A": None, "B": None}),
    ([{"externalIds": {"ArXiv": "2309.00101"}, "citationCount": 991}, B], {"A": None, "B": 18}),
    ([{"externalIds": [], "citationCount": 1}, None], {"A": None, "B": None}),
    ([{"title": "Flow around a vertical wall", "citationCount": 3}, None], {"A": None, "B": None}),
])
def test_batch_citations_match_identifiers(monkeypatch, rows, expected):
    assert fetch(monkeypatch, rows) == expected


@pytest.mark.parametrize("value", [-1, "7", True, 2.5])
def test_invalid_citation_counts_are_not_stored(monkeypatch, value):
    assert fetch(monkeypatch, [{**A, "citationCount": value}, B]) == {"A": None, "B": 18}


def test_missing_citations_on_otherwise_complete_record_are_retryable():
    paper = dict(title="Bubbles near boundaries", authors="Anna Doe", published="2025-01-01",
                 doi="10.1234/flow", venue="Fluid Dynamics", abstract="A real abstract.", citation_count=None)
    assert enrich.paper_needs_enrichment_work(paper)
    assert not enrich.paper_needs_enrichment_work({**paper, "citation_count": 0})


def test_replacement_abstract_replaces_status_and_source_together():
    paper = {"abstract": "old snippet", "abstract_status": "unreliable_google_scholar_snippet",
             "abstract_source": "google_scholar", "scholar_snippet": "old snippet"}
    patch = {"abstract": "Full published abstract.", "abstract_status": "enriched", "abstract_source": "openalex"}
    enrich._merge_patch(paper, patch)
    assert paper == {**patch, "scholar_snippet": "old snippet"}
    enrich._merge_patch(paper, {**patch, "abstract": "Later text.", "abstract_source": "crossref"})
    assert paper["abstract"] == patch["abstract"] and paper["abstract_source"] == "openalex"


def test_accepted_crossref_record_claims_doi_only_after_validation(monkeypatch):
    good = {"DOI": "10.1234/test", "title": ["A study of turbulent flows"], "type": "journal-article",
            "published": {"date-parts": [[2026, 1, 2]]}}
    seen = set()
    monkeypatch.setattr(cr, "finalize_paper", lambda p, cfg: p)
    for record in ({**good, "title": []}, {**good, "published": {}}, {**good, "type": "editorial"}):
        assert cr._parse_crossref_item(record, "2026-01-01", "2026-02-01", {}, seen) is None
        assert not seen
    assert cr._parse_crossref_item(good, "2026-01-01", "2026-02-01", {}, seen)["id"] == "10.1234/test"
    assert cr._parse_crossref_item(good, "2026-01-01", "2026-02-01", {}, seen) is None


@pytest.mark.parametrize("clean", [enrich._clean_abstract_markup, cr._clean_abstract])
def test_cloud_abstract_cleanup_keeps_equations(clean):
    assert clean("<jats:p>For x < 2 and y > 5, CO<sub>2</sub> flows.</jats:p>") == "For x < 2 and y > 5, CO₂ flows."


def test_ssrn_record_is_not_the_article_it_was_linked_to():
    row = dict(doi="https://doi.org/10.2139/SSRN.5101644", venue="Tribology Transactions",
               publication_type="journal", is_preprint=False)
    refresh_site_metadata(row)
    assert row["is_preprint"] and row["publication_type"] == "preprint"
    assert row["venue"] == "SSRN" and row["venue_candidate"] == "Tribology Transactions"
    assert paper_to_zotero_item(row)["repository"] == "SSRN"
    assert paper_to_zotero_item({**row, "is_preprint": False, "publication_type": "journal"})["itemType"] == "preprint"


@pytest.mark.parametrize("raw,expected,ztype", [
    ("book-chapter", "book-chapter", "bookSection"), ("book", "book", "book"), ("edited-book", "book", "book"),
])
def test_crossref_books_on_site_and_in_zotero(raw, expected, ztype):
    row = dict(doi="10.1201/123", publication_types=[raw], publication_type="journal",
               venue="Numerical Methods", is_preprint=False)
    zot = paper_to_zotero_item(row)
    assert zot["itemType"] == ztype and "publicationTitle" not in zot
    if ztype == "bookSection":
        assert zot["bookTitle"] == row["venue"]
    normalize_publication_status(row)
    assert row["publication_type"] == expected and not row["is_preprint"]


def test_quarantine_keeps_the_source_record_out_of_exports_and_enrichment():
    from scripts.export_to_zotero import _eligible_papers

    held = {"id": "old", "doi": "10.1234/x", "title": "Uncertain", "identity_status": "conflict"}
    ok = {"id": "ok", "arxiv_id": "2401.12345"}
    assert not enrich.paper_needs_enrichment_work(held)
    assert _eligible_papers([held, ok]) == [ok]


def test_book_editor_keeps_credit_in_zotero():
    paper = {"authors": "Ada Smith, Bob Tam", "creator_role": "editor", "publication_type": "book"}
    assert [c["creatorType"] for c in paper_to_zotero_item(paper)["creators"]] == ["editor", "editor"]


@pytest.mark.parametrize("key", ["created", "deposited"])
def test_enrichment_retains_metadata_date_status_without_overwriting_publication_year(key):
    item = {key: {"date-parts": [[2024, 5, 12]]}}
    patch = enrich._crossref_item_to_patch({}, item)
    assert patch["date_source"] == "crossref_" + key
    assert patch["date_status"] == "metadata_" + key
    assert patch["date_precision"] == "metadata"
    assert "published" not in enrich._crossref_item_to_patch({"published": "2023"}, item)
    item[key]["date-parts"] = [[2024, 5]]
    assert "published" not in enrich._crossref_item_to_patch({"published": "2023"}, item)


def test_s2_title_alone_cannot_assign_an_identifier_to_a_doi():
    p = {"title": "Computational Fluid Dynamics Techniques", "doi": "10.5555/aaa"}
    item = {"paperId": "other", "title": p["title"], "citationCount": 123, "externalIds": {}}
    assert enrich._s2_items_to_patch(p, [item]) == ({}, False)


def test_ambiguous_batch_has_no_winner_and_unrelated_record_still_matches():
    a = {"paperId": "one", "externalIds": {"DOI": "10.5555/ABC"}}
    b = {"paperId": "two", "externalIds": {"DOI": "10.5555/abc"}}
    c = {"paperId": "three", "externalIds": {"ArXiv": "2301.12345v3"}}
    assert enrich._s2_batch_by_identifier([a, b, c, a, {"paperId": "unmapped"}]) == {"ArXiv:2301.12345": c}


@pytest.mark.parametrize("count", [False, "0", -2, 2.2, 0])
def test_count_validation_also_applies_to_enrichment(count):
    p = {"title": "Computational Fluid Dynamics Techniques", "doi": "10.5555/aaa"}
    s2 = {"paperId": "one", "title": p["title"], "citationCount": count, "externalIds": {"DOI": p["doi"]}}
    oa = {"doi": p["doi"], "cited_by_count": count, "title": p["title"]}
    cr_item = {"DOI": p["doi"], "is-referenced-by-count": count}
    for patch in [enrich._s2_items_to_patch(p, [s2])[0], enrich._crossref_item_to_patch(p, cr_item),
                  enrich._openalex_candidates_to_patch(p, [oa], exact_doi=p["doi"])]:
        assert ("citation_count" in patch) == (type(count) is int and count == 0)


@pytest.mark.parametrize("doi,repository", [
    ("10.21203/rs.3.rs-1284059/v1", "Research Square"),
    ("10.20944/preprints202401.0988.v1", "Preprints.org"),
    ("10.36227/techrxiv.175356085.57200011/v2", "TechRxiv"),
])
def test_repository_doi_cannot_inherit_a_formal_journal(doi, repository):
    from daily_paper.merge import has_formal_doi

    row = {"doi": doi, "venue": "Scientific Reports", "impact_factor": 5,
           "publication_type": "journal", "is_preprint": False}
    assert not has_formal_doi(row)
    assert paper_to_zotero_item(row)["repository"] == repository
    normalize_publication_status(row)
    assert row["is_preprint"] and row["venue"] == row["conference"] == repository
    assert row["venue_candidate"] == "Scientific Reports" and row["impact_factor"] is None


def test_disputed_links_are_retained_only_in_the_archive():
    from daily_paper import merge
    from scripts.generate_html import HTMLGenerator
    from scripts.export_to_zotero import _eligible_papers

    pre = {"id": "2607.24248v1", "source": "arxiv", "is_preprint": True, "arxiv_id": "2607.24248",
           "published": "2026-07-27", "authors": "Anna Doe", "title": "Flow near a downstream vertical wall"}
    pub = dict(pre, source="crossref", id="10.1234/a", doi="10.1234/a", is_preprint=False,
               preprint_pdf_url="https://arxiv.org/pdf/2607.24248", arxiv_url="https://arxiv.org/abs/2607.24248",
               semantic_scholar_id="shared", pending_identifiers=["arxiv_id", "semantic_scholar_id"])
    assert not merge.should_merge_papers(pre, pub)
    assert not merge.PreprintMatchIndex({"2026-07": [pre]}).find_matches(pub)
    assert len(merge.merge_paper_list([pre, pub])) == len(merge.merge_paper_list([pub, pre])) == 2
    for view in [HTMLGenerator.frontend_paper(pub), _eligible_papers([pub])[0]]:
        assert view["doi"] == pub["doi"]
        assert not any(k in view for k in ("arxiv_id", "arxiv_url", "preprint_pdf_url", "semantic_scholar_id"))
    assert "2607.24248" not in paper_to_zotero_item(pub).get("extra", "")
    assert pub["arxiv_id"] and pub["semantic_scholar_id"] and pub["preprint_pdf_url"]
    assert merge.should_merge_papers(pre, {**pub, "pending_identifiers": []})


def test_date_and_source_follow_the_winning_value_after_merge():
    from daily_paper.merge import merge_two_papers

    a = dict(id="a", published="2024-11-01", date_status="metadata_created", date_precision="month",
             citation_count=10, citation_source="openalex_work")
    b = dict(id="a", published="2023", date_status="year_only", date_precision="year", citation_count=14)
    for left, right in ((a, b), (b, a)):
        merged = merge_two_papers(left, right)
        assert merged["published"] == "2023" and merged["citation_count"] == 14
        assert "citation_source" not in merged
    assert merge_two_papers(a, dict(b, citation_count=3))["citation_source"] == "openalex_work"
