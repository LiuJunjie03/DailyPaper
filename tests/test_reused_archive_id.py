"""Cloud source-local IDs must not move history between unrelated articles."""
import pytest

from daily_paper import merge, storage
from scripts.fetch_papers import PaperFetcher


OLD = {
    "id": "journal-shared", "source": "official_journal",
    "title": "Pulsatile flow through a vascular stenosis", "authors": "Alice Smith",
    "paper_url": "https://journal.example/articles/104", "published": "2024-03-14",
    "code_link": "https://github.com/example/stenosis", "first_seen": "2024-03-14",
}
OTHER = {
    "id": OLD["id"], "source": OLD["source"],
    "title": "Aerodynamic heating during hypersonic atmospheric entry", "authors": "",
    "paper_url": "https://journal.example/articles/207", "published": "2026-05-12",
}


def test_reused_id_cannot_inherit_history_or_overwrite_archive(tmp_path):
    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["pdf_enrich"] = {"enabled": False}
    bucket = tmp_path / "2024-03.json"
    storage.write_month_json(bucket, [OLD])
    before = bucket.read_bytes()
    candidate = dict(OTHER)
    by_key = {key: [OLD] for key in merge.identity_keys(OLD)}
    fetcher._align_candidates_with_history([candidate], by_key, "2026-05-12")
    assert not candidate.get("code_link") and not candidate.get("first_seen")
    assert not candidate.get("authors")
    assert len(merge.merge_paper_list([OLD, candidate], prefinalized_prefix=1)) == 2
    with pytest.raises(RuntimeError, match="journal-shared"):
        fetcher.save_collected_papers([candidate])
    assert bucket.read_bytes() == before
    assert not (tmp_path / "2026-05.json").exists()
    assert not (tmp_path / "latest_run.json").exists()


@pytest.mark.parametrize("changes", [
    {"title": "Updated pulsatile flow through a vascular stenosis"},
    {"paper_url": "http://journal.example/articles/104/?ref=updated#abstract"},
    {"paper_url": "https://new-journal.example/paper/104"},
    {"paper_url": ""},
    {"authors": OLD["authors"]},
])
def test_corrected_title_or_moved_landing_page_still_updates(changes):
    new = dict(OTHER, **changes)
    assert merge._direct_identity_match(OLD, new, allow_primary_id=True)
    paper, = merge.merge_paper_list([OLD, new], prefinalized_prefix=1)
    assert paper["title"] == new["title"]
    assert paper["first_seen"] == OLD["first_seen"]


@pytest.mark.parametrize("key,left,right", [
    ("doi", "10.1000/test", "https://doi.org/10.1000/TEST"),
    ("arxiv_id", "2601.10001v1", "2601.10001v2"),
])
def test_reused_id_guard_preserves_strong_match(key, left, right):
    old, new = {**OLD, key: left}, {**OTHER, key: right}
    assert merge._direct_identity_match(old, new, allow_primary_id=True)
    assert len(merge.merge_paper_list([old, new], prefinalized_prefix=1)) == 1


def test_bridging_record_collapses_archived_preprint_and_formal_without_duplicate_id(tmp_path):
    """When an archived preprint and an archived formal record share neither DOI nor arXiv ID yet,
    an incoming record carrying both must collapse both slots into one without RuntimeError."""
    fetcher = PaperFetcher()
    fetcher.config["output"]["data_dir"] = str(tmp_path)
    fetcher.config["pdf_enrich"] = {"enabled": False}

    preprint = {
        "id": "2503.01273v1",
        "title": "OptMetaOpenFOAM: Large Language Model Driven Chain of Thought for Sensitivity Analysis and Parameter Optimization based on CFD",
        "authors": "Yuxuan Chen, Long Zhang, Xu Zhu, Hua Zhou, Zhuyin Ren",
        "published": "2025-03-03",
        "arxiv_id": "2503.01273",
        "arxiv_url": "http://arxiv.org/abs/2503.01273v1",
        "pdf_url": "https://arxiv.org/pdf/2503.01273v1",
        "preprint_pdf_url": "https://arxiv.org/pdf/2503.01273",
        "source": "arxiv",
        "is_preprint": True,
        "publication_type": "preprint",
        "abstract": "Detailed OptMetaOpenFOAM abstract.",
        "tags": ["流体力学", "流体力学 / 智能CFD", "流体力学 / 燃烧与传热"],
    }
    formal = {
        "id": "10.1016/j.taml.2026.100660",
        "title": "Large language model-assisted sensitivity analysis and parameter optimization in computational fluid dynamics",
        "authors": "Yuxuan Chen, Long Zhang, Xu Zhu, Hua Zhou, Zhuyin Ren",
        "published": "2026-09-01",
        "doi": "10.1016/j.taml.2026.100660",
        "arxiv_id": "",
        "source": "crossref",
        "is_preprint": False,
        "publication_type": "journal",
        "abstract": "",
        "tags": ["流体力学", "流体力学 / 智能CFD", "流体力学 / 其他"],
        "first_seen": "2026-08-08",
    }
    storage.write_month_json(tmp_path / "2025-03.json", [preprint])
    storage.write_month_json(tmp_path / "2026-09.json", [formal])

    incoming = {
        "id": "10.1016/j.taml.2026.100660",
        "title": "Large language model-assisted sensitivity analysis and parameter optimization in computational fluid dynamics",
        "authors": "Yuxuan Chen, Long Zhang, Xu Zhu, Hua Zhou, Zhuyin Ren",
        "published": "2026-09-01",
        "doi": "10.1016/j.taml.2026.100660",
        "arxiv_id": "2503.01273",
        "source": "openalex",
        "is_preprint": False,
        "publication_type": "journal",
        "abstract": "",
        "tags": ["流体力学", "流体力学 / 智能CFD", "流体力学 / 其他"],
    }
    fetcher.save_collected_papers([incoming], run_day="2026-12-15")

    mar_rows = storage.load_monthly_data(str(tmp_path), months=["2025-03"]).get("2025-03", [])
    sep_rows = storage.load_monthly_data(str(tmp_path), months=["2026-09"]).get("2026-09", [])
    assert mar_rows == []
    assert len(sep_rows) == 1
    rec = sep_rows[0]
    assert rec["id"] == "10.1016/j.taml.2026.100660"
    assert rec["previous_ids"] == ["2503.01273v1"]
    assert rec["first_seen"] == "2026-08-08"
    assert rec["abstract"] == "Detailed OptMetaOpenFOAM abstract."
    assert rec["preprint_pdf_url"] == "https://arxiv.org/pdf/2503.01273"


def test_bridge_merge_rejects_conflicting_formal_dois_or_disjoint_authors():
    """A third record must never collapse two archived records that carry distinct formal DOIs or disjoint authors."""
    left_formal = {
        "id": "10.1000/left",
        "title": "Neural solver for turbulent wakes in cylinder flow",
        "authors": "Alice Smith, Bob Lee",
        "published": "2026-05-01",
        "doi": "10.1000/left",
        "source": "crossref",
        "is_preprint": False,
    }
    right_formal = {
        "id": "10.1000/right",
        "title": "Neural solver for turbulent wakes in cylinder flow",
        "authors": "Alice Smith, Bob Lee",
        "published": "2026-06-01",
        "doi": "10.1000/right",
        "source": "crossref",
        "is_preprint": False,
    }
    noisy_title_only = {
        "id": "gs-noisy-1",
        "title": "Neural solver for turbulent wakes in cylinder flow",
        "authors": "Alice Smith, Bob Lee",
        "published": "2026-07-01",
        "source": "google_scholar",
    }
    out_diff_doi = merge.merge_paper_list([left_formal, right_formal, noisy_title_only], prefinalized_prefix=2)
    assert len(out_diff_doi) == 2

    disjoint_left = {
        "id": "2601.11111v1",
        "title": "Shared Title Physics Study",
        "authors": "Carol White",
        "published": "2026-01-01",
        "arxiv_id": "2601.11111",
        "source": "arxiv",
        "is_preprint": True,
    }
    disjoint_right = {
        "id": "10.1000/disjoint",
        "title": "Shared Title Physics Study",
        "authors": "David Brown",
        "published": "2026-03-01",
        "doi": "10.1000/disjoint",
        "source": "crossref",
        "is_preprint": False,
    }
    bad_bridge = {
        "id": "10.1000/disjoint",
        "title": "Shared Title Physics Study",
        "authors": "David Brown",
        "published": "2026-03-01",
        "doi": "10.1000/disjoint",
        "arxiv_id": "2601.11111",
        "source": "openalex",
        "is_preprint": False,
    }
    out_disjoint = merge.merge_paper_list([disjoint_left, disjoint_right, bad_bridge], prefinalized_prefix=2)
    assert len(out_disjoint) == 2
