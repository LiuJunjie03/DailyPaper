"""Identity checks for metadata completion. All provider responses are local."""
from types import SimpleNamespace

import pytest

from daily_paper import enrich


TITLE = "Introduction to Computational Fluid Dynamics"
DOI = "10.5860/choice.43-4683"
OTHER = "10.1201/9781003663171-1"
AUTHOR = "Karim Ghaib"
OTHER_AUTHOR = "Naseem Uddin"
ABSTRACT = (
    "An investigation of transport equations and computational methods for turbulent flow "
    "in a channel reveals a close correspondence between two numerical schemes."
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(enrich, "is_s2_rate_limited", lambda: False)
    monkeypatch.setattr(enrich, "is_openalex_rate_limited", lambda: False)
    monkeypatch.setattr(enrich, "is_openalex_breaker_blocking", lambda _: False)
    monkeypatch.setattr(enrich, "wait_for_domain_slot", lambda _: None)
    monkeypatch.setattr(enrich, "_cascade_request_json", lambda *a, **kw: pytest.fail("unexpected HTTP"))


def candidate(provider, doi, author):
    if provider == "crossref":
        return {"title": [TITLE], "DOI": doi, "author": [{"name": author}], "abstract": ABSTRACT}
    if provider == "openalex":
        return {"id": "W1", "title": TITLE, "doi": doi, "authorships": [{"author": {"display_name": author}}],
                "abstract_inverted_index": {ABSTRACT: [0]}}
    if provider == "datacite":
        return {"attributes": {"titles": [{"title": TITLE}], "doi": doi, "creators": [{"name": author}],
                               "descriptions": [{"description": ABSTRACT}]}}
    return {"paperId": "s2id", "title": TITLE, "authors": [{"name": author}],
            "externalIds": {"DOI": doi}, "abstract": ABSTRACT, "citationCount": 99}


def search(monkeypatch, provider, paper, items):
    payload = {"crossref": {"message": {"items": items}}, "openalex": {"results": items}}.get(
        provider, {"data": items})
    monkeypatch.setattr(enrich, "_cascade_request_json", lambda *a, **kw: payload)
    return {"crossref": enrich._enrich_crossref_title_search, "openalex": enrich._enrich_openalex_title_search,
            "s2": enrich._enrich_s2_title_search, "datacite": enrich._enrich_from_datacite}[provider](paper)


@pytest.mark.parametrize("provider", ["s2", "crossref", "openalex", "datacite"])
@pytest.mark.parametrize("target_doi,returned_doi,author", [
    (DOI, OTHER, AUTHOR),
    ("", OTHER, OTHER_AUTHOR),
    ("", OTHER, "Karim Uddin"),  # Matching given name alone is not a matching author.
])
def test_title_search_rejects_conflicts_and_continues_to_valid_result(
    monkeypatch, provider, target_doi, returned_doi, author,
):
    paper = {"title": TITLE, "authors": AUTHOR, "doi": target_doi}
    wrong = candidate(provider, returned_doi, author)
    assert search(monkeypatch, provider, paper, [wrong]) == {}
    correct = candidate(provider, DOI, AUTHOR)
    patch = search(monkeypatch, provider, paper, [wrong, correct])
    assert patch["abstract"] == ABSTRACT
    assert patch.get("doi", DOI) == DOI


@pytest.mark.parametrize("provider", ["s2", "crossref", "openalex"])
def test_direct_doi_lookup_rejects_foreign_work_with_matching_title(monkeypatch, provider):
    paper = {"title": TITLE, "doi": DOI, "authors": AUTHOR}
    wrong = candidate(provider, OTHER, AUTHOR)
    payload = {"message": wrong} if provider == "crossref" else wrong
    monkeypatch.setattr(enrich, "_cascade_request_json", lambda *a, **kw: payload)
    lookup = {"s2": enrich._enrich_from_semantic_scholar, "crossref": enrich._enrich_from_crossref,
              "openalex": enrich._enrich_from_openalex}[provider]
    assert lookup(paper) == {}


@pytest.mark.parametrize("provider", ["s2", "crossref", "openalex"])
def test_normalized_exact_doi_still_wins_over_author_spelling(provider):
    paper = {"title": TITLE, "doi": DOI, "authors": AUTHOR}
    item = candidate(provider, "https://doi.org/" + DOI.upper(), "K. G.")
    if provider == "s2":
        patch, matched = enrich._s2_items_to_patch(paper, [item])
        assert matched
    elif provider == "openalex":
        patch = enrich._openalex_candidates_to_patch(paper, [item], exact_doi=DOI)
    else:
        patch = enrich._crossref_item_to_patch(paper, item)
    assert patch["abstract"] == ABSTRACT


def test_s2_arxiv_id_must_match_even_when_titles_match():
    paper = {"title": TITLE, "authors": AUTHOR, "arxiv_id": "2601.00123v3"}
    item = candidate("s2", DOI, AUTHOR)
    item["externalIds"]["ArXiv"] = "2601.00124"
    assert enrich._s2_items_to_patch(paper, [item]) == ({}, False)
    item["externalIds"]["ArXiv"] = "2601.00123v1"
    patch, matched = enrich._s2_items_to_patch(paper, [item])
    assert matched and patch["doi"] == DOI and patch["abstract"] == ABSTRACT


def test_formal_work_can_use_matching_openalex_arxiv_version(monkeypatch):
    paper = {"title": TITLE, "authors": AUTHOR, "doi": DOI}
    twin = candidate("openalex", "10.48550/arXiv.2601.00123", AUTHOR)
    patch = search(monkeypatch, "openalex", paper, [twin])
    assert patch["arxiv_id"] == "2601.00123" and patch["abstract"] == ABSTRACT
    assert "doi" not in patch
    assert search(monkeypatch, "openalex", dict(paper, arxiv_id="2601.99999"), [twin]) == {}


@pytest.mark.parametrize("returned", ["2601.99999v1", ""])
def test_arxiv_lookup_never_attributes_an_unverified_entry_to_requested_id(monkeypatch, returned):
    paper = {"title": TITLE, "arxiv_id": "2601.00123v1"}
    response = SimpleNamespace(status_code=200, text=(
        f"<feed><entry><id>https://arxiv.org/abs/{returned}</id><title>{TITLE}</title>"
        f"<author><name>{AUTHOR}</name></author><summary>{ABSTRACT}</summary></entry></feed>"
    ))
    monkeypatch.setattr(enrich.requests, "get", lambda *a, **kw: response)
    assert enrich._enrich_from_arxiv(paper) == {}
    response.text = response.text.replace("/abs/" + returned, "/abs/2601.00123v2")
    assert enrich._enrich_from_arxiv(paper)["abstract"] == ABSTRACT


@pytest.mark.parametrize("case", ["short", "reordered", "malformed", "explicit"])
def test_s2_batch_uses_verified_keys_when_positions_are_unreliable(monkeypatch, case):
    papers = [{"id": doi, "title": TITLE, "authors": AUTHOR, "doi": doi} for doi in (DOI, OTHER)]
    anonymous = candidate("s2", "", AUTHOR)
    verified = candidate("s2", OTHER, AUTHOR)
    verified["paperId"] = "correct"
    responses = {
        "short": [anonymous],
        "reordered": [verified, anonymous],
        "malformed": [dict(anonymous, externalIds=["invalid"]), verified],
        "explicit": [verified],
    }
    monkeypatch.setattr(enrich, "_cascade_s2_batch_post", lambda *a, **kw: responses[case])
    monkeypatch.setattr(enrich, "_cascade_request_json", lambda *a, **kw: {})
    monkeypatch.setattr(enrich, "_enrich_from_publisher", lambda p: {})
    monkeypatch.setattr(enrich, "_enrich_from_arxiv", lambda p: {})
    enrich.cascade_enrich_papers(papers, {}, today_str="2026-12-12")
    assert not papers[0].get("semantic_scholar_id") and not papers[0].get("abstract")
    if case == "short":
        assert not papers[1].get("semantic_scholar_id")
    else:
        assert papers[1]["semantic_scholar_id"] == "correct"


def test_arxiv_title_lookup_does_not_turn_invalid_entry_id_into_a_link(monkeypatch):
    response = SimpleNamespace(status_code=200, text=(
        f"<feed><entry><id>invalid</id><title>{TITLE}</title>"
        f"<author><name>{AUTHOR}</name></author><summary>{ABSTRACT}</summary></entry></feed>"
    ))
    monkeypatch.setattr(enrich.requests, "get", lambda *a, **kw: response)
    assert enrich._enrich_from_arxiv({"title": TITLE, "authors": AUTHOR}) == {}
