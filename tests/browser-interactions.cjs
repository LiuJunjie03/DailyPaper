const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { execFileSync } = require('node:child_process');

const inputs = {selectedPaperIds: new Set(['one']), allPapersData: [{id: 'one', doi: '10.1234/example'}], currentDate: 'invalid'};
let copies = 0;
let destroyed = 0;
const elements = {};
const document = {
    querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
    getElementById: id => elements[id], createElement: () => ({select() {}}),
    body: {appendChild() {}, removeChild() {}},
    execCommand(command) { assert.equal(command, 'copy'); copies++; return true; }
};
const base = {state: inputs, dom: {}, window: {location: {href: 'https://example.org'}},
    navigator: {}, URL, document, alert() {}, loadMonthsIndex() {}, debugLog() {}};
function load(file, context) {
    const source = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
    vm.runInContext(source.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), context);
}
async function run() {
    for (const suite of [
        'browser-selection.cjs', 'browser-dashboard.cjs', 'browser-scope.cjs',
        'browser-gallery-recovery.cjs', 'browser-data-integrity.cjs',
        'browser-search-recovery.cjs', 'browser-records.cjs',
        'browser-paper-focus.cjs', 'browser-trend.cjs', 'browser-local-state.cjs',
    ]) {
        execFileSync(process.execPath, [path.join(__dirname, suite)], { stdio: 'inherit' });
    }
    const app = vm.createContext({...base});
    load('utils.js', app);
    load('paper-card.js', app);
    assert.equal(app.safeURL('',''), '');
    assert.equal(app.safeURL('javascript:void(0)', '#'), '#');
    assert.ok(!app.createPaperHTML({published: '<img>'}).includes('<img'));
    for (const pdf_url of ['javascript:void(0)', 'relative.pdf', '']) {
        assert.equal(app.hasPDF({pdf_url}), false);
        const fallback = 'https://example.org/paper.pdf';
        assert.equal(app.getPaperPDFUrl({pdf_url, preprint_pdf_url: fallback}), fallback);
    }
    assert.equal(app.hasPDF({arxiv_id: '2411.12345'}), true);
    const highlighted = app.highlightSearch('WENO <img> level-set & neural', 'weno <img> neural');
    assert.match(highlighted, /<mark class="search-hit">WENO<\/mark>/);
    assert.match(highlighted, /&lt;img&gt;/);
    assert.ok(!highlighted.includes('<img>'));
    // Hyphen-tolerant highlighting + math protection ($Re$ untouched by <mark>)
    const mathAndHyphen = app.highlightSearch('JAX-Fluids flow at $Re = 1000$ Re number', 'jaxfluids re');
    assert.match(mathAndHyphen, /<mark class="search-hit">JAX-Fluids<\/mark>/);
    assert.ok(mathAndHyphen.includes('$Re = 1000$'));
    assert.match(mathAndHyphen, /<mark class="search-hit">Re<\/mark> number/);
    assert.deepEqual(Array.from(app.suggestEnglishSynonyms('界面捕捉').slice(0, 2)), ['interface capturing', 'VOF']);
    assert.match(app.makeBibTeX([{id:'1', title:'WENO & CFD', is_preprint:true, arxiv_id:'2401.00123'}]),
        /archivePrefix = \{arXiv\}/);
    assert.match(app.makeBibTeX([{id:'2', title:'X', publication_type:'conference', venue:'ICML'}]),
        /@inproceedings/);
    const ris = app.makeRIS([{id:'3', title:'Sharp Interface CFD', authors:['Ada Lovelace','Qian Xuesen'], published:'2026-12-04', venue:'JCP', doi:'https://doi.org/10.1016/j.jcp.2026.1'}]);
    assert.match(ris, /TY  - JOUR/);
    assert.match(ris, /AU  - Ada Lovelace/);
    assert.match(ris, /DO  - 10\.1016\/j\.jcp\.2026\.1/);
    assert.equal(app.tagClass('前沿算法 / 闭环与后验训练 (SITL)'), 'tag-frontier');
    const dedupJournal = app.buildPaperActionLinks({
        doi: '10.1016/j.jcp.2026.1',
        paper_url: 'https://doi.org/10.1016/j.jcp.2026.1',
        source: 'crossref',
    });
    assert.equal((dedupJournal.match(/<a /g) || []).length, 1);
    assert.match(dedupJournal, />DOI<\/a>/);
    const dedupArxiv = app.buildPaperActionLinks({
        arxiv_url: 'https://arxiv.org/abs/2509.04030',
        paper_url: 'https://arxiv.org/abs/2509.04030v1',
        pdf_url: 'https://arxiv.org/pdf/2509.04030v1.pdf',
        preprint_pdf_url: 'https://arxiv.org/pdf/2509.04030',
        source: 'arxiv',
    });
    assert.equal((dedupArxiv.match(/<a /g) || []).length, 2);
    assert.match(dedupArxiv, />PDF 全文<\/a>/);
    assert.match(dedupArxiv, />arXiv<\/a>/);
    const dedupDoiInPdf = app.buildPaperActionLinks({
        doi: '10.1016/j.jcp.2026.1',
        pdf_url: 'https://doi.org/10.1016/j.jcp.2026.1',
        paper_url: 'https://doi.org/10.1016/j.jcp.2026.1',
        source: 'crossref',
    });
    assert.equal(app.isDirectPdfUrl('https://doi.org/10.1016/j.jcp.2026.1'), false);
    assert.equal(app.isDirectPdfUrl('http://dx.doi.org/10.2172/2002540'), false);
    assert.equal(app.isDirectPdfUrl('https://www.osti.gov/biblio/1860756'), false);
    assert.equal(app.isDirectPdfUrl('https://hal.science/hal-03846122'), false);
    assert.equal(app.isDirectPdfUrl('https://www.tandfonline.com/doi/pdf/10.1080/x?needAccess=true'), false);
    assert.equal(app.isDirectPdfUrl('https://hal.science/hal-03955468/document'), true);
    assert.equal(app.isDirectPdfUrl('https://www.osti.gov/servlets/purl/2339843'), true);
    assert.equal(app.isDirectPdfUrl('https://www.mdpi.com/2226-4310/9/1/35/pdf?version=1'), true);
    assert.equal(app.hasPDF({pdf_url: 'https://doi.org/10.1016/j.jcp.2026.1'}), false);
    assert.equal((dedupDoiInPdf.match(/<a /g) || []).length, 1);
    assert.match(dedupDoiInPdf, />DOI<\/a>/);
    load('math.js', app);
    assert.equal(app.hasMathSyntax('aiming to minimize ($\\sigma_T$)'), true);
    assert.equal(app.hasMathSyntax('cost is $100 today'), false);
    console.log('Research tools: escaped literal highlighting and BibTeX types passed.');
    const filters = vm.createContext({...base});
    load('utils.js', filters);
    load('paper-card.js', filters);
    load('filters.js', filters);
    assert.ok(filters.isChinesePaper({source: 'crossref', title: '流体计算'}));
    assert.equal(filters.categoryLabel('前沿算法'), '前沿求解与训练算法');
    const savedDate = inputs.currentDate;
    Object.assign(inputs, {currentDate: '', currentStatus: 'all', currentPdf: 'all', currentLanguage: 'all', currentSpecial: '', searchTerm: ''});
    inputs.currentCategory = '前沿算法';
    assert.equal(filters.matchesFilters({
        title: 'Generic surrogate', published: '2026-12-01', source: 'arxiv',
        tags: ['机器学习', '流体力学', '流体力学 / 智能CFD', '流体力学 / 智能CFD / 代理模型与算子学习'],
    }), false);
    assert.equal(filters.matchesFilters({
        title: 'SITL WENO', published: '2026-12-01', source: 'arxiv',
        tags: ['机器学习', '前沿算法', '前沿算法 / 闭环与后验训练 (SITL)'],
    }), true);
    inputs.currentCategory = '前沿算法 / 闭环与后验训练 (SITL)';
    assert.equal(filters.matchesFilters({
        title: 'SITL WENO', published: '2026-12-01', source: 'arxiv',
        tags: ['机器学习', '前沿算法', '前沿算法 / 闭环与后验训练 (SITL)'],
    }), true);
    inputs.currentCategory = 'all';
    inputs.currentDate = savedDate;
    load('dashboard.js', app);
    const timers = new Map();
    let timerID = 0;
    let filterCalls = 0;
    let onSearch;
    elements.searchInput = {value: '', addEventListener: (_, fn) => { onSearch = fn; }};
    app.setTimeout = (fn, delay) => {
        assert.equal(delay, 180);
        timers.set(++timerID, fn);
        return timerID;
    };
    app.clearTimeout = id => timers.delete(id);
    app.filterAndSortPapers = () => { filterCalls++; };
    app.loadMonthData = () => assert.fail('Filtering must not restart the month download');
    load('main.js', app);
    Object.assign(inputs, {currentMonth: 'all', monthExplicit: true, dataLoadStatus: 'loading'});
    app.applyFilters();
    assert.equal(filterCalls, 1);
    for (const value of ['F', 'Flow']) {
        elements.searchInput.value = value;
        onSearch.call(elements.searchInput);
    }
    assert.equal(timers.size, 1);
    assert.equal(filterCalls, 1);
    timers.values().next().value();
    assert.equal(inputs.searchTerm, 'flow');
    assert.equal(filterCalls, 2);
    console.log('Streaming: filters keep the active download; search coalesces input after 180 ms.');
    app.copySelectedDOIs();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(copies, 1);
    app.localToday = () => '2024-02-28';
    assert.equal(vm.runInContext('_dateOffset(1)', app), '2024-02-29');
    app.localToday = () => '2026-12-03';
    elements.seenCountsData = {textContent: JSON.stringify({'2026-07-30': 18, '2026-12-02': 60, '2026-12-03': 259})};
    app.dom.dailyDatePicker = {value: ''};
    inputs.defaultMonth = '2026-12';
    inputs.currentMonth = '2026-07';
    inputs.currentDate = '';
    inputs.currentSeenDate = '';
    inputs.monthExplicit = true;
    app.syncMonthControls();
    assert.equal(app.dom.dailyDatePicker.value, '2026-07-01');
    assert.equal(vm.runInContext('_dateOffset(1)', app), '2026-07-02');
    app.navigateToDate('');
    assert.equal(inputs.currentMonth, '2026-12');
    assert.equal(inputs.monthExplicit, false);
    assert.equal(app.summaryActionIsActive('month'), false);
    inputs.monthExplicit = true;
    assert.equal(app.summaryActionIsActive('month'), true);
    app.dom.monthlyPicker = {value: ''};
    inputs.currentMonth = '2027-01';
    app.syncMonthControls();
    assert.equal(app.dom.dailyDatePicker.value, '2027-01-01');
    assert.equal(app.summaryActionIsActive('month'), true);
    assert.equal(app.shiftMonth('2026-12', 1), '2027-01');
    assert.equal(app.shiftMonth('2027-01', 1), '2027-02');
    assert.equal(app.shiftMonth('2027-01', -1), '2026-12');
    assert.equal(app.isCalendarMonth('2027-13'), false);
    app.navigateToDate('2026-10-16');
    assert.equal(app.activeCardMonth(), '2026-10');
    assert.equal(app.summaryActionIsActive('month'), false);
    assert.equal(app.summaryActionIsActive('today'), true);
    app.updateMonthCard();
    assert.equal(app.dom.monthlyPicker.value, '2026-10');
    inputs.currentMonth = '2026-unk';
    inputs.currentDate = '';
    assert.equal(app.activeCardMonth(), '2026-12');
    inputs.currentMonth = inputs.defaultMonth;
    // Stepping publication date prev -> next (and next -> prev) back to today restores default state
    let lastLoadedMonth = null;
    app.loadMonthData = m => { lastLoadedMonth = m; return Promise.resolve(); };
    inputs.defaultMonth = '2026-12';
    inputs.currentMonth = '2026-12';
    inputs.currentDate = '';
    inputs.currentSeenDate = '';
    inputs.searchTerm = '';
    inputs.monthExplicit = false;
    app.syncMonthControls();
    vm.runInContext('_shiftDate(-1)', app);
    assert.equal(inputs.currentDate, '2026-12-02');
    assert.equal(app.summaryActionIsActive('today'), true);
    vm.runInContext('_shiftDate(1)', app);
    assert.equal(inputs.currentDate, '');
    assert.equal(app.summaryActionIsActive('today'), false);
    vm.runInContext('_shiftDate(1)', app);
    assert.equal(inputs.currentDate, '2026-12-04');
    assert.equal(app.summaryActionIsActive('today'), true);
    vm.runInContext('_shiftDate(-1)', app);
    assert.equal(inputs.currentDate, '');
    assert.equal(app.summaryActionIsActive('today'), false);
    // Stepping month prev -> next (and next -> prev) back to home month restores default state
    vm.runInContext('selectCalendarMonth(shiftMonth(activeCardMonth(), -1))', app);
    assert.equal(inputs.currentMonth, '2026-11');
    assert.equal(inputs.monthExplicit, true);
    assert.equal(app.summaryActionIsActive('month'), true);
    vm.runInContext('selectCalendarMonth(shiftMonth(activeCardMonth(), 1))', app);
    assert.equal(inputs.currentMonth, '2026-12');
    assert.equal(inputs.monthExplicit, false);
    assert.equal(app.summaryActionIsActive('month'), false);
    // Card 4 qualityCountValue dynamic updates without partial-load jump
    elements.qualityCombosData = {textContent: JSON.stringify({'0000': 1000, '1000': 820, '1100': 610})};
    elements.qualityCountValue = {dataset: {defaultCount: '1000'}, textContent: '1000'};
    elements.qualitySubDetail = {dataset: {defaultDetail: '全库总量'}, textContent: '全库总量'};
    Object.assign(inputs, {currentPdf: 'available', currentStatus: 'all', currentSpecial: '', extraFilters: {}});
    app.updateQualityCard();
    assert.equal(elements.qualityCountValue.textContent, '820');
    inputs.currentStatus = 'published';
    app.updateQualityCard();
    assert.equal(elements.qualityCountValue.textContent, '610');
    inputs.currentPdf = 'all';
    inputs.currentStatus = 'all';
    app.updateQualityCard();
    assert.equal(elements.qualityCountValue.textContent, '1000');
    // Card 3 radarCountValue updates to current month's count (e.g. 47) when clicked even on default month
    elements.radarCountValue = {dataset: {defaultCount: '6680'}, textContent: '6680'};
    elements.radarSubDetail = {dataset: {defaultDetail: '数值方法增强 720'}, textContent: '数值方法增强 720'};
    Object.assign(inputs, {
        currentMonth: '2026-12', monthExplicit: false, currentDate: '',
        dataLoadStatus: 'ready', currentCategory: '流体力学 / 智能CFD',
        filteredPapers: new Array(47).fill({}),
    });
    app.updateRadarCard();
    assert.equal(elements.radarCountValue.textContent, '47');
    inputs.currentCategory = 'all';
    app.updateRadarCard();
    assert.equal(elements.radarCountValue.textContent, '6680');

    // Card 1 four modes: default 今日发表, 近 7 天发表 (window=7), 本期新抓获 (currentSeenDate), and Card 2 rolling 30-day window
    const dayCardNodes = {
        '.summary-value': {dataset: {}, textContent: '0'},
        '.summary-label': {textContent: '今日发表'},
        '.summary-detail': {dataset: {}, textContent: '近 7 天 3 篇 | 本期新抓获 2 篇'},
    };
    const monthCardNodes = {
        '.summary-value': {textContent: '242'},
        '.summary-label': {textContent: '本月新增'},
        '.summary-detail': {textContent: '2026-12 · 上月 888 篇'},
        '.summary-compare': {textContent: '较上月 -646'},
        '.summary-spark > span': {style: {width: '100%'}},
    };
    app.localToday = () => '2026-12-05';
    elements.seenCountsData = {textContent: JSON.stringify({'2026-11-30': 1, '2026-12-02': 1, '2026-12-05': 2})};
    app.document.querySelector = sel => {
        if (sel.includes('data-summary-action="today"')) return {dataset: {latestSeen: '2026-12-05', latestSeenCount: '2'}, querySelector: s => dayCardNodes[s]};
        if (sel.includes('data-summary-action="month"')) return {dataset: {}, querySelector: s => monthCardNodes[s]};
        return null;
    };
    inputs.monthsIndex = [
        {month: '2026-12', count: 2},
        {month: '2026-11', count: 3},
        {month: '2026-10', count: 2},
    ];
    inputs.monthsCache = {
        '2026-12': [
            {id: 'd1', published: '2026-12-04', first_seen: '2026-12-05', title: 'Dec 4'},
            {id: 'd2', published: '2026-12-01', first_seen: '2026-12-02', title: 'Dec 1'},
        ],
        '2026-11': [
            {id: 'n1', published: '2026-11-30', first_seen: '2026-12-05', title: 'Nov 30 seen Dec 5'},
            {id: 'n2', published: '2026-11-15', first_seen: '2026-11-30', title: 'Nov 15'},
            {id: 'n3', published: '2026-11-01', first_seen: '2026-12-05', title: 'Nov 1 backfill (>30d before Dec 5)'},
        ],
        '2026-10': [
            {id: 'o1', published: '2026-10-20', first_seen: '2026-12-05', title: 'Oct 20 backfill'},
            {id: 'o2', published: '2026-10-01', title: 'Oct 1'},
        ],
    };
    // Mode A: click 近 7 天 -> switches Card 1 to 近 7 天发表 = 3
    inputs.currentDate = '';
    inputs.currentSeenDate = '';
    inputs.extraFilters = {window: '7'};
    assert.equal(app.summaryActionIsActive('today'), true);
    assert.equal(app.summaryActionIsActive('month'), false);
    app.updateTodayCount();
    assert.equal(dayCardNodes['.summary-label'].textContent, '近 7 天发表');
    assert.equal(dayCardNodes['.summary-value'].textContent, '3'); // Dec 4, Dec 1, Nov 30
    assert.match(dayCardNodes['.summary-detail'].textContent, /11-29 ~ 12-05/);

    // Mode B: click 本期新抓获 -> switches Card 1 to 本期新抓获（12-05） = 2 and renders ingest-badge on cards
    inputs.extraFilters = {};
    inputs.currentSeenDate = '2026-12-05';
    assert.equal(app.summaryActionIsActive('today'), true);
    app.updateTodayCount();
    assert.equal(dayCardNodes['.summary-label'].textContent, '本期新抓获（12-05）');
    assert.equal(dayCardNodes['.summary-value'].textContent, '2');
    const cardHtml = app.createPaperHTML({id: 'n1', title: 'Nov 30 seen Dec 5', published: '2026-11-30', first_seen: '2026-12-05', source: 'openalex'});
    assert.match(cardHtml, /class="meta-item ingest-badge"[^>]*>12-05 新入库<\/span>/);
    inputs.currentSeenDate = '';

    // Mode C: default inactive Card 1 stays 今日发表 (0 on 2026-12-05), while Card 2 shows 近 30 天新增 = 4
    inputs.extraFilters = {window: '30'};
    inputs.currentMonth = 'all';
    app.syncMonthControls();
    assert.equal(app.summaryActionIsActive('today'), false);
    assert.equal(app.summaryActionIsActive('month'), true);
    app.updateTodayCount();
    assert.equal(dayCardNodes['.summary-label'].textContent, '今日发表');
    assert.equal(dayCardNodes['.summary-value'].textContent, '0');
    app.updateMonthCard();
    assert.equal(monthCardNodes['.summary-label'].textContent, '近 30 天新增');
    assert.equal(monthCardNodes['.summary-value'].textContent, '4'); // Dec 4, Dec 1, Nov 30, Nov 15 (2026-11-06..2026-12-05)
    assert.match(monthCardNodes['.summary-detail'].textContent, /11-06 ~ 12-05/);
    assert.equal(monthCardNodes['.summary-compare'].textContent, '较前 30 天 +2 篇'); // prev 2026-10-07..2026-11-05 has Nov 1 + Oct 20 = 2

    // When 30-day window is combined with a Card 3 chip and loadedMonth === 'all', Card 2 dynamically reflects filtered count
    inputs.loadedMonth = 'all';
    inputs.dataLoadStatus = 'ready';
    inputs.currentCategory = '前沿算法 / 离散格式与界面算子嵌入';
    inputs.filteredPapers = [{id: 'd1'}, {id: 'n1'}];
    app.updateMonthCard();
    assert.equal(monthCardNodes['.summary-value'].textContent, '2');
    assert.match(monthCardNodes['.summary-detail'].textContent, /窗口共 4 篇/);
    inputs.loadedMonth = null;
    inputs.currentCategory = 'all';

    // Verify filters.js sorts across all 30 days in descending date order
    filters.localToday = () => '2026-12-05';
    filters.updateSummaryActionStates = () => {};
    filters.updateTodayCount = () => {};
    filters.updateMonthCard = () => {};
    filters.updateRadarCard = () => {};
    filters.updateQualityCard = () => {};
    filters.window = {location: {pathname: '/', search: '', hash: ''}, CATEGORIES: []};
    filters.URLSearchParams = URLSearchParams;
    filters.history = {replaceState() {}};
    filters.IntersectionObserver = class { observe() {} disconnect() {} };
    document.createDocumentFragment = () => ({appendChild() {}});
    filters.dom.papersContainer = {replaceChildren() {}, appendChild() {}, getBoundingClientRect: () => ({top: 200})};
    filters.dom.resultsCount = {textContent: ''};
    Object.assign(inputs, {
        allPapersData: [...inputs.monthsCache['2026-11'], ...inputs.monthsCache['2026-12']],
        initialBatchSize: 20,
        subsequentBatchSize: 10,
        currentSort: 'date-desc',
        currentStatus: 'all',
        currentPdf: 'all',
        currentLanguage: 'all',
        currentCategory: 'all',
        currentSpecial: '',
        searchTerm: '',
        extraFilters: {window: '30'},
    });
    filters.filterAndSortPapers();
    assert.deepEqual(inputs.filteredPapers.map(p => p.id), ['d1', 'd2', 'n1', 'n2']);

    // Verify #seen=2026-12-05 matches recent-30-day + Early Access papers (d1, n1, ea1) and excludes historical backfills (n3, o1)
    inputs.extraFilters = {};
    inputs.currentSeenDate = '2026-12-05';
    inputs.allPapersData = [
        ...inputs.monthsCache['2026-10'],
        ...inputs.monthsCache['2026-11'],
        ...inputs.monthsCache['2026-12'],
        {id: 'ea1', published: '2027-01-15', first_seen: '2026-12-05', is_early_access: true, title: 'Early Access Jan 2027'},
    ];
    const activeFiltersBar = {hidden: true, innerHTML: ''};
    elements.activeFilters = activeFiltersBar;
    filters.filterAndSortPapers();
    assert.deepEqual(Array.from(inputs.filteredPapers.map(p => p.id)), ['d1', 'n1', 'ea1']);
    assert.equal(filters.dom.resultsCount.textContent, '2026-12-05 新收录 3 篇论文');
    assert.equal(activeFiltersBar.hidden, false);
    assert.match(activeFiltersBar.innerHTML, /data-clear-filter="seen">本期新抓获：2026-12-05 ×<\/button>/);
    inputs.currentSeenDate = '';
    delete elements.activeFilters;

    // Verify hyphen-tolerant search: searching 'jaxfluids' matches 'JAX-Fluids'
    inputs.extraFilters = {};
    inputs.allPapersData = [
        {id: 'jf1', published: '2025-03-01', title: 'JAX-Fluids 2.0: Differentiable CFD', source: 'arxiv', tags: [], keywords: ['Differentiable CFD', 'Two-phase flow']},
        {id: 'stokes1', published: '2025-03-01', title: 'Creeping Stokes-flow around a sphere', source: 'arxiv', tags: [], keywords: ['Stokes flow']},
        {id: 'ns1', published: '2025-03-01', title: 'Navier-Stokes solver for turbulent channel flow', source: 'arxiv', tags: [], keywords: ['Turbulence']},
    ];
    inputs.searchTerm = 'jaxfluids';
    filters.filterAndSortPapers();
    assert.deepEqual(Array.from(inputs.filteredPapers.map(p => p.id)), ['jf1']);

    // Verify quoted phrase search ("Stokes flow" matches Stokes-flow, does NOT match Navier-Stokes + turbulent flow)
    inputs.searchTerm = '"stokes flow"';
    filters.filterAndSortPapers();
    assert.deepEqual(Array.from(inputs.filteredPapers.map(p => p.id)), ['stokes1']);
    const phraseHl = app.highlightSearch('Stokes flow vs turbulent flow', '"Stokes flow"');
    assert.equal(phraseHl, '<mark class="search-hit">Stokes flow</mark> vs turbulent flow');

    // Verify independent #kw= filter without touching searchTerm
    inputs.searchTerm = '';
    inputs.extraFilters = {kw: 'Two-phase flow'};
    filters.filterAndSortPapers();
    assert.deepEqual(Array.from(inputs.filteredPapers.map(p => p.id)), ['jf1']);
    inputs.extraFilters = {};

    inputs.extraFilters = {};
    inputs.currentMonth = inputs.defaultMonth;
    app.document.querySelector = () => null;
    app.localToday = () => '2026-12-03';
    console.log('Month card: calendar arithmetic, auto-return-to-default and Card 3/4 counts passed.');
    const location = {pathname: '/', search: '', hash: ''};
    filters.window = {location};
    filters.URLSearchParams = URLSearchParams;
    const pushedUrls = [];
    filters.history = {
        replaceState: (_, __, url) => { location.hash = url.startsWith('#') ? url : ''; location.full = url; },
        pushState: (_, __, url) => { pushedUrls.push(url); location.hash = url.startsWith('#') ? url : ''; location.full = url; },
    };
    Object.assign(inputs, {currentStatus:'all', currentPdf:'all', currentLanguage:'all',
        currentCategory:'all', currentSort:'date-desc', searchTerm:'', suppressHashChange: false});
    inputs.monthExplicit = false;
    filters.saveStateToURL();
    assert.equal(location.full, '/');
    assert.equal(pushedUrls.length, 0);
    inputs.currentMonth = 'all';
    inputs.monthExplicit = true;
    filters.saveStateToURL({ push: true });
    assert.equal(location.hash, '#month=all');
    assert.equal(pushedUrls.length, 1);
    // Repeated save with identical hash uses replaceState, not duplicate pushState
    filters.saveStateToURL({ push: true });
    assert.equal(pushedUrls.length, 1);
    // Verify #seen= writes clean #seen=YYYY-MM-DD (without redundant month=all) and supports Back/Forward hash restoration
    inputs.monthExplicit = false;
    inputs.currentMonth = 'all';
    inputs.currentSeenDate = '2026-12-08';
    filters.saveStateToURL({ push: true });
    assert.equal(location.hash, '#seen=2026-12-08');
    assert.equal(pushedUrls.length, 2);
    inputs.currentSeenDate = '';
    inputs.currentMonth = inputs.defaultMonth;
    filters.saveStateToURL({ push: true });
    assert.equal(location.hash, '');
    assert.equal(pushedUrls.length, 3);

    // Test applyLocationHashToState round-trip for #seen=2026-12-08 and Back to ''
    const loaderCtx = vm.createContext({
        ...base,
        AbortController,
        state: {
            ...inputs,
            monthsIndex: [{ month: '2026-12', count: 10 }, { month: '2026-11', count: 10 }, { month: '2026-09', count: 10 }],
            monthsCache: {
                '2026-12': [{ id: 's1', published: '2026-12-07', first_seen: '2026-12-08', title: 'Seen Dec 8' }],
                '2026-11': [{ id: 's2', published: '2026-11-20', first_seen: '2026-12-08', title: 'Late Nov seen Dec 8' }],
                '2026-09': [{ id: 'bf', published: '2026-09-10', first_seen: '2026-12-08', title: 'Sep backfill' }],
            },
            defaultMonth: '2026-12',
            extraFilters: {},
        },
        dom: {
            dailyDatePicker: { value: '' },
            pubDatePicker: { value: '' },
            papersContainer: { replaceChildren() {}, appendChild() {}, getBoundingClientRect: () => ({ top: 200 }) },
            resultsCount: { textContent: '' },
            statusBtns: [], pdfBtns: [], languageBtns: [], sortBtns: [], summaryActions: [],
        },
        window: { location: { href: 'https://example.org/#seen=2026-12-08', pathname: '/', search: '', hash: '#seen=2026-12-08' }, CATEGORIES: [] },
        history: { pushState() {}, replaceState() {} },
        IntersectionObserver: class { observe() {} disconnect() {} },
        URLSearchParams,
    });
    load('utils.js', loaderCtx);
    load('paper-card.js', loaderCtx);
    load('dashboard.js', loaderCtx);
    load('filters.js', loaderCtx);
    load('data-loader.js', loaderCtx);
    await loaderCtx.applyLocationHashToState();
    assert.equal(loaderCtx.state.currentSeenDate, '2026-12-08');
    assert.equal(loaderCtx.state.currentMonth, 'all');
    assert.equal(loaderCtx.state.seenMinLoadMonth, '2026-11');
    // Only 2026-11 and 2026-12 were loaded (2026-09 was NOT even pulled into allPapersData!), matching s1 and s2
    assert.deepEqual(Array.from(loaderCtx.state.filteredPapers.map(p => p.id)), ['s1', 's2']);
    // Simulate browser Back button returning hash to ''
    loaderCtx.window.location.hash = '';
    await loaderCtx.applyLocationHashToState();
    assert.equal(loaderCtx.state.currentSeenDate, '');
    assert.equal(loaderCtx.state.currentMonth, '2026-12');
    for (const hash of ['#date=2026-02-29', '#seen=2026-04-31', '#date=bad']) {
        loaderCtx.window.location.hash = hash;
        await loaderCtx.applyLocationHashToState();
        assert.equal(loaderCtx.state.currentDate, '');
        assert.equal(loaderCtx.state.currentSeenDate, '');
        assert.equal(loaderCtx.state.currentMonth, '2026-12');
    }
    console.log('Dashboard: default vs explicit month, historical date navigation and URL state passed.');
    elements.trendChart = {};
    elements.trendNotice = {};
    elements.trendYearSelect = {appendChild() {}, addEventListener() {}};
    app.window.SMART_CFD_TRENDS = {subdirs:['CFD'], years:['2024'], default_year:'2024',
        yearly:{2024:{labels:['01'], trends:{CFD:[1]}}}};
    app.Chart = class { destroy() { destroyed++; } };
    load('trend-chart.js', app);
    elements.trendYearSelect.value = '1900';
    app.renderTrendChart();
    assert.equal(destroyed, 1);
    assert.ok(elements.trendNotice.textContent);

    // Verify Hero Gallery Beijing-date non-repeating permutation cycle & shuffle offset
    const galCtx = vm.createContext({...base, Intl});
    load('utils.js', galCtx);
    load('math.js', galCtx);
    load('gallery.js', galCtx);
    const galleryItems = JSON.parse(fs.readFileSync(path.join(__dirname, '../scripts/templates/gallery.json'), 'utf8'));
    const flowCount = galleryItems.filter(x => x.pool === 'flow').length;
    const seenFlows = new Set();
    for (let d = 0; d < flowCount; d += 1) {
        const dt = new Date(Date.UTC(2026, 0, 1 + d)).toISOString().slice(0, 10);
        const trio = galCtx.pickDailyGalleryTrio(galleryItems, dt, 0);
        seenFlows.add(trio.flow.id);
    }
    assert.equal(seenFlows.size, flowCount, 'Every flow entry must appear once per permutation cycle without repeats');
    const trioToday = galCtx.pickDailyGalleryTrio(galleryItems, '2026-12-05', 0);
    const trioNext = galCtx.pickDailyGalleryTrio(galleryItems, '2026-12-05', 1);
    assert.notEqual(trioToday.flow.id, trioNext.flow.id);
    assert.equal(galCtx.shortOriginLabel('Theodore von Kármán'), 'von Kármán');
    assert.equal(galCtx.shortOriginLabel('Z. Li, N. Kovachki, K. Azizzadenesheli & A. Anandkumar'), 'Li et al.');

    // Verify AMD-immune native ESM KaTeX bundle works even when window.define.amd is present
    globalThis.define = Object.assign(() => { throw new Error('AMD hijacked KaTeX!'); }, { amd: true });
    const katexMod = await import(path.FileURL ? path.toNamespacedPath('') : ('file:///' + path.join(__dirname, '../scripts/templates/vendor/katex/katex-esm.js').replace(/\\/g, '/')));
    const renderedEq = katexMod.katex.renderToString('\\frac{\\partial u_i}{\\partial t} + u_j \\frac{\\partial u_i}{\\partial x_j}', { displayMode: true });
    assert.ok(renderedEq.includes('katex-display') && renderedEq.includes('katex-html'));
    assert.equal(typeof katexMod.renderMathInElement, 'function');
    delete globalThis.define;

    // Verify Collapsible & Floating Navigation Console preserves reading viewport scroll position
    const navClasses = new Set();
    let simulatedScrollY = 2400;
    let mainLayoutShift = 0;
    const navElements = {
        navConsole: {
            offsetHeight: 520,
            classList: {
                add: c => navClasses.add(c),
                remove: c => navClasses.delete(c),
                toggle: (c, force) => {
                    const next = typeof force === 'boolean' ? force : !navClasses.has(c);
                    if (next) navClasses.add(c); else navClasses.delete(c);
                },
            },
        },
        navConsoleAnchor: {
            style: { height: '' },
            getBoundingClientRect: () => ({ bottom: -1200 }),
        },
        navConsoleBody: { hidden: false },
        navCollapseToggleBtn: { textContent: '收起导航盘', setAttribute() {}, addEventListener() {} },
        floatingNavTriggerBtn: { hidden: true, textContent: '弹出导航盘', setAttribute() {}, addEventListener() {} },
        navFloatingBackdrop: { hidden: true, addEventListener() {} },
        floatingDock: { style: {}, classList: { toggle() {} } },
        backToTop: { hidden: true, style: {}, classList: { toggle() {} }, addEventListener() {} },
    };
    const navCtx = vm.createContext({
        ...base,
        setTimeout, clearTimeout,
        state: { ...inputs, extraFilters: {}, navCollapsed: false },
        dom: {},
        window: {
            location: { href: 'https://example.org' },
            innerHeight: 900,
            get scrollY() { return simulatedScrollY; },
            scrollTo: (_x, y) => { simulatedScrollY = y; },
            addEventListener() {},
        },
        document: {
            ...document,
            getElementById: id => navElements[id] || null,
            querySelector: sel => sel === 'main'
                ? { getBoundingClientRect: () => ({ top: -1500 + (navClasses.has('is-floating-open') ? 0 : mainLayoutShift) - (simulatedScrollY - 2400) }) }
                : null,
        },
    });
    load('utils.js', navCtx);
    load('paper-card.js', navCtx);
    load('dashboard.js', navCtx);
    navCtx.filterAndSortPapers = () => {};
    navCtx.renderExtraFilters = () => {};
    navCtx.loadMorePapers = () => {};
    navCtx.renderMathInNode = () => {};
    navCtx.initHeroGallery = () => {};
    navCtx.closeGalleryOverlaysOnEscape = () => false;
    load('main.js', navCtx);
    // A second browser navigation must not be discarded while the first is in flight.
    let historyRestores = 0;
    navCtx.applyLocationHashToState = () => { historyRestores++; };
    navCtx.state.suppressHashChange = true;
    navCtx.handleBrowserHistoryNavigation();
    await Promise.resolve();
    assert.equal(historyRestores, 1);
    navCtx.state.suppressHashChange = false;
    navCtx.updateFloatingControls();
    assert.equal(navElements.floatingNavTriggerBtn.hidden, false);
    navCtx.openFloatingNavConsole();
    assert.equal(navElements.navConsoleAnchor.style.height, '520px');
    assert.equal(navClasses.has('is-floating-open'), true);
    if (navElements.floatingDock) assert.equal(navElements.floatingDock.hidden, true);
    assert.equal(simulatedScrollY, 2400);
    // Simulate #activeFilters adding 48px inside #navConsole while floating; closing must compensate so <main> stays fixed
    mainLayoutShift = 48;
    navCtx.closeFloatingNavConsole();
    assert.equal(navClasses.has('is-floating-open'), false);
    if (navElements.floatingDock) assert.equal(navElements.floatingDock.hidden, false);
    assert.equal(navElements.navConsoleAnchor.style.height, '');
    assert.equal(simulatedScrollY, 2448);

    // Verify per-month hash URL resolution & cached single-pass search
    const perfCtx = vm.createContext({
        ...base,
        window: {
            location: { href: 'https://example.org', pathname: '/', search: '', hash: '' },
            DATA_VERSION: 'globalv',
            FRONTIER_VERSION: 'frontv1',
            MONTHS_INDEX: [{ month: '2026-12', count: 10, lite_hash: 'lite12ab', abs_hash: 'abs12cd' }],
        },
        state: {
            allPapersData: [
                { id: 'p1', title: 'Turbulence closure with FNO', authors: 'A. Author', published: '2026-12-02', source: 'arxiv', is_preprint: true, arxiv_id: '2612.00001', tags: ['流体力学', '流体力学 / 智能CFD'] },
                { id: 'p2', title: 'Sharp VOF interface capturing', authors: 'B. Author', published: '2026-12-03', source: 'crossref', is_preprint: false, pdf_url: 'https://example.org/p2.pdf', tags: ['流体力学'] },
            ],
            currentMonth: '2026-12', defaultMonth: '2026-12', monthExplicit: false,
            currentStatus: 'all', currentPdf: 'all', currentLanguage: 'all', currentCategory: 'all',
            currentSort: 'date-desc', currentDate: '', currentSpecial: '', searchTerm: 'turbulence',
            extraFilters: {}, favorites: new Set(), readPapers: new Set(), filteredPapers: [],
            loadedCount: 0, isLoading: false, _lastFacets: null, initialBatchSize: 20, subsequentBatchSize: 10,
        },
        dom: {
            statusBtns: [], languageBtns: [], pdfBtns: [], sortBtns: [], summaryActions: [],
            papersContainer: { replaceChildren() {}, appendChild() {}, getBoundingClientRect: () => ({ top: 200 }) },
        },
        IntersectionObserver: class { observe() {} disconnect() {} },
        history: { pushState() {}, replaceState() {} },
        URLSearchParams,
    });
    load('utils.js', perfCtx);
    load('paper-card.js', perfCtx);
    load('dashboard.js', perfCtx);
    load('filters.js', perfCtx);
    load('gallery.js', perfCtx);
    assert.equal(perfCtx.dataURL('data/lite/2026-12.json'), 'data/lite/2026-12.json?v=lite12ab');
    assert.equal(perfCtx.dataURL('data/abs/2026-12.json'), 'data/abs/2026-12.json?v=abs12cd');
    assert.equal(perfCtx.dataURL('data/frontier.json'), 'data/frontier.json?v=frontv1');
    assert.equal(perfCtx.dataURL('data/lite/2025-01.json'), 'data/lite/2025-01.json?v=globalv');
    assert.equal(perfCtx.shortOriginLabel('Hermann von Helmholtz, Lord Kelvin (William Thomson)'), 'Helmholtz & Kelvin');
    perfCtx.filterAndSortPapers();
    assert.equal(perfCtx.state.filteredPapers.length, 1);
    assert.equal(perfCtx.state.filteredPapers[0].id, 'p1');
    assert.equal(typeof perfCtx.state.allPapersData[0]._s, 'string');
    assert.equal(perfCtx.state.allPapersData[0]._c, undefined);
    assert.ok(perfCtx.sortTimestamp(perfCtx.state.allPapersData[0]) > 0);
    assert.equal(typeof perfCtx.state.allPapersData[0]._ts, 'number');
    assert.equal(perfCtx.state._lastFacets.status.preprint, 1);
    assert.equal(perfCtx.state._lastFacets.status.published, 0);

    // Verify persistent galleryOriginBar renders on Gallery search and clears when search changes
    const galOriginEl = { hidden: true, innerHTML: '' };
    perfCtx.document = { ...document, getElementById: id => id === 'galleryOriginBar' ? galOriginEl : null };
    perfCtx.state.dataLoadStatus = 'ready';
    perfCtx.state.gallerySearchOrigin = { title: 'Fourier 神经算子 FNO', query: 'turbulence' };
    perfCtx.filterAndSortPapers();
    assert.equal(galOriginEl.hidden, false);
    assert.match(galOriginEl.innerHTML, /来自图鉴：<strong>Fourier 神经算子 FNO<\/strong> \| 1 篇/);
    perfCtx.state.searchTerm = 'vof';
    perfCtx.filterAndSortPapers();
    assert.equal(perfCtx.state.gallerySearchOrigin, null);
    assert.equal(galOriginEl.hidden, true);

    // Verify clearing search input applies synchronously (0ms, no 180ms debounce wait)
    inputs.currentMonth = '2026-12';
    inputs.monthExplicit = false;
    inputs.searchTerm = 'flow';
    elements.searchInput.value = '';
    onSearch.call(elements.searchInput);
    assert.equal(inputs.searchTerm, '');

    // Verify scopeEscalatedFrom restoration (Early Access -> Expand All -> Cancel Early Access returns to default month)
    let restoredMonthCall = null;
    navCtx.loadMonthData = m => { restoredMonthCall = m; return Promise.resolve(); };
    let frontierCalled = 0;
    navCtx.loadFrontierData = () => { frontierCalled++; return Promise.resolve(); };
    Object.assign(navCtx.state, {
        defaultMonth: '2026-12',
        currentMonth: '2026-12',
        monthExplicit: false,
        currentDate: '',
        currentSpecial: 'early-access',
        currentPdf: 'all',
        currentStatus: 'all',
        currentCategory: 'all',
        searchTerm: '',
        extraFilters: {},
        scopeEscalatedFrom: null,
    });
    vm.runInContext("captureScopeBeforeEscalation(); selectMonth('all', true, { keepEscalation: true });", navCtx);
    assert.equal(navCtx.state.currentMonth, 'all');
    assert.equal(navCtx.state.monthExplicit, true);
    assert.equal(navCtx.state.scopeEscalatedFrom.month, '2026-12');
    navCtx.state.currentSpecial = '';
    vm.runInContext('maybeRestoreEscalatedScope()', navCtx);
    assert.equal(navCtx.state.currentMonth, '2026-12');
    assert.equal(navCtx.state.monthExplicit, false);
    assert.equal(restoredMonthCall, '2026-12');

    // Verify markPointerDeselected suppresses sticky hover/focus until pointerleave
    let blurred = 0;
    let leaveHandler = null;
    const fakeToggleBtn = {
        dataset: {},
        blur: () => { blurred++; },
        addEventListener: (ev, fn) => { if (ev === 'pointerleave') leaveHandler = fn; },
    };
    vm.runInContext('markPointerDeselected', navCtx)(fakeToggleBtn, { detail: 1 });
    assert.equal(fakeToggleBtn.dataset.justDeselected, '1');
    assert.equal(blurred, 1);
    leaveHandler();
    assert.equal(fakeToggleBtn.dataset.justDeselected, undefined);

    // Verify cancelling 30d window while a Card 3 frontier chip is active restores frontier scope
    Object.assign(navCtx.state, {
        currentMonth: 'all',
        monthExplicit: false,
        currentDate: '',
        currentCategory: '前沿算法 / 离散格式与界面算子嵌入',
        extraFilters: {},
    });
    vm.runInContext('restoreAfterWindowCleared()', navCtx);
    assert.equal(frontierCalled, 1);

    // Verify #exportRis loads unknown-month abstracts and aborts on abstract hydration failure (Item 22)
    let risClickHandler = null;
    const risNotices = [];
    const risDownloads = [];
    const risBlobs = [];
    const fakeRisFetchCalls = [];
    let shouldFailAbsFetch = false;
    const risState = {
        allPapersData: [
            {id: 'unk-1', title: 'Unknown Date Paper', published: 'unknown', month: 'unknown', source: 'crossref', has_abstract: true},
            {id: 'dec-1', title: 'Dec Date Paper', published: '2026-12-01', month: '2026-12', source: 'crossref', has_abstract: true},
        ],
        monthsCache: {},
        frontierCache: [],
        selectedPaperIds: new Set(['unk-1']),
        currentMonth: '2026-12',
        defaultMonth: '2026-12',
        monthExplicit: false,
        currentDate: '',
        currentSeenDate: '',
        extraFilters: {},
        favorites: new Set(),
        readPapers: new Set(),
        filteredPapers: [],
    };
    risState.monthsCache.unknown = [risState.allPapersData[0]];
    risState.monthsCache['2026-12'] = [risState.allPapersData[1]];
    const risToastEl = {
        classList: {add() {}, remove() {}},
        set textContent(val) { risNotices.push(String(val)); },
        get textContent() { return risNotices[risNotices.length - 1] || ''; },
    };
    const risBtnEl = {addEventListener: (ev, fn) => { if (ev === 'click') risClickHandler = fn; }};
    const risCtx = vm.createContext({
        state: risState,
        dom: {},
        window: {location: {href: 'https://example.org'}, LITE_MONTHS_ENABLED: true, DATA_VERSION: 'v1'},
        navigator: {},
        document: {
            querySelectorAll: () => [],
            querySelector: () => null,
            addEventListener() {},
            getElementById: id => {
                if (id === 'exportRis') return risBtnEl;
                if (id === 'uiToast') return risToastEl;
                return null;
            },
            createElement: tag => tag === 'a' ? {
                _href: '', _download: '',
                set href(v) { this._href = v; }, get href() { return this._href; },
                set download(v) { this._download = v; }, get download() { return this._download; },
                click() { risDownloads.push({href: this._href, download: this._download}); },
            } : {select() {}},
            body: {appendChild() {}, removeChild() {}},
        },
        Blob: class { constructor(parts) { this.text = parts.join(''); risBlobs.push(this.text); } },
        URL: { createObjectURL: () => 'blob:ris-test', revokeObjectURL() {} },
        setTimeout, clearTimeout,
        AbortController,
        Promise,
        fetch: async url => {
            fakeRisFetchCalls.push(String(url));
            if (shouldFailAbsFetch) {
                return {ok: false, status: 500, json: async () => ({})};
            }
            if (String(url).includes('data/abs/unknown.json')) {
                return {ok: true, status: 200, json: async () => ({'unk-1': 'Unknown bucket full abstract'})};
            }
            return {ok: true, status: 200, json: async () => ({})};
        },
        alert(msg) { risNotices.push(String(msg)); },
        debugLog() {},
    });
    load('utils.js', risCtx);
    load('paper-card.js', risCtx);
    load('dashboard.js', risCtx);
    load('filters.js', risCtx);
    load('data-loader.js', risCtx);
    load('gallery.js', risCtx);
    load('math.js', risCtx);
    risCtx.loadMonthsIndex = () => {}; // The RIS fixture supplies its own loaded rows.
    load('main.js', risCtx);
    assert.ok(typeof risClickHandler === 'function');

    await risClickHandler();
    assert.ok(fakeRisFetchCalls.some(u => u.includes('data/abs/unknown.json')));
    assert.equal(risDownloads.length, 1);
    assert.match(risBlobs[0], /AB  - Unknown bucket full abstract/);
    assert.match(risNotices[risNotices.length - 1], /^✓ 已导出/);

    // Now test failed abstract hydration for 2026-12: RIS download must abort with failure warning
    shouldFailAbsFetch = true;
    risState.selectedPaperIds = new Set(['dec-1']);
    await risClickHandler();
    assert.equal(risDownloads.length, 1);
    assert.match(risNotices[risNotices.length - 1], /中止 RIS 导出|加载失败/);

    // Unknown date fallback in paperMonthKey
    assert.match(
        app.createPaperHTML({ id: 'unk-date-1', title: 'No date', published: 'unknown', has_abstract: true }),
        /data-lazy-abstract="unk-date-1"[^>]*data-paper-month="unknown"/
    );

    // Lazy abstract loading: loadMorePapers with abstractsExpanded, cached month DOM hydration, missing key fallback, and retry button
    const lazyElements = new Map();
    let lazyFetchCounts = {};
    let lazyFailuresLeft = 3;
    let papersContainerClickHandler = null;
    function makeLazyP(id, month) {
        const attrs = new Map([['data-lazy-abstract', id], ['data-paper-month', month]]);
        return {
            _html: '正在加载摘要全文…',
            _text: '正在加载摘要全文…',
            getAttribute: k => attrs.get(k) ?? null,
            hasAttribute: k => attrs.has(k),
            setAttribute: (k, v) => attrs.set(k, String(v)),
            removeAttribute: k => attrs.delete(k),
            get innerHTML() { return this._html; },
            set innerHTML(v) { this._html = String(v); this._text = String(v); },
            get textContent() { return this._text; },
            set textContent(v) { this._text = String(v); this._html = String(v); },
            closest: sel => sel === 'details' ? { open: true } : null,
        };
    }
    const lazyP1 = makeLazyP('p-m1-1', '2026-08');
    const lazyP2 = makeLazyP('p-m1-missing', '2026-08');
    const lazyP3 = makeLazyP('p-m2-fail', '2026-07');
    lazyElements.set('all', [lazyP1, lazyP2, lazyP3]);

    const lazyDomContainer = {
        children: [],
        _nodes: [],
        replaceChildren() { this._nodes = []; this.children = []; },
        appendChild(frag) {
            if (frag && Array.isArray(frag._children)) {
                this._nodes.push(...frag._children);
                this.children = this._nodes;
            } else if (frag) {
                this._nodes.push(frag);
                this.children = this._nodes;
            }
        },
        querySelectorAll: sel => {
            if (sel.includes('details[open]')) {
                return lazyElements.get('all').filter(p => p.hasAttribute('data-lazy-abstract'));
            }
            return [];
        },
        addEventListener(ev, fn) { if (ev === 'click') papersContainerClickHandler = fn; },
    };
    const lazyState = {
        monthsCache: {
            '2026-08': [
                { id: 'p-m1-1', month: '2026-08', title: 'P1', published: '2026-08-10', has_abstract: true },
                { id: 'p-m1-missing', month: '2026-08', title: 'P2', published: '2026-08-09', has_abstract: false },
            ],
            '2026-07': [
                { id: 'p-m2-fail', month: '2026-07', title: 'P3', published: '2026-07-05', has_abstract: true },
            ],
        },
        monthsIndex: [
            { month: '2026-08', count: 2, abs_bytes: 512 },
            { month: '2026-07', count: 1, abs_bytes: 512 },
        ],
        allPapersData: [],
        filteredPapers: [],
        loadedCount: 0,
        initialBatchSize: 3,
        subsequentBatchSize: 2,
        abstractsExpanded: true,
        currentMonth: 'all',
        extraFilters: {},
        selectedPaperIds: new Set(),
        favorites: new Set(),
        readPapers: new Set(),
    };
    lazyState.allPapersData = [...lazyState.monthsCache['2026-08'], ...lazyState.monthsCache['2026-07']];
    lazyState.filteredPapers = [...lazyState.allPapersData];
    const lazyCtx = vm.createContext({
        state: lazyState,
        dom: { papersContainer: lazyDomContainer, resultsCount: { textContent: '' } },
        window: { location: { href: 'https://example.org', origin: 'https://example.org', pathname: '/', search: '', hash: '' }, LITE_MONTHS_ENABLED: true, DATA_VERSION: 'v1' },
        navigator: {},
        document: {
            querySelectorAll: sel => sel === 'p[data-lazy-abstract]' ? lazyElements.get('all').filter(p => p.hasAttribute('data-lazy-abstract')) : [],
            querySelector: () => null,
            getElementById: id => id === 'papers-container' ? lazyDomContainer : null,
            addEventListener() {},
            createElement: () => ({ _children: [], appendChild(c) { this._children.push(c); }, set innerHTML(_) {}, get firstElementChild() { return { nodeType: 1 }; } }),
            createDocumentFragment: () => ({ _children: [], appendChild(c) { this._children.push(c); } }),
        },
        URL,
        AbortController,
        Promise,
        setTimeout,
        clearTimeout,
        renderMathInNode() {},
        renderMathInCards() {},
        updateTodayCount() {},
        updateMonthCard() {},
        updateRadarCard() {},
        updateQualityCard() {},
        renderExtraFilters() {},
        updateSummaryActionStates() {},
        syncMonthControls() {},
        getLatestSeenDate: () => '2026-08-10',
        getMinSeenDate: () => '2026-07-01',
        fetch: async url => {
            const u = String(url);
            lazyFetchCounts[u] = (lazyFetchCounts[u] || 0) + 1;
            if (u.includes('data/abs/2026-08.json')) {
                return { ok: true, status: 200, json: async () => ({ 'p-m1-1': 'Loaded abstract for P1' }) };
            }
            if (u.includes('data/abs/2026-07.json')) {
                if (lazyFailuresLeft-- > 0) {
                    throw new Error('network error');
                }
                return { ok: true, status: 200, json: async () => ({ 'p-m2-fail': 'Recovered abstract after retry' }) };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        },
        debugLog() {},
    });
    load('utils.js', lazyCtx);
    load('paper-card.js', lazyCtx);
    load('filters.js', lazyCtx);
    load('data-loader.js', lazyCtx);
    lazyCtx.loadMonthsIndex = () => {}; // Keep this card fixture independent of boot.
    load('main.js', lazyCtx);

    lazyCtx.loadMorePapers();
    await new Promise(resolve => setTimeout(resolve, 2700));
    assert.equal(lazyP1.innerHTML, 'Loaded abstract for P1');
    assert.equal(lazyP1.hasAttribute('data-lazy-abstract'), false);
    // Missing key in absMap must resolve to unavailable hint instead of staying stuck
    assert.match(lazyP2.textContent, /未开放/);
    assert.equal(lazyP2.hasAttribute('data-lazy-abstract'), false);
    // Failed month shows retry button and stays recoverable
    assert.match(lazyP3.innerHTML, /data-retry-abstract-month="2026-07"/);
    assert.equal(lazyP3.hasAttribute('data-lazy-abstract'), true);
    assert.equal(lazyCtx.hasMonthAbstractFailed('2026-07'), true);

    // Cached month DOM hydration must update newly inserted lazy node without extra fetch
    const lazyP1Late = makeLazyP('p-m1-1', '2026-08');
    lazyElements.get('all').push(lazyP1Late);
    const prevAugCount = lazyFetchCounts['data/abs/2026-08.json?v=v1'] || 0;
    await lazyCtx.ensureMonthAbstracts('2026-08');
    assert.equal(lazyP1Late.innerHTML, 'Loaded abstract for P1');
    assert.equal(lazyP1Late.hasAttribute('data-lazy-abstract'), false);
    assert.equal(lazyFetchCounts['data/abs/2026-08.json?v=v1'] || 0, prevAugCount);

    // Clicking inline retry button recovers failed month DOM
    assert.ok(typeof papersContainerClickHandler === 'function');
    papersContainerClickHandler({
        preventDefault() {},
        target: {
            closest(sel) {
                if (sel === '[data-retry-abstract-month]') {
                    return { getAttribute: attr => (attr === 'data-retry-abstract-month' ? '2026-07' : null) };
                }
                return null;
            },
        },
    });
    await new Promise(resolve => setTimeout(resolve, 100));
    assert.equal(lazyP3.innerHTML, 'Recovered abstract after retry');
    assert.equal(lazyP3.hasAttribute('data-lazy-abstract'), false);
    assert.equal(lazyCtx.hasMonthAbstractFailed('2026-07'), false);

    // Bundle loader test: small months use 1 lite-bundle + 1 abs-bundle request, and fallback to per-month on 500
    const bundleFetchUrls = [];
    let failBundles = false;
    const bundleState = {
        monthsIndex: [
            { month: '2020-03', count: 1, abs_bytes: 120 },
            { month: '2020-02', count: 1, abs_bytes: 120 },
            { month: '2020-01', count: 1, abs_bytes: 120 },
        ],
        monthsCache: {},
        allPapersData: [],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(),
        favorites: new Set(),
        readPapers: new Set(),
        searchTerm: 'turbulence',
    };
    const bundleCtx = vm.createContext({
        state: bundleState,
        dom: { resultsCount: { textContent: '', innerHTML: '' } },
        window: {
            location: { href: 'https://example.org', hash: '' },
            LITE_MONTHS_ENABLED: true,
            DATA_VERSION: 'v1',
            SMALL_MONTHS_BUNDLE: { months: ['2020-03', '2020-02', '2020-01'], lite_hash: 'lb1', abs_hash: 'ab1' },
            MONTHS_INDEX: bundleState.monthsIndex,
        },
        navigator: {},
        document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener() {} },
        URL,
        URLSearchParams,
        AbortController,
        Promise,
        setTimeout,
        clearTimeout,
        filterAndSortPapers() {
            const q = (bundleState.searchTerm || '').toLowerCase();
            bundleState.filteredPapers = Object.values(bundleState.monthsCache).flat().filter(p =>
                (p.title || '').toLowerCase().includes(q) || (p.abstract || '').toLowerCase().includes(q)
            );
        },
        syncMonthControls() {},
        updateTodayCount() {},
        updateMonthCard() {},
        getLatestSeenDate: () => '2020-03-01',
        getMinSeenDate: () => '2020-01-01',
        fetch: async url => {
            const u = String(url);
            bundleFetchUrls.push(u);
            if (u.includes('data/lite-bundle.json')) {
                if (failBundles) return { ok: false, status: 500, json: async () => ({}) };
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        '2020-03': [{ id: 'b3', month: '2020-03', title: 'Flow 3', published: '2020-03-01', has_abstract: true }],
                        '2020-02': [{ id: 'b2', month: '2020-02', title: 'Flow 2', published: '2020-02-01', has_abstract: true }],
                        '2020-01': [{ id: 'b1', month: '2020-01', title: 'Flow 1', published: '2020-01-01', has_abstract: true }],
                    }),
                };
            }
            if (u.includes('data/abs-bundle.json')) {
                if (failBundles) return { ok: false, status: 500, json: async () => ({}) };
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        '2020-03': { b3: 'Turbulence bundle match 3' },
                        '2020-02': { b2: 'Laminar flow 2' },
                        '2020-01': { b1: 'Turbulence bundle match 1' },
                    }),
                };
            }
            if (u.includes('data/lite/')) {
                const m = /data\/lite\/([^.?]+)/.exec(u)[1];
                return { ok: true, status: 200, json: async () => [{ id: `f-${m}`, month: m, title: `Fallback ${m}`, published: `${m}-01`, has_abstract: true }] };
            }
            if (u.includes('data/abs/')) {
                const m = /data\/abs\/([^.?]+)/.exec(u)[1];
                return { ok: true, status: 200, json: async () => ({ [`f-${m}`]: 'Turbulence fallback match' }) };
            }
            return { ok: true, status: 200, json: async () => ({}) };
        },
        debugLog() {},
    });
    load('utils.js', bundleCtx);
    load('data-loader.js', bundleCtx);

    bundleCtx.resetAbstractLoaderState();
    await bundleCtx.loadMonthData('all');
    assert.equal(bundleFetchUrls.filter(u => u.includes('data/lite-bundle.json?v=lb1')).length, 1);
    assert.equal(bundleFetchUrls.filter(u => u.includes('data/lite/')).length, 0);
    assert.equal(Object.keys(bundleState.monthsCache).length, 3);

    await bundleCtx.ensureLoadedAbstractsForSearch('turbulence');
    assert.equal(bundleFetchUrls.filter(u => u.includes('data/abs-bundle.json?v=ab1')).length, 1);
    assert.equal(bundleFetchUrls.filter(u => u.includes('data/abs/')).length, 0);
    assert.equal(bundleState.filteredPapers.length, 2);

    // A 200 bundle can have an empty or misplaced month. Recover only that month.
    const fetchBundle = bundleCtx.fetch;
    bundleCtx.fetch = async url => {
        const response = await fetchBundle(url);
        if (!String(url).includes('lite-bundle.json')) return response;
        const bundle = await response.json();
        bundle['2020-01'] = [];
        return { ok: true, json: async () => bundle };
    };
    bundleFetchUrls.length = 0;
    bundleState.monthsCache = {};
    bundleState.selectedPaperIds.add('f-2020-01');
    bundleCtx.resetAbstractLoaderState();
    await bundleCtx.loadMonthData('all');
    assert.deepEqual(bundleFetchUrls.filter(u => u.includes('/lite/')).map(u => u.split('?')[0]), ['data/lite/2020-01.json']);
    assert.equal(bundleState.selectedPaperIds.has('f-2020-01'), true);
    assert.equal(bundleState.allPapersData.length, 3);
    bundleCtx.fetch = fetchBundle;

    // Bundle failure falls back cleanly to per-month fetches
    bundleFetchUrls.length = 0;
    failBundles = true;
    bundleState.monthsCache = {};
    bundleCtx.resetAbstractLoaderState();
    await bundleCtx.loadMonthData('all');
    assert.equal(bundleFetchUrls.filter(u => u.includes('data/lite/')).length, 3);
    await bundleCtx.ensureLoadedAbstractsForSearch('turbulence');
    assert.equal(bundleFetchUrls.filter(u => u.includes('data/abs/')).length, 3);
    assert.equal(bundleState.filteredPapers.length, 3);

    // Concurrency cap & cancellation isolation test: 12 regular months + 3 small months (bundle included)
    const regMonths = Array.from({ length: 12 }, (_, i) => `2025-${String(12 - i).padStart(2, '0')}`);
    const smallBundleMonths = ['2020-03', '2020-02', '2020-01'];
    const capMonths = [...regMonths, ...smallBundleMonths];
    let inFlightNow = 0;
    let peakLiteInFlight = 0;
    let peakAbsInFlight = 0;
    let mode = 'lite';
    let abortableAbsHold = null;
    const capState = {
        monthsIndex: capMonths.map(m => ({ month: m, count: 1, abs_bytes: 120 })),
        monthsCache: {},
        allPapersData: [],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(),
        favorites: new Set(),
        readPapers: new Set(),
        searchTerm: 'pinn',
    };
    const capCtx = vm.createContext({
        state: capState,
        dom: { resultsCount: { textContent: '', innerHTML: '' } },
        window: {
            location: { href: 'https://example.org', hash: '' },
            LITE_MONTHS_ENABLED: true,
            DATA_VERSION: 'v1',
            SMALL_MONTHS_BUNDLE: { months: smallBundleMonths, lite_hash: 'clb', abs_hash: 'cab' },
            MONTHS_INDEX: capState.monthsIndex,
        },
        navigator: {},
        document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener() {} },
        URL,
        URLSearchParams,
        AbortController,
        Promise,
        setTimeout,
        clearTimeout,
        filterAndSortPapers() {
            capState.filteredPapers = Object.values(capState.monthsCache).flat();
        },
        syncMonthControls() {},
        updateTodayCount() {},
        updateMonthCard() {},
        getLatestSeenDate: () => '2025-12-01',
        getMinSeenDate: () => '2020-01-01',
        fetch: async (url, opts = {}) => {
            inFlightNow++;
            if (mode === 'lite') peakLiteInFlight = Math.max(peakLiteInFlight, inFlightNow);
            if (mode === 'abs') peakAbsInFlight = Math.max(peakAbsInFlight, inFlightNow);
            try {
                const u = String(url);
                if (u.includes('data/abs/2025-12.json') && opts.signal) {
                    // Hold so we can test search cancellation vs independent card click
                    await new Promise((resolve, reject) => {
                        const t = setTimeout(resolve, 60);
                        opts.signal.addEventListener('abort', () => {
                            clearTimeout(t);
                            reject(new Error('Aborted'));
                        }, { once: true });
                    });
                } else {
                    await new Promise(resolve => setTimeout(resolve, 12));
                }
                if (u.includes('data/lite-bundle.json')) {
                    const obj = {};
                    smallBundleMonths.forEach(m => { obj[m] = [{ id: `c-${m}`, month: m, title: 'PINN', published: `${m}-01`, has_abstract: true }]; });
                    return { ok: true, status: 200, json: async () => obj };
                }
                if (u.includes('data/abs-bundle.json')) {
                    const obj = {};
                    smallBundleMonths.forEach(m => { obj[m] = { [`c-${m}`]: 'PINN abstract' }; });
                    return { ok: true, status: 200, json: async () => obj };
                }
                if (u.includes('data/lite/')) {
                    const m = /data\/lite\/([^.?]+)/.exec(u)[1];
                    return { ok: true, status: 200, json: async () => [{ id: `c-${m}`, month: m, title: 'PINN', published: `${m}-01`, has_abstract: true }] };
                }
                if (u.includes('data/abs/')) {
                    const m = /data\/abs\/([^.?]+)/.exec(u)[1];
                    return { ok: true, status: 200, json: async () => ({ [`c-${m}`]: 'PINN abstract' }) };
                }
                return { ok: true, status: 200, json: async () => ({}) };
            } finally {
                inFlightNow--;
            }
        },
        debugLog() {},
    });
    load('utils.js', capCtx);
    load('data-loader.js', capCtx);
    capCtx.resetAbstractLoaderState();
    await capCtx.loadMonthData('all');
    assert.ok(peakLiteInFlight >= 2 && peakLiteInFlight <= 5, `Expected lite peak in-flight <= 5, got ${peakLiteInFlight}`);
    mode = 'abs';
    await capCtx.ensureLoadedAbstractsForSearch('pinn');
    assert.ok(peakAbsInFlight >= 2 && peakAbsInFlight <= 4, `Expected abs peak in-flight <= 4, got ${peakAbsInFlight}`);

    // Cancelling abstract search must not break an independent card ensureMonthAbstracts(month) call
    capCtx.resetAbstractLoaderState();
    capState.monthsCache['2025-12'] = [{ id: 'c-2025-12', month: '2025-12', title: 'PINN', published: '2025-12-01', has_abstract: true }];
    const searchPromise = capCtx.ensureLoadedAbstractsForSearch('pinn');
    const cardPromise = capCtx.ensureMonthAbstracts('2025-12');
    capCtx.cancelAbstractSearch();
    await searchPromise.catch(() => {});
    const cardResult = await cardPromise;
    assert.equal(cardResult, true);
    assert.equal(capState.monthsCache['2025-12'][0].abstract, 'PINN abstract');
    assert.equal(capCtx.hasMonthAbstractFailed('2025-12'), false);

    // abs-head fast path, partial DOM hydration, full fallback, polite preload yielding, and persistent Cache API
    assert.match(
        app.createPaperHTML({ id: 'head-1', month: '2026-11', title: 'Head Paper', published: '2026-11-28', has_abstract: true, abs_head: 1 }),
        /data-lazy-abstract="head-1"[^>]*data-abs-head="1"/
    );
    const cacheStore = new Map();
    const fakeCaches = {
        async open() {
            return {
                async match(reqUrl) {
                    const text = cacheStore.get(String(reqUrl));
                    if (!text) return null;
                    return { ok: true, async json() { return JSON.parse(text); } };
                },
                async put(reqUrl, resp) {
                    const parsed = await resp.json();
                    cacheStore.set(String(reqUrl), JSON.stringify(parsed));
                },
                async keys() {
                    return Array.from(cacheStore.keys()).map(u => ({ url: u }));
                },
                async delete(req) {
                    cacheStore.delete(String(req?.url || req));
                },
            };
        },
    };
    const headRequests = [];
    let headFailuresLeft = 0;
    let startedLite;
    const liteReady = new Promise(resolve => { startedLite = resolve; });
    let preloadAborted = false;
    const headNodeP = makeLazyP('nov-head-1', '2026-11');
    headNodeP.setAttribute('data-abs-head', '1');
    const tailNodeP = makeLazyP('nov-tail-1', '2026-11');
    tailNodeP.closest = sel => sel === 'details' ? { open: false } : null;
    const headNodes = [headNodeP, tailNodeP];
    const headState = {
        defaultMonth: '2026-12',
        currentMonth: '2026-12',
        monthExplicit: false,
        dataLoadStatus: 'ready',
        monthsIndex: [
            { month: '2026-12', count: 2, lite_hash: 'dl12', abs_hash: 'da12', abs_head_hash: 'dh12', abs_bytes: 1000 },
            { month: '2026-11', count: 2, lite_hash: 'nl11', abs_hash: 'na11', abs_head_hash: 'nh11', abs_bytes: 2000 },
            { month: '2026-10', count: 2, lite_hash: 'ol10', abs_hash: 'oa10', abs_head_hash: 'oh10', abs_bytes: 2000 },
            { month: '2026-09', count: 2, lite_hash: 'sl09', abs_hash: 'sa09', abs_head_hash: 'sh09', abs_bytes: 2000 },
        ],
        monthsCache: {
            '2026-12': [{ id: 'dec-h1', month: '2026-12', title: 'Dec 1', published: '2026-12-01', has_abstract: true, abs_head: 1 }],
            '2026-11': [
                { id: 'nov-head-1', month: '2026-11', title: 'Nov Head', published: '2026-11-28', has_abstract: true, abs_head: 1 },
                { id: 'nov-tail-1', month: '2026-11', title: 'Nov Tail', published: '2026-11-01', has_abstract: true },
            ],
        },
        allPapersData: [],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(),
        favorites: new Set(),
        readPapers: new Set(),
    };
    const makeJsonResp = (obj) => {
        const payload = JSON.stringify(obj);
        return {
            ok: true,
            status: 200,
            async json() { return JSON.parse(payload); },
            clone() { return makeJsonResp(obj); },
        };
    };
    const headCtx = vm.createContext({
        state: headState,
        dom: { resultsCount: { textContent: '' } },
        window: {
            location: { href: 'https://example.org/DailyPaper/', hash: '' },
            LITE_MONTHS_ENABLED: true,
            DATA_VERSION: 'v1',
            FRONTIER_VERSION: 'fv1',
            MONTHS_INDEX: headState.monthsIndex,
        },
        navigator: {},
        caches: fakeCaches,
        document: {
            querySelectorAll: sel => sel === 'p[data-lazy-abstract]' ? headNodes.filter(p => p.hasAttribute('data-lazy-abstract')) : [],
            querySelector: sel => sel.includes('data-abs-head="1"') ? (headNodeP.hasAttribute('data-lazy-abstract') ? headNodeP : null) : null,
            getElementById: () => null,
            addEventListener() {},
        },
        URL,
        URLSearchParams,
        AbortController,
        Promise,
        setTimeout,
        clearTimeout,
        localToday: () => '2026-12-11',
        filterAndSortPapers() {},
        syncMonthControls() {},
        updateTodayCount() {},
        updateMonthCard() {},
        renderMathInNode() {},
        getLatestSeenDate: () => '2026-12-11',
        getMinSeenDate: () => '2026-01-01',
        fetch: async (url, opts = {}) => {
            const u = String(url);
            headRequests.push({ url: u, priority: opts.priority || '' });
            if (u.includes('data/lite/2026-11.json') && opts.signal && opts.priority === 'low') {
                startedLite();
                await new Promise((resolve, reject) => {
                    const t = setTimeout(() => {
                        resolve(makeJsonResp([{ id: 'l-2026-11', month: '2026-11', title: 'Paper 2026-11', published: '2026-11-01', has_abstract: true }]));
                    }, 300);
                    opts.signal.addEventListener('abort', () => {
                        clearTimeout(t);
                        preloadAborted = true;
                        reject(new Error('Aborted'));
                    }, { once: true });
                });
            }
            if (u.includes('data/abs-head/2026-11.json')) {
                if (headFailuresLeft-- > 0) {
                    return { ok: false, status: 500, async json() { return {}; } };
                }
                return makeJsonResp({ 'nov-head-1': 'Fast head abstract for Nov' });
            }
            if (u.includes('data/abs-head/2026-12.json')) {
                return makeJsonResp({ 'dec-h1': 'Fast head abstract for Dec' });
            }
            if (u.includes('data/abs/2026-11.json')) {
                return makeJsonResp({ 'nov-head-1': 'Fast head abstract for Nov', 'nov-tail-1': 'Full tail abstract for Nov' });
            }
            if (u.includes('data/frontier.json')) {
                return makeJsonResp([]);
            }
            if (u.includes('data/lite/')) {
                const m = /data\/lite\/([^.?]+)/.exec(u)[1];
                return makeJsonResp([1, 2].map(n => ({ id: `l-${m}-${n}`, month: m, title: `Paper ${m}`, published: `${m}-01`, has_abstract: true })));
            }
            return makeJsonResp({});
        },
        debugLog() {},
    });
    load('utils.js', headCtx);
    load('data-loader.js', headCtx);
    headCtx.resetAbstractLoaderState();

    // 1) preferHead=true only fetches abs-head (~26KB) and leaves non-head lazy node intact (NOT "unreliable/unavailable")
    await headCtx.ensureMonthAbstracts('2026-11', undefined, { preferHead: true });
    assert.ok(headRequests.some(r => r.url.includes('data/abs-head/2026-11.json?v=nh11') && r.priority === 'high'));
    assert.equal(headRequests.some(r => r.url.includes('data/abs/2026-11.json')), false);
    assert.equal(headNodeP.innerHTML, 'Fast head abstract for Nov');
    assert.equal(headNodeP.hasAttribute('data-lazy-abstract'), false);
    assert.equal(tailNodeP.hasAttribute('data-lazy-abstract'), true);
    assert.equal(tailNodeP.innerHTML, '正在加载摘要全文…');

    // 2) Clicking a non-head card (preferHead=false) loads full abs/2026-11.json and resolves tail card
    await headCtx.ensureMonthAbstracts('2026-11', undefined, { preferHead: false });
    assert.equal(headRequests.filter(r => r.url.includes('data/abs/2026-11.json?v=na11')).length, 1);
    assert.equal(tailNodeP.innerHTML, 'Full tail abstract for Nov');
    assert.equal(tailNodeP.hasAttribute('data-lazy-abstract'), false);

    // 3) Persistent Cache API hits 0-network on matching ?v=, keeps canonical URL entry, and cleans stale ?v= on version bump
    const beforeCacheHits = headRequests.length;
    headState.monthsCache['2026-11'].forEach(p => { delete p.abstract; });
    headCtx.resetAbstractLoaderState();
    await headCtx.ensureMonthAbstracts('2026-11', undefined, { preferHead: false });
    assert.equal(headRequests.length, beforeCacheHits); // 0 new network calls!
    assert.equal(cacheStore.has('https://example.org/DailyPaper/data/abs/2026-11.json?v=na11'), true);
    assert.equal(
        Array.from(cacheStore.keys()).filter(u => u.includes('/data/abs/2026-11.json')).length,
        1
    );
    headState.monthsIndex[1].abs_hash = 'na11_v2';
    headState.monthsCache['2026-11'].forEach(p => { delete p.abstract; });
    headCtx.resetAbstractLoaderState();
    await headCtx.ensureMonthAbstracts('2026-11', undefined, { preferHead: false });
    assert.equal(headRequests.length, beforeCacheHits + 1);
    await new Promise(resolve => setImmediate(resolve)); // cache.put and version cleanup run in the background.
    assert.equal(cacheStore.has('https://example.org/DailyPaper/data/abs/2026-11.json?v=na11'), false);
    assert.equal(cacheStore.has('https://example.org/DailyPaper/data/abs/2026-11.json?v=na11_v2'), true);

    // 4) abs-head 500 seamlessly falls back to full data/abs/2026-11.json without showing error
    headCtx.resetAbstractLoaderState();
    headFailuresLeft = 3;
    headState.monthsCache['2026-11'].forEach(p => { delete p.abstract; });
    const fbNode = makeLazyP('nov-head-1', '2026-11');
    fbNode.setAttribute('data-abs-head', '1');
    headNodes.push(fbNode);
    await headCtx.ensureMonthAbstracts('2026-11', undefined, { preferHead: true, bypassCache: true });
    assert.equal(fbNode.innerHTML, 'Fast head abstract for Nov');
    assert.equal(fbNode.hasAttribute('data-lazy-abstract'), false);

    // 5) Polite preload never bursts 12 months: only frontier + default head + immediate prev month (no 2026-10 / 2026-09)
    headRequests.length = 0;
    headCtx.resetAbstractLoaderState();
    headState.frontierCache = null;
    headCtx.startRecentYearPreload();
    await new Promise(resolve => setTimeout(resolve, 3600));
    const preloadedUrls = headRequests.map(r => r.url);
    assert.ok(preloadedUrls.some(u => u.includes('data/frontier.json')));
    assert.ok(preloadedUrls.some(u => u.includes('data/abs-head/2026-12.json')));
    assert.equal(preloadedUrls.some(u => u.includes('2026-10') || u.includes('2026-09')), false);

    // 6) Foreground loadMonthData('2026-09') immediately aborts in-flight low-priority 2026-11 preload
    delete headState.monthsCache['2026-11'];
    cacheStore.clear();
    preloadAborted = false;
    headCtx.resetAbstractLoaderState();
    headState.frontierCache = [];
    headState.recentYearPreloading = false;
    const plPromise = headCtx.startRecentYearPreload();
    await liteReady;
    await headCtx.loadMonthData('2026-09');
    await plPromise.catch(() => {});
    assert.equal(preloadAborted, true);

    // 7) 612cde8 P2: Foreground loadFrontierData during in-flight preload must NOT escalate to loadMonthData('all')
    let startedFrontier;
    const frontierReady = new Promise(resolve => { startedFrontier = resolve; });
    let frontierFetches = 0;
    let loadAllFallback = false;
    const frState = {
        defaultMonth: '2026-12',
        currentMonth: '2026-12',
        monthExplicit: false,
        dataLoadStatus: 'ready',
        monthsIndex: [
            { month: '2026-12', count: 1, lite_hash: 'fl12', abs_bytes: 0 },
            { month: '2026-11', count: 1, lite_hash: 'fl11', abs_bytes: 0 },
        ],
        monthsCache: { '2026-12': [{ id: 'dec-1', month: '2026-12', title: 'D1', published: '2026-12-01', tags: [] }] },
        allPapersData: [],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(['dec-1']),
        favorites: new Set(),
        readPapers: new Set(),
        currentStatus: 'all',
        currentPdf: 'all',
        currentLanguage: 'all',
        currentCategory: 'all',
    };
    const frCtx = vm.createContext({
        state: frState,
        dom: { resultsCount: { textContent: '' }, selectedCount: { textContent: '1' } },
        window: { location: { href: 'https://example.org/DailyPaper/', hash: '' }, LITE_MONTHS_ENABLED: true, DATA_VERSION: 'v1', FRONTIER_VERSION: 'fv1', MONTHS_INDEX: frState.monthsIndex },
        navigator: {},
        document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener() {} },
        URL, URLSearchParams, AbortController, Promise, setTimeout, clearTimeout,
        localToday: () => '2026-12-11',
        filterAndSortPapers() {
            frState.filteredPapers = frState.allPapersData;
            if (frState.loadedMonth === 'all' || frState.allPapersData.some(p => p.id === 'fallback-all')) loadAllFallback = true;
        },
        syncMonthControls() {}, updateTodayCount() {}, updateMonthCard() {},
        getLatestSeenDate: () => '2026-12-11', getMinSeenDate: () => '2026-01-01',
        fetch: async (url, opts = {}) => {
            const u = String(url);
            if (u.includes('data/frontier.json')) {
                frontierFetches++;
                startedFrontier();
                await new Promise((resolve, reject) => {
                    const t = setTimeout(resolve, 120);
                    opts.signal?.addEventListener?.('abort', () => { clearTimeout(t); reject(new Error('Aborted')); }, { once: true });
                });
                return makeJsonResp([{ id: 'fr-1', month: '2026-12', title: 'SITL Solver', published: '2026-12-01', tags: ['前沿算法 / 闭环与后验训练 (SITL)'] }]);
            }
            if (u.includes('data/lite/2026-11.json')) {
                if (opts.priority !== 'low') loadAllFallback = true;
                return makeJsonResp([{ id: 'fallback-all', month: '2026-11', title: 'All Fallback' }]);
            }
            return makeJsonResp([]);
        },
        debugLog() {},
    });
    load('utils.js', frCtx);
    load('data-loader.js', frCtx);
    frCtx.resetAbstractLoaderState();
    const bgPreload = frCtx.startRecentYearPreload();
    await frontierReady;
    await frCtx.loadFrontierData();
    await bgPreload.catch(() => {});
    assert.equal(loadAllFallback, false);
    assert.equal(frState.loadedMonth, 'frontier');
    assert.equal(frState.allPapersData.length, 1);
    assert.equal(frState.allPapersData[0].id, 'fr-1');
    assert.equal(frontierFetches, 1);

    // 8) 612cde8 P2: Temporary month load failure preserves state.selectedPaperIds
    let failDec = true;
    const selState = {
        defaultMonth: '2026-12',
        currentMonth: '2026-12',
        monthsIndex: [{ month: '2026-12', count: 1, lite_hash: 's12' }],
        monthsCache: {},
        allPapersData: [{ id: 'keep-me', month: '2026-12', title: 'Saved selection' }],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(['keep-me']),
        favorites: new Set(),
        readPapers: new Set(),
    };
    const selCtx = vm.createContext({
        state: selState,
        dom: { selectedCount: { textContent: '1' }, resultsCount: { textContent: '' } },
        window: { location: { href: 'https://example.org/DailyPaper/', hash: '' }, LITE_MONTHS_ENABLED: true, DATA_VERSION: 'v1', MONTHS_INDEX: selState.monthsIndex },
        navigator: {},
        document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener() {} },
        URL, URLSearchParams, AbortController, Promise, setTimeout, clearTimeout,
        localToday: () => '2026-12-11',
        filterAndSortPapers() {}, syncMonthControls() {}, updateTodayCount() {}, updateMonthCard() {},
        getLatestSeenDate: () => '2026-12-11', getMinSeenDate: () => '2026-01-01',
        fetch: async url => {
            if (String(url).includes('data/lite/2026-12.json')) {
                if (failDec) return { ok: false, status: 503, async json() { return []; } };
                return makeJsonResp([{ id: 'keep-me', month: '2026-12', title: 'Saved selection', published: '2026-12-01' }]);
            }
            return makeJsonResp([]);
        },
        debugLog() {},
    });
    load('utils.js', selCtx);
    load('data-loader.js', selCtx);
    selCtx.resetAbstractLoaderState();
    await selCtx.loadMonthData('2026-12');
    assert.equal(selState.dataLoadStatus, 'failed');
    assert.equal(selState.selectedPaperIds.has('keep-me'), true);
    failDec = false;
    await selCtx.loadMonthData('2026-12');
    assert.equal(selState.dataLoadStatus, 'ready');
    assert.equal(selState.selectedPaperIds.has('keep-me'), true);

    // A successful HTTP response must agree with the index before clearing selections.
    const dec = '2026-12';
    const full = [{ id: 'keep-me', month: dec }, { id: 'other', month: dec }];
    selState.monthsIndex[0].count = 2;
    selState.monthsCache = {};
    selCtx.setTimeout = (fn, ms) => setTimeout(fn, [600, 1800].includes(ms) ? 0 : ms);
    selCtx.window.__INITIAL_LITE_PREFETCH__ = {
        month: dec, url: selCtx.dataURL('data/lite/' + dec + '.json'),
        promise: Promise.resolve({ resp: makeJsonResp([]) }),
    };
    selCtx.fetch = async () => makeJsonResp(full.slice(1));
    await selCtx.loadMonthData(dec);
    assert.equal(selState.dataLoadStatus, 'failed');
    assert.deepEqual([...selState.failedMonths], [dec]);
    assert.equal(selState.selectedPaperIds.has('keep-me'), true);
    assert.equal(selState.monthsCache[dec], undefined);
    for (const badRows of [[full[0], full[0]], [full[0], {id:'other',month:'2026-11'}], [full[0], {}]]) {
        selCtx.fetch = async () => makeJsonResp(badRows);
        await assert.rejects(selCtx.preloadLiteMonth(dec));
        assert.equal(selState.monthsCache[dec], undefined);
    }
    selCtx.fetch = async () => makeJsonResp(full);
    await selCtx.loadMonthData(dec);
    assert.equal(selState.dataLoadStatus, 'ready');
    assert.equal(selState.selectedPaperIds.has('keep-me'), true);
    assert.equal(selState.monthsCache[dec].length, 2);
    selState.monthsIndex[0].count = 0;
    assert.equal(selCtx.isCompleteLiteMonth(dec, []), true);

    // 9) 612cde8 P3: Invalid array payload [] for abstract dict must mark failed & allow explicit retry
    let returnBadShape = true;
    let absShapeCalls = 0;
    const shapeP = makeLazyP('sh-1', '2026-11');
    const shapeState = {
        monthsIndex: [{ month: '2026-11', count: 1, abs_hash: 'sh11', abs_bytes: 200 }],
        monthsCache: { '2026-11': [{ id: 'sh-1', month: '2026-11', title: 'Bad Shape', published: '2026-11-01', has_abstract: true }] },
        allPapersData: [],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(),
        favorites: new Set(),
        readPapers: new Set(),
    };
    const shapeCtx = vm.createContext({
        state: shapeState,
        dom: {},
        window: { location: { href: 'https://example.org/DailyPaper/', hash: '' }, LITE_MONTHS_ENABLED: true, DATA_VERSION: 'v1', MONTHS_INDEX: shapeState.monthsIndex },
        navigator: {},
        document: {
            querySelectorAll: sel => sel === 'p[data-lazy-abstract]' ? (shapeP.hasAttribute('data-lazy-abstract') ? [shapeP] : []) : [],
            querySelector: () => null, getElementById: () => null, addEventListener() {},
        },
        URL, URLSearchParams, AbortController, Promise, setTimeout, clearTimeout,
        renderMathInNode() {},
        getLatestSeenDate: () => '2026-12-11', getMinSeenDate: () => '2026-01-01',
        fetch: async () => {
            absShapeCalls++;
            if (returnBadShape) return makeJsonResp([]);
            return makeJsonResp({ 'sh-1': 'Valid abstract after retry' });
        },
        debugLog() {},
    });
    load('utils.js', shapeCtx);
    load('data-loader.js', shapeCtx);
    shapeCtx.resetAbstractLoaderState();
    await shapeCtx.ensureMonthAbstracts('2026-11');
    assert.equal(shapeCtx.hasMonthAbstractFailed('2026-11'), true);
    assert.match(shapeP.innerHTML, /data-retry-abstract-month="2026-11"/);
    returnBadShape = false;
    await shapeCtx.ensureMonthAbstracts('2026-11', undefined, { bypassCache: true });
    assert.ok(absShapeCalls >= 4); // 3 failed attempts returning [] + 1 retry
    assert.equal(shapeCtx.hasMonthAbstractFailed('2026-11'), false);
    assert.equal(shapeP.innerHTML, 'Valid abstract after retry');

    // 10) Option A: consume __INITIAL_LITE_PREFETCH__ with 0 extra fetches & lazy-load data/id-aliases.json on #paper=
    const optFetchUrls = [];
    const optState = {
        monthsIndex: [
            { month: '2026-12', count: 1, lite_hash: 'ol12', abs_bytes: 0 },
            { month: '2026-05', count: 1, lite_hash: 'ol05', abs_bytes: 0 },
        ],
        monthsCache: {},
        allPapersData: [],
        filteredPapers: [],
        extraFilters: {},
        selectedPaperIds: new Set(),
        favorites: new Set(),
        readPapers: new Set(),
        currentStatus: 'all', currentPdf: 'all', currentLanguage: 'all', currentCategory: 'all', currentSort: 'date-desc',
    };
    const optWindow = {
        location: { href: 'https://example.org/DailyPaper/', hash: '' },
        LITE_MONTHS_ENABLED: true,
        DATA_VERSION: 'v1',
        ID_ALIASES: {},
        ID_ALIASES_VERSION: 'iah1',
        MONTHS_INDEX: optState.monthsIndex,
        __INITIAL_LITE_PREFETCH__: {
            month: '2026-12',
            url: 'data/lite/2026-12.json?v=ol12',
            promise: Promise.resolve(makeJsonResp([{ id: 'dec-pref', month: '2026-12', title: 'Prefetched Dec', published: '2026-12-10' }])),
        },
    };
    const optCtx = vm.createContext({
        state: optState,
        dom: { resultsCount: { textContent: '' } },
        window: optWindow,
        navigator: {},
        document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener() {} },
        URL, URLSearchParams, AbortController, Promise, setTimeout, clearTimeout,
        localToday: () => '2026-12-11',
        filterAndSortPapers() { optState.filteredPapers = optState.allPapersData; },
        syncMonthControls() {}, updateTodayCount() {}, updateMonthCard() {},
        getLatestSeenDate: () => '2026-12-11', getMinSeenDate: () => '2026-01-01',
        fetch: async url => {
            const u = String(url);
            optFetchUrls.push(u);
            if (u.includes('data/id-aliases.json?v=iah1')) {
                return makeJsonResp({ 'legacy-id-5': '2605.12345' });
            }
            if (u.includes('data/lite/2026-05.json')) {
                return makeJsonResp([{ id: '2605.12345', month: '2026-05', title: 'Resolved Alias Paper', published: '2026-05-01' }]);
            }
            return makeJsonResp([]);
        },
        debugLog() {},
    });
    load('utils.js', optCtx);
    load('data-loader.js', optCtx);
    optCtx.resetAbstractLoaderState();
    await optCtx.loadMonthsIndex();
    assert.equal(optFetchUrls.length, 0); // Consumed __INITIAL_LITE_PREFETCH__ and skipped id-aliases.json!
    assert.equal(optState.monthsCache['2026-12'][0].id, 'dec-pref');

    const writes = {};
    optCtx.localStorage = { setItem(key, value) { writes[key] = JSON.parse(value); } };
    optState.favorites = new Set(['legacy-id-5', '2605.12345', 'unknown']);
    optState.readPapers = new Set(['legacy-id-5']);
    optWindow.location.hash = '#month=2026-05&saved=1';
    await optCtx.applyLocationHashToState();
    assert.deepEqual([...optState.favorites].sort(), ['2605.12345', 'unknown']);
    assert.deepEqual(writes['dailypaper.favorites'].sort(), ['2605.12345', 'unknown']);
    assert.deepEqual(writes['dailypaper.read'], ['2605.12345']);

    optWindow.location.hash = '#paper=legacy-id-5';
    await optCtx.applyLocationHashToState();
    assert.ok(optFetchUrls.some(u => u.includes('data/id-aliases.json?v=iah1')));
    assert.equal(optState.currentMonth, '2026-05');
    assert.equal(optWindow.ID_ALIASES['legacy-id-5'], '2605.12345');

    // A slow alias lookup for an older hash must not undo the latest month.
    optCtx.resetAbstractLoaderState();
    optState.favorites.clear();
    optState.readPapers.clear();
    let resolveAlias;
    optCtx.fetch = () => new Promise(resolve => { resolveAlias = resolve; });
    optWindow.location.hash = '#month=2026-05&paper=legacy-id-5';
    const staleNav = optCtx.applyLocationHashToState();
    while (!resolveAlias) await new Promise(resolve => setTimeout(resolve, 1));
    optWindow.location.hash = '#month=2026-12';
    await optCtx.applyLocationHashToState();
    resolveAlias(makeJsonResp({ 'legacy-id-5': '2605.12345' }));
    await staleNav;
    assert.equal(optState.currentMonth, '2026-12');
    assert.equal(optState.loadedMonth, '2026-12');
    assert.equal(optState.suppressHashChange, false);

    // 11) f9a2db1 P2: Fast __INITIAL_LITE_PREFETCH__ succeeds without fallback; hanging header/body times out, calls abort(), and falls back to fetchJSON
    for (const mode of ['fast-hit', 'header-hang', 'body-hang']) {
        let abortCalls = 0;
        let fallbackCalled = false;
        const hangState = {
            defaultMonth: '2026-12',
            currentMonth: '2026-12',
            monthsIndex: [{ month: '2026-12', count: 1, lite_hash: 'hg12', abs_bytes: 0 }],
            monthsCache: {},
            allPapersData: [],
            filteredPapers: [],
            extraFilters: {},
            selectedPaperIds: new Set(),
            favorites: new Set(),
            readPapers: new Set(),
        };
        const hangPrefetch = mode === 'fast-hit'
            ? {
                month: '2026-12',
                url: 'data/lite/2026-12.json?v=hg12',
                abort() { abortCalls++; },
                promise: new Promise(resolve => setTimeout(() => resolve({
                    resp: makeJsonResp([{ id: 'ok-fast-hit', month: '2026-12', title: 'Fast Prefetch OK', published: '2026-12-11' }]),
                    fromCache: false,
                }), 5)),
            }
            : mode === 'header-hang'
                ? {
                    month: '2026-12',
                    url: 'data/lite/2026-12.json?v=hg12',
                    abort() { abortCalls++; },
                    promise: new Promise(() => {}),
                }
                : {
                    month: '2026-12',
                    url: 'data/lite/2026-12.json?v=hg12',
                    abort() { abortCalls++; },
                    promise: Promise.resolve({
                        resp: { ok: true, status: 200, clone() { return this; }, json: () => new Promise(() => {}) },
                        fromCache: false,
                    }),
                };
        const hangCtx = vm.createContext({
            state: hangState,
            dom: { resultsCount: { textContent: '' } },
            window: {
                location: { href: 'https://example.org/DailyPaper/', hash: '' },
                LITE_MONTHS_ENABLED: true,
                DATA_VERSION: 'v1',
                MONTHS_INDEX: hangState.monthsIndex,
                __PREFETCH_TIMEOUTS__: { headerMs: 25, bodyMs: 25 },
                __INITIAL_LITE_PREFETCH__: hangPrefetch,
            },
            navigator: {},
            document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener() {} },
            URL, URLSearchParams, AbortController, Promise, setTimeout, clearTimeout,
            localToday: () => '2026-12-11',
            filterAndSortPapers() { hangState.filteredPapers = hangState.allPapersData; },
            syncMonthControls() {}, updateTodayCount() {}, updateMonthCard() {},
            getLatestSeenDate: () => '2026-12-11', getMinSeenDate: () => '2026-01-01',
            fetch: async url => {
                if (String(url).includes('data/lite/2026-12.json')) {
                    fallbackCalled = true;
                    return makeJsonResp([{ id: `ok-${mode}`, month: '2026-12', title: 'Fallback OK', published: '2026-12-11' }]);
                }
                return makeJsonResp([]);
            },
            debugLog() {},
        });
        load('utils.js', hangCtx);
        load('data-loader.js', hangCtx);
        hangCtx.resetAbstractLoaderState();
        await hangCtx.loadMonthData('2026-12');
        if (mode === 'fast-hit') {
            assert.equal(abortCalls, 0, 'fast-hit should not abort prefetch');
            assert.equal(fallbackCalled, false, 'fast-hit should not fall back to fetchJSON');
        } else {
            assert.ok(abortCalls >= 1, `${mode} should call pref.abort()`);
            assert.equal(fallbackCalled, true, `${mode} should fall back to fetchJSON`);
        }
        assert.equal(hangState.dataLoadStatus, 'ready');
        assert.equal(hangState.monthsCache['2026-12'][0].id, `ok-${mode}`);
    }

    // Exercise the real bundle path, not just a direct call to ensureMonthAbstracts.
    for (const invalid of [[], {}, { unrelated: 'Valid text but wrong ID' }, { b1: ' ' }]) {
        const requests = [];
        bundleCtx.resetAbstractLoaderState();
        bundleState.currentMonth = 'all';
        bundleState.monthsCache = {
            '2020-01': [{ id: 'b1', month: '2020-01', has_abstract: true }],
            '2020-02': [{ id: 'b2', month: '2020-02', has_abstract: true }],
        };
        bundleCtx.fetch = async url => {
            requests.push(String(url).split('?')[0]);
            if (String(url).includes('abs-bundle')) {
                return makeJsonResp({ '2020-01': invalid, '2020-02': { b2: 'Valid Feb' } });
            }
            return makeJsonResp({ b1: 'Recovered per-month abstract' });
        };
        await bundleCtx.ensureLoadedAbstractsForSearch(bundleState.searchTerm);
        assert.deepEqual(requests, ['data/abs-bundle.json', 'data/abs/2020-01.json']);
        assert.equal(bundleState.monthsCache['2020-01'][0].abstract, 'Recovered per-month abstract');
        assert.equal(bundleState.monthsCache['2020-02'][0].abstract, 'Valid Feb');
        assert.equal(bundleState.lastAbstractSearchReport.failedCount, 0);
    }

    // 13) f9a2db1 P3: Corrupted Cache Storage entry [] is evicted on read and overwritten by explicit bypassCache retry
    {
        const cacheMap = new Map();
        const abs2610Url = 'https://example.org/DailyPaper/data/abs/2026-10.json?v=ab2610';
        cacheMap.set(abs2610Url, { ok: true, status: 200, clone() { return this; }, async json() { return []; } });
        let abs2610NetworkCalls = 0;
        const cacheP = makeLazyP('cs-1', '2026-10');
        const cacheState = {
            monthsIndex: [{ month: '2026-10', count: 1, abs_hash: 'ab2610', abs_bytes: 200 }],
            monthsCache: { '2026-10': [{ id: 'cs-1', month: '2026-10', title: 'Cache Evict', published: '2026-10-05', has_abstract: true }] },
            allPapersData: [],
            filteredPapers: [],
            extraFilters: {},
            selectedPaperIds: new Set(),
            favorites: new Set(),
            readPapers: new Set(),
        };
        const fakeCaches = {
            async open() {
                return {
                    async match(k) { return cacheMap.get(String(k)) || null; },
                    async put(k, resp) { cacheMap.set(String(k), resp); },
                    async delete(k) { cacheMap.delete(String(k?.url || k)); },
                    async keys() { return Array.from(cacheMap.keys()).map(u => ({ url: u })); },
                };
            },
        };
        const cacheCtx = vm.createContext({
            state: cacheState,
            dom: {},
            caches: fakeCaches,
            window: { location: { href: 'https://example.org/DailyPaper/', hash: '' }, LITE_MONTHS_ENABLED: true, DATA_VERSION: 'v1', MONTHS_INDEX: cacheState.monthsIndex },
            navigator: {},
            document: {
                querySelectorAll: sel => sel === 'p[data-lazy-abstract]' ? (cacheP.hasAttribute('data-lazy-abstract') ? [cacheP] : []) : [],
                querySelector: () => null, getElementById: () => null, addEventListener() {},
            },
            URL, URLSearchParams, AbortController, Promise, setTimeout, clearTimeout,
            renderMathInNode() {},
            getLatestSeenDate: () => '2026-12-11', getMinSeenDate: () => '2026-01-01',
            fetch: async () => {
                abs2610NetworkCalls++;
                return makeJsonResp({ 'cs-1': 'Fresh cached abstract' });
            },
            debugLog() {},
        });
        load('utils.js', cacheCtx);
        load('data-loader.js', cacheCtx);
        cacheCtx.resetAbstractLoaderState();
        await cacheCtx.ensureMonthAbstracts('2026-10');
        assert.equal(abs2610NetworkCalls, 1);
        assert.equal(cacheP.innerHTML, 'Fresh cached abstract');
        cacheMap.set(abs2610Url, { ok: true, status: 200, clone() { return this; }, async json() { return []; } });
        await cacheCtx.writePersistentDataCache('data/abs/2026-10.json?v=ab2610', makeJsonResp({ 'cs-1': 'Overwritten valid abstract' }));
        const cachedAfterWrite = await cacheCtx.readPersistentDataCache('data/abs/2026-10.json?v=ab2610', true);
        assert.deepEqual(cachedAfterWrite, { 'cs-1': 'Overwritten valid abstract' });
        cacheMap.set(abs2610Url, makeJsonResp({}));
        cacheCtx.resetAbstractLoaderState();
        delete cacheState.monthsCache['2026-10'][0].abstract;
        await cacheCtx.ensureMonthAbstracts('2026-10');
        assert.equal(abs2610NetworkCalls, 2);
        assert.equal(cacheState.monthsCache['2026-10'][0].abstract, 'Fresh cached abstract');
        const hung = () => new Promise(() => {});
        for (const open of [hung, async () => ({ match: hung }),
            async () => ({ match: () => ({ json: hung }) }),
            async () => ({ match: () => makeJsonResp([]), delete: hung })]) {
            cacheCtx.caches = { open };
            const result = await Promise.race([
                cacheCtx.fetchJSON(abs2610Url, { allowObject: true }),
                new Promise(resolve => setTimeout(() => resolve(null), 1200)),
            ]);
            assert.equal(result?.['cs-1'], 'Fresh cached abstract');
        }
    }
}
// Node exits successfully with an unresolved promise if no timer or I/O remains.
const watchdog = setTimeout(() => {
    console.error('Browser interaction suite did not finish');
    process.exit(1);
}, 120000);
run().then(() => console.log('Browser interaction suite completed.'))
    .catch(error => { console.error(error); process.exitCode = 1; })
    .finally(() => clearTimeout(watchdog));
