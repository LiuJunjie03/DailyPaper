import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from archive_guard import (
    compute_archive_metrics,
    merge_directories,
    merge_preserving_enrichments,
)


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
    (target_dir / "2026-03.json").write_text(json.dumps([base_paper]), encoding="utf-8")

    # Incoming has a formal DOI record replacing 2603.00001 without authors/abstract, a brand new paper, and a peer-review stub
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
    (incoming_dir / "2026-03.json").write_text(json.dumps([formal_update]), encoding="utf-8")
    (incoming_dir / "2026-12.json").write_text(json.dumps([new_paper, review_stub]), encoding="utf-8")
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
