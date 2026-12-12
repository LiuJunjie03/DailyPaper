import json
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from generate_html import (
    BEIJING_TZ,
    HTMLGenerator,
    build_dashboard_stats,
    build_smart_cfd_trends,
    is_complete_publication_date,
)
from daily_paper.sources.google_scholar import _looks_like_scholar_snippet
from daily_paper.sources.cnki_detail import apply_cnki_detail, parse_cnki_detail_html
from enrich_abstracts import is_reliable_abstract, needs_enrichment, openalex_abstract


def write_sample_month(data_dir: Path):
    data_dir.mkdir()
    papers = [
        {
            "id": "2606.00001",
            "title": "Neural surrogate model for turbulent flow",
            "authors": ["Ada Lovelace", "Qian Xuesen"],
            "abstract": "A CFD surrogate model for turbulent flow.",
            "published": "2026-06-01",
            "first_seen": "2026-06-02",
            "tags": ["流体力学", "流体力学 / 智能CFD", "机器学习"],
            "keywords": ["CFD", "turbulence"],
            "categories": ["physics.flu-dyn"],
            "arxiv_id": "2606.00001",
            "arxiv_url": "https://arxiv.org/abs/2606.00001",
            "paper_url": "https://arxiv.org/abs/2606.00001",
            "pdf_url": "https://arxiv.org/pdf/2606.00001",
            "doi": "10.0000/example",
            "citation_count": 5,
        }
    ]
    (data_dir / "2026-06.json").write_text(json.dumps(papers, ensure_ascii=False), encoding="utf-8")


def _read_all_js(output_dir: Path) -> str:
    """拼接 docs/js/ 下所有 JS 文件内容，用于跨模块断言"""
    parts = []
    for f in sorted((output_dir / "js").glob("*.js")):
        parts.append(f.read_text(encoding="utf-8"))
    return "".join(parts)


def test_frontend_generation_uses_compact_dashboard(tmp_path):
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "docs"
    write_sample_month(data_dir)

    generator = HTMLGenerator(data_dir=str(data_dir), output_dir=str(output_dir))
    generator.run()

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    css = (output_dir / "css" / "style.css").read_text(encoding="utf-8")
    js = _read_all_js(output_dir)

    from html.parser import HTMLParser

    class ButtonAudit(HTMLParser):
        in_button = False

        def handle_starttag(self, tag, attrs):
            if tag == "button":
                assert not self.in_button, "nested button in the generated HTML"
                self.in_button = True
            if dict(attrs).get("id") == "monthlyPicker":
                assert tag == "input" and dict(attrs).get("type") == "month"
                assert "max" not in dict(attrs)

        def handle_endtag(self, tag):
            if tag == "button":
                self.in_button = False

    ButtonAudit().feed(html)
    assert 'class="summary-item summary-action" data-summary-action="month"' in html
    assert 'class="month-filter" aria-pressed="false"' in html
    assert 'id="monthPrevBtn"' in html and 'id="monthNextBtn"' in html
    assert 'id="monthlyPicker"' in html

    assert "dashboard-summary" in html
    assert "dailyDatePicker" in html
    assert "seenCountsData" in html
    assert "recentPubCountsData" in html
    assert "按论文发表日期筛选" in html
    assert "本次新入库" not in html
    assert "今日发表" in html
    assert "昨天发表" in html
    assert "本期新抓获" in html
    assert "summary-detail" in html
    assert "summary-compare" in html
    assert "summary-spark" in html
    assert "summary-ring" in html
    assert "data-summary-action=\"pdf\"" in html
    assert "data-summary-action=\"smart-cfd\"" in html
    assert "smartCfdTrendsData" in html
    assert "data-trend-mode=\"year\"" in html
    assert "data-trend-mode=\"quarter\"" in html
    assert "data-chart-type=\"line\"" in html
    assert "data-chart-type=\"bar\"" in html
    assert "trendYearSelect" in html
    assert "评分计算说明" in html
    assert "本月新增" in html
    assert "较上月" in html
    assert "总量" in html
    assert "占比 " in html
    assert "智能 CFD" in html
    assert "四类快筛" in html
    assert 'id="radarSubDetail" data-default-detail="全库占比' in html
    assert "预出版" in html
    assert "筛选条件" in html
    assert "推荐优先" in html
    assert "影响力优先" in html
    assert "影响力分综合影响因子" in html
    assert "选中当前页" in html
    assert "复制标识符" in html
    assert "dashboard-summary" in css
    assert "daily-date-picker" in css
    assert "summary-action" in css
    assert "再次点击恢复默认" in css
    assert "summary-spark" in css
    assert "summary-ring" in css
    assert "conic-gradient" in css
    assert "filter-panel" in css
    assert "recommendationScore" in js
    assert "recommendationDetails" in js
    assert "score-pill" in js
    assert "currentDate" in js
    assert "currentSeenDate" in js
    assert "isDailyIngestedPaper" in js
    assert "currentSpecial" in js
    assert "summaryActionIsActive" in js
    assert "Boolean(state.currentSeenDate)" in js
    assert "ingest-badge" in js
    assert "summaryActions" in js
    assert 'class="today-filter" aria-pressed="false"' in html
    assert "event.target.closest('.today-date-controls')" in js
    assert 'dom.dailyDatePicker.value = state.currentDate ||' in js
    assert "early-access" in js
    assert "SMART_CFD_TRENDS" in js
    assert "currentChartType" in js
    assert "currentMode" in js
    assert "发表 ${count} 篇论文" in js
    assert "filteredPapers.slice(0, state.loadedCount)" in js
    assert "摘要待补全" in js


def test_google_scholar_snippets_are_not_reliable_abstracts():
    """GS snippet 不应作为前端摘要；但若已被可靠来源补全则允许有 abstract。"""
    _RELIABLE_SOURCES = {"crossref", "openalex", "semantic_scholar", "publisher_meta"}
    data_dir = Path(__file__).parent.parent / "data"
    for month_file in data_dir.glob("????-??.json"):
        papers = json.loads(month_file.read_text(encoding="utf-8"))
        for paper in papers:
            if paper.get("abstract_status") == "unreliable_google_scholar_snippet":
                assert paper.get("source") == "google_scholar"
                # 如果已被可靠来源补全，abstract 可不为空
                enriched_by = paper.get("abstract_source", "")
                if enriched_by not in _RELIABLE_SOURCES:
                    assert not (paper.get("abstract") or "").strip()
                    assert (paper.get("scholar_snippet") or "").strip()


def test_incomplete_publication_dates_do_not_drive_homepage_stats_or_sorting(tmp_path):
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "docs"
    data_dir.mkdir()
    from datetime import datetime
    import re

    today = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    current_month = today[:7]
    complete_paper = {
        "id": "today",
        "title": "Complete date CFD paper",
        "authors": ["Ada"],
        "abstract": "A reliable abstract about CFD.",
        "published": today,
        "first_seen": today,
        "tags": ["流体力学"],
        "keywords": [],
        "categories": ["physics.flu-dyn"],
        "arxiv_url": "https://arxiv.org/abs/2606.00001",
        "paper_url": "https://arxiv.org/abs/2606.00001",
        "pdf_url": "",
    }
    year_only_paper = {
        **complete_paper,
        "id": "year-only",
        "title": "Year only CFD paper",
        "published": today[:4],
        "first_seen": today,
    }
    backfilled_old_paper = {
        **complete_paper,
        "id": "backfilled-old",
        "title": "Historical backfilled CFD paper",
        "published": "2024-03-10",
        "first_seen": today,
    }
    (data_dir / f"{current_month}.json").write_text(
        json.dumps([complete_paper, year_only_paper], ensure_ascii=False),
        encoding="utf-8",
    )
    (data_dir / "2024-03.json").write_text(
        json.dumps([backfilled_old_paper], ensure_ascii=False),
        encoding="utf-8",
    )

    generator = HTMLGenerator(data_dir=str(data_dir), output_dir=str(output_dir))
    generator.run()

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    js = _read_all_js(output_dir)
    summary_values = re.findall(r'<span class="summary-value">(.*?)</span>', html)

    assert summary_values[:2] == ["1", "1"]
    assert is_complete_publication_date(today)
    assert not is_complete_publication_date(today[:4])
    assert "function isCompleteDate" in js
    assert "function sortTimestamp" in js
    assert "if (!isCompleteDate(paper.published)) return 365;" in js


def test_frontend_template_never_displays_scholar_snippet_as_abstract():
    # 该逻辑在 paper-card.js 中
    templates = Path(__file__).parent.parent / "scripts" / "templates"
    js_files = sorted(templates.glob("*.js"))
    js = "".join(f.read_text(encoding="utf-8") for f in js_files)

    assert "paper.scholar_snippet" not in js
    assert 'paper["scholar_snippet"]' not in js
    assert "paper['scholar_snippet']" not in js
    assert "unreliable_google_scholar_snippet" in js


def test_google_scholar_snippet_detector_flags_fragments():
    assert _looks_like_scholar_snippet(
        "using neural networks. Furthermore, there is a potential to develop specialized network   datasets"
    )
    assert not _looks_like_scholar_snippet(
        "This paper presents a complete abstract with a clear subject, method, and result. "
        "It explains the computational setup, summarizes the main finding, and ends as a normal paragraph. "
        "The wording is coherent enough to be treated as an abstract rather than a search-result snippet."
    )


def test_abstract_enrichment_helpers():
    inverted = {"This": [0], "abstract": [2], "is": [1], "ordered": [3]}
    assert openalex_abstract(inverted) == "This is abstract ordered"
    assert not is_reliable_abstract("short fragment")
    assert is_reliable_abstract(
        "This abstract describes a complete study with enough methodological and result detail to be useful. "
        "It explains the experimental setup, the computational procedure, the principal observation, and the "
        "interpretation of the results in a coherent paragraph. The final sentence closes normally."
    )


def test_cnki_detail_parser_extracts_metadata():
    html = """
    <section class="brief">
      <h1>计算流体力学代理模型研究 网络首发</h1>
      <h3 class="author"><a>张三1</a><a>李四2</a></h3>
      <h3 class="author"><a>1. 清华大学</a><a>2. 北京大学</a></h3>
      <span class="icon-shoufa"></span>
    </section>
    <div class="doc-top"><a>力学学报</a></div>
    <div class="head-time">2026-06-01</div>
    <div class="abstract-text">本文提出一种面向流场预测的代理模型方法，用于提升计算流体力学仿真效率。</div>
    <p class="keywords"><a>计算流体力学;</a><a>代理模型;</a></p>
    <p class="fund">国家自然科学基金</p>
    <div class="clc-code">O35</div>
    <ul class="module-tab tpl_lieteratures"><li data-id="cited">被引 12</li></ul>
    """

    detail = parse_cnki_detail_html(html)

    assert detail["title"] == "计算流体力学代理模型研究"
    assert detail["authors"] == ["张三", "李四"]
    assert detail["affiliations"] == ["清华大学", "北京大学"]
    assert detail["journal"] == "力学学报"
    assert detail["keywords"] == ["计算流体力学", "代理模型"]
    assert detail["classification"] == "O35"
    assert detail["isOnlineFirst"] is True
    assert detail["citationInfo"]["cited"]["count"] == 12


def test_cnki_detail_merge_and_enrichment_routing():
    paper = {"source": "cnki", "paper_url": "https://kns.cnki.net/kcms2/article/abstract"}
    assert needs_enrichment(paper)

    updated = apply_cnki_detail(paper, {
        "abstract": "这是一段来自 CNKI 详情页的正式摘要。",
        "keywords": ["流体力学", "机器学习"],
        "journal": "工程力学",
        "fund": "国家自然科学基金",
    })

    assert updated["abstract_source"] == "cnki_detail"
    assert updated["abstract_status"] == "enriched"
    assert updated["official_keywords"] == ["机器学习", "流体力学"]
    assert updated["venue"] == "工程力学"
    assert updated["cnki_detail"]["fund"] == "国家自然科学基金"


def test_build_dashboard_stats_pure_computation():
    """build_dashboard_stats 是纯计算函数，验证核心统计逻辑。"""
    from datetime import datetime

    today = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    current_month = today[:7]
    papers = [
        {
            "id": "1",
            "title": "Paper A",
            "is_preprint": False,
            "published": today,
            "tags": ["流体力学", "流体力学 / 智能CFD", "流体力学 / 智能CFD / 代理模型与算子学习", "流体力学 / 智能CFD / 物理信息神经网络", "流体力学 / 智能CFD / 数值方法增强"],
            "pdf_url": "https://example.com/a.pdf",
            "conference": "NeurIPS",
            "is_early_access": False,
        },
        {
            "id": "2",
            "title": "Paper B",
            "is_preprint": True,
            "published": today,
            "tags": ["流体力学"],
            "pdf_url": "",
            "is_early_access": True,
        },
        {
            "id": "3",
            "title": "Paper C",
            "is_preprint": True,
            "published": "2020-01-01",
            "tags": ["机器学习"],
            "is_early_access": False,
        },
    ]

    stats = build_dashboard_stats(papers, {current_month: papers[:2]})

    assert stats["today_count"] == 2
    assert stats["total_count"] == 3
    assert stats["published_count"] == 1
    assert stats["preprint_count"] == 2
    assert stats["pdf_count"] == 1
    assert stats["smart_cfd_count"] == 1
    assert stats["early_access_count"] == 1
    assert stats["pdf_rate"] == 33
    assert stats["current_month_count"] == 2
    assert stats["quality_combos"]["0000"] == 3
    assert stats["quality_combos"]["1000"] == 1
    assert stats["quality_combos"]["0100"] == 1
    assert stats["quality_combos"]["1100"] == 1
    assert stats["quality_combos"]["0010"] == 1
    assert stats["quality_combos"]["1010"] == 0
    assert "代理模型与算子学习" not in stats["smart_top_text"]
    assert "物理信息神经网络" not in stats["smart_top_text"]
    assert "数值方法增强 1" in stats["smart_top_text"]
    assert stats["last_7d_count"] == 2
    assert stats["last_30d_count"] == 2
    assert "全库占比" in stats["radar_default_detail"]
    assert "四类快筛" in stats["radar_default_detail"]


def test_build_smart_cfd_trends_groups_subdirs_by_year_and_quarter():
    surrogate = "流体力学 / 智能CFD / 代理模型与算子学习"
    turbulence = "流体力学 / 智能CFD / 湍流建模与闭合"
    papers_by_month = {
        "2025-12": [
            {"id": "old", "conference": "Journal", "tags": [surrogate]},
        ],
        "2026-01": [
            {"id": "a", "conference": "Journal", "tags": [surrogate]},
            {"id": "b", "tags": []},
        ],
        "2026-03": [
            {"id": "c", "conference": "Conference", "tags": [turbulence]},
        ],
        "not-a-month": [{"id": "ignored"}],
    }

    trends = build_smart_cfd_trends(papers_by_month)

    assert trends["years"] == ["2025", "2026"]
    assert surrogate in trends["subdirs"]
    assert trends["short_names"][surrogate] == "代理模型与算子学习"
    year_2026 = trends["yearly"]["2026"]
    assert year_2026["labels"][0] == "2026-01"
    assert year_2026["trends"][surrogate][0] == 1
    assert year_2026["trends"][surrogate][1] == 0
    assert year_2026["trends"][surrogate][2] == 0
    assert year_2026["trends"][turbulence][2] == 1
    assert trends["quarters"]["labels"] == ["2025 Q4", "2026 Q1"]
    assert trends["quarters"]["trends"][surrogate] == [1, 1]
    assert trends["quarters"]["trends"][turbulence] == [0, 1]


def test_build_dashboard_stats_empty():
    """空论文列表不崩溃，返回安全的默认值。"""
    stats = build_dashboard_stats([], {})

    assert stats["today_count"] == 0
    assert stats["total_count"] == 0
    assert stats["pdf_rate"] == 0
    assert stats["published_rate"] == 0
    assert stats["smart_top_text"] == "子方向待积累"


def test_all_js_modules_are_deployed(tmp_path):
    """generate_html 将所有 JS module 复制到 docs/js/。"""
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "docs"
    write_sample_month(data_dir)

    generator = HTMLGenerator(data_dir=str(data_dir), output_dir=str(output_dir))
    generator.run()

    js_dir = output_dir / "js"
    expected_modules = [
        "main.js", "state.js", "utils.js", "paper-card.js",
        "data-loader.js", "filters.js", "dashboard.js", "trend-chart.js", "math.js", "gallery.js",
    ]
    import re

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    version = re.search(r"js/app\.bundle\.js\?v=([0-9a-f]+)", html).group(1)
    assert f"from './state.js?v={version}'" in (js_dir / "main.js").read_text(encoding="utf-8")
    assert f'href="js/app.bundle.js?v={version}"' in html
    assert (js_dir / "app.bundle.js").exists()
    assert (output_dir / "vendor" / "katex" / "katex.min.js").exists()
    assert (output_dir / "vendor" / "katex" / "katex-esm.js").exists()
    assert (output_dir / "vendor" / "katex" / "katex.min.css").exists()
    assert "vendor/katex/katex.min.css" in html
    for name in expected_modules:
        assert (js_dir / name).exists(), f"Missing JS module: {name}"


def test_entry_module_uses_es_imports():
    """main.js 是入口模块，使用 import 语法。"""
    templates = Path(__file__).parent.parent / "scripts" / "templates"
    main_js = (templates / "main.js").read_text(encoding="utf-8")
    assert "import " in main_js
    assert "from './state.js'" in main_js


def test_data_loader_ignores_stale_concurrent_loads():
    """快速切换全部月份和单月时，旧请求不能污染月份缓存或当前列表。"""
    loader = Path(__file__).parent.parent / "scripts" / "templates" / "data-loader.js"
    runner = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const loaderPath = process.argv[1];
const utils = fs.readFileSync(process.argv[2], 'utf8').replace(/^export /gm, '');
let source = fs.readFileSync(loaderPath, 'utf8')
    .replace(/^import\s+.*;\s*$/gm, '')
    .replace(/\bexport\s+(?=(?:async\s+)?function)/g, '');
source += '\nglobalThis.__loadMonthData = loadMonthData;';

const delay = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const makePapers = (date, count) => Array.from(
    { length: count },
    (_, index) => ({ id: `${date}-${index}`, published: date })
);
const julyPapers = [
    ...makePapers('2026-07-01', 123),
    ...makePapers('2026-07-27', 18),
    ...makePapers('2026-07-28', 14),
];
const payloads = {
    'data/index.json': [
        { month: '2027-01', count: 4 },
        { month: '2026-07', count: 155 },
        { month: '2026-06', count: 3 },
    ],
    'data/2026-07.json': julyPapers,
    'data/2026-06.json': makePapers('2026-06-30', 3),
    'data/2027-01.json': makePapers('2027-01-01', 4),
};
const state = { allPapersData: [], monthsCache: {}, monthsIndex: payloads['data/index.json'], monthExplicit: true };
let aborted = 0;
let holdCancellableFetches = true;
const pendingResolvers = [];
const context = {
    console,
    setTimeout,
    state,
    dom: {},
    dataURL: path => path,
    ...vm.runInNewContext(utils + '\n({ shiftIsoDay, defaultMonthForDate, searchExpandsScope })'),
    debugLog: () => {},
    filterAndSortPapers: () => {},
    syncMonthControls: () => {},
    AbortController,
    clearTimeout,
    localToday: () => "2026-12-03",
    fetch: async (url, { signal } = {}) => {
        await new Promise((resolve, reject) => {
            if (signal?.aborted) {
                aborted++;
                reject(signal.reason);
                return;
            }
            const cancel = () => {
                aborted++;
                reject(signal.reason);
            };
            signal?.addEventListener('abort', cancel, { once: true });
            if (!holdCancellableFetches || url === 'data/index.json') {
                Promise.resolve().then(() => {
                    signal?.removeEventListener('abort', cancel);
                    if (!signal?.aborted) resolve();
                });
            } else {
                pendingResolvers.push(() => {
                    signal?.removeEventListener('abort', cancel);
                    if (!signal?.aborted) resolve();
                });
            }
        });
        return {
            ok: true,
            json: async () => structuredClone(payloads[url]),
        };
    },
};
vm.createContext(context);
new vm.Script(source, { filename: loaderPath }).runInContext(context);

(async () => {
    const firstAll = context.__loadMonthData('all');
    await Promise.resolve();
    const firstJuly = context.__loadMonthData('2026-07');
    await Promise.resolve();
    const secondAll = context.__loadMonthData('all');
    await Promise.resolve();
    holdCancellableFetches = false;
    const finalJuly = context.__loadMonthData('2026-07');
    while (pendingResolvers.length) pendingResolvers.shift()();
    await Promise.all([firstAll, firstJuly, secondAll, finalJuly]);

    const count = date => state.allPapersData.filter(paper => paper.published === date).length;
    assert.equal(count('2026-07-01'), 123);
    assert.equal(count('2026-07-27'), 18);
    assert.equal(count('2026-07-28'), 14);
    assert.equal(state.allPapersData.length, julyPapers.length);
    assert.equal(state.monthsCache['2026-07'].length, julyPapers.length);
    assert.ok(aborted > 0);
    assert.deepEqual(Object.keys(state.monthsCache), ['2026-07']);
    assert.equal(state.failedMonths.length, 0);
    const notice = {appendChild(button) { this.button = button; }};
    context.document = {getElementById: () => notice, createElement: () => ({})};
    context.fetch = async () => ({ok: false, status: 404});
    delete state.monthsCache['2026-07'];
    await context.__loadMonthData('2026-07');
    assert.equal(state.allPapersData.length, 0);
    assert.match(notice.textContent, /2026-07/);
    assert.equal(notice.button.textContent, '重试');
    await context.__loadMonthData('1999-01');
    assert.match(notice.textContent, /暂无/);
    context.fetch = async url => url.endsWith('2026-07.json')
        ? {ok: false, status: 404}
        : {ok: true, json: async () => payloads[url]};
    await context.__loadMonthData('all');
    assert.match(notice.textContent, /已加载 2.3 个月/);
    context.window = {location: {hash: '#special=early-access&month=2026-06'}};
    context.URLSearchParams = URLSearchParams;
    context.document.querySelectorAll = () => [];
    context.fetch = async url => ({ok: true, json: async () => payloads[url]});
    await context.loadMonthsIndex();
    assert.equal(state.currentSpecial, 'early-access');
    assert.equal(state.currentMonth, '2026-06');
    assert.equal(state.monthExplicit, true);
    context.window.location.hash = '';
    await context.loadMonthsIndex();
    assert.equal(state.defaultMonth, '2026-07');
    assert.equal(state.currentMonth, '2026-07');
    assert.equal(state.monthExplicit, false);
    context.window.location.hash = '#month=all';
    await context.loadMonthsIndex();
    assert.equal(state.monthExplicit, true);
    assert.equal(state.allPapersData.length, 162);
    delete state.monthsCache['2026-07'];
    let retryCount = 0;
    context.fetch = async (url, options) => {
        retryCount++;
        if (retryCount === 1) throw new TypeError('Connection closed');
        assert.equal(options.cache, 'default');
        return {ok: true, json: async () => payloads[url]};
    };
    await context.__loadMonthData('2026-07');
    assert.equal(retryCount, 2);
    assert.equal(state.dataLoadStatus, 'ready');
    assert.equal(state.allPapersData.length, julyPapers.length);
    context.window = {location: {hash: ''}, MONTHS_INDEX: [
        {month: '2027-01', count: 4},
    ]};
    await context.loadMonthsIndex();
    assert.equal(state.defaultMonth, 'all');
    assert.equal(state.monthExplicit, false);
    assert.equal(state.allPapersData.length, 4);
    state.monthsCache = {};
    state.monthsIndex = [
        {month: '2026-12', count: 2},
        {month: '2026-11', count: 3},
        {month: '2026-06', count: 3},
    ];
    state.windowStart = '2026-12-03';
    state.windowEnd = '2026-12-03';
    state.extraFilters = {window: '30'};
    context.fetch = async url => {
        if (url.includes('2026-12.json')) return {ok: true, json: async () => makePapers('2026-12-02', 2)};
        if (url.includes('2026-11.json')) return {ok: true, json: async () => makePapers('2026-11-15', 3)};
        return {ok: true, json: async () => []};
    };
    await context.__loadMonthData('all');
    assert.equal(state.windowStart, '2026-11-04');
    assert.equal(state.allPapersData.length, 5);
    state.extraFilters = {};
    context.fetch = async () => ({ok: false, status: 404});
    state.monthsIndex = null;
    await context.__loadMonthData('all');
    assert.match(notice.textContent, /索引加载失败/);
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
"""
    result = subprocess.run(
        ["node", "-e", runner, str(loader), str(loader.with_name("utils.js"))],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_index_html_uses_module_script(tmp_path):
    """生成的 index.html 使用 type=module 加载 JS。"""
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "docs"
    write_sample_month(data_dir)

    generator = HTMLGenerator(data_dir=str(data_dir), output_dir=str(output_dir))
    generator.run()

    html = (output_dir / "index.html").read_text(encoding="utf-8")
    assert '<script type="module"' in html
    assert "js/app.bundle.js" in html
    bundle_path = output_dir / "js" / "app.bundle.js"
    assert bundle_path.exists()
    subprocess.run(["node", "--check", str(bundle_path)], check=True)


def test_abstract_changes_data_version(tmp_path):
    import re

    data = tmp_path / "data"
    docs = tmp_path / "docs"
    write_sample_month(data)
    path = data / "2026-06.json"
    versions = []
    for abstract in ["turbulent flow", "updated turbulent flow"]:
        rows = json.loads(path.read_text("utf8"))
        rows[0]["abstract"] = abstract
        path.write_text(json.dumps(rows))
        HTMLGenerator(str(data), str(docs)).run()
        versions.append(re.search(r'DATA_VERSION = "([^"]+)"', (docs / "index.html").read_text("utf8"))[1])
    assert versions[0] != versions[1]


def test_browser_interaction_regressions():
    subprocess.run(["node", str(Path(__file__).with_name("browser-interactions.cjs"))], check=True)


def test_compact_month_projection_preserves_source_archive(tmp_path):
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "docs"
    write_sample_month(data_dir)
    source = next(data_dir.glob("*.json"))
    papers = json.loads(source.read_text(encoding="utf-8"))
    papers[0].update(
        venue="Example journal", conference="Example journal", access_url="",
        keywords=[], citation_count=0, classification_score=42, external_ids={"internal": 1},
    )
    source.write_text(json.dumps(papers, ensure_ascii=False), encoding="utf-8")
    original = source.read_bytes()

    HTMLGenerator(data_dir=str(data_dir), output_dir=str(output_dir)).run()

    # Legacy full-month JSON in docs/data/<YYYY-MM>.json is no longer emitted (saves ~49MB)
    assert not (output_dir / "data" / source.name).exists()
    assert source.read_bytes() == original

    lite_raw = (output_dir / "data" / "lite" / source.name).read_text(encoding="utf-8")
    assert "\n" not in lite_raw
    lite_generated = json.loads(lite_raw)
    abs_generated = json.loads((output_dir / "data" / "abs" / source.name).read_text(encoding="utf-8"))
    paper = lite_generated[0]
    assert paper["venue"] == "Example journal"
    assert paper["first_seen"] == "2026-06-02"
    assert paper["citation_count"] == 0
    assert paper["is_early_access"] is False
    assert not {"classification_score", "external_ids", "conference", "access_url", "keywords", "abstract"} & paper.keys()
    assert paper["has_abstract"] is True
    assert abs_generated[paper["id"]] == papers[0]["abstract"]

    idx_generated = json.loads((output_dir / "data" / "index.json").read_text(encoding="utf-8"))
    assert idx_generated[0].get("lite_hash") and idx_generated[0].get("abs_hash")
    assert idx_generated[0].get("abs_bytes", 0) > 0
    assert (output_dir / ".nojekyll").exists()
    gal_full = json.loads((output_dir / "data" / "gallery-full.json").read_text(encoding="utf-8"))
    assert any(it.get("svg_markup", "").startswith("<svg") for it in gal_full)
    assert (output_dir / "index.html").stat().st_size < 185_000


def test_research_metadata_normalization():
    from daily_paper.normalizer import IMPACT_FACTOR_TABLE, get_impact_factor, refresh_site_metadata

    assert get_impact_factor({"venue": "The Physics of Fluids"}, IMPACT_FACTOR_TABLE) == IMPACT_FACTOR_TABLE["Physics of Fluids"]
    assert get_impact_factor({"venue": "Journal of Fluid Mechanics (JFM)"}, IMPACT_FACTOR_TABLE) == IMPACT_FACTOR_TABLE["Journal of Fluid Mechanics"]
    assert get_impact_factor({"venue": "NeurIPS 2025"}, IMPACT_FACTOR_TABLE) == IMPACT_FACTOR_TABLE["NeurIPS"]
    assert get_impact_factor({"venue": "Journal of Membrane Science"}, IMPACT_FACTOR_TABLE) is None
    assert get_impact_factor({"venue": "计算物理"}, IMPACT_FACTOR_TABLE) == 1.169
    for venue in ("TechRxiv", "Research Square", "SSRN", "Preprints.org", "Authorea"):
        paper = {"venue": venue, "publication_type": "journal",
                 "abstract": "Code is available (https://github.com/example/solver)."}
        refresh_site_metadata(paper)
        assert paper["is_preprint"] and paper["code_link"] == "https://github.com/example/solver"
    paper = {"doi": "https://doi.org/10.21203/example", "abstract": "Dataset https://zenodo.org/records/123"}
    refresh_site_metadata(paper)
    assert paper["is_preprint"] and not paper["code_link"]
    paper["comment"] = "Source code: https://zenodo.org/records/123."
    refresh_site_metadata(paper)
    assert paper["code_link"] == "https://zenodo.org/records/123"
    dirty = {
        "title": "CFD–ML Analysis of CO\n                    <sub>2</sub>\n                    Separation Hollow‐Fiber Membrane Performance",
        "venue": "Journal of &amp;amp; <scp>CFD</scp>",
        "abstract": "Addressing <i>a posteriori</i> stability in Hall-H&amp;eacute;roult flow.",
    }
    refresh_site_metadata(dirty)
    assert dirty["title"] == "CFD–ML Analysis of CO₂ Separation Hollow‐Fiber Membrane Performance"
    assert dirty["venue"] == "Journal of & CFD"
    assert "a posteriori" in dirty["abstract"] and "<i>" not in dirty["abstract"]
    assert "Hall-Héroult" in dirty["abstract"]


def test_pdf_url_landing_page_demotion():
    from daily_paper.normalizer import demote_non_pdf_urls, is_direct_pdf_url

    assert is_direct_pdf_url("https://doi.org/10.1016/j.jcp.2026.1") is False
    assert is_direct_pdf_url("https://www.osti.gov/biblio/1860756") is False
    assert is_direct_pdf_url("https://hal.science/hal-03846122") is False
    assert is_direct_pdf_url("https://arxiv.org/pdf/2501.01234") is True
    assert is_direct_pdf_url("https://hal.science/hal-03955468/document") is True
    assert is_direct_pdf_url("https://www.osti.gov/servlets/purl/2339843") is True

    p_doi = {"doi": "10.1016/j.jcp.2026.1", "pdf_url": "https://doi.org/10.1016/j.jcp.2026.1", "paper_url": ""}
    demote_non_pdf_urls(p_doi)
    assert p_doi["pdf_url"] == ""
    assert p_doi["paper_url"] == "https://doi.org/10.1016/j.jcp.2026.1"

    p_img = {"pdf_url": "https://ars.els-cdn.com/content/image/1-s2.0-ga1_lrg.jpg", "paper_url": ""}
    demote_non_pdf_urls(p_img)
    assert p_img["pdf_url"] == ""
    assert p_img["paper_url"] == ""


def test_hero_gallery_integrity_and_archive_search_hits(tmp_path):
    import re
    from daily_paper.storage import is_month_file

    repo_root = Path(__file__).parent.parent
    templates_dir = repo_root / "scripts" / "templates"
    gallery_path = templates_dir / "gallery.json"
    assert gallery_path.exists()
    items = json.loads(gallery_path.read_text(encoding="utf-8"))
    assert len(items) >= 30

    ids = [it["id"] for it in items]
    assert len(ids) == len(set(ids)), "Gallery IDs must be unique"
    for pool_name in ("flow", "model", "equation"):
        assert sum(1 for it in items if it.get("pool") == pool_name) >= 10

    required_fields = ("id", "pool", "title_zh", "title_en", "year", "origin", "latex", "latex_html", "source", "purpose", "significance", "reference", "search_query", "svg")
    for it in items:
        for f in required_fields:
            assert it.get(f) not in (None, ""), f"Missing {f} on {it.get('id')}"
        assert isinstance(it["year"], int) and 1600 <= it["year"] <= 2030
        assert "katex-html" in it["latex_html"] and "\u00b7" not in it["latex_html"]
        svg_file = templates_dir / it["svg"]
        assert svg_file.exists() and svg_file.read_text(encoding="utf-8").lstrip().startswith("<svg")

    kolm = next(it for it in items if it["id"] == "kolmogorov-flow")
    assert kolm["year"] == 1961 and "1959" in kolm["source"] and "1961" in kolm["source"]

    # Verify every search_query matches 5..300 papers in the real archive (using exact phrase + word rules)
    real_data_dir = repo_root / "data"
    month_files = [p for p in real_data_dir.glob("*.json") if is_month_file(p.name)]
    if month_files:
        import unicodedata

        hyphen_re = re.compile(r"[-‐‑‒–—_]+")
        space_re = re.compile(r"\s+")

        def _norm_phrase(val: str) -> str:
            nfd = unicodedata.normalize("NFD", str(val or ""))
            stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
            return space_re.sub(" ", hyphen_re.sub(" ", stripped.lower())).strip()

        corpus = []
        lite_corpus = []
        for mf in month_files:
            for rec in json.loads(mf.read_text(encoding="utf-8")):
                authors = " ".join(rec["authors"]) if isinstance(rec.get("authors"), list) else str(rec.get("authors") or "")
                kws = " ".join(rec["keywords"]) if isinstance(rec.get("keywords"), list) else str(rec.get("keywords") or "")
                lite_raw = " ".join([
                    str(rec.get("title") or ""),
                    authors,
                    "",
                    str(rec.get("venue") or ""),
                    str(rec.get("conference") or ""),
                    kws,
                    str(rec.get("doi") or ""),
                    str(rec.get("arxiv_id") or ""),
                ]).lower()
                raw = lite_raw + " " + str(rec.get("abstract") or "").lower()
                lite_corpus.append((lite_raw, hyphen_re.sub("", lite_raw), _norm_phrase(lite_raw)))
                corpus.append((raw, hyphen_re.sub("", raw), _norm_phrase(raw)))

        for it in items:
            q = it["search_query"].strip().lower()
            tokens = []
            for m in re.finditer(r'["“]([^"”]+)["”]|(\S+)', q):
                if m.group(1) is not None:
                    ph = _norm_phrase(m.group(1))
                    if ph:
                        pat = re.compile(r"(?:^|[^a-z0-9])" + re.escape(ph) + r"(?=$|[^a-z0-9])") if re.fullmatch(r"[a-z0-9 ]+", ph) else None
                        tokens.append(("phrase", ph, pat))
                elif m.group(2):
                    w = m.group(2).strip('"“”\'')
                    cw = hyphen_re.sub("", w)
                    tokens.append(("word", w, cw if (len(cw) >= 3 and cw.isalnum() and cw.isascii()) else ""))

            def _count_hits(target_corpus):
                return sum(
                    1
                    for raw, compact, norm in target_corpus
                    if all(
                        (aux.search(norm) is not None if aux is not None else val in norm)
                        if kind == "phrase"
                        else (val in raw or (aux and aux in compact))
                        for kind, val, aux in tokens
                    )
                )

            lite_hit_count = _count_hits(lite_corpus)
            hit_count = _count_hits(corpus)
            assert lite_hit_count >= 5, (
                f"Gallery item {it['id']} search_query={it['search_query']!r} hit only {lite_hit_count} papers on title+keywords (expected >= 5)!"
            )
            max_focused_hits = max(300, int(len(corpus) * 0.015))
            assert 5 <= hit_count <= max_focused_hits, (
                f"Gallery item {it['id']} search_query={it['search_query']!r} hit {hit_count} papers (expected 5..{max_focused_hits})!"
            )

    # Also verify generated HTML removes hero-pill-icon & old watermarks and renders gallery + aligned scoring formula
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "docs"
    write_sample_month(data_dir)
    HTMLGenerator(data_dir=str(data_dir), output_dir=str(out_dir)).run()
    html = (out_dir / "index.html").read_text(encoding="utf-8")
    css = (out_dir / "css" / "style.css").read_text(encoding="utf-8")
    js_all = _read_all_js(out_dir)
    assert "hero-pill-icon" not in html
    assert "header-formula-left" not in html
    assert "\u00b7" not in html, "Middle dot U+00B7 causes white-box glyphs in custom Edge font setups"
    assert "\u00b7" not in css
    assert "\u00b7" not in js_all
    assert 'id="heroFlowCard"' in html
    assert 'id="heroModelCard"' in html
    assert 'id="heroEquationBar"' in html
    assert 'id="navConsole"' in html
    assert 'id="navCollapseToggleBtn"' in html
    assert 'id="floatingNavTriggerBtn"' in html
    assert r"\begin{aligned}" in html
    assert (out_dir / "vendor" / "gallery" / "karman-vortex-street.svg").exists()


def test_non_paper_artifact_filter_and_jax_fluids_archive_completeness():
    from daily_paper.classify import is_non_paper_artifact
    from daily_paper.enrich import _datacite_title_clause, _is_reliable_abstract

    assert is_non_paper_artifact({"doi": "10.1002/cjce.24548/v1/review1", "title": 'Review for "CFD study"'}) is True
    assert is_non_paper_artifact({"doi": "10.1002/cjce.24548/v1/decision1", "title": 'Decision letter for "CFD"'}) is True
    assert is_non_paper_artifact({"doi": "10.1016/j.cpc.2024.109433", "title": "JAX-Fluids 2.0: Towards HPC for differentiable CFD"}) is False
    assert "Fluids" in _datacite_title_clause("JAX-Fluids: Toward Differentiable CFD of Compressible Single- and Two-phase Flows")
    assert _is_reliable_abstract("3D compressible two-phase flow simulations are accelerated with differentiable high-order schemes and validated on canonical shock-bubble benchmarks.") is True

    data_dir = Path(__file__).parent.parent / "data"
    targets = {
        "jax-fluids: toward differentiable cfd of compressible single- and two-phase flows": False,
        "jax-fluids 2.0: towards hpc for differentiable cfd of compressible two-phase flows": False,
    }
    for mf in data_dir.glob("????-??.json"):
        for p in json.loads(mf.read_text(encoding="utf-8")):
            t_low = str(p.get("title") or "").strip().lower()
            if t_low in targets:
                assert str(p.get("authors") or "").strip(), f"Missing authors on {p.get('title')}"
                assert len(str(p.get("abstract") or "").strip()) >= 200, f"Missing abstract on {p.get('title')}"
                assert p.get("abstract_status") != "unreliable_google_scholar_snippet"
                targets[t_low] = True
    assert all(targets.values()), f"Expected benchmark papers in archive: {targets}"


def test_small_months_bundle_generation_and_audit(tmp_path):
    import subprocess

    repo_root = Path(__file__).parent.parent

    # Fewer than 4 small months -> no bundle emitted
    single_data = tmp_path / "single_data"
    single_out = tmp_path / "single_docs"
    write_sample_month(single_data)
    HTMLGenerator(data_dir=str(single_data), output_dir=str(single_out)).run()
    assert not (single_out / "data" / "lite-bundle.json").exists()
    assert not (single_out / "data" / "abs-bundle.json").exists()
    assert "window.SMALL_MONTHS_BUNDLE = null;" in (single_out / "index.html").read_text(encoding="utf-8")

    # 4 small months (<=100 papers) + 1 large month (>100 papers) -> bundles cover only small months
    data_dir = tmp_path / "bundle_data"
    out_dir = tmp_path / "bundle_docs"
    data_dir.mkdir()
    index_entries = []
    small_months = ["2020-01", "2020-02", "2020-03", "2020-04"]
    for m in small_months:
        rows = [
            {
                "id": f"arx-{m}-1",
                "title": f"PINN study {m}",
                "authors": ["Alice"],
                "published": f"{m}-10",
                "source": "arxiv",
                "abstract": f"Abstract for {m}",
                "tags": ["流体力学", "流体力学 / 智能CFD"],
            }
        ]
        (data_dir / f"{m}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        index_entries.append({
            "month": m,
            "count": 1,
            "published_count": 1,
            "preprint_count": 0,
            "unknown_count": 0,
            "early_access_count": 0,
        })

    large_month = "2026-10"
    large_rows = [
        {
            "id": f"arx-{large_month}-{i}",
            "title": f"Large month PINN {i}",
            "authors": ["Bob"],
            "published": f"{large_month}-05",
            "source": "arxiv",
            "abstract": f"Large month abstract {i}",
            "tags": ["流体力学", "流体力学 / 智能CFD"],
        }
        for i in range(105)
    ]
    (data_dir / f"{large_month}.json").write_text(json.dumps(large_rows, ensure_ascii=False), encoding="utf-8")
    index_entries.append({
        "month": large_month,
        "count": len(large_rows),
        "published_count": len(large_rows),
        "preprint_count": 0,
        "unknown_count": 0,
        "early_access_count": 0,
    })
    (data_dir / "index.json").write_text(json.dumps(index_entries, ensure_ascii=False), encoding="utf-8")

    HTMLGenerator(data_dir=str(data_dir), output_dir=str(out_dir)).run()

    lite_bundle = json.loads((out_dir / "data" / "lite-bundle.json").read_text(encoding="utf-8"))
    abs_bundle = json.loads((out_dir / "data" / "abs-bundle.json").read_text(encoding="utf-8"))
    assert set(lite_bundle.keys()) == set(small_months)
    assert set(abs_bundle.keys()) == set(small_months)
    assert large_month not in lite_bundle and large_month not in abs_bundle
    for m in small_months:
        assert lite_bundle[m] == json.loads((out_dir / "data" / "lite" / f"{m}.json").read_text(encoding="utf-8"))
        assert abs_bundle[m] == json.loads((out_dir / "data" / "abs" / f"{m}.json").read_text(encoding="utf-8"))

    html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert '"months": ["2020-04", "2020-03", "2020-02", "2020-01"]' in html or '"months":["2020-04","2020-03","2020-02","2020-01"]' in html

    proc = subprocess.run(
        ["node", str(repo_root / "scripts" / "audit_site_data.cjs"), str(out_dir), str(data_dir)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    audit = json.loads(proc.stdout.strip())
    assert audit["bundleMismatch"] == 0
    assert audit["shown"] == 109


def test_abs_head_generation_and_audit(tmp_path):
    import subprocess

    repo_root = Path(__file__).parent.parent
    data_dir = tmp_path / "head_data"
    out_dir = tmp_path / "head_docs"
    data_dir.mkdir()

    large_month = "2026-11"
    small_month = "2026-01"
    large_rows = []
    for i in range(130):
        day = 28 - (i % 28)
        large_rows.append({
            "id": f"arx-nov-{i:03d}",
            "title": f"Fluid dynamics paper {i}",
            "authors": ["Alice"],
            "published": f"{large_month}-{day:02d}",
            "source": "arxiv",
            "citation_count": 500 if i == 125 else i,
            "abstract": f"Detailed fluid abstract {i}",
            "tags": ["流体力学", "流体力学 / 智能CFD"],
        })
    small_rows = [
        {
            "id": "arx-jan-1",
            "title": "Small month paper 1",
            "authors": ["Bob"],
            "published": f"{small_month}-05",
            "source": "arxiv",
            "abstract": "Small month abstract 1",
            "tags": ["流体力学", "流体力学 / 智能CFD"],
        },
        {
            "id": "arx-jan-2",
            "title": "Small month paper 2",
            "authors": ["Bob"],
            "published": f"{small_month}-04",
            "source": "arxiv",
            "abstract": "Small month abstract 2",
            "tags": ["流体力学", "流体力学 / 智能CFD"],
        },
    ]
    (data_dir / f"{large_month}.json").write_text(json.dumps(large_rows, ensure_ascii=False), encoding="utf-8")
    (data_dir / f"{small_month}.json").write_text(json.dumps(small_rows, ensure_ascii=False), encoding="utf-8")
    (data_dir / "index.json").write_text(
        json.dumps([
            {"month": large_month, "count": len(large_rows), "published_count": len(large_rows), "preprint_count": 0, "unknown_count": 0, "early_access_count": 0},
            {"month": small_month, "count": len(small_rows), "published_count": len(small_rows), "preprint_count": 0, "unknown_count": 0, "early_access_count": 0},
        ], ensure_ascii=False),
        encoding="utf-8",
    )

    HTMLGenerator(data_dir=str(data_dir), output_dir=str(out_dir)).run()

    head_file = out_dir / "data" / "abs-head" / f"{large_month}.json"
    assert head_file.exists()
    assert not (out_dir / "data" / "abs-head" / f"{small_month}.json").exists()
    head_map = json.loads(head_file.read_text(encoding="utf-8"))
    assert 35 <= len(head_map) <= 45
    assert "arx-nov-125" in head_map  # top-cited included

    lite_rows = json.loads((out_dir / "data" / "lite" / f"{large_month}.json").read_text(encoding="utf-8"))
    marked_ids = {r["id"] for r in lite_rows if r.get("abs_head") == 1}
    assert marked_ids == set(head_map.keys())

    idx_out = json.loads((out_dir / "data" / "index.json").read_text(encoding="utf-8"))
    nov_idx = next(e for e in idx_out if e["month"] == large_month)
    jan_idx = next(e for e in idx_out if e["month"] == small_month)
    assert nov_idx.get("abs_head_hash")
    assert "abs_head_hash" not in jan_idx

    proc = subprocess.run(
        ["node", str(repo_root / "scripts" / "audit_site_data.cjs"), str(out_dir), str(data_dir)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    audit = json.loads(proc.stdout.strip())
    assert audit["absHeadMismatch"] == 0

    # Tampering abs-head must fail audit
    head_map["arx-nov-125"] = "Tampered abstract text"
    head_file.write_text(json.dumps(head_map, ensure_ascii=False), encoding="utf-8")
    tamper_proc = subprocess.run(
        ["node", str(repo_root / "scripts" / "audit_site_data.cjs"), str(out_dir), str(data_dir)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    assert tamper_proc.returncode != 0
    assert json.loads(tamper_proc.stdout.strip())["absHeadMismatch"] > 0
