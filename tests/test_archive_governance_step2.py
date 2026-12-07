"""Commit 2 archive governance tests: 3-gate safe deduplication, formal-over-preprint primary
selection, previous_ids preservation (passing archive_guard verify without --allow-prune),
and holding conference-vs-journal / generic-title collisions in the human review manifest."""

from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import storage
import archive_guard
import deduplicate_archive


def _cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def test_deduplicate_archive_merges_preprint_into_formal_preserves_previous_ids_and_holds_ambiguous_pairs(tmp_path):
    cfg = _cfg()
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # Pair 1 (Should AUTO-MERGE): 2025-11 OpenAlex arXiv preprint (10.48550/arxiv.*) + 2026-06 Crossref formal JCP paper
    preprint = {
        "id": "10.48550/arxiv.2511.21879",
        "doi": "10.48550/arxiv.2511.21879",
        "arxiv_id": "",
        "title": "Dynamic mixed turbulence modeling using a super-resolution generative network for CFD",
        "authors": "Ludovico Nista, Christoph Schumann",
        "abstract": (
            "We introduce a super-resolution generative neural network for dynamic subgrid-scale turbulence "
            "closure modeling in large-eddy simulation of compressible flows."
        ),
        "published": "2025-11-20",
        "preprint_pdf_url": "https://arxiv.org/pdf/2511.21879",
        "is_preprint": True,
        "source": "openalex",
    }
    formal_jcp = {
        "id": "10.1016/j.jcp.2026.114999",
        "doi": "10.1016/j.jcp.2026.114999",
        "title": "Dynamic mixed turbulence modeling using a super-resolution generative network for CFD",
        "authors": "L. Nista, C. Schumann",
        "abstract": "",
        "published": "2026-06-15",
        "venue": "Journal of Computational Physics",
        "conference": "Journal of Computational Physics",
        "is_preprint": False,
        "source": "crossref",
    }

    # Pair 2 (Should HOLD FOR REVIEW): Conference proceedings DOI + Extended Journal DOI with same title & authors
    conf_ver = {
        "id": "10.1115/gt2025-82531",
        "doi": "10.1115/gt2025-82531",
        "title": "Machine-learnt turbulence closures for axial compressor wake mixing in CFD",
        "authors": "Yuri Frey Marioni, Paolo Adami",
        "published": "2025-06-10",
        "venue": "ASME Turbo Expo",
        "is_preprint": False,
        "source": "crossref",
    }
    jour_ver = {
        "id": "10.1115/1.4066919",
        "doi": "10.1115/1.4066919",
        "title": "Machine-learnt turbulence closures for axial compressor wake mixing in CFD",
        "authors": "Yuri Frey Marioni, Paolo Adami",
        "published": "2026-04-12",
        "venue": "Journal of Turbomachinery",
        "is_preprint": False,
        "source": "semantic_scholar",
    }

    # Pair 3 (Should HOLD FOR REVIEW): Same title, disjoint authors
    diff_auth_a = {
        "id": "2507.02525v1",
        "arxiv_id": "2507.02525",
        "title": "Data-Driven Transient Growth Analysis in Turbulent Channel Flow",
        "authors": "Peter Frame, Aaron Towne",
        "published": "2025-07-03",
        "is_preprint": True,
        "source": "arxiv",
    }
    diff_auth_b = {
        "id": "2509.18974v1",
        "arxiv_id": "2509.18974",
        "title": "Data-Driven Transient Growth Analysis in Turbulent Channel Flow",
        "authors": "Yin Wang, Xuerui Mao",
        "published": "2025-09-22",
        "is_preprint": True,
        "source": "arxiv",
    }

    storage.write_month_json(data_dir / "2025-06.json", [conf_ver])
    storage.write_month_json(data_dir / "2025-07.json", [diff_auth_a])
    storage.write_month_json(data_dir / "2025-09.json", [diff_auth_b])
    storage.write_month_json(data_dir / "2025-11.json", [preprint])
    storage.write_month_json(data_dir / "2026-04.json", [jour_ver])
    storage.write_month_json(data_dir / "2026-06.json", [formal_jcp])

    before_papers = archive_guard.load_dir_papers(data_dir)
    review_md = tmp_path / "review.md"
    res = deduplicate_archive.run_archive_dedup(
        data_dir,
        cfg,
        review_manifest_path=review_md,
        prune_irrelevant=False,
        dry_run=False,
    )

    assert res["auto_merged_groups"] == 1
    assert res["absorbed_records"] == 1
    assert res["review_groups"] == 2
    assert review_md.is_file()
    md_text = review_md.read_text(encoding="utf-8")
    assert "multiple_distinct_formal_dois" in md_text
    assert "disjoint_authors" in md_text

    # Verify merged JCP record kept formal DOI/venue, inherited preprint abstract/arxiv_id/PDF, and recorded previous_ids
    june_rows = storage.load_monthly_data(str(data_dir), months={"2026-06"})["2026-06"]
    assert len(june_rows) == 1
    surv = june_rows[0]
    assert surv["id"] == "10.1016/j.jcp.2026.114999"
    assert surv["doi"] == "10.1016/j.jcp.2026.114999"
    assert surv["venue"] == "Journal of Computational Physics"
    assert surv["is_preprint"] is False
    assert surv["arxiv_id"] == "2511.21879"
    assert surv["preprint_pdf_url"] == "https://arxiv.org/pdf/2511.21879"
    assert "super-resolution generative neural network" in surv["abstract"]
    assert "10.48550/arxiv.2511.21879" in surv["previous_ids"]

    # Verify archive_guard recognizes previous_ids absorption with ZERO missing records and ZERO field regressions!
    after_papers = archive_guard.load_dir_papers(data_dir)
    assert len(after_papers) == len(before_papers) - 1
    regs = archive_guard.find_per_record_regressions(before_papers, after_papers)
    assert regs == {"missing_records": [], "lost_authors": [], "lost_abstracts": [], "lost_pdfs": []}
    assert archive_guard._count_absorbed_duplicates(before_papers, after_papers) == 1
