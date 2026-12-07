"""Commit 1 archive governance tests: strict 智能CFD tag alignment, S2 90s cooldown,
14-day rolling health monitor & automatic CI ::warning:: alerts, and audit_archive_reality CLI."""

import json
from pathlib import Path
import sys

import pytest
from requests import Response
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from daily_paper import classify, health_monitor, http, storage
from daily_paper.sources import semantic_scholar
import archive_guard
import audit_archive_reality
import validate_data


def _load_repo_config():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def _json_resp(url: str, status: int, body: dict) -> Response:
    r = Response()
    r.url = url
    r.status_code = status
    r._content = json.dumps(body).encode("utf-8")
    return r


def test_icfd_tag_strictly_aligned_with_is_intelligent_cfd_paper_and_wall_model_fixed():
    cfg = _load_repo_config()

    # 1. Pure traditional WMLES / wall-model paper (NO ML terms) -> MUST NOT get '流体力学 / 智能CFD' or any 智能CFD leaf!
    wall_model_paper = {
        "title": "A Curvature-Corrected Wall Model for Axisymmetric Turbulent Boundary Layers",
        "abstract": (
            "In wall-modeled large-eddy simulation (WMLES), velocity is sampled in the turbulence resolving region "
            "and coupled with an algebraic Reynolds stress closure for Navier-Stokes boundary layer simulation."
        ),
    }
    assert classify.is_intelligent_cfd_paper(wall_model_paper) is False
    wm_tags = classify.classify_paper(wall_model_paper, cfg)
    assert "流体力学" in wm_tags
    assert "机器学习" not in wm_tags
    assert not any("智能CFD" in t for t in wm_tags), f"Pure wall-model paper leaked into 智能CFD: {wm_tags}"

    # 2. Broad fluid-adjacent ML application (phase-change heat storage with AI, lacking narrow CFD flow context)
    #    -> keeps '机器学习' & '流体力学 / 燃烧与传热', MUST NOT get '流体力学 / 智能CFD'!
    broad_ml_heat_paper = {
        "title": "Physics-guided machine learning for latent heat transfer in phase-change thermal storage",
        "abstract": (
            "We train a neural network surrogate model to predict latent heat transfer temperature profiles "
            "inside battery phase-change energy storage modules."
        ),
    }
    assert classify.is_intelligent_cfd_paper(broad_ml_heat_paper) is False
    heat_tags = classify.classify_paper(broad_ml_heat_paper, cfg)
    assert "机器学习" in heat_tags
    assert "流体力学" in heat_tags
    assert not any("智能CFD" in t for t in heat_tags), f"Non-CFD heat ML paper got 智能CFD: {heat_tags}"

    # 3. Genuine Intelligent CFD paper -> passes is_intelligent_cfd_paper AND gets '流体力学 / 智能CFD' + leaf tag
    true_icfd_paper = {
        "title": "Data-driven Reynolds stress turbulence closure for RANS airfoil flow using deep neural networks",
        "abstract": (
            "We propose a deep neural network turbulence modeling framework for compressible Navier-Stokes "
            "flow simulation over transonic airfoils."
        ),
    }
    assert classify.is_intelligent_cfd_paper(true_icfd_paper) is True
    icfd_tags = classify.classify_paper(true_icfd_paper, cfg)
    assert "机器学习" in icfd_tags
    assert "流体力学 / 智能CFD" in icfd_tags
    assert "流体力学 / 智能CFD / 湍流建模与闭合" in icfd_tags

    # 4. classifier_version changed relative to Step B/C ("0f29f1a62339294d") so CI will auto-reclassify all 81 files
    new_ver = classify.compute_classifier_version(cfg)
    assert len(new_ver) == 16
    assert new_ver != "0f29f1a62339294d"


def test_s2_deferred_retry_waits_remaining_90s_cooldown_since_trip(monkeypatch):
    http.reset_s2_rate_limit_state()
    semantic_scholar.reset_last_s2_report()

    clock = {"now": 500.0}
    sleeps = []
    monkeypatch.setattr(http.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(semantic_scholar.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    monkeypatch.setattr(semantic_scholar.time, "sleep", lambda s: sleeps.append(round(s, 1)))

    phase = {"retry": False}

    def fake_get(url: str, params=None, headers=None, timeout=25):
        if not phase["retry"]:
            return Response()  # non-200? Let's return 429 with long Retry-After to trip at t=500.0!
        return _json_resp(url, 200, {"total": 0, "data": []})

    def fake_get_429_then_200(url: str, params=None, headers=None, timeout=25):
        if not phase["retry"]:
            r = _json_resp(url, 429, {"message": "Rate limited"})
            r.headers["Retry-After"] = "120"
            return r
        return _json_resp(url, 200, {"total": 0, "data": []})

    monkeypatch.setattr(semantic_scholar.requests, "get", fake_get_429_then_200)

    cfg = {
        "sources": {
            "semantic_scholar": {
                "enabled": True,
                "mode": "bulk",
                "rotation_offset": 0,
                "bulk_queries": ["q1", "q2"],
                "deferred_retry_cooldown_seconds": 90,
            }
        }
    }
    with pytest.raises(RuntimeError):
        semantic_scholar.fetch_semantic_scholar_papers(cfg, ss_api_key="valid-key")

    assert http.get_s2_rate_limit_summary()["tripped_at_monotonic"] == 500.0

    # Enrichment only took 35s (t=535.0) -> deferred retry sleeps 55.0s cooldown first (then 2.5s S2 domain pacing between q1 & q2)!
    clock["now"] = 535.0
    phase["retry"] = True
    semantic_scholar.retry_failed_semantic_scholar_queries(cfg, ss_api_key="valid-key")
    assert sleeps[0] == 55.0


def test_14_day_rolling_health_alerts_delta_persistence_and_validate_data(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sample_paper = {
        "id": "10.1000/p1",
        "doi": "10.1000/p1",
        "title": "Physics-informed neural network for turbulent CFD flow",
        "authors": "Alice",
        "abstract": "",
        "published": "2026-12-01",
        "venue": "JCP",
        "source": "crossref",
        "tags": ["机器学习", "流体力学", "流体力学 / 智能CFD"],
        "enrich_attempts": 2,
        "enrich_last_attempt": "2026-12-08",
    }
    storage.write_month_json(data_dir / "2026-12.json", [sample_paper])
    assert health_monitor.count_active_backoff_queue(data_dir) == 1

    cfg = {
        "health_alerts": {
            "history_days": 14,
            "s2_min_queries_succeeded": 3,
            "s2_low_streak_days": 3,
            "openalex_max_daily_credits": 2000,
            "backoff_growth_streak_days": 7,
            "max_elapsed_seconds": 1200,
        }
    }

    # Insert 16 days of synthetic history -> trimmed to 14 days, last 7 days have monotonic backoff growth,
    # last 3 days have S2 < 3, and day 16 has OpenAlex=2500 credits & elapsed=1350s -> triggers all 4 alerts!
    for day in range(1, 17):
        d_str = f"2026-12-{day:02d}"
        entry = {
            "date": d_str,
            "elapsed_seconds": 1350.0 if day == 16 else 420.0,
            "s2_queries_succeeded": 1 if day >= 14 else 7,
            "s2_queries_total": 9,
            "openalex_credits_used": 2500 if day == 16 else 380,
            "backoff_queue_size": 100 + day if day >= 10 else 100,
        }
        payload, alerts = health_monitor.record_and_check_pipeline_health(data_dir, entry, cfg)

    assert len(payload["history"]) == 14
    assert payload["history"][0]["date"] == "2026-12-03"
    assert payload["history"][-1]["date"] == "2026-12-16"
    titles = {t for t, _ in alerts}
    assert titles == {
        "Pipeline Health: Semantic Scholar Low Completion",
        "Pipeline Health: OpenAlex High Credit Usage",
        "Pipeline Health: Backoff Queue Growing",
        "Pipeline Health: Runtime Exceeded Threshold",
    }

    # Verify validate_data.py skips pipeline_health.json cleanly with 0 errors
    monkeypatch.setattr(sys, "argv", ["validate_data.py", "--data-dir", str(data_dir)])
    assert validate_data.main() == 0

    # Verify archive_guard extract-delta + apply-delta preserves pipeline_health.json
    ph_loaded = json.loads((data_dir / "pipeline_health.json").read_text(encoding="utf-8"))
    bundle = archive_guard.extract_delta_from_papers([sample_paper], [sample_paper], pipeline_health=ph_loaded)
    target_dir = tmp_path / "target_data"
    target_dir.mkdir()
    storage.write_month_json(target_dir / "2026-12.json", [sample_paper])
    archive_guard.apply_delta_bundle(bundle, target_dir)
    assert json.loads((target_dir / "pipeline_health.json").read_text(encoding="utf-8")) == ph_loaded

    # Verify audit_archive_reality runs cleanly on data_dir
    rep = audit_archive_reality.audit_archive(data_dir)
    assert rep["total_papers"] == 1
