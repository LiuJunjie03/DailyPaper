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
