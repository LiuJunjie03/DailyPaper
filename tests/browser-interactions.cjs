const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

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
    assert.match(app.makeBibTeX([{id:'1', title:'WENO & CFD', is_preprint:true, arxiv_id:'2401.00123'}]),
        /archivePrefix = \{arXiv\}/);
    assert.match(app.makeBibTeX([{id:'2', title:'X', publication_type:'conference', venue:'ICML'}]),
        /@inproceedings/);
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
    app.dom.dailyDatePicker = {value: ''};
    inputs.defaultMonth = '2026-12';
    inputs.currentMonth = '2026-07';
    inputs.currentDate = '';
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
    app.updateMonthCard();
    assert.equal(app.dom.monthlyPicker.value, '2026-10');
    inputs.currentMonth = '2026-unk';
    inputs.currentDate = '';
    assert.equal(app.activeCardMonth(), '2026-12');
    inputs.currentMonth = inputs.defaultMonth;
    // Stepping date prev -> next (and next -> prev) back to today restores default state
    let lastLoadedMonth = null;
    app.loadMonthData = m => { lastLoadedMonth = m; return Promise.resolve(); };
    inputs.defaultMonth = '2026-12';
    inputs.currentMonth = '2026-12';
    inputs.currentDate = '';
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
    console.log('Month card: calendar arithmetic, auto-return-to-default and Card 3/4 counts passed.');
    const location = {pathname: '/', search: '', hash: ''};
    filters.window = {location};
    filters.URLSearchParams = URLSearchParams;
    filters.history = {replaceState: (_, __, url) => { location.hash = url; }};
    Object.assign(inputs, {currentStatus:'all', currentPdf:'all', currentLanguage:'all',
        currentCategory:'all', currentSort:'date-desc', searchTerm:''});
    inputs.monthExplicit = false;
    filters.saveStateToURL();
    assert.equal(location.hash, '/');
    inputs.currentMonth = 'all';
    inputs.monthExplicit = true;
    filters.saveStateToURL();
    assert.equal(location.hash, '#month=all');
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
}
run().catch(error => {console.error(error); process.exitCode = 1;});
