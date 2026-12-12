const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Count cards without building a huge real DOM in the failure case.
function setup(rows, focus) {
    const state = {
        allPapersData: rows, filteredPapers: [], focusPaperId: focus, currentMonth: 'all', dataLoadStatus: 'ready',
        currentSort: 'date-desc', failedMonths: [], initialBatchSize: 20, subsequentBatchSize: 10,
        extraFilters: {}, loadedCount: 0, suppressHashChange: true,
    };
    const visible = [];
    const makeCard = p => ({ dataset: { paperId: p.id }, classList: { add() {} }, querySelector: () => null });
    const container = {
        querySelectorAll: selector => selector === '.paper-card' ? visible : [],
        querySelector: selector => visible.find(el => selector.includes('"' + el.dataset.paperId + '"')),
        replaceChildren: () => { visible.length = 0; },
        getBoundingClientRect: () => ({ top: -50 }),
    };
    const app = vm.createContext({
        state, dom: { papersContainer: container }, document: { getElementById() {} }, window: {},
        localToday: () => '2026-12-12', shiftIsoDay: x => x,
        computeSinglePassFacets: () => ({ filtered: rows.slice() }),
        sortTimestamp: p => p.rank || 0,
    });
    const source = fs.readFileSync(path.join(__dirname, '../scripts/templates/filters.js'), 'utf8');
    vm.runInContext(source.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), app);
    for (const fn of ['updateStatusButtonCounts', 'updateLanguageButtonCounts', 'updatePDFButtonCounts',
        'updateCategoryButtonCounts', 'updateTodayCount', 'updateMonthCard', 'updateRadarCard', 'updateQualityCard',
        'renderExtraFilters', 'updateSummaryActionStates', 'debugLog', 'updateLoadTrigger', 'renderEmptyResults']) {
        app[fn] = () => {};
    }
    app.searchWords = () => [];
    app.computeSinglePassFacets = () => ({ filtered: rows.slice() });
    app.loadMorePapers = () => {
        const end = Math.min(state.filteredPapers.length, state.loadedCount + (state.loadedCount ? 10 : 20));
        visible.push(...state.filteredPapers.slice(state.loadedCount, end).map(makeCard));
        state.loadedCount = end;
    };
    const render = () => app.filterAndSortPapers({ preserve: true });
    return {state, render, visible};
}

test('a link to an old paper does not mount every preceding card, and the result set stays intact', () => {
    const rows = Array.from({ length: 28910 }, (_, i) => ({ id: 'paper-' + i, rank: -i }));
    const target = rows.at(-1);
    const { state, render, visible } = setup(rows, target.id);
    render();
    assert.ok(visible.length <= 20, 'mounted card count: ' + visible.length);
    assert.equal(visible[state.focusedCardIndex].dataset.paperId, target.id);
    assert.equal(new Set(state.filteredPapers).size, rows.length);
    assert.deepEqual(state.filteredPapers.filter(p => p !== target), rows.slice(0, -1));
});

test('a shared arXiv reference never outranks an exact paper ID', () => {
    const rows = [{ id: '10.1016/example', arxiv_id: '2607.24248' }, { id: '2607.24248v1', arxiv_id: '2607.24248' }];
    const { state, render, visible } = setup(rows, rows[1].id);
    render();
    assert.equal(visible[state.focusedCardIndex].dataset.paperId, rows[1].id);
});

test('a partial download keeps the pending share target until month retry succeeds', () => {
    const rows = [{ id: 'other' }];
    const { state, render, visible } = setup(rows, 'wanted');
    state.failedMonths = ['2026-01'];
    render();
    assert.equal(state.focusPaperId, 'wanted');
    state.failedMonths = [];
    rows.push({ id: 'wanted' });
    render();
    assert.equal(visible[state.focusedCardIndex].dataset.paperId, 'wanted');
});
