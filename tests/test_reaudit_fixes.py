"""Regression tests covering all 13 findings from 2026-12-10-project-reaudit.md."""

from __future__ import annotations

import copy
import datetime as dt
import inspect
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import archive_guard
import export_to_zotero
import fetch_papers
import generate_html
import repair_publication_dates
from daily_paper import chinese_pipeline, enrich, outbound
from daily_paper.storage import load_monthly_data, save_monthly_data


def test_reaudit_1_concurrent_local_writers_preserve_both_records_and_cross_month_crash_recovery(tmp_path):
    """Two independent writers starting from the same snapshot must preserve both A and B under archive_write_lock."""
    data_dir = tmp_path / "data"
    seed_rec = {
        "id": "seed-1",
        "title": "Physics-Informed Navier-Stokes Seed Paper",
        "authors": "A. Seed",
        "abstract": "Original seed paper in archive.",
        "published": "2026-12-05",
        "source": "crossref",
        "doi": "10.1000/seed.1",
        "publication_type": "journal",
        "is_preprint": False,
        "tags": ["流体力学 / 智能CFD"],
    }
    save_monthly_data({"2026-12": [seed_rec]}, str(data_dir), docs_dir="")

    # Spawn two real independent Python processes reading and saving concurrently against the same data_dir.
    code_a = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / 'scripts')!r})
import fetch_papers
fetcher = fetch_papers.PaperFetcher({str(ROOT / 'config.yaml')!r})
fetcher.config['output']['data_dir'] = {str(data_dir)!r}
fetcher.config['pdf_enrich']['enabled'] = False
rec_a = {{
    'id': 'writer-a-1',
    'title': 'Neural Operator Compressible Flow A',
    'authors': 'Writer A',
    'abstract': 'Turbulence solver paper A for physics-informed CFD.',
    'published': '2026-12-08',
    'source': 'crossref',
    'doi': '10.1000/writer.a',
    'publication_type': 'journal',
    'is_preprint': False,
}}
# Simulate stale memory cache populated BEFORE Writer B writes!
fetcher._get_historical_data({str(data_dir)!r})
import time; time.sleep(0.25)
fetcher.save_collected_papers([rec_a])
"""
    code_b = f"""
import json, pathlib, sys
sys.path.insert(0, {str(ROOT)!r})
from daily_paper import chinese_pipeline
import yaml
cfg = yaml.safe_load(pathlib.Path({str(ROOT / 'config.yaml')!r}).read_text('utf-8'))
rec_b = {{
    'id': 'writer-b-1',
    'title': '物理信息神经网络多相流数值模拟B',
    'authors': '张伟',
    'abstract': '基于物理信息神经网络的多相流界面追踪求解器研究。',
    'published': '2026-12-08',
    'source': 'official_journal',
    'doi': '10.1000/writer.b',
    'publication_type': 'journal',
    'is_preprint': False,
}}
chinese_pipeline.merge_and_save([], [rec_b], pathlib.Path({str(data_dir)!r}), cfg)
"""
    child_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    p_a = subprocess.Popen([sys.executable, "-c", code_a], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=child_env)
    p_b = subprocess.Popen([sys.executable, "-c", code_b], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=child_env)
    out_a, err_a = p_a.communicate(timeout=30)
    out_b, err_b = p_b.communicate(timeout=30)
    assert p_a.returncode == 0, out_a + err_a
    assert p_b.returncode == 0, out_b + err_b

    rows = load_monthly_data(str(data_dir))["2026-12"]
    ids = {r["id"] for r in rows}
    assert ids == {"seed-1", "writer-a-1", "writer-b-1"}

    # Cross-month migration crash simulation: destination bucket written first; rerun reconciles to exactly one copy
    mig_dir = tmp_path / "mig"
    save_monthly_data(
        {
            "2026-01": [
                {
                    "id": "mig-1",
                    "title": "Placeholder Date Paper",
                    "authors": "Test Author",
                    "published": "2026-01-01",
                    "source": "openalex",
                    "publication_type": "journal",
                    "is_preprint": False,
                },
                {
                    "id": "stay-1",
                    "title": "Staying January Paper",
                    "authors": "Test Author",
                    "published": "2026-01-20",
                    "source": "crossref",
                    "publication_type": "journal",
                    "is_preprint": False,
                },
            ]
        },
        str(mig_dir),
        docs_dir="",
    )
    calls = []
    from daily_paper import storage as dp_storage
    real_wmj = dp_storage.write_month_json

    def crash_on_second_write(path, rws):
        calls.append(Path(path).name)
        if len(calls) == 2:
            raise RuntimeError("simulated crash between destination and source bucket writes")
        return real_wmj(path, rws)

    # First run writes migration journal + first bucket, then crashes before finishing second bucket
    dp_storage.write_month_json = crash_on_second_write
    try:
        with pytest.raises(RuntimeError, match="simulated crash"):
            repair_publication_dates.repair_dates_in_directory(
                mig_dir,
                repair_fn=lambda p: {"published": "2026-02-14", "publication_date_source": "crossref_doi"},
            )
    finally:
        dp_storage.write_month_json = real_wmj

    assert sorted(calls) == ["2026-01.json", "2026-02.json"]
    # Journal recovery on rerun completes migration cleanly leaving exactly 1 copy of each ID
    repair_publication_dates.repair_dates_in_directory(
        mig_dir,
        repair_fn=lambda p: {"published": "2026-02-14", "publication_date_source": "crossref_doi"},
    )
    final_buckets = load_monthly_data(str(mig_dir))
    assert [p["id"] for p in final_buckets["2026-01"]] == ["stay-1"]
    assert [p["id"] for p in final_buckets["2026-02"]] == ["mig-1"]


def test_reaudit_2_8_10_run_mode_isolation_zero_new_daily_and_monotonic_delta(tmp_path):
    """Covers #2, #8, and #10 including cold-start backfill, current-month backfill, healthy 0-new daily, un-writable marker failure, monotonic archive_guard merge, and PowerShell fallback filter."""
    beijing_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    curr_ym = beijing_today[:7]

    def make_fetcher(ddir: Path) -> fetch_papers.PaperFetcher:
        f = fetch_papers.PaperFetcher(str(ROOT / "config.yaml"))
        f.config["output"]["data_dir"] = str(ddir)
        f.config["pdf_enrich"]["enabled"] = False
        f._source_health = [{"source": "ArXiv", "status": "empty", "count": 0, "elapsed_s": 0.1}]
        return f

    # Case A: Same-month backfill when yesterday's daily marker exists -> date MUST stay 2026-12-09
    d_a = tmp_path / "case_a"
    d_a.mkdir()
    (d_a / "latest_run.json").write_text(
        json.dumps({"date": "2026-12-09", "last_daily_date": "2026-12-09", "updated_at": "2026-12-09 01:30:00 UTC", "run_mode": "daily"}),
        encoding="utf-8",
    )
    f_a = make_fetcher(d_a)
    f_a.set_date_window(f"{curr_ym}-01", f"{curr_ym}-28")
    assert f_a._effective_run_mode() == "backfill"
    f_a.save_collected_papers([
        {
            "id": "bf-1",
            "title": "Backfill Paper",
            "authors": "Author",
            "published": f"{curr_ym}-05",
            "source": "crossref",
            "doi": "10.1000/bf.1",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学"],
        }
    ])
    lr_a = json.loads((d_a / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_a["date"] == "2026-12-09"
    assert lr_a["last_daily_date"] == "2026-12-09"
    assert lr_a["run_mode"] == "backfill"

    # Case B: Cold-start backfill (no prior latest_run.json) -> MUST NOT fabricate today's daily date
    d_b = tmp_path / "case_b"
    d_b.mkdir()
    f_b = make_fetcher(d_b)
    f_b.set_date_window("2026-11-01", "2026-11-30")
    f_b.save_collected_papers([
        {
            "id": "bf-2",
            "title": "Cold Backfill Paper",
            "authors": "Author",
            "published": "2026-11-10",
            "source": "crossref",
            "doi": "10.1000/bf.2",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学"],
        }
    ])
    lr_b = json.loads((d_b / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_b["date"] == ""
    assert lr_b["last_daily_date"] == ""
    assert lr_b["run_mode"] == "backfill"

    # Case C: Healthy daily run returning 0 papers -> MUST still update latest_run.json to today!
    d_c = tmp_path / "case_c"
    d_c.mkdir()
    f_c = make_fetcher(d_c)
    f_c.set_run_mode("daily")
    f_c.save_collected_papers([])
    lr_c = json.loads((d_c / "latest_run.json").read_text(encoding="utf-8"))
    assert lr_c["date"] == beijing_today
    assert lr_c["run_mode"] == "daily"

    # Case D: Unwritable latest_run.json must raise instead of silently warning (#8)
    d_d = tmp_path / "case_d"
    d_d.mkdir()
    (d_d / "latest_run.json").mkdir()  # directory blocks file read/replace
    f_d = make_fetcher(d_d)
    with pytest.raises(OSError):
        f_d.save_collected_papers([])

    # Case E (#10): archive_guard merge_latest_run_monotonic & merge_pipeline_health_history never regress
    target_e = tmp_path / "case_e"
    target_e.mkdir()
    (target_e / "latest_run.json").write_text(
        json.dumps({"date": "2026-12-10", "last_daily_date": "2026-12-10", "updated_at": "2026-12-10 02:00:00 UTC", "run_mode": "daily", "classifier_version": "v2"}),
        encoding="utf-8",
    )
    (target_e / "pipeline_health.json").write_text(
        json.dumps({"history": [{"date": "2026-12-09", "total_elapsed_s": 50}, {"date": "2026-12-10", "total_elapsed_s": 60}], "updated_at": "2026-12-10 02:00:00 UTC"}),
        encoding="utf-8",
    )
    archive_guard.apply_delta_bundle(
        {
            "delta_records": [],
            "latest_run": {"date": "2026-12-08", "last_daily_date": "2026-12-08", "updated_at": "2026-12-08 01:30:00 UTC", "run_mode": "daily"},
            "pipeline_health": {"history": [{"date": "2026-12-08", "total_elapsed_s": 40}], "updated_at": "2026-12-08 01:30:00 UTC"},
        },
        target_e,
    )
    merged_lr = json.loads((target_e / "latest_run.json").read_text(encoding="utf-8"))
    merged_ph = json.loads((target_e / "pipeline_health.json").read_text(encoding="utf-8"))
    assert merged_lr["date"] == "2026-12-10"
    assert [h["date"] for h in merged_ph["history"]] == ["2026-12-08", "2026-12-09", "2026-12-10"]

    # Case F: PowerShell fallback script filtering (only Windows when C:\ai-knowledge script exists)
    ps_fallback = Path(r"C:\ai-knowledge\scripts\run_due_intelligent_cfd_digest.ps1")
    if os.name == "nt" and ps_fallback.is_file():
        ps_check = f"""
$ast = [System.Management.Automation.Language.Parser]::ParseFile({str(ps_fallback)!r}, [ref]$null, [ref]$errs)
if ($errs.Count -gt 0) {{ throw ("PS parse error: " + ($errs | Out-String)) }}
$src = Get-Content -LiteralPath {str(ps_fallback)!r} -Raw
$fnText = ($src -split '(?m)^function Wait-ForUpstreamDailyPaper')[0] -replace '(?ms)^param\\(.*?\\)\\s*', ''
$fnText = ($fnText -split '(?m)^if \\(\\$dow -eq')[1]
# Load only Get-EffectiveDailyDate & Test-IsCloudDailyMainRun
$idx = $src.IndexOf('function Get-EffectiveDailyDate')
$end = $src.IndexOf('function Ensure-CloudDailyPaperTriggered')
Invoke-Expression ($src.Substring($idx, $end - $idx))
$res = [PSCustomObject]@{{
    backfillEff = Get-EffectiveDailyDate ([PSCustomObject]@{{ date = '2026-12-10'; run_mode = 'backfill' }})
    dailyWithLast = Get-EffectiveDailyDate ([PSCustomObject]@{{ date = ''; last_daily_date = '2026-12-09'; run_mode = 'backfill' }})
    backfillRun = Test-IsCloudDailyMainRun ([PSCustomObject]@{{ headBranch = 'main'; event = 'workflow_dispatch'; displayTitle = 'Update Papers [backfill]' }})
    featureRun = Test-IsCloudDailyMainRun ([PSCustomObject]@{{ headBranch = 'dev'; event = 'workflow_dispatch'; displayTitle = 'Update Papers [daily]' }})
    dailyRun = Test-IsCloudDailyMainRun ([PSCustomObject]@{{ headBranch = 'main'; event = 'schedule'; displayTitle = 'Update Papers [daily]' }})
}}
$res | ConvertTo-Json -Compress
"""
        pr = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_check],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        parsed = json.loads(pr.stdout.strip().splitlines()[-1])
        assert parsed["backfillEff"] == ""
        assert parsed["dailyWithLast"] == "2026-12-09"
        assert parsed["backfillRun"] is False
        assert parsed["featureRun"] is False
        assert parsed["dailyRun"] is True


def test_reaudit_3_outbound_pinned_ip_and_zotero_pdf_safety(monkeypatch):
    """Covers #3: Fake-IP disabled in CI, connection-layer IP pinning blocks unpinned/rebound targets, and Zotero PDF rejects HTML/oversized/internal redirects."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(
        outbound.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.18.0.10", port))],
    )
    with pytest.raises(ValueError, match="disallowed resolved IP"):
        outbound.validate_and_resolve_public_url("https://fakeip.example.org/paper.pdf")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    # Pinned connection must block connecting to an unpinned internal host or port inside context
    validated = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))]
    with outbound.pinned_outbound_connection("93.184.216.34", 443, validated, proxy_addrs=()):
        with pytest.raises(ValueError, match="Blocked unpinned outbound connection"):
            outbound._urllib3_conn.create_connection(("127.0.0.1", 8080))

    # Zotero PDF download safety: rejects HTML disguised as application/pdf, oversized streams, and internal redirects
    monkeypatch.setattr(
        outbound.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", port))]
        if host == "cdn.example.org"
        else [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.5", port))],
    )

    class _FakeResp:
        def __init__(self, status_code, headers=None, chunks=()):
            self.status_code = status_code
            self.headers = headers or {}
            self._chunks = list(chunks)
            self.encoding = "utf-8"

        def iter_content(self, chunk_size=16384):
            for ch in self._chunks:
                yield ch

        def close(self):
            pass

    paper = {"id": "p1", "title": "Safe PDF Test", "pdf_url": "https://cdn.example.org/paper.pdf"}

    # 1) HTML disguised as application/pdf -> rejected
    st, payload, _ = export_to_zotero.try_download_pdf_for_paper(
        paper,
        http_get=lambda *a, **kw: _FakeResp(200, {"Content-Type": "application/pdf"}, [b"<html>Sign in</html>"]),
    )
    assert st == "download_failed" and payload is None

    # 2) Oversized response -> rejected
    st, payload, _ = export_to_zotero.try_download_pdf_for_paper(
        paper,
        max_bytes=20,
        http_get=lambda *a, **kw: _FakeResp(200, {"Content-Type": "application/pdf"}, [b"%PDF-1.7 " + b"A" * 50]),
    )
    assert st == "download_failed" and payload is None

    # 3) Redirect to private IP -> rejected
    st, payload, _ = export_to_zotero.try_download_pdf_for_paper(
        paper,
        http_get=lambda *a, **kw: _FakeResp(302, {"Location": "http://internal.example.org/secret.pdf"}),
    )
    assert st == "download_failed" and payload is None

    # 4) Valid PDF bytes -> accepted
    st, payload, _ = export_to_zotero.try_download_pdf_for_paper(
        paper,
        http_get=lambda *a, **kw: _FakeResp(200, {"Content-Type": "application/pdf"}, [b"%PDF-1.5\n%..."]),
    )
    assert st == "ok" and payload is not None and payload[0].startswith(b"%PDF-1.5")


class _SignatureFaithfulFakeZotero:
    """Fake client strictly matching real pyzotero.zotero.Zotero signatures (and intentionally lacking collection_template)."""

    def __init__(self, *, attachment_receipt_override=None):
        self.items_store: list[dict] = []
        self.children_map: dict[str, list[dict]] = {}
        self.collections_store: list[dict] = []
        self.attachment_receipt_override = attachment_receipt_override
        # Verify real pyzotero method signatures exist as expected
        from pyzotero import zotero as real_zot
        assert not hasattr(real_zot.Zotero, "collection_template")
        for m in ("all_collections", "create_collections", "addto_collection", "children", "create_items", "attachment_simple"):
            assert callable(getattr(real_zot.Zotero, m))

    def all_collections(self, collid: str | None = None) -> list:
        if collid:
            return [c for c in self.collections_store if c["key"] == collid]
        return list(self.collections_store)

    def create_collections(self, payload: list[dict], last_modified: int | None = None):
        created = {}
        for idx, spec in enumerate(payload):
            assert "name" in spec
            ck = f"COL{len(self.collections_store) + 1:03d}"
            entry = {
                "key": ck,
                "version": 1,
                "data": {"key": ck, "name": spec["name"], "parentCollection": spec.get("parentCollection") or False},
            }
            self.collections_store.append(entry)
            created[str(idx)] = entry
        return {"successful": created, "failed": {}, "unchanged": {}}

    def _filter_items(self, *, top_only: bool = False, **kwargs):
        q = str(kwargs.get("q") or "").strip().lower()
        qmode = str(kwargs.get("qmode") or "titleCreatorYear").strip()
        item_type_expr = str(kwargs.get("itemType") or "").strip()
        start = int(kwargs.get("start") or 0)
        limit = int(kwargs.get("limit") or 25)
        matched = []
        for it in self.items_store:
            data = it.get("data") if isinstance(it.get("data"), dict) else it
            itype = str(data.get("itemType") or "")
            if top_only and (itype in ("attachment", "note") or data.get("parentItem")):
                continue
            if item_type_expr == "-attachment || -note" and itype in ("attachment", "note"):
                continue
            elif item_type_expr == "-attachment || note" and itype == "attachment":
                continue
            if not q:
                matched.append(it)
                continue
            # Faithful to Zotero dataserver/model/Items.inc.php#L343-L370:
            # ?q (including qmode=everything) searches title, creators, 4-digit year, and fulltext, NOT DOI/url/archiveID.
            creators_txt = " ".join(
                " ".join([str(c.get("firstName") or ""), str(c.get("lastName") or ""), str(c.get("name") or "")])
                for c in (data.get("creators") or [])
                if isinstance(c, dict)
            )
            year_txt = str(data.get("date") or "")[:4]
            searchable = [str(data.get("title") or "").lower(), creators_txt.lower(), year_txt.lower()]
            if qmode == "everything":
                searchable.append(str(data.get("fulltext") or "").lower())
            haystack = " ".join(searchable)
            if all(tok in haystack for tok in q.split()):
                matched.append(it)
        return matched[start : start + limit]

    def items(self, **kwargs):
        return self._filter_items(top_only=False, **kwargs)

    def top(self, **kwargs):
        return self._filter_items(top_only=True, **kwargs)

    def create_items(self, payload: list[dict]):
        created = {}
        for idx, item in enumerate(payload):
            k = f"ITEM{len(self.items_store) + 1:03d}"
            stored = {"key": k, "version": 1, "data": {"key": k, **copy.deepcopy(item)}}
            self.items_store.append(stored)
            self.children_map[k] = []
            created[str(idx)] = stored
        return {"successful": created, "failed": {}, "unchanged": {}}

    def children(self, item: str, **kwargs):
        return list(self.children_map.get(item, []))

    def addto_collection(self, collection: str, payload: dict):
        colls = payload["data"].setdefault("collections", [])
        if collection not in colls:
            colls.append(collection)
        payload["version"] = int(payload.get("version", 1)) + 1
        return {"ok": True}

    def attachment_simple(self, files: list[str], parentid: str | None = None):
        if self.attachment_receipt_override is not None:
            return self.attachment_receipt_override
        assert isinstance(files, list) and all(Path(p).is_file() for p in files)
        self.children_map.setdefault(parentid, []).append(
            {
                "key": f"ATT{len(self.children_map[parentid]) + 1}",
                "data": {
                    "itemType": "attachment",
                    "contentType": "application/pdf",
                    "filename": Path(files[0]).name,
                    "deleted": 0,
                },
            }
        )
        return {"success": [{"key": self.children_map[parentid][-1]["key"]}], "failure": [], "unchanged": []}


def test_reaudit_4_7_zotero_collections_empty_receipt_and_pdf_recovery():
    """Covers #4 & #7: nested collections via create_collections, empty {} receipt rejected, download failure increments attachment_failed, and rerun recovers missing PDF without duplicate parent."""
    from pyzotero import zotero as real_zot
    for method in ("all_collections", "create_collections", "addto_collection", "children", "create_items", "attachment_simple"):
        real_sig = inspect.signature(getattr(real_zot.Zotero, method))
        fake_sig = inspect.signature(getattr(_SignatureFaithfulFakeZotero, method))
        assert list(real_sig.parameters.keys())[1] == list(fake_sig.parameters.keys())[1]

    zot = _SignatureFaithfulFakeZotero()
    c_key = export_to_zotero.find_collection_by_path(zot, ["流体力学", "智能CFD", "数值方法"])
    # Nested same-name sibling under a different parent must create distinct key!
    c_other = export_to_zotero.ensure_collection(zot, "数值方法", parent_key=None)
    assert c_key != c_other
    assert export_to_zotero.find_collection_by_path(zot, ["流体力学", "智能CFD", "数值方法"]) == c_key

    # Empty attachment receipt must be treated as failed
    ok, _ = export_to_zotero._attachment_upload_succeeded({})
    assert ok is False

    paper = {
        "id": "p-zot-rec",
        "title": "Recoverable PDF Paper",
        "authors": "A. Author",
        "published": "2026-12-08",
        "doi": "10.1016/j.jcp.2026.777777",
        "pdf_url": "https://cdn.example.org/p777.pdf",
        "publication_type": "journal",
        "is_preprint": False,
        "tags": ["流体力学 / 智能CFD"],
    }

    # Run 1: PDF download fails -> parent created=1, attachment_failed=1, download_failed=1
    rep1 = export_to_zotero.export_papers_to_zotero(
        [paper], zot, collection_key=c_key, download_pdf_fn=lambda _p: None, sleep_seconds=0
    )
    assert rep1["created"] == 1
    assert rep1["attachment_failed"] == 1
    assert rep1["attachment_download_failed"] == 1
    assert rep1["attachment_succeeded"] == 0
    assert len(zot.items_store) == 1

    # Run 2: Download recovers -> parent NOT duplicated (skipped=1), missing collection & PDF recovered!
    rep2 = export_to_zotero.export_papers_to_zotero(
        [paper], zot, collection_key=c_other, download_pdf_fn=lambda _p: (b"%PDF-1.4\nbody", "p777.pdf"), sleep_seconds=0
    )
    assert len(zot.items_store) == 1
    assert rep2["created"] == 0
    assert rep2["skipped"] == 1
    assert rep2["attachment_succeeded"] == 1
    assert rep2["attachment_failed"] == 0
    assert c_other in zot.items_store[0]["data"]["collections"]

    # Run 3: Already has PDF attachment -> skipped without re-uploading
    rep3 = export_to_zotero.export_papers_to_zotero(
        [paper], zot, collection_key=c_other, download_pdf_fn=lambda _p: (_ for _ in ()).throw(AssertionError("should not download")), sleep_seconds=0
    )
    assert rep3["attachment_already_present"] == 1
    assert rep3["attachment_failed"] == 0


def test_reaudit_5_site_audit_catches_swapped_missing_orphan_and_gs_snippet_abstracts(tmp_path):
    """Covers #5: audit_site_data.cjs fails on swapped abstracts, deleted pair, orphan abstract, GS snippet leak, and month-name swap."""
    data_dir = tmp_path / "data"
    docs_dir = tmp_path / "docs"
    papers = [
        {
            "id": "p1",
            "title": "Turbulence LES Paper One",
            "authors": "Author One",
            "abstract": "Abstract for turbulence paper one with H<sub>2</sub>O chemistry.",
            "published": "2026-12-05",
            "source": "crossref",
            "doi": "10.1016/j.jcp.2026.1",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 湍流与燃烧"],
        },
        {
            "id": "p2",
            "title": "Compressible Shock Paper Two",
            "authors": "Author Two",
            "abstract": "Abstract for compressible shock paper two.",
            "published": "2026-12-06",
            "source": "crossref",
            "doi": "10.1016/j.jcp.2026.2",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 湍流与燃烧"],
        },
        {
            "id": "p3-gs",
            "title": "Google Scholar Snippet Excluded",
            "authors": "Author Three",
            "abstract": "Raw snippet from Google Scholar that must stay unpublished.",
            "abstract_status": "unreliable_google_scholar_snippet",
            "published": "2026-12-07",
            "source": "google_scholar",
            "doi": "10.1016/j.jcp.2026.3",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 湍流与燃烧"],
        },
        {
            "id": "p4-irrel",
            "title": "Les documents pontificaux dans la masse : étude historique",
            "authors": "Author Four",
            "abstract": "Non-fluid historical study retained in raw archive with empty tags.",
            "published": "2026-12-08",
            "source": "crossref",
            "doi": "10.1016/j.hist.2026.4",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": [],
        },
    ]
    save_monthly_data({"2026-12": papers}, str(data_dir), docs_dir="")
    from daily_paper.storage import build_month_index
    build_month_index(str(data_dir), classifier_version="v-audit-test")
    generate_html.HTMLGenerator(str(data_dir), str(docs_dir)).run()

    def run_audit(d_dir: Path) -> tuple[int, dict]:
        proc = subprocess.run(
            ["node", str(ROOT / "scripts/audit_site_data.cjs"), str(d_dir), str(data_dir)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    rc_ok, sum_ok = run_audit(docs_dir)
    assert rc_ok == 0
    assert sum_ok["shown"] == 3
    assert sum_ok["excludedIrrelevant"] == 1
    assert sum_ok["idSetMismatch"] == 0
    assert sum_ok["abstractContentMismatch"] == 0
    assert sum_ok["abstractMapMismatch"] == 0

    # Fault 1: Swap abstracts between p1 and p2
    d1 = tmp_path / "docs_swap"
    shutil.copytree(docs_dir, d1)
    abs1 = json.loads((d1 / "data/abs/2026-12.json").read_text("utf-8"))
    abs1["p1"], abs1["p2"] = abs1["p2"], abs1["p1"]
    (d1 / "data/abs/2026-12.json").write_text(json.dumps(abs1, ensure_ascii=False), encoding="utf-8")
    rc1, sum1 = run_audit(d1)
    assert rc1 != 0 and sum1["abstractContentMismatch"] == 2

    # Fault 2: Remove p2 from both lite.has_abstract and abs map
    d2 = tmp_path / "docs_omit"
    shutil.copytree(docs_dir, d2)
    lite2 = json.loads((d2 / "data/lite/2026-12.json").read_text("utf-8"))
    for row in lite2:
        if row["id"] == "p2":
            row.pop("has_abstract", None)
    (d2 / "data/lite/2026-12.json").write_text(json.dumps(lite2, ensure_ascii=False), encoding="utf-8")
    abs2 = json.loads((d2 / "data/abs/2026-12.json").read_text("utf-8"))
    abs2.pop("p2", None)
    (d2 / "data/abs/2026-12.json").write_text(json.dumps(abs2, ensure_ascii=False), encoding="utf-8")
    rc2, sum2 = run_audit(d2)
    assert rc2 != 0 and sum2["abstractContentMismatch"] >= 1

    # Fault 3: Orphan key in abs map
    d3 = tmp_path / "docs_orphan"
    shutil.copytree(docs_dir, d3)
    abs3 = json.loads((d3 / "data/abs/2026-12.json").read_text("utf-8"))
    abs3["orphan-999"] = "Injected unmapped abstract"
    (d3 / "data/abs/2026-12.json").write_text(json.dumps(abs3, ensure_ascii=False), encoding="utf-8")
    rc3, sum3 = run_audit(d3)
    assert rc3 != 0 and sum3["abstractMapMismatch"] >= 1

    # Fault 4: Unreliable GS snippet leaked into abs map
    d4 = tmp_path / "docs_gs"
    shutil.copytree(docs_dir, d4)
    abs4 = json.loads((d4 / "data/abs/2026-12.json").read_text("utf-8"))
    abs4["p3-gs"] = "Raw snippet from Google Scholar that must stay unpublished."
    (d4 / "data/abs/2026-12.json").write_text(json.dumps(abs4, ensure_ascii=False), encoding="utf-8")
    rc4, sum4 = run_audit(d4)
    assert rc4 != 0 and sum4["abstractContentMismatch"] >= 1

    # Fault 5: Irrelevant record accidentally published into lite/
    d5 = tmp_path / "docs_irrel_leak"
    shutil.copytree(docs_dir, d5)
    lite5 = json.loads((d5 / "data/lite/2026-12.json").read_text("utf-8"))
    lite5.append({"id": "p4-irrel", "title": "Les documents pontificaux", "published": "2026-12-08", "source": "crossref", "is_preprint": False})
    (d5 / "data/lite/2026-12.json").write_text(json.dumps(lite5, ensure_ascii=False), encoding="utf-8")
    rc5, sum5 = run_audit(d5)
    assert rc5 != 0 and sum5["idSetMismatch"] >= 1


def test_reaudit_6_cascade_enrichment_preserves_month_date_precision_end_to_end(tmp_path):
    """Covers #6: Crossref cascade enrichment receiving [[2026, 12]] must mark month precision and stay excluded from day-level stats."""
    paper = {
        "id": "cand-month-enrich",
        "title": "Month Precision Enriched Fluid Solver",
        "authors": "R. Researcher",
        "abstract": "Turbulent Navier-Stokes finite volume solver.",
        "published": "2026",
        "date_status": "year_only",
        "date_precision": "year",
        "doi": "10.1016/j.jcp.2026.55555",
        "source": "crossref",
        "publication_type": "journal",
        "is_preprint": False,
        "first_seen": "2026-12-10",
        "tags": ["流体力学 / 湍流与燃烧"],
    }
    cr_item = {
        "DOI": "10.1016/j.jcp.2026.55555",
        "title": ["Month Precision Enriched Fluid Solver"],
        "published-print": {"date-parts": [[2026, 12]]},
    }
    patch = enrich._crossref_item_to_patch(paper, cr_item)
    assert patch["published"] == "2026-12-01"
    assert patch["date_precision"] == "month"
    assert patch["published_raw"] == "2026-12"
    assert patch["date_status"] == "approximate"

    enrich._merge_patch(paper, patch)
    assert paper["published"] == "2026-12-01"
    assert paper["date_precision"] == "month"
    assert paper["date_status"] == "approximate"

    # Also verify downstream HTML generation & ingestion stats keep it OUT of exact day-level counts
    assert generate_html.has_day_level_publication_date(paper) is False
    assert generate_html.is_daily_ingested_paper(paper, seen_date="2026-12-10") is False
    stats = generate_html.build_dashboard_stats([paper], {"2026-12": [paper]})
    assert "2026-12-01" not in stats["recent_pub_counts"]


def test_reaudit_9_11_12_verified_artifact_publish_untried_pool_and_lockfile():
    """Covers #9, #11, #12, plus update-papers DAG condition and hard fluid anchors."""
    # #9: Workflow builds into external verified-docs dir, audits it, verifies manifest hash, and deploys with skip_build=true
    wf = yaml.safe_load((ROOT / ".github/workflows/update-papers.yml").read_text(encoding="utf-8"))
    pub_if = str(wf["jobs"]["update-papers"].get("if") or "")
    assert "!cancelled()" in pub_if
    assert "needs.collect-daily.result == 'success'" in pub_if
    assert "github.ref == 'refs/heads/main'" in pub_if
    pub_steps = "\n".join(str(s.get("run") or "") for s in wf["jobs"]["update-papers"]["steps"])
    assert 'VERIFIED_DOCS="$RUNNER_TEMP/verified-docs"' in pub_steps
    assert "skip_build" in json.dumps(wf["jobs"]["update-papers"]["steps"])
    assert "audit_site_data.cjs" in pub_steps and "$VERIFIED_DOCS" in pub_steps
    assert "MANIFEST_HASH_FILE" in pub_steps

    # #11: select_due_historical_backoff_papers budgets both due retries and never-tried historical records
    historical = {
        "2025-05": [
            {
                "id": "untried-with-doi",
                "title": "Never Enriched Old Paper",
                "authors": "Old Author",
                "abstract": "",
                "published": "2025-05-12",
                "doi": "10.1016/j.jcp.2025.001",
                "source": "crossref",
                "enrich_attempts": 0,
            },
            {
                "id": "due-retry-1",
                "title": "Due Retry Old Paper",
                "authors": "Retry Author",
                "abstract": "",
                "published": "2025-05-10",
                "doi": "10.1016/j.jcp.2025.002",
                "source": "crossref",
                "enrich_attempts": 1,
                "enrich_last_attempt": "2025-06-01",
            },
        ]
    }
    chosen, st = fetch_papers.PaperFetcher.select_due_historical_backoff_papers(
        historical, current_candidates=[], today_bj="2026-12-10", batch_limit=4, untried_quota=2
    )
    assert {p["id"] for p in chosen} == {"due-retry-1", "untried-with-doi"}
    assert st["selected_due"] == 1
    assert st["selected_untried"] == 1
    assert st["untried_total"] == 1

    # #12: requires-python >= 3.12 and requirements.lock exists with exact pinned versions
    import tomllib
    pp = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pp["project"]["requires-python"] == ">=3.12"
    lock_lines = [ln.strip() for ln in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert len(lock_lines) >= 50
    assert all("==" in ln for ln in lock_lines)

    # Hard fluid anchors protect genuine vascular FSI, elastohydrodynamic, and hydraulic fracture papers
    from daily_paper.classify import is_relevant_paper
    assert is_relevant_paper({
        "title": "Vascular fluid-structure interaction: unified continuum formulation, image-based medical image segmentation",
        "abstract": "Hemodynamic blood flow coupling across arterial walls.",
        "categories": ["physics.flu-dyn"],
    }) is True
    assert is_relevant_paper({
        "title": "The fluidic memristor: collective phenomena in elastohydrodynamic networks",
        "abstract": "Viscous fluid transport in compliant microchannels.",
        "categories": ["physics.flu-dyn"],
    }) is True
    assert is_relevant_paper({
        "title": "Notes on Hydraulic Fracture Mechanics",
        "abstract": "Viscoplastic crack propagation driven by injected fluid.",
        "categories": ["physics.flu-dyn"],
    }) is True
