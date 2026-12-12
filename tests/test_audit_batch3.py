"""Regression tests for Batch 3 audit fixes (Items #6, #11, #12, #14, #15, #16, #17, #18, #20, #21, #24)."""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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
from daily_paper.normalizer import finalize_paper, normalize_dates
from daily_paper.pdf_enrich import PDF_EXTRACT_SCRIPT, _browser_fetch_pdf
from daily_paper.sources.arxiv_fetcher import _arxiv_result_to_paper
from daily_paper.sources.browser import BrowserScriptError
from daily_paper.sources.crossref_fetcher import _parse_crossref_item
from daily_paper.storage import (
    build_month_index,
    load_monthly_data,
    paper_publication_status,
    read_stored_classifier_version,
    save_monthly_data,
)


def _run_node_eval(js_code: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", js_code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


def test_item11_frontend_abstract_failure_notice_and_frontier_cache_reuse():
    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

let fail202611 = true;
let abs202612Fetches = 0;

const state = {
  monthsIndex: [
    { month: '2026-12', count: 1, published_count: 1, preprint_count: 0, unknown_count: 0, abs_bytes: 512 },
    { month: '2026-11', count: 1, published_count: 1, preprint_count: 0, unknown_count: 0, abs_bytes: 512 },
  ],
  monthsCache: {
    '2026-12': [{ id: 'p-dec', month: '2026-12', title: 'CFD solver', published: '2026-12-05', has_abstract: true, tags: ['前沿算法'], is_preprint: false, publication_type: 'journal' }],
    '2026-11': [{ id: 'p-nov', month: '2026-11', title: 'Mesh solver', published: '2026-11-10', has_abstract: true, tags: ['流体力学'], is_preprint: false, publication_type: 'journal' }],
  },
  allPapersData: [],
  filteredPapers: [],
  frontierCache: null,
  currentMonth: 'all',
  defaultMonth: '2026-12',
  monthExplicit: true,
  currentDate: '',
  currentSeenDate: '',
  currentStatus: 'all',
  currentPdf: 'all',
  currentLanguage: 'all',
  currentCategory: 'all',
  currentSpecial: '',
  currentSort: 'date-desc',
  searchTerm: 'turbulence',
  extraFilters: {},
  favorites: new Set(),
  readPapers: new Set(),
  selectedPaperIds: new Set(),
  failedMonths: [],
  dataLoadStatus: 'ready',
};
state.allPapersData = [...state.monthsCache['2026-12'], ...state.monthsCache['2026-11']];

const dom = {
  resultsCount: {
    innerHTML: '',
    get textContent() { return this.innerHTML.replace(/<[^>]*>/g, ''); },
    set textContent(value) { this.innerHTML = value; },
  },
  statusBtns: [],
  pdfBtns: [],
  languageBtns: [],
  sortBtns: [],
  summaryActions: [],
};

async function mockFetch(url) {
  const u = String(url);
  if (u.includes('data/abs/2026-12.json')) {
    abs202612Fetches += 1;
    return {
      ok: true,
      status: 200,
      async json() { return { 'p-dec': 'High-order turbulence simulation abstract.' }; },
    };
  }
  if (u.includes('data/abs/2026-11.json')) {
    if (fail202611) {
      return { ok: false, status: 503, async json() { return {}; } };
    }
    return {
      ok: true,
      status: 200,
      async json() { return { 'p-nov': 'Adaptive mesh turbulence closure abstract.' }; },
    };
  }
  if (u.includes('data/frontier.json')) {
    return {
      ok: true,
      status: 200,
      async json() {
        return [{ id: 'p-dec', month: '2026-12', title: 'CFD solver', published: '2026-12-05', has_abstract: true, tags: ['前沿算法'], is_preprint: false, publication_type: 'journal' }];
      },
    };
  }
  throw new Error('Unexpected URL: ' + u);
}

const ctx = vm.createContext({
  state,
  dom,
  fetch: mockFetch,
  AbortController,
  URL,
  URLSearchParams,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  console,
  window: { LITE_MONTHS_ENABLED: true, location: { href: 'https://example.org/', hash: '' } },
  document: {
    querySelectorAll: () => [],
    querySelector: () => null,
    getElementById: () => null,
  },
  renderMathInNode: () => {},
  renderMathInCards: () => {},
  renderPapers: () => {},
});
ctx.globalThis = ctx;

for (const file of ['utils.js', 'paper-card.js', 'dashboard.js', 'filters.js', 'data-loader.js']) {
  const src = fs.readFileSync(path.join('scripts/templates', file), 'utf8')
    .replace(/^import .*;$/gm, '')
    .replace(/^export /gm, '');
  vm.runInContext(src, ctx);
}

(async () => {
  // Run the real filters and result renderer so status text cannot erase the retry action.
  state.suppressHashChange = true;
  state.loadedCount = 0;
  for (const name of ['updateCategoryButtonCounts', 'renderExtraFilters', 'updateSummaryActionStates',
      'loadMorePapers', 'renderEmptyResults', 'updateLoadTrigger', 'updateQualityCard', 'updateRadarCard']) {
    ctx[name] = () => {};
  }

  // 1) Partial failure: 2026-12 succeeds, 2026-11 fails with 503 -> warning shown, NOT "已包含全部匹配"
  ctx.filterAndSortPapers();
  await ctx.ensureLoadedAbstractsForSearch('turbulence');
  const partialNotice = dom.resultsCount.textContent;
  assert.ok(partialNotice.includes('1/2 个月摘要加载失败'), partialNotice);
  assert.match(dom.resultsCount.innerHTML, /data-search-abstracts/);
  assert.ok(!partialNotice.includes('已包含全部匹配'), partialNotice);
  assert.equal(state.filteredPapers.length, 1);

  // 2) Order A: month abstract already loaded BEFORE frontier.json is fetched -> frontier reuses cached absMap without extra fetch
  const fetchesBeforeFrontier = abs202612Fetches;
  await ctx.loadFrontierData();
  assert.equal(abs202612Fetches, fetchesBeforeFrontier);
  assert.equal(state.frontierCache[0].abstract, 'High-order turbulence simulation abstract.');

  // 3) Retry after 2026-11 recovers -> succeeds and reports complete matches
  fail202611 = false;
  state.allPapersData = [...state.monthsCache['2026-12'], ...state.monthsCache['2026-11']];
  state.currentMonth = 'all';
  ctx.filterAndSortPapers();
  await ctx.ensureLoadedAbstractsForSearch('turbulence');
  const recoveredNotice = dom.resultsCount.textContent;
  assert.ok(recoveredNotice.includes('已包含全部匹配'), recoveredNotice);
  assert.doesNotMatch(dom.resultsCount.innerHTML, /data-search-abstracts/);
  assert.equal(state.filteredPapers.length, 2);

  // 4) Order B: reset abstract cache, load frontier FIRST, then load month abstract -> both hydrated
  ctx.resetAbstractLoaderState();
  state.monthsCache['2026-12'][0].abstract = '';
  state.frontierCache = null;
  await ctx.loadFrontierData();
  assert.equal(Boolean(state.frontierCache[0].abstract), false);
  await ctx.ensureMonthAbstracts('2026-12');
  assert.equal(state.monthsCache['2026-12'][0].abstract, 'High-order turbulence simulation abstract.');
  assert.equal(state.frontierCache[0].abstract, 'High-order turbulence simulation abstract.');

  console.log(JSON.stringify({ ok: true, partialNotice, recoveredNotice }));
})();
"""
    res = _run_node_eval(js)
    assert res["ok"] is True


def test_item15_unknown_publication_status_mutually_exclusive_and_unboosted(tmp_path):
    today = dt.datetime.now(generate_html.BEIJING_TZ).strftime("%Y-%m-%d")
    month = today[:7]
    papers = [
        {
            "id": "pub-1",
            "title": "Journal CFD Paper",
            "published": today,
            "source": "crossref",
            "doi": "10.1016/j.jcp.2026.100001",
            "venue": "Journal of Computational Physics",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 智能CFD"],
        },
        {
            "id": "pre-1",
            "title": "ArXiv Preprint Paper",
            "published": today,
            "source": "arxiv",
            "arxiv_id": "2612.00001",
            "publication_type": "preprint",
            "is_preprint": True,
            "tags": ["流体力学 / 智能CFD"],
        },
        {
            "id": "unk-1",
            "title": "Unverified Repository Entry",
            "published": today,
            "source": "openalex",
            "publication_type": "unknown",
            "is_preprint": False,
            "tags": ["流体力学 / 智能CFD"],
        },
    ]

    statuses = [paper_publication_status(p) for p in papers]
    assert statuses == ["published", "preprint", "unknown"]

    stats = generate_html.build_dashboard_stats(papers, {month: papers})
    assert stats["published_count"] == 1
    assert stats["preprint_count"] == 1
    assert stats["unknown_count"] == 1
    assert stats["published_count"] + stats["preprint_count"] + stats["unknown_count"] == stats["total_count"]
    assert stats["quality_combos"]["0100"] == 1

    save_monthly_data({month: papers}, str(tmp_path), docs_dir="")
    build_month_index(str(tmp_path), classifier_version="v-test")
    idx = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert idx[0]["published_count"] == 1
    assert idx[0]["preprint_count"] == 1
    assert idx[0]["unknown_count"] == 1
    assert idx[0]["published_count"] + idx[0]["preprint_count"] + idx[0]["unknown_count"] == idx[0]["count"]

    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ctx = vm.createContext({
  state: { searchTerm: '', selectedPaperIds: new Set(), readPapers: new Set(), favorites: new Set() },
  window: { location: { href: 'https://example.org/' } },
  URL,
});
for (const f of ['utils.js', 'paper-card.js']) {
  const s = fs.readFileSync('scripts/templates/' + f, 'utf8').replace(/^import .*;$/gm, '').replace(/^export /gm, '');
  vm.runInContext(s, ctx);
}
const base = { id: 'x', title: 'Test', published: '2026-12-05', source: 'openalex', tags: [] };
const pubP = { ...base, publication_type: 'journal', is_preprint: false };
const unkP = { ...base, publication_type: 'unknown', is_preprint: false };
const preP = { ...base, publication_type: 'preprint', is_preprint: true };

assert.equal(ctx.publicationStatus(pubP), 'published');
assert.equal(ctx.publicationStatus(unkP), 'unknown');
assert.equal(ctx.publicationStatus(preP), 'preprint');
assert.equal(ctx.publicationTypeLabel('unknown', false), 'Unverified');

const recPub = ctx.recommendationDetails(pubP);
const recUnk = ctx.recommendationDetails(unkP);
assert.ok(recPub.reasons.includes('已发表'));
assert.ok(!recUnk.reasons.includes('已发表'));
assert.equal(recPub.score - recUnk.score, 6);
assert.equal(ctx.influenceScore(pubP) - ctx.influenceScore(unkP), 8);
console.log(JSON.stringify({ ok: true }));
"""
    assert _run_node_eval(js)["ok"] is True


def test_item16_month_only_dates_excluded_from_day_level_stats():
    cfg = {"categories": {}, "keywords": []}
    cr_exact = _parse_crossref_item(
        {
            "DOI": "10.1016/j.jcp.2026.01",
            "title": ["Exact Dec 1st Turbulent Flow Solver"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "published-online": {"date-parts": [[2026, 12, 1]]},
            "type": "journal-article",
        },
        "2026-11-01",
        "2026-12-31",
        cfg,
        set(),
    )
    cr_month = _parse_crossref_item(
        {
            "DOI": "10.1016/j.jcp.2026.02",
            "title": ["Month Only December Turbulent Flow Solver"],
            "author": [{"given": "Alan", "family": "Turing"}],
            "published-print": {"date-parts": [[2026, 12]]},
            "type": "journal-article",
        },
        "2026-11-01",
        "2026-12-31",
        cfg,
        set(),
    )
    raw_month = {"id": "raw-m", "title": "Raw YYYY-MM", "published": "2026-12", "first_seen": "2026-12-05"}
    raw_year = {"id": "raw-y", "title": "Raw YYYY", "published": "2026", "first_seen": "2026-12-05"}
    normalize_dates([raw_month, raw_year])

    assert cr_exact["published"] == "2026-12-01"
    assert cr_exact["date_precision"] == "day"
    assert cr_month["published"] == "2026-12-01"
    assert cr_month["date_precision"] == "month"
    assert cr_month["published_raw"] == "2026-12"
    assert cr_month["date_status"] == "approximate"
    assert raw_month["published"] == "2026-12-01"
    assert raw_month["date_precision"] == "month"
    assert raw_year["date_precision"] == "year"

    cr_exact["first_seen"] = "2026-12-05"
    cr_month["first_seen"] = "2026-12-05"

    assert generate_html.is_daily_ingested_paper(cr_exact, seen_date="2026-12-05") is True
    assert generate_html.is_daily_ingested_paper(cr_month, seen_date="2026-12-05") is False
    assert generate_html.is_daily_ingested_paper(raw_month, seen_date="2026-12-05") is False
    assert generate_html.is_daily_ingested_paper(raw_year, seen_date="2026-12-05") is False

    ingest = generate_html.compute_ingestion_stats(
        [cr_exact, cr_month, raw_month, raw_year],
        reference_today="2026-12-10",
    )
    assert ingest["seen_counts"]["2026-12-05"] == 1

    fe_month = generate_html.HTMLGenerator.frontend_paper(cr_month)
    assert fe_month["date_precision"] == "month"
    assert fe_month["published_raw"] == "2026-12"

    js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ctx = vm.createContext({ window: { location: { href: 'https://example.org/' } }, URL });
vm.runInContext(fs.readFileSync('scripts/templates/utils.js', 'utf8').replace(/^export /gm, ''), ctx);

const exactDay = { published: '2026-12-01', date_precision: 'day', first_seen: '2026-12-05' };
const monthOnly = { published: '2026-12-01', published_raw: '2026-12', date_precision: 'month', first_seen: '2026-12-05' };
const yearOnly = { published: '2026', date_precision: 'year', date_status: 'year_only', first_seen: '2026-12-05' };

assert.equal(ctx.hasExactPublicationDay(exactDay), true);
assert.equal(ctx.hasExactPublicationDay(monthOnly), false);
assert.equal(ctx.hasExactPublicationDay(yearOnly), false);
assert.equal(ctx.isDailyIngestedPaper(exactDay, '2026-12-05'), true);
assert.equal(ctx.isDailyIngestedPaper(monthOnly, '2026-12-05'), false);
assert.equal(ctx.formatDate(exactDay.published, exactDay.date_precision), '2026年12月1日');
assert.equal(ctx.formatDate(monthOnly.published, monthOnly.date_precision), '2026年12月');
assert.equal(ctx.formatDate(monthOnly.published_raw, monthOnly.date_precision), '2026年12月');
assert.equal(ctx.formatDate(yearOnly.published, yearOnly.date_precision), '2026年');
console.log(JSON.stringify({ ok: true }));
"""
    assert _run_node_eval(js)["ok"] is True


def test_item12_delta_preserves_explicit_tag_clear_and_updates_index_classifier_version(tmp_path):
    base_records = [
        {
            "id": "p-clear",
            "title": "Brain Tumor Level Set Segmentation",
            "authors": "Alice Smith",
            "abstract": "Valid medical imaging abstract that must never be lost during tag clear.",
            "abstract_status": "enriched",
            "published": "2026-12-03",
            "source": "crossref",
            "doi": "10.1000/clear.1",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 其他"],
            "primary_domain": "流体力学 / 其他",
        },
        {
            "id": "p-replace",
            "title": "Compressible WENO Neural Solver",
            "authors": "Bob Lee",
            "abstract": "Compressible flow neural WENO scheme abstract.",
            "published": "2026-12-04",
            "source": "crossref",
            "doi": "10.1000/replace.1",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 其他"],
            "primary_domain": "流体力学 / 其他",
        },
        {
            "id": "p-unchanged",
            "title": "Turbulent Channel DNS",
            "authors": "Carol Wu",
            "abstract": "Direct numerical simulation of channel flow.",
            "published": "2026-12-05",
            "source": "crossref",
            "doi": "10.1000/unchanged.1",
            "publication_type": "journal",
            "is_preprint": False,
            "tags": ["流体力学 / 湍流与燃烧"],
            "primary_domain": "流体力学 / 湍流与燃烧",
        },
    ]

    target_dir = tmp_path / "data"
    save_monthly_data({"2026-12": copy.deepcopy(base_records)}, str(target_dir), docs_dir="")
    build_month_index(str(target_dir), classifier_version="cls-v1")
    assert read_stored_classifier_version(str(target_dir)) == "cls-v1"

    updated_records = copy.deepcopy(base_records)
    updated_records[0]["tags"] = []
    updated_records[0]["primary_domain"] = ""
    updated_records[1]["tags"] = ["流体力学 / 智能CFD", "前沿算法 / 离散格式与界面算子嵌入"]
    updated_records[1]["primary_domain"] = "前沿算法 / 离散格式与界面算子嵌入"

    delta = archive_guard.extract_delta_from_papers(
        base_records,
        updated_records,
        latest_run={"date": "2026-12-10", "updated_at": "2026-12-10 01:20:00 UTC", "classifier_version": "cls-v2"},
    )
    archive_guard.apply_delta_bundle(delta, target_dir)

    persisted = {p["id"]: p for p in load_monthly_data(str(target_dir))["2026-12"]}
    assert persisted["p-clear"]["tags"] == []
    assert persisted["p-clear"]["primary_domain"] == ""
    assert "Valid medical imaging abstract" in persisted["p-clear"]["abstract"]
    assert persisted["p-replace"]["tags"] == ["流体力学 / 智能CFD", "前沿算法 / 离散格式与界面算子嵌入"]
    assert persisted["p-unchanged"]["tags"] == ["流体力学 / 湍流与燃烧"]

    # Monthly index must immediately reflect cls-v2 so a second run does not re-trigger full reclassification
    assert read_stored_classifier_version(str(target_dir)) == "cls-v2"


def test_item14_historical_due_backoff_sampling_and_oldest_wait_days():
    today_bj = "2026-12-10"
    historical = {
        "2026-09": [
            {
                "id": "due-old",
                "title": "Turbulent Boundary Layer Paper Needing Abstract",
                "authors": "Zhang San",
                "abstract": "",
                "published": "2026-09-15",
                "doi": "10.1016/j.jcp.2026.9001",
                "source": "crossref",
                "enrich_attempts": 2,  # 2 attempts -> 3-day backoff; 2026-11-25 -> 15 days wait (DUE)
                "enrich_last_attempt": "2026-11-25",
            },
            {
                "id": "not-due",
                "title": "Recent Attempted Paper Still In Backoff",
                "authors": "Li Si",
                "abstract": "",
                "published": "2026-09-16",
                "doi": "10.1016/j.jcp.2026.9002",
                "source": "crossref",
                "enrich_attempts": 3,  # 3 attempts -> 7-day backoff; 2026-12-08 -> only 2 days (NOT DUE)
                "enrich_last_attempt": "2026-12-08",
            },
            {
                "id": "exhausted",
                "title": "Exhausted Max Attempts Paper",
                "authors": "Wang Wu",
                "abstract": "",
                "published": "2026-09-17",
                "doi": "10.1016/j.jcp.2026.9003",
                "source": "crossref",
                "enrich_attempts": 5,  # MAX_ENRICH_ATTEMPTS reached -> SKIP
                "enrich_last_attempt": "2026-10-01",
            },
        ]
    }

    selected, stats = fetch_papers.PaperFetcher.select_due_historical_backoff_papers(
        historical,
        current_candidates=[],
        today_bj=today_bj,
        batch_limit=10,
    )
    assert [p["id"] for p in selected] == ["due-old"]
    assert stats["due_total"] == 1
    assert stats["selected"] == 1
    assert stats["oldest_wait_days"] == 15
    assert stats["not_due_skipped"] == 1
    assert stats["exhausted_skipped"] == 1


def test_item18_arxiv_retains_upstream_doi_and_journal_ref_without_false_formal_claim():
    cfg = {
        "categories": {},
        "keywords": [],
        "venues": {"journals": ["Journal of Computational Physics"], "conferences": ["NeurIPS"]},
    }
    pub_dt = dt.datetime(2026, 12, 8, 12, 0, tzinfo=dt.timezone.utc)

    res_with_doi = SimpleNamespace(
        entry_id="http://arxiv.org/abs/2612.01234v1",
        title="Physics-Informed Finite Volume Solver for Two-Phase Boiling",
        authors=[SimpleNamespace(name="Ada Lovelace"), SimpleNamespace(name="Qian Xuesen")],
        summary="A conservative neural finite-volume solver for boiling flow.",
        published=pub_dt,
        pdf_url="http://arxiv.org/pdf/2612.01234v1",
        categories=["physics.flu-dyn"],
        doi="https://doi.org/10.1016/j.jcp.2026.115000",
        journal_ref="Journal of Computational Physics, Vol. 520, 115000 (2026)",
        comment="28 pages, 12 figures",
    )
    p1 = _arxiv_result_to_paper(res_with_doi, cfg)
    assert p1["doi"] == "10.1016/j.jcp.2026.115000"
    assert p1["doi_source"] == "arxiv"
    assert p1["external_ids"]["DOI"] == "10.1016/j.jcp.2026.115000"
    assert p1["journal_ref"] == "Journal of Computational Physics, Vol. 520, 115000 (2026)"
    assert p1["journal_ref_source"] == "arxiv"
    assert p1["venue_candidate"] == "Journal of Computational Physics"
    # Remains preprint until independently verified by a formal publication source
    assert p1["is_preprint"] is True
    assert p1["publication_type"] == "preprint"
    assert p1["venue"] == ""

    res_no_doi = SimpleNamespace(
        entry_id="http://arxiv.org/abs/2612.01235v1",
        title="Pure ArXiv Preprint on LES Turbulence Closure",
        authors=[SimpleNamespace(name=" Ludwig Prandtl ")],
        summary="Subgrid-scale closure model.",
        published=pub_dt,
        pdf_url="http://arxiv.org/pdf/2612.01235v1",
        categories=["physics.flu-dyn"],
        doi=None,
        journal_ref=None,
        comment=None,
    )
    p2 = _arxiv_result_to_paper(res_no_doi, cfg)
    assert p2["doi"] == ""
    assert "doi_source" not in p2
    assert "journal_ref" not in p2

    res_freetext = SimpleNamespace(
        entry_id="http://arxiv.org/abs/2612.01236v1",
        title="Free-Text Journal Reference Preprint on Droplet Impact",
        authors=[SimpleNamespace(name="G. I. Taylor")],
        summary="Droplet impact dynamics.",
        published=pub_dt,
        pdf_url="http://arxiv.org/pdf/2612.01236v1",
        categories=["physics.flu-dyn"],
        doi="",
        journal_ref="Fluid Dyn. Res. 58 (2026) 045501",
        comment="",
    )
    p3 = _arxiv_result_to_paper(res_freetext, cfg)
    assert p3["doi"] == ""
    assert p3["journal_ref"] == "Fluid Dyn. Res. 58 (2026) 045501"
    assert p3["journal_ref_source"] == "arxiv"
    assert p3["is_preprint"] is True
    assert p3["venue"] == ""


def test_item17_repair_publication_dates_migrates_month_bucket_and_is_idempotent(tmp_path):
    jan_records = [
        {
            "id": "move-to-feb",
            "title": "Placeholder Jan 1 Paper Actually Published in Feb",
            "authors": " Osborne Reynolds ",
            "published": "2026-01-01",
            "source": "openalex",
            "publication_type": "journal",
            "is_preprint": False,
        },
        {
            "id": "stay-in-jan",
            "title": "Confirmed Jan 15 Paper",
            "authors": " Claude Navier ",
            "published": "2026-01-15",
            "source": "crossref",
            "publication_type": "journal",
            "is_preprint": False,
        },
    ]
    save_monthly_data({"2026-01": jan_records}, str(tmp_path), docs_dir="")
    build_month_index(str(tmp_path), classifier_version="v-init")

    def fake_repair(paper):
        if paper["id"] == "move-to-feb":
            return {"published": "2026-02-13", "publication_date_source": "crossref_doi"}
        return None

    res1 = repair_publication_dates.repair_dates_in_directory(tmp_path, repair_fn=fake_repair)
    assert res1 == {"checked": 1, "updated": 1, "migrated": 1, "dry_run": False}

    buckets = load_monthly_data(str(tmp_path))
    assert [p["id"] for p in buckets["2026-01"]] == ["stay-in-jan"]
    assert [p["id"] for p in buckets["2026-02"]] == ["move-to-feb"]
    assert buckets["2026-02"][0]["published"] == "2026-02-13"
    assert buckets["2026-02"][0]["date_precision"] == "day"

    idx = {e["month"]: e["count"] for e in json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))}
    assert idx == {"2026-02": 1, "2026-01": 1}

    # Re-running the exact same maintenance command must be a no-op
    res2 = repair_publication_dates.repair_dates_in_directory(tmp_path, repair_fn=fake_repair)
    assert res2 == {"checked": 0, "updated": 0, "migrated": 0, "dry_run": False}


def test_item21_pdf_extract_script_executes_cleanly_without_reference_error(monkeypatch):
    js = f"""
const assert = require('node:assert/strict');
const vm = require('node:vm');

const metas = {{
  'meta[name="citation_pdf_url"], meta[property="citation_pdf_url"]': {{
    content: '/content/pdfs/10.1016_j.jcp.2026.101.pdf',
  }},
}};
const anchors = [
  {{
    getAttribute: (k) => k === 'href' ? 'https://arxiv.org/pdf/2612.09999.pdf' : '',
    textContent: 'Download Preprint PDF',
  }},
  {{
    getAttribute: (k) => k === 'href' ? 'javascript:void(0)' : '',
    textContent: 'Broken link .pdf',
  }},
];

const ctx = vm.createContext({{
  __DAILYPAPER_PDF_WAIT_MS: 0,
  location: {{ href: 'https://publisher.example.org/article/view/101' }},
  document: {{
    querySelector: (sel) => metas[sel] || null,
    querySelectorAll: (sel) => sel === 'a[href]' ? anchors : [],
  }},
  URL,
  setTimeout: (fn) => {{ fn(); return 1; }},
}});
ctx.globalThis = ctx;

const fn = vm.runInContext('(' + {json.dumps(PDF_EXTRACT_SCRIPT)} + ')', ctx);
fn().then(out => {{
  assert.equal(out.url, 'https://publisher.example.org/article/view/101');
  assert.equal(out.resultCount, 2);
  assert.equal(out.results[0].href, 'https://publisher.example.org/content/pdfs/10.1016_j.jcp.2026.101.pdf');
  assert.equal(out.results[1].href, 'https://arxiv.org/pdf/2612.09999.pdf');
  console.log(JSON.stringify(out));
}});
"""
    out = _run_node_eval(js)
    assert out["resultCount"] == 2

    monkeypatch.setattr(
        "daily_paper.pdf_enrich._resolve_safe_browser_destination",
        lambda url, allowed_domains=None, **kw: "https://www.sciencedirect.com/article/view/101",
    )

    # Also verify _browser_fetch_pdf handles script error dict cleanly and populates pdf_url on valid result
    paper = {"id": "p1", "doi": "10.1016/j.jcp.2026.101"}
    monkeypatch.setattr(
        "daily_paper.pdf_enrich.evaluate_in_chrome",
        lambda *a, **kw: {"error": "ReferenceError: foo", "error_type": "ReferenceError", "results": []},
    )
    assert _browser_fetch_pdf(paper, {}, {}) is False
    assert "pdf_url" not in paper

    monkeypatch.setattr(
        "daily_paper.pdf_enrich.evaluate_in_chrome",
        lambda *a, **kw: {"url": out["url"], "resultCount": 1, "results": [out["results"][0]]},
    )
    assert _browser_fetch_pdf(paper, {}, {"allowed_domains": ["publisher.example.org", "sciencedirect.com"]}) is True
    assert paper["pdf_url"] == "https://publisher.example.org/content/pdfs/10.1016_j.jcp.2026.101.pdf"

    err = BrowserScriptError("boom", error_type="ReferenceError")
    assert err.error_type == "ReferenceError"


def test_item24_quickstart_scripts_use_pytest_and_propagate_exit_codes(tmp_path):
    ps1_text = (ROOT / "quickstart.ps1").read_text(encoding="utf-8")
    sh_text = (ROOT / "quickstart.sh").read_text(encoding="utf-8")
    assert "test.py" not in ps1_text
    assert "test.py" not in sh_text
    assert "pytest" in ps1_text
    assert "pytest" in sh_text
    assert "set -euo pipefail" in sh_text

    pass_test = tmp_path / "test_ok.py"
    pass_test.write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    fail_test = tmp_path / "test_fail.py"
    fail_test.write_text("def test_fail():\n    assert 1 == 2\n", encoding="utf-8")

    base_env = os.environ.copy()
    base_env["PYTHONUTF8"] = "1"
    base_env["PYTHONIOENCODING"] = "utf-8"
    base_env["DAILYPAPER_PYTHON"] = sys.executable
    base_env["DAILYPAPER_VENV_PYTHON"] = sys.executable
    base_env["DAILYPAPER_SKIP_BUILD"] = "1"
    cmd = (
        ["pwsh", "-NoProfile", "-File", str(ROOT / "quickstart.ps1")]
        if os.name == "nt"
        else ["bash", str(ROOT / "quickstart.sh")]
    )

    # 1) Passing run -> exit 0
    env_ok = {**base_env, "DAILYPAPER_SKIP_INSTALL": "1", "DAILYPAPER_PYTEST_ARGS": f"-q {pass_test}"}
    r_ok = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env_ok,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "完成！" in r_ok.stdout

    # 2) Failing test -> non-zero exit & must NOT print success banner
    env_fail_test = {**base_env, "DAILYPAPER_SKIP_INSTALL": "1", "DAILYPAPER_PYTEST_ARGS": f"-q {fail_test}"}
    r_fail_test = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env_fail_test,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert r_fail_test.returncode != 0
    assert "完成！" not in r_fail_test.stdout

    # 3) Failing pip install -> non-zero exit & must NOT print success banner
    missing_req = tmp_path / "nonexistent_requirements.txt"
    env_fail_pip = {
        **base_env,
        "DAILYPAPER_SKIP_INSTALL": "0",
        "DAILYPAPER_PIP_ARGS": f"--no-index -r {missing_req}",
        "DAILYPAPER_PYTEST_ARGS": f"-q {pass_test}",
    }
    r_fail_pip = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env_fail_pip,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert r_fail_pip.returncode != 0
    assert "完成！" not in r_fail_pip.stdout


class _FakeZoteroClient:
    def __init__(self, *, fail_create: bool = False, fail_attachment: bool = False):
        self.fail_create = fail_create
        self.fail_attachment = fail_attachment
        self.store: list[dict] = []
        self.create_payloads: list[list[dict]] = []
        self.attachment_calls: list[tuple[list[str], str | None, bool]] = []

    def _filter_items(self, *, top_only: bool = False, **kwargs):
        q_low = str(kwargs.get("q") or "").strip().lower()
        qmode = str(kwargs.get("qmode") or "titleCreatorYear").strip()
        item_type_expr = str(kwargs.get("itemType") or "").strip()
        start = int(kwargs.get("start") or 0)
        limit = int(kwargs.get("limit") or 25)
        matched = []
        for entry in self.store:
            data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
            itype = str(data.get("itemType") or "")
            if top_only and (itype in ("attachment", "note") or data.get("parentItem")):
                continue
            if item_type_expr == "-attachment || -note" and itype in ("attachment", "note"):
                continue
            elif item_type_expr == "-attachment || note" and itype == "attachment":
                continue
            if not q_low:
                matched.append(entry)
                continue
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
            if all(tok in haystack for tok in q_low.split()):
                matched.append(entry)
        return matched[start : start + limit]

    def items(self, **kwargs):
        return self._filter_items(top_only=False, **kwargs)

    def top(self, **kwargs):
        return self._filter_items(top_only=True, **kwargs)

    def create_items(self, payload: list[dict]):
        self.create_payloads.append(copy.deepcopy(payload))
        if self.fail_create:
            return {"successful": {}, "unchanged": {}, "failed": {"0": {"code": 400, "message": "Invalid item"}}}
        created = {}
        for idx, item in enumerate(payload):
            key = f"ZKEY{len(self.store) + 1:04d}"
            stored = {"key": key, "data": {"key": key, **copy.deepcopy(item)}}
            self.store.append(stored)
            created[str(idx)] = stored
        return {"successful": created, "unchanged": {}, "failed": {}}

    def attachment_simple(self, files: list[str], parentid: str | None = None):
        assert isinstance(files, list) and all(isinstance(p, str) for p in files)
        all_exist = all(Path(p).is_file() and Path(p).read_bytes().startswith(b"%PDF") for p in files)
        self.attachment_calls.append((list(files), parentid, all_exist))
        if self.fail_attachment:
            return {"success": [], "failure": files, "unchanged": []}
        return {"success": [{"key": f"ATT_{parentid}"}], "failure": [], "unchanged": []}


def test_item6_zotero_exporter_full_metadata_dedup_unknown_buckets_and_receipts(tmp_path):
    # 1) Unknown month buckets (2026-unk.json and unknown.json) must be enumerated alongside YYYY-MM.json
    save_monthly_data(
        {
            "2026-12": [
                {
                    "id": "doi-paper",
                    "title": "High-Order Discontinuous Galerkin Boiling Solver",
                    "authors": "Ada Lovelace, Qian Xuesen",
                    "abstract": "Full boiling flow abstract.",
                    "published": "2026-12-06",
                    "doi": "https://doi.org/10.1016/j.jcp.2026.108888",
                    "pdf_url": "https://example.org/doi-paper.pdf",
                    "venue": "Journal of Computational Physics",
                    "publication_type": "journal",
                    "is_preprint": False,
                    "tags": ["流体力学 / 多相流"],
                }
            ],
            "2026-unk": [
                {
                    "id": "arxiv-only",
                    "title": "Pure ArXiv Neural Operator Paper",
                    "authors": "Alan Turing",
                    "abstract": "Neural operator abstract.",
                    "published": "2026",
                    "arxiv_id": "2612.54321v2",
                    "publication_type": "preprint",
                    "is_preprint": True,
                    "tags": ["流体力学 / 智能CFD"],
                }
            ],
            "unknown": [
                {
                    "id": "unk-doi",
                    "title": "Unknown Date Conference Paper",
                    "authors": "John von Neumann",
                    "abstract": "Shock capturing abstract.",
                    "published": "unknown",
                    "doi": "10.1145/9999999.8888888",
                    "pdf_url": "https://example.org/unk-doi.pdf",
                    "venue": "Proceedings of ICML 2026",
                    "publication_type": "conference",
                    "is_preprint": False,
                    "tags": ["机器学习"],
                }
            ],
        },
        str(tmp_path),
        docs_dir="",
    )

    loaded = export_to_zotero.load_papers(str(tmp_path))
    assert {p["id"] for p in loaded} == {"doi-paper", "arxiv-only", "unk-doi"}

    # 2) Full failure receipt -> created=0, failed=3 (never falsely counted as success!)
    zot_fail = _FakeZoteroClient(fail_create=True)
    rep_fail = export_to_zotero.export_papers_to_zotero(
        loaded,
        zot_fail,
        no_pdf=True,
        sleep_seconds=0,
    )
    assert rep_fail["created"] == 0
    assert rep_fail["failed"] == 3
    # Verify first submission already contains full metadata (not bare {"itemType": "journalArticle", "DOI": ...})
    first_submitted = zot_fail.create_payloads[0][0]
    assert first_submitted["title"] == "High-Order Discontinuous Galerkin Boiling Solver"
    assert first_submitted["abstractNote"] == "Full boiling flow abstract."
    assert len(first_submitted["creators"]) == 2
    assert first_submitted["publicationTitle"] == "Journal of Computational Physics"

    # 3) Parent creation succeeds + PDF attachment fails -> created=3, attachment_failed=3
    zot_att_fail = _FakeZoteroClient(fail_create=False, fail_attachment=True)
    rep_att_fail = export_to_zotero.export_papers_to_zotero(
        loaded,
        zot_att_fail,
        no_pdf=False,
        download_pdf_fn=lambda p: (b"%PDF-1.4 fake bytes", f"{p['id']}.pdf"),
        sleep_seconds=0,
    )
    assert rep_att_fail["created"] == 3
    assert rep_att_fail["failed"] == 0
    assert rep_att_fail["attachment_succeeded"] == 0
    assert rep_att_fail["attachment_failed"] == 3
    assert all(file_existed for _, _, file_existed in zot_att_fail.attachment_calls)

    # 4) Re-running against the populated Zotero client -> both DOI and pure-arXiv records are deduplicated!
    rep_rerun = export_to_zotero.export_papers_to_zotero(
        loaded,
        zot_att_fail,
        no_pdf=False,
        download_pdf_fn=lambda p: (b"%PDF-1.4 fake bytes", f"{p['id']}.pdf"),
        sleep_seconds=0,
    )
    assert rep_rerun["created"] == 0
    assert rep_rerun["skipped"] == 3
    assert rep_rerun["failed"] == 0
    assert len(zot_att_fail.store) == 3


def test_item20_workflows_separate_read_collect_from_write_publish_and_pin_action_shas():
    import re

    sha_re = re.compile(r"^[^/]+/[^@]+@[0-9a-f]{40}$")
    update_wf = yaml.safe_load((ROOT / ".github/workflows/update-papers.yml").read_text(encoding="utf-8"))
    deploy_wf = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8"))
    composite = yaml.safe_load((ROOT / ".github/actions/build-deploy/action.yml").read_text(encoding="utf-8"))

    jobs = update_wf["jobs"]
    assert jobs["collect-backfill"]["permissions"] == {"contents": "read"}
    assert jobs["collect-daily"]["permissions"] == {"contents": "read"}
    assert jobs["update-papers"]["permissions"] == {"contents": "write"}
    assert deploy_wf["jobs"]["build-verify-deploy"]["permissions"] == {"contents": "write"}

    # Ensure external API secrets are NOT exposed in the write-privileged update-papers publish job
    publish_steps_dump = json.dumps(jobs["update-papers"]["steps"])
    assert "OPENALEX_API_KEY" not in publish_steps_dump
    assert "SEMANTIC_SCHOLAR_API_KEY" not in publish_steps_dump
    assert "WOS_API_KEY" not in publish_steps_dump

    all_steps = (
        [s for job in jobs.values() for s in job.get("steps", [])]
        + [s for job in deploy_wf["jobs"].values() for s in job.get("steps", [])]
        + list(composite["runs"]["steps"])
    )
    for step in all_steps:
        uses = step.get("uses")
        if not uses or uses.startswith("./"):
            continue
        assert sha_re.match(uses), f"Unpinned GitHub Action reference: {uses}"
