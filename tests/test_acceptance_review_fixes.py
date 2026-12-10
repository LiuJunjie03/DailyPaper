"""Regression tests for 2026-12-10 production acceptance review (Items #1-#7 + OpenReview Item 0)."""

from __future__ import annotations

import copy
import io
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
import urllib3
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import classify, health_monitor, normalizer, outbound, storage
from daily_paper.sources import openreview_fetcher
import archive_guard
import enrich_metadata
import export_to_zotero
import reclassify_papers
import repair_publication_dates


class _CrashAfterKWrites(RuntimeError):
    """Injected crash used to simulate mid-migration write failure."""


def _read_ids_by_month(data_dir: Path) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for month, rows in storage.load_monthly_data(str(data_dir)).items():
        out[month] = {str(r["id"]) for r in rows}
    return out


# ═══════════════════════════════════════════════════════════
# Item 0: OpenReview Public_Article 字典作者与 12-31 未来占位日期
# ═══════════════════════════════════════════════════════════

def test_item0_openreview_dict_authors_and_future_dec31_date_sanitized():
    note = {
        "id": "4M28qQvIHd",
        "forum": "4M28qQvIHd",
        # 2026-12-31 UTC placeholder pdate (1798675200000), while cdate is 2026-04-01 UTC
        "pdate": 1798675200000,
        "odate": None,
        "cdate": 1775001600000,
        "tcdate": 1783407526315,
        "content": {
            "title": {"value": "Hybrid Cold-Start Recommender System for Closure Model Selection in Multiphase Flow Simulations"},
            "abstract": {"value": "Physics-informed closure selection for multiphase CFD simulations."},
            "venue": {"value": "CoRR 2026"},
            "venueid": {"value": "OpenReview.net/Public_Article"},
            "authors": {
                "value": [
                    {"fullname": "Susann Hänsch", "username": ""},
                    {"fullname": "Rodrigo Alves", "username": "~Rodrigo_Alves1"},
                ]
            },
            "pdf": {"value": "https://arxiv.org/pdf/2604.09112v1"},
        },
    }
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    paper = openreview_fetcher._parse_openreview_note(
        note, "2026-01-01", "2026-12-31", cfg, set()
    )
    assert paper is not None
    assert paper["id"] == "2604.09112"
    assert paper["authors"] == "Susann Hänsch; Rodrigo Alves"
    assert "fullname" not in paper["authors"]
    assert paper["published"] == "2026-04-01"
    assert paper["date_status"] == "approximate"
    assert paper["date_precision"] == "month"
    assert paper["published_raw"] == "2026-04"

    # sanitize_authors_string also rescues legacy already-stringified dict reprs
    dirty = "{'fullname': 'Paul Hill', 'username': 'https://orcid.org/1'}; {'fullname': 'Alin Achim', 'username': ''}"
    assert normalizer.sanitize_authors_string(dirty) == "Paul Hill; Alin Achim"


# ═══════════════════════════════════════════════════════════
# Item 1: 跨桶互换 / 链式迁移 / 迁入空桶 崩溃可恢复
# ═══════════════════════════════════════════════════════════

@pytest.mark.parametrize("scenario", ["swap", "chain", "into_empty"])
def test_item1_cross_bucket_migration_crash_recovery_preserves_every_id(tmp_path, monkeypatch, scenario):
    if scenario == "swap":
        initial = {
            "2024-01": [{"id": "A", "title": "Paper A", "published": "2024", "doi": "10.1/a"}],
            "2025-01": [{"id": "B", "title": "Paper B", "published": "2025", "doi": "10.1/b"}],
        }
        moves = {"A": ("2025-01-10", "2025-01"), "B": ("2024-01-15", "2024-01")}
    elif scenario == "chain":
        initial = {
            "2024-01": [{"id": "A", "title": "Paper A", "published": "2024", "doi": "10.1/a"}],
            "2024-02": [{"id": "B", "title": "Paper B", "published": "2024", "doi": "10.1/b"}],
            "2024-03": [{"id": "C", "title": "Paper C", "published": "2024", "doi": "10.1/c"}],
        }
        moves = {
            "A": ("2024-02-11", "2024-02"),
            "B": ("2024-03-12", "2024-03"),
            "C": ("2024-04-13", "2024-04"),
        }
    else:
        initial = {
            "2024-unk": [{"id": "A", "title": "Paper A", "published": "2024", "doi": "10.1/a"}],
        }
        moves = {"A": ("2024-05-20", "2024-05")}

    expected_buckets: dict[str, set[str]] = {}
    for old_m, rows in initial.items():
        for rec in rows:
            _, dest_m = moves[rec["id"]]
            expected_buckets.setdefault(dest_m, set()).add(rec["id"])
    all_expected_ids = {rec["id"] for rows in initial.values() for rec in rows}

    def fake_repair(paper):
        pub, _ = moves[paper["id"]]
        return {"published": pub, "publication_date_source": "crossref"}

    for crash_after in (1, 2):
        case_dir = tmp_path / f"{scenario}_crash_{crash_after}"
        storage.save_monthly_data(copy.deepcopy(initial), str(case_dir), docs_dir="")
        storage.build_month_index(str(case_dir), classifier_version="v-test")

        real_write_month = storage.write_month_json
        real_unlink = Path.unlink
        write_calls = 0

        def crashing_write(path, rows):
            nonlocal write_calls
            write_calls += 1
            if write_calls == crash_after:
                raise _CrashAfterKWrites(f"crash on step #{crash_after}: {Path(path).name}")
            return real_write_month(path, rows)

        def crashing_unlink(self_path, missing_ok=False):
            nonlocal write_calls
            if scenario == "into_empty" and self_path.name == "2024-unk.json" and storage.MIGRATION_JOURNAL_NAME not in str(self_path):
                write_calls += 1
                if write_calls == crash_after:
                    raise _CrashAfterKWrites(f"crash on unlink step #{crash_after}: {self_path.name}")
            return real_unlink(self_path, missing_ok=missing_ok)

        with patch.object(storage, "write_month_json", side_effect=crashing_write), patch.object(
            Path, "unlink", autospec=True, side_effect=crashing_unlink
        ):
            with pytest.raises(_CrashAfterKWrites):
                repair_publication_dates.repair_dates_in_directory(case_dir, repair_fn=fake_repair)

        assert (case_dir / storage.MIGRATION_JOURNAL_NAME).is_file()

        # Re-running repair_dates_in_directory (without crash) must auto-recover journal & preserve all IDs!
        repair_publication_dates.repair_dates_in_directory(case_dir, repair_fn=fake_repair)
        assert not (case_dir / storage.MIGRATION_JOURNAL_NAME).exists()

        actual = _read_ids_by_month(case_dir)
        actual_all_ids = [pid for s in actual.values() for pid in s]
        assert sorted(actual_all_ids) == sorted(all_expected_ids)
        for m, ids in expected_buckets.items():
            assert actual.get(m, set()) == ids

        idx = json.loads((case_dir / "index.json").read_text(encoding="utf-8"))
        assert sum(entry["count"] for entry in idx) == len(all_expected_ids)


# ═══════════════════════════════════════════════════════════
# Item 2 & 6: enrich_metadata 迁桶 + 元旦逻辑 + 并发锁定保护
# ═══════════════════════════════════════════════════════════

def test_item2_and_6_enrich_metadata_jan1_branch_migration_and_concurrent_reclassify(tmp_path, monkeypatch):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    enricher = enrich_metadata.MetadataEnricher(data_dir=tmp_path, delay=0)

    # 1) Jan-1 placeholder logic: real arXiv & Crossref day-precision preserved; unverified placeholder selected
    assert enricher.needs_date_enrichment({"published": "2026-01-01", "date_source": "arxiv", "date_status": "approximate"}) is False
    assert enricher.needs_date_enrichment({"published": "2026-01-01", "date_source": "crossref_doi", "date_precision": "day", "date_status": "approximate"}) is False
    assert enricher.needs_date_enrichment({"published": "2026-01-01", "date_source": "openalex", "date_status": "approximate"}) is True
    assert enricher.needs_date_enrichment({"published": "2026-01-01", "date_source": "", "date_status": "approximate"}) is True
    assert enricher.needs_date_enrichment({"published": "2026-01-01", "date_source": "crossref", "date_status": "reliable"}) is False

    # 2) Prepare archive in 2025-unk & 2025-02, simulate concurrent reclassify running during slow HTTP fetch
    p_migrate = {
        "id": "p-year-only",
        "title": "Physics-informed neural operator for Navier-Stokes turbulence",
        "authors": "A. Author",
        "abstract": "Turbulence closure with neural operators.",
        "published": "2025",
        "date_status": "year_only",
        "doi": "10.1016/j.jcp.2025.100",
        "tags": [],
    }
    p_same_month = {
        "id": "p-tagged-concurrently",
        "title": "Large eddy simulation of compressible turbulent boundary layer",
        "authors": "B. Author",
        "abstract": "LES of supersonic turbulent boundary layer.",
        "published": "2025-05-11",
        "date_status": "reliable",
        "abstract_status": "unreliable_google_scholar_snippet",
        "tags": [],
    }
    p_reclassify_only = {
        "id": "p-reclassify-only",
        "title": "Extending deep learning U-Net architecture for predicting unsteady fluid flows in microchannels",
        "authors": "C. Author",
        "abstract": "Deep learning surrogate model for fluid dynamics velocity field prediction using Lattice Boltzmann simulation data for unsteady fluid flows in microchannels.",
        "published": "2025-05-12",
        "date_status": "reliable",
        "abstract_status": "complete",
        "tags": [],
    }
    storage.save_monthly_data(
        {"2025-unk": [p_migrate], "2025-05": [p_same_month, p_reclassify_only]},
        str(tmp_path),
        docs_dir="",
    )
    storage.build_month_index(str(tmp_path), classifier_version="old-ver")

    # Concurrent reclassify finishes while enrich_metadata is waiting on slow network lookup
    def slow_date_fetcher(paper):
        reclassify_papers.reclassify(str(tmp_path), cfg)
        return ("2025-05-19", {"date_source": "crossref_doi"})

    monkeypatch.setattr(enrich_metadata, "DATE_FETCHERS", [slow_date_fetcher])
    monkeypatch.setattr(
        enrich_metadata,
        "ABSTRACT_FETCHERS",
        [lambda p: ("Improved LES abstract for supersonic boundary layers.", {"abstract_source": "crossref"})],
    )

    enricher.run(dry_run=False)

    disk = storage.load_monthly_data(str(tmp_path))
    assert "2025-unk" not in disk
    assert {r["id"] for r in disk["2025-05"]} == {"p-year-only", "p-tagged-concurrently", "p-reclassify-only"}

    by_id = {r["id"]: r for r in disk["2025-05"]}
    # Both enricher updates AND concurrent reclassify tags preserved!
    assert by_id["p-year-only"]["published"] == "2025-05-19"
    assert by_id["p-year-only"]["date_precision"] == "day"
    assert "流体力学 / 智能CFD" in by_id["p-year-only"]["tags"]
    assert by_id["p-tagged-concurrently"]["abstract"].startswith("Improved LES abstract")
    assert "流体力学" in by_id["p-tagged-concurrently"]["tags"]
    assert len(by_id["p-tagged-concurrently"]["tags"]) >= 2
    assert "流体力学 / 智能CFD" in by_id["p-reclassify-only"]["tags"]

    idx = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert len(idx) == 1 and idx[0]["month"] == "2025-05" and idx[0]["count"] == 3


# ═══════════════════════════════════════════════════════════
# Item 3: 真实 requests.Response 流式无 charset PDF 不再误报失败
# ═══════════════════════════════════════════════════════════

def test_item3_streaming_pdf_response_without_charset_never_triggers_stream_consumed(monkeypatch):
    pdf_bytes = b"%PDF-1.5\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
    monkeypatch.setattr(
        outbound.socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(outbound.socket.AF_INET, outbound.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def make_real_streaming_pdf_resp(url, **kwargs):
        raw_http = urllib3.response.HTTPResponse(
            body=io.BytesIO(pdf_bytes),
            headers={"Content-Type": "application/pdf"},
            status=200,
            preload_content=False,
        )
        resp = requests.Response()
        resp.status_code = 200
        resp.url = url
        resp.headers = requests.structures.CaseInsensitiveDict({"Content-Type": "application/pdf"})
        resp.encoding = None
        resp.raw = raw_http
        return resp

    fetched = outbound.safe_fetch_outbound_response(
        "https://example.org/open-access/paper.pdf",
        max_bytes=1024 * 1024,
        require_pdf_magic=True,
        http_get=make_real_streaming_pdf_resp,
    )
    assert fetched is not None
    raw_out, enc, final_url = fetched
    assert raw_out == pdf_bytes
    assert enc == "binary"
    assert final_url == "https://example.org/open-access/paper.pdf"

    # End-to-end Zotero exporter attachment download + upload path
    captured_bytes: list[bytes] = []

    class _FakeZot:
        def all_collections(self, **kw):
            return []

        def items(self, **kw):
            return []

        def create_items(self, payload):
            return {"successful": {"0": {"key": "P1", "version": 1, "data": payload[0]}}, "failed": {}}

        def children(self, key, **kw):
            return []

        def attachment_simple(self, files, parentid=None):
            captured_bytes.append(Path(files[0]).read_bytes())
            return {"success": [{"key": "ATT1"}], "failure": [], "unchanged": []}

    paper = {
        "id": "p-pdf-stream",
        "title": "Streaming PDF Without Charset",
        "authors": "A. Author",
        "published": "2026-12-08",
        "doi": "10.1016/j.jcp.2026.9001",
        "pdf_url": "https://example.org/open-access/paper.pdf",
        "publication_type": "journal",
        "is_preprint": False,
        "tags": ["流体力学 / 智能CFD"],
    }
    rep = export_to_zotero.export_papers_to_zotero(
        [paper],
        _FakeZot(),
        download_pdf_fn=lambda p: export_to_zotero.download_pdf_for_paper(p, http_get=make_real_streaming_pdf_resp),
        sleep_seconds=0,
    )
    assert rep["attachment_succeeded"] == 1
    assert rep["attachment_failed"] == 0
    assert rep["attachment_download_failed"] == 0
    assert captured_bytes == [pdf_bytes]


# ═══════════════════════════════════════════════════════════
# Item 4: U-Net + LBM 微通道智能 CFD 论文配对真实医学分割负例
# ═══════════════════════════════════════════════════════════

def test_item4_unet_lbm_microchannel_cfd_rescued_while_medical_segmentation_stays_excluded():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfd_pos = {
        "id": "10.1615/TFEC2025.ml.055517",
        "title": "Extending deep learning U-Net architecture for predicting unsteady fluid flows in textured microchannels",
        "abstract": (
            "In this study, we have explored an application of deep learning architecture of the U-Net model, "
            "originally designed for biomedical image segmentation, in a regression analysis aimed at predicting "
            "fluid flows through textured microchannels. The data for this analysis is generated using the "
            "lattice Boltzmann method through extensive simulations, capturing the intricate behaviors of fluid "
            "dynamics in a microscale environment. A parametric analysis of the U-Net with attention mechanism "
            "showed that the velocity field prediction is contingent upon the solid-fluid interaction parameter "
            "and surface wettability. The U-Net equipped with an attention mechanism predicts the velocity "
            "magnitude and components for textured microchannels with an average error of 5.18%."
        ),
        "venue": "Proceeding of 10th Thermal and Fluids Engineering Conference",
        "doi": "10.1615/TFEC2025.ml.055517",
    }
    cfd_pos["tags"] = classify.classify_paper(cfd_pos, cfg)
    assert classify.is_relevant_paper(cfd_pos) is True
    assert "流体力学 / 智能CFD" in cfd_pos["tags"]

    med_neg_1 = {
        "id": "10.82444/warw.33742540",
        "title": "Medical image segmentation using edge-based active contours.",
        "abstract": "Edge-based active contour evolution for MRI and CT biomedical image segmentation.",
    }
    med_neg_2 = {
        "id": "10.3389/fradi.2026.1913575",
        "title": "AV-MapNet: geodesic vessel tokenization and sequential refinement for retinal vessel segmentation",
        "abstract": "Deep network for retinal vessel segmentation and artery/vein classification in fundus images.",
    }
    for neg in (med_neg_1, med_neg_2):
        neg["tags"] = classify.classify_paper(neg, cfg)
        assert classify.is_relevant_paper(neg) is False


# ═══════════════════════════════════════════════════════════
# Item 5: 同日逆序 / 跨日迟到 / 重复重放均不倒退时间戳与分类器版本
# ═══════════════════════════════════════════════════════════

@pytest.mark.parametrize(
    "case_name,incoming_lr",
    [
        (
            "same_day_older",
            {
                "date": "2026-12-10",
                "last_daily_date": "2026-12-10",
                "updated_at": "2026-12-10 09:00:00 UTC",
                "classifier_version": "ver-0900",
                "run_mode": "daily",
            },
        ),
        (
            "older_day",
            {
                "date": "2026-12-09",
                "last_daily_date": "2026-12-09",
                "updated_at": "2026-12-09 23:00:00 UTC",
                "classifier_version": "ver-prevday",
                "run_mode": "daily",
            },
        ),
        (
            "duplicate_same",
            {
                "date": "2026-12-10",
                "last_daily_date": "2026-12-10",
                "updated_at": "2026-12-10 12:00:00 UTC",
                "classifier_version": "ver-1200",
                "run_mode": "daily",
            },
        ),
    ],
)
def test_item5_monotonic_latest_run_and_index_version_against_out_of_order_deltas(tmp_path, case_name, incoming_lr):
    storage.save_monthly_data(
        {"2026-12": [{"id": "p1", "title": "CFD Flow", "published": "2026-12-10"}]},
        str(tmp_path),
        docs_dir="",
    )
    existing_lr = {
        "date": "2026-12-10",
        "last_daily_date": "2026-12-10",
        "updated_at": "2026-12-10 12:00:00 UTC",
        "classifier_version": "ver-1200",
        "run_mode": "daily",
    }
    (tmp_path / "latest_run.json").write_text(json.dumps(existing_lr), encoding="utf-8")
    storage.build_month_index(str(tmp_path), classifier_version="ver-1200")

    merged_direct = archive_guard.merge_latest_run_monotonic(existing_lr, incoming_lr)
    assert merged_direct["updated_at"] == "2026-12-10 12:00:00 UTC"
    assert merged_direct["classifier_version"] == "ver-1200"

    archive_guard.apply_delta_bundle({"delta_records": [], "latest_run": incoming_lr}, tmp_path)
    lr_after = json.loads((tmp_path / "latest_run.json").read_text(encoding="utf-8"))
    idx_after = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert lr_after["date"] == "2026-12-10"
    assert lr_after["updated_at"] == "2026-12-10 12:00:00 UTC"
    assert lr_after["classifier_version"] == "ver-1200"
    assert idx_after[0]["classifier_version"] == "ver-1200"


# ═══════════════════════════════════════════════════════════
# Item 7: 当日已启用来源零成功告警（0/10 告警 vs 0/0 不误报）
# ═══════════════════════════════════════════════════════════

def test_item7_health_alerts_flag_single_day_zero_success_enabled_source():
    zero_day = [
        {
            "date": "2026-12-10",
            "elapsed_seconds": 694.2,
            "s2_queries_total": 10,
            "s2_queries_succeeded": 0,
            "s2_deferred_recovered": 0,
            "openalex_credits_used": 904,
            "backoff_queue_size": 966,
            "failed_enabled_sources": ["Semantic Scholar"],
        }
    ]
    alerts_zero = health_monitor.evaluate_health_alerts(zero_day)
    assert any(
        title == "Pipeline Health: Enabled Source Zero Success" and "0/10" in msg
        for title, msg in alerts_zero
    )

    no_planned_queries = [
        {
            "date": "2026-12-10",
            "elapsed_seconds": 300.0,
            "s2_queries_total": 0,
            "s2_queries_succeeded": 0,
            "s2_deferred_recovered": 0,
            "openalex_credits_used": 100,
            "backoff_queue_size": 100,
            "failed_enabled_sources": [],
        }
    ]
    alerts_none = health_monitor.evaluate_health_alerts(no_planned_queries)
    assert not any(title == "Pipeline Health: Enabled Source Zero Success" for title, _ in alerts_none)
