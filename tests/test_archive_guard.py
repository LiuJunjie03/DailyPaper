import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from archive_guard import (
    ARTIFACT_WARN_THRESHOLD,
    apply_delta_bundle,
    compute_archive_metrics,
    extract_delta_from_papers,
    find_per_record_regressions,
    is_zero_git_ref,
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


def test_three_way_delta_merge_preserves_concurrent_same_field_edits_and_deletions(tmp_path: Path):
    """Simulate a 6-hour CI run where main deletes a paper AND edits the SAME venue field CI also touched."""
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
        "venue": "arXiv",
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

    # CI updates citation_count (2 -> 9) AND sets venue ("arXiv" -> "J. Comput. Phys. (auto)") on p_edited_at_base
    ci_post_fetch = [
        {**p_deleted_on_main, "citation_count": 1},
        {**p_edited_at_base, "citation_count": 9, "venue": "J. Comput. Phys. (auto)"},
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
    assert len(bundle["delta_records"]) == 3

    # Meanwhile on main: p_deleted_on_main was deleted, and p_edited_at_base had its venue & tags manually curated!
    summary_file = tmp_path / "step_summary.md"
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

    import os
    old_env = os.environ.get("GITHUB_STEP_SUMMARY")
    os.environ["GITHUB_STEP_SUMMARY"] = str(summary_file)
    try:
        total, added, updated, written = apply_delta_bundle(bundle, target_dir)
    finally:
        if old_env is None:
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
        else:
            os.environ["GITHUB_STEP_SUMMARY"] = old_env

    assert total == 3
    assert added == 1
    assert updated == 1
    assert written == 2  # Only 2026-03 and 2026-12 written; 2024-05 untouched!
    assert not (target_dir / "2025-11.json").exists()
    assert (target_dir / "2024-05.json").stat().st_mtime_ns == old_2024_mtime

    march_rows = json.loads((target_dir / "2026-03.json").read_text(encoding="utf-8"))
    # Manual same-field edit ("Journal of Computational Physics") beats CI's "J. Comput. Phys. (auto)" via 3-way check!
    assert march_rows[0]["venue"] == "Journal of Computational Physics"
    assert "前沿算法 / 闭环与后验训练 (SITL)" in march_rows[0]["tags"]
    assert march_rows[0]["citation_count"] == 9
    assert "3-Way Field Conflicts" in summary_file.read_text(encoding="utf-8")
    written_lr = json.loads((target_dir / "latest_run.json").read_text(encoding="utf-8"))
    assert written_lr["date"] == "2026-12-06"
    assert "new_count" not in written_lr


def test_duplicate_merge_delete_syncs_only_when_unmodified_on_main(tmp_path: Path):
    """When CI merges a preprint into a formal record (previous_ids), delete the preprint on main iff untouched."""
    preprint_a = {
        "id": "2501.11111",
        "arxiv_id": "2501.11111",
        "title": "Differentiable interface capturing",
        "authors": "Ada Lovelace",
        "abstract": "Preprint abstract for differentiable interface capturing.",
        "published": "2025-01-10",
        "source": "arxiv",
    }
    preprint_b = {
        "id": "2502.22222",
        "arxiv_id": "2502.22222",
        "title": "Adjoint turbulence closure",
        "authors": "Grace Hopper",
        "abstract": "Preprint abstract for adjoint turbulence closure.",
        "published": "2025-02-12",
        "source": "arxiv",
    }
    base = [preprint_a, preprint_b]

    formal_a = {
        "id": "10.1016/j.jcp.2026.11111",
        "doi": "10.1016/j.jcp.2026.11111",
        "arxiv_id": "2501.11111",
        "previous_ids": ["2501.11111"],
        "title": "Differentiable interface capturing",
        "authors": "Ada Lovelace",
        "abstract": "Formal journal abstract for differentiable interface capturing.",
        "published": "2026-04-01",
        "venue": "Journal of Computational Physics",
        "source": "crossref",
    }
    formal_b = {
        "id": "10.1016/j.jcp.2026.22222",
        "doi": "10.1016/j.jcp.2026.22222",
        "arxiv_id": "2502.22222",
        "previous_ids": ["2502.22222"],
        "title": "Adjoint turbulence closure",
        "authors": "Grace Hopper",
        "abstract": "Formal journal abstract for adjoint turbulence closure.",
        "published": "2026-04-02",
        "venue": "Journal of Computational Physics",
        "source": "crossref",
    }
    # Note: extract_delta sees formal_a/formal_b matching preprint_a/preprint_b by arxiv_id if single,
    # OR if BOTH formal_a and preprint_a existed at base and CI consolidated them into formal_a:
    base_with_dups = [preprint_a, formal_a_unmerged := {**formal_a, "previous_ids": []}, preprint_b, formal_b_unmerged := {**formal_b, "previous_ids": []}]
    ci_consolidated = [formal_a, formal_b]

    bundle = extract_delta_from_papers(base_with_dups, ci_consolidated)
    delete_ops = [e for e in bundle["delta_records"] if e["op"] == "delete"]
    assert {e["target_id"] for e in delete_ops} == {"2501.11111", "2502.22222"}

    # On main: preprint_a is untouched, while preprint_b was manually edited with a custom code_link!
    target_dir = tmp_path / "target"
    write_month_json(target_dir / "2025-01.json", [preprint_a])
    write_month_json(target_dir / "2025-02.json", [{**preprint_b, "code_link": "https://github.com/user/custom"}])
    write_month_json(target_dir / "2026-04.json", [formal_a_unmerged, formal_b_unmerged])

    apply_delta_bundle(bundle, target_dir)
    # Untouched preprint_a was cleanly removed; modified preprint_b was kept safe!
    assert json.loads((target_dir / "2025-01.json").read_text(encoding="utf-8")) == []
    assert len(json.loads((target_dir / "2025-02.json").read_text(encoding="utf-8"))) == 1


def test_artifact_purge_above_threshold_blocks_without_allow_prune(tmp_path: Path):
    target_dir = tmp_path / "target"
    stubs = [
        {
            "id": f"10.1002/cjce.{i}/v1/review1",
            "doi": f"10.1002/cjce.{i}/v1/review1",
            "title": f'Review for "Paper {i}"',
            "published": "2026-05-01",
            "publication_types": ["peer-review"],
        }
        for i in range(ARTIFACT_WARN_THRESHOLD + 2)
    ]
    write_month_json(target_dir / "2026-05.json", stubs)

    with pytest.raises(RuntimeError, match="Refusing to delete"):
        apply_delta_bundle({"delta_records": []}, target_dir)

    # Succeeds when allow_prune + prune_reason are explicitly provided
    total, _, _, _ = apply_delta_bundle(
        {"delta_records": []},
        target_dir,
        allow_prune=True,
        prune_reason="Approved cleanup of publisher peer-review stubs",
    )
    assert total == 0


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
