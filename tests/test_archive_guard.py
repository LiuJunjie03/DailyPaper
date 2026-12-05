import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from archive_guard import (
    apply_delta_bundle,
    compute_archive_metrics,
    extract_delta_from_papers,
    find_per_record_regressions,
    is_zero_git_ref,
    merge_directories,
    merge_preserving_enrichments,
)
from daily_paper.storage import write_month_json


def test_merge_preserving_enrichments_never_drops_authors_or_abstract():
    enriched_base = {
        "id": "10.1016/j.jcp.2026.100001",
        "doi": "10.1016/j.jcp.2026.100001",
        "title": "High-order differentiable solver for multiphase CFD",
        "authors": "Deniz A. Bezgin, Nikolaus A. Adams",
        "abstract": "We present a fully differentiable high-order finite-volume solver for compressible two-phase flows with sharp interface capturing and adjoint-consistent time integration.",
        "abstract_status": "enriched",
        "abstract_source": "crossref",
        "published": "2026-03-15",
        "venue": "Journal of Computational Physics",
        "pdf_url": "https://arxiv.org/pdf/2603.10001",
        "code_link": "https://github.com/example/solver",
        "source": "crossref",
    }
    stale_ci_record = {
        "id": "10.1016/j.jcp.2026.100001",
        "doi": "10.1016/j.jcp.2026.100001",
        "title": "High-order differentiable solver for multiphase CFD",
        "authors": "",
        "abstract": "",
        "published": "2026-03-15",
        "venue": "",
        "pdf_url": "https://doi.org/10.1016/j.jcp.2026.100001",
        "citation_count": 12,
        "source": "crossref",
    }
    merged = merge_preserving_enrichments(enriched_base, stale_ci_record)
    assert merged["authors"] == "Deniz A. Bezgin, Nikolaus A. Adams"
    assert merged["abstract"].startswith("We present a fully differentiable")
    assert merged["abstract_status"] == "enriched"
    assert merged["pdf_url"] == "https://arxiv.org/pdf/2603.10001"
    assert merged["code_link"] == "https://github.com/example/solver"
    assert merged["citation_count"] == 12


def test_delta_merge_preserves_upstream_deletions_and_field_edits_without_touching_clean_months(tmp_path: Path):
    """Simulate a 6-hour CI run where main concurrently deletes an irrelevant paper and edits tags/venue."""
    p_deleted_on_main = {
        "id": "bad-irrelevant-1",
        "title": "Unrelated agri-food study",
        "authors": "J. Doe",
        "abstract": "An unrelated study that was manually removed on main while CI was running.",
        "published": "2025-11-10",
        "source": "crossref",
    }
    p_edited_at_base = {
        "id": "10.1016/j.jcp.2026.0005",
        "doi": "10.1016/j.jcp.2026.0005",
        "title": "Solver-in-the-loop WENO scheme",
        "authors": "Alice Chen",
        "abstract": "A solver-in-the-loop WENO discretization for compressible shock-turbulence interaction.",
        "published": "2026-03-10",
        "venue": "Preprint",
        "tags": ["流体力学"],
        "citation_count": 2,
        "source": "crossref",
    }
    p_untouched_old = {
        "id": "2024-old-1",
        "title": "Untouched 2024 paper",
        "authors": "Old Author",
        "abstract": "Historical turbulent boundary layer benchmark study.",
        "published": "2024-05-01",
        "source": "arxiv",
    }
    base_snapshot = [p_deleted_on_main, p_edited_at_base, p_untouched_old]

    # CI updates citation_count on p_edited_at_base, still has p_deleted_on_main (even with bumped citation!), and fetches 1 brand-new paper
    ci_post_fetch = [
        {**p_deleted_on_main, "citation_count": 1},
        {**p_edited_at_base, "citation_count": 9},
        p_untouched_old,
        {
            "id": "2612.09999",
            "arxiv_id": "2612.09999",
            "title": "Brand new December CFD paper",
            "authors": "Bob Li",
            "abstract": "New operator learning framework for three-dimensional multiphase flow.",
            "published": "2026-12-06",
            "pdf_url": "https://arxiv.org/pdf/2612.09999",
            "source": "arxiv",
        },
    ]
    bundle = extract_delta_from_papers(base_snapshot, ci_post_fetch, latest_run={"date": "2026-12-06", "new_count": 1})
    # Untouched 2024 paper is NOT in delta
    assert len(bundle["delta_records"]) == 3

    # Meanwhile on main: p_deleted_on_main was deleted, and p_edited_at_base had its venue & tags manually fixed!
    target_dir = tmp_path / "main_data"
    write_month_json(target_dir / "2024-05.json", [p_untouched_old])
    write_month_json(
        target_dir / "2026-03.json",
        [{
            **p_edited_at_base,
            "venue": "Journal of Computational Physics",
            "tags": ["流体力学", "前沿算法", "前沿算法 / 闭环与后验训练 (SITL)"],
        }],
    )
    old_2024_mtime = (target_dir / "2024-05.json").stat().st_mtime_ns

    total, added, updated, written = apply_delta_bundle(bundle, target_dir)
    assert total == 3
    assert added == 1
    assert updated == 1
    assert written == 2  # Only 2026-03 and 2026-12 written; 2024-05 untouched!
    assert not (target_dir / "2025-11.json").exists()  # Deleted paper was NOT resurrected!
    assert (target_dir / "2024-05.json").stat().st_mtime_ns == old_2024_mtime

    march_rows = json.loads((target_dir / "2026-03.json").read_text(encoding="utf-8"))
    assert march_rows[0]["venue"] == "Journal of Computational Physics"  # Manual edit preserved!
    assert "前沿算法 / 闭环与后验训练 (SITL)" in march_rows[0]["tags"]  # Manual tags preserved!
    assert march_rows[0]["citation_count"] == 9  # CI's delta citation update applied!


def test_per_record_regression_catches_masked_abstract_loss_and_zero_ref():
    assert is_zero_git_ref("0" * 40) is True
    assert is_zero_git_ref("a368c5e") is False

    before = [
        {
            "id": "p-existing",
            "title": "Existing paper",
            "authors": "Jane Doe",
            "abstract": "A complete reliable abstract that was previously enriched and verified.",
            "published": "2026-01-01",
            "pdf_url": "https://arxiv.org/pdf/2601.00001",
        }
    ]
    # Suppose p-existing lost its abstract, while 2 brand-new papers with abstracts were added (so net abstract count went UP 1 -> 2!)
    after = [
        {
            "id": "p-existing",
            "title": "Existing paper",
            "authors": "Jane Doe",
            "abstract": "",
            "published": "2026-01-01",
            "pdf_url": "https://arxiv.org/pdf/2601.00001",
        },
        {
            "id": "p-new-1",
            "title": "New 1",
            "authors": "A",
            "abstract": "Reliable abstract one with sufficient detail.",
            "published": "2026-12-06",
        },
        {
            "id": "p-new-2",
            "title": "New 2",
            "authors": "B",
            "abstract": "Reliable abstract two with sufficient detail.",
            "published": "2026-12-06",
        },
    ]
    assert compute_archive_metrics(after)["reliable_abstracts"] > compute_archive_metrics(before)["reliable_abstracts"]
    reg = find_per_record_regressions(before, after)
    assert reg["lost_abstracts"] == ["p-existing"]


def test_merge_directories_preserves_base_records_adds_new_and_purges_review_stubs(tmp_path: Path):
    target_dir = tmp_path / "target"
    incoming_dir = tmp_path / "incoming"
    target_dir.mkdir()
    incoming_dir.mkdir()

    base_paper = {
        "id": "2603.00001",
        "arxiv_id": "2603.00001",
        "title": "Fourier neural operator for turbulent channel flow",
        "authors": "Alice Chen",
        "abstract": "An operator learning method for wall-bounded turbulent channel flow simulations with spectral accuracy.",
        "published": "2026-03-10",
        "pdf_url": "https://arxiv.org/pdf/2603.00001",
        "source": "arxiv",
    }
    write_month_json(target_dir / "2026-03.json", [base_paper])

    formal_update = {
        "id": "10.1016/j.jcp.2026.00001",
        "doi": "10.1016/j.jcp.2026.00001",
        "arxiv_id": "2603.00001",
        "title": "Fourier neural operator for turbulent channel flow",
        "authors": "",
        "abstract": "",
        "published": "2026-03-12",
        "venue": "Journal of Computational Physics",
        "source": "crossref",
    }
    new_paper = {
        "id": "2612.00009",
        "arxiv_id": "2612.00009",
        "title": "Conservative WENO scheme with neural shock sensor",
        "authors": "Bob Li",
        "abstract": "A conservative finite-volume WENO scheme embedded with a lightweight neural shock indicator.",
        "published": "2026-12-05",
        "pdf_url": "https://arxiv.org/pdf/2612.00009",
        "source": "arxiv",
    }
    review_stub = {
        "id": "10.1002/we.70042/v2/response1",
        "doi": "10.1002/we.70042/v2/response1",
        "title": 'Author response for "CFD Wind Study"',
        "published": "2026-12-05",
        "publication_types": ["peer-review"],
    }
    write_month_json(incoming_dir / "2026-03.json", [formal_update])
    write_month_json(incoming_dir / "2026-12.json", [new_paper, review_stub])
    (incoming_dir / "latest_run.json").write_text(json.dumps({"date": "2026-12-05", "new_count": 1}), encoding="utf-8")

    before = compute_archive_metrics([base_paper])
    total, added, updated = merge_directories(incoming_dir, target_dir)
    assert total == 2 and added == 1 and updated == 1

    merged_march = json.loads((target_dir / "2026-03.json").read_text(encoding="utf-8"))
    merged_dec = json.loads((target_dir / "2026-12.json").read_text(encoding="utf-8"))
    assert len(merged_march) == 1 and len(merged_dec) == 1
    assert merged_march[0]["authors"] == "Alice Chen"
    assert "2603.00001" in (merged_march[0].get("previous_ids") or []) or merged_march[0]["id"] == "2603.00001"

    after = compute_archive_metrics(merged_march + merged_dec)
    for k in ("total_papers", "non_empty_authors", "reliable_abstracts", "direct_pdfs"):
        assert after[k] >= before[k]
