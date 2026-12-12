const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function setup() {
    const month = '2026-11';
    const row = { month, id: 'one', has_abstract: true, title: 'general topic' };
    const state = {
        monthsIndex: [{ month, count: 1, abs_bytes: 80 }],
        monthsCache: { [month]: [row] }, currentMonth: 'all', loadedMonth: 'all',
        selectedPaperIds: new Set(), extraFilters: {}, failedMonths: [], currentCategory: 'all',
        filteredPapers: [], allPapersData: [row], dataLoadStatus: 'ready', searchTerm: 'convection',
        currentSort: 'date-desc', loadedCount: 0, suppressHashChange: true,
    };
    let markup = '';
    const resultsCount = {
        get innerHTML() { return markup; }, set innerHTML(v) { markup = v; },
        get textContent() { return markup.replace(/<[^>]*>/g, ''); }, set textContent(v) { markup = v; },
    };
    const requests = [];
    const app = vm.createContext({
        state, dom: { resultsCount }, window: { LITE_MONTHS_ENABLED: true }, AbortController,
        setTimeout: (fn, ms) => setTimeout(fn, ms < 2000 ? 0 : ms), clearTimeout,
        document: { getElementById: () => null, querySelectorAll: () => [] },
        fetch: async (url, opts) => {
            requests.push(opts.cache);
            return { ok: true, json: async () => app.fail ? [] : { one: 'convection' } };
        },
    });
    for (const file of ['utils.js', 'filters.js', 'data-loader.js']) {
        const text = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
        vm.runInContext(text.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), app);
    }
    for (const name of ['updateStatusButtonCounts', 'updateLanguageButtonCounts', 'updatePDFButtonCounts',
        'updateCategoryButtonCounts', 'updateTodayCount', 'updateMonthCard', 'updateRadarCard', 'updateQualityCard',
        'renderExtraFilters', 'updateSummaryActionStates', 'loadMorePapers', 'renderEmptyResults', 'debugLog']) {
        app[name] = () => {};
    }
    app.computeSinglePassFacets = () => ({ filtered: state.allPapersData.filter(p => p.abstract === state.searchTerm) });
    return { app, state, month, row, resultsCount, requests };
}

test('a failed full abstract search retains its retry control and only retries the missing data', async () => {
    const { app, state, resultsCount, requests } = setup();
    app.fail = true;
    await app.ensureLoadedAbstractsForSearch(state.searchTerm);
    assert.equal(state.lastAbstractSearchReport.failedCount, 1);
    assert.match(resultsCount.textContent, /失败/);
    assert.match(resultsCount.innerHTML, /data-search-abstracts/);
    app.fail = false;
    await app.ensureLoadedAbstractsForSearch(state.searchTerm);
    assert.equal(state.lastAbstractSearchReport.failedCount, 0);
    assert.equal(state.filteredPapers.length, 1);
    assert.equal(requests.length, 4);
    assert.equal(requests.at(-1), 'reload');
    assert.match(resultsCount.textContent, /已包含全部匹配/);
});

test('a failed lite month prevents a false complete result after abstract search or a rerender', async () => {
    const { app, state, resultsCount } = setup();
    state.failedMonths = ['2026-12'];
    await app.ensureLoadedAbstractsForSearch(state.searchTerm);
    assert.doesNotMatch(resultsCount.textContent, /已包含全部匹配/);
    app.filterAndSortPapers();
    assert.doesNotMatch(resultsCount.textContent, /已包含全部匹配/);
    assert.match(resultsCount.textContent, /不完整/);
});

test('a search active while switching months includes abstract-only matches, including cached lite rows', async () => {
    const { app, state, month, resultsCount } = setup();
    state.monthExplicit = true;
    state.currentMonth = month;
    await app.loadMonthData(month);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(state.filteredPapers.length, 1);
    assert.match(resultsCount.textContent, /匹配 1 篇/);
});

test('a single-month abstract failure can be retried even with no matching cards', async () => {
    const { app, state, month, resultsCount } = setup();
    state.currentMonth = month;
    state.monthExplicit = true;
    app.fail = true;
    await app.ensureLoadedAbstractsForSearch(state.searchTerm);
    assert.match(resultsCount.innerHTML, /data-search-abstracts/);
    app.fail = false;
    await app.ensureLoadedAbstractsForSearch(state.searchTerm);
    assert.equal(state.filteredPapers.length, 1);
    assert.doesNotMatch(resultsCount.innerHTML, /data-search-abstracts/);
});
