const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function dashboard(buildToday = '2026-12-12', today = '2026-12-13') {
    function card(dataset) {
        const parts = {
            '.summary-value': { dataset: {}, textContent: '8' },
            '.summary-label': {},
            '.summary-detail': { dataset: {}, textContent: '近 7 天 200 篇 | 本期新抓获 9 篇' },
            '.summary-compare': {},
            '.summary-spark > span': { style: {} },
        };
        return { dataset, querySelector: sel => parts[sel] };
    }
    const day = card({ buildToday, win7Count: '200', latestSeen: buildToday, latestSeenCount: '9' });
    const month = card({ buildToday, win30Count: '800' });
    const state = {
        currentMonth: today.slice(0, 7), currentDate: '', currentSeenDate: '',
        currentStatus: 'all', currentCategory: 'all', currentPdf: 'all', currentLanguage: 'all',
        dataLoadStatus: 'loading', failedMonths: [], extraFilters: {},
        monthsCache: {}, monthsIndex: [{ month: '2026-12', count: 2 }, { month: '2026-07', count: 1 }],
    };
    const recent = { textContent: JSON.stringify({ '2026-12-12': 8 }) };
    const ctx = vm.createContext({
        state, dom: { dailyDatePicker: { value: today } },
        document: {
            getElementById: id => id === 'recentPubCountsData' ? recent : null,
            querySelector: sel => sel.includes('"today"') ? day : month,
        },
    });
    for (const file of ['utils.js', 'dashboard.js']) {
        const src = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
        vm.runInContext(src.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), ctx);
    }
    ctx.localToday = () => today;
    return { ctx, state, day, month, recent };
}

test('a stale build cannot supply today or rolling totals after midnight', () => {
    const { ctx, state, day } = dashboard();
    const value = day.querySelector('.summary-value');
    const detail = day.querySelector('.summary-detail');
    ctx.updateTodayCount();
    assert.equal(value.textContent, '…');
    assert.doesNotMatch(detail.textContent, /200/);
    state.dataLoadStatus = 'ready';
    state.monthsCache['2026-12'] = [
        { id: 'old', published: '2026-12-06' },
        { id: 'new', published: '2026-12-13' },
    ];
    ctx.updateTodayCount();
    assert.equal(value.textContent, '1');
    assert.equal(detail.textContent, '近 7 天 1 篇 | 本期新抓获 9 篇');
});

test('a rolling window can combine the previous build and the newly loaded month', () => {
    const { ctx, state, day, recent } = dashboard('2026-12-31', '2027-01-01');
    recent.textContent = JSON.stringify({ '2026-12-25': 100, '2026-12-31': 2 });
    state.monthsIndex.push({ month: '2027-01', count: 1 });
    state.monthsCache['2027-01'] = [{ id: 'new', published: '2027-01-01' }];
    ctx.updateTodayCount();
    assert.match(day.querySelector('.summary-detail').textContent, /近 7 天 3 篇/);
    state.extraFilters.window = '7';
    ctx.updateTodayCount();
    assert.equal(day.querySelector('.summary-value').textContent, '3');
});

test('failed old months are unknown, while a confirmed zero in the 60-day range stays zero', () => {
    const { ctx, state, day } = dashboard();
    state.currentDate = '2026-07-17';
    state.failedMonths = ['2026-07'];
    state.dataLoadStatus = 'failed';
    ctx.updateTodayCount();
    assert.equal(day.querySelector('.summary-value').textContent, '—');
    state.monthsCache['2026-07'] = [{ id: 'old', published: '2026-07-17' }];
    state.failedMonths = [];
    state.dataLoadStatus = 'ready';
    ctx.updateTodayCount();
    assert.equal(day.querySelector('.summary-value').textContent, '1');
    state.currentDate = '2026-12-10';
    ctx.updateTodayCount();
    assert.equal(day.querySelector('.summary-value').textContent, '0');
});

test('failed rolling windows without a full fallback do not claim zero', () => {
    const { ctx, state, day, month } = dashboard();
    state.dataLoadStatus = 'failed';
    state.failedMonths = ['2026-12'];
    state.extraFilters.window = '7';
    ctx.updateTodayCount();
    assert.equal(day.querySelector('.summary-value').textContent, '—');
    state.extraFilters.window = '30';
    ctx.updateMonthCard();
    assert.equal(month.querySelector('.summary-value').textContent, '—');
});

test('publication and ingestion filters use real calendar days', () => {
    const { ctx } = dashboard();
    for (const date of ['0000-01-01', '2026-02-29', '2026-02-30', '2026-04-31', '2026-13-01']) {
        assert.equal(ctx.isCompleteDate(date), false, date);
        assert.equal(ctx.hasExactPublicationDay({ published: date }), false, date);
        assert.equal(ctx.isDailyIngestedPaper({ first_seen: '2026-03-01', published: date }), false, date);
    }
    assert.equal(ctx.isCompleteDate('2024-02-29'), true);
    assert.equal(ctx.isDailyIngestedPaper({ first_seen: '0000-01-01', published: '2026-01-01' }), false);
});

test('home month ignores future, invalid and empty buckets', () => {
    const { ctx } = dashboard();
    const index = [
        { month: '2026-12', count: 0 }, { month: '2027-01', count: 3 },
        { month: '2026-11', count: 4 }, { month: '2026-unk', count: 8 },
        { month: '2025-14', count: 5 }, { month: '2026-08', count: 1 },
    ];
    assert.equal(ctx.defaultMonthForDate(index, '2026-12-12'), '2026-11');
    assert.equal(ctx.defaultMonthForDate(index, '2026-01-01'), 'all');
});

test('quality counts only advertise a global result size for filters covered by the precomputed mask', () => {
    const { ctx, state } = dashboard();
    for (const file of ['paper-card.js', 'filters.js']) {
        const src = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
        vm.runInContext(src.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), ctx);
    }
    const nodes = {
        qualityCombosData: { textContent: '{"0100":17064}' },
        qualityCountValue: { dataset: { defaultCount: '28910' } },
        qualitySubDetail: { dataset: {} },
    };
    const appended = [];
    ctx.window = {};
    ctx.document.getElementById = id => nodes[id];
    ctx.document.createElement = () => ({ dataset: {}, append(...items) { appended.push(...items); } });
    ctx.dom.resultsCount = { innerHTML: '' };
    ctx.dom.papersContainer = { replaceChildren() {}, appendChild(item) { appended.push(item); } };
    for (const name of ['updateStatusButtonCounts', 'updateLanguageButtonCounts', 'updatePDFButtonCounts',
        'updateCategoryButtonCounts', 'updateSummaryActionStates', 'renderExtraFilters', 'saveStateToURL', 'loadMorePapers']) {
        ctx[name] = () => {};
    }
    Object.assign(state, {
        currentStatus: 'published', dataLoadStatus: 'ready', loadedMonth: '2026-12',
        searchTerm: '', allPapersData: [{ id: 'zh', title: '流体' }, { id: 'en', title: 'Fluid' }],
    });
    ctx.filterAndSortPapers();
    assert.match(ctx.dom.resultsCount.innerHTML, /查看全库 .*17064/);
    state.currentLanguage = 'zh';
    ctx.filterAndSortPapers();
    assert.equal(state.filteredPapers.length, 1);
    assert.match(ctx.dom.resultsCount.innerHTML, /当前月匹配 1 篇.*data-expand-all-months/);
    assert.doesNotMatch(ctx.dom.resultsCount.innerHTML, /17064/);
    assert.equal(nodes.qualityCountValue.textContent, '1');
    assert.doesNotMatch(nodes.qualitySubDetail.textContent, /17064/);
    state.failedMonths = ['2026-11'];
    ctx.updateQualityCard();
    assert.equal(nodes.qualityCountValue.textContent, '—');
    state.failedMonths = [];
    state.currentLanguage = 'en';
    state.allPapersData = state.allPapersData.slice(0, 1);
    ctx.filterAndSortPapers();
    assert.equal(state.filteredPapers.length, 0);
    assert.ok(appended.some(item => item.dataset.expandAllMonths));
    assert.ok(appended.every(item => !/17064/.test(item.textContent)));
});

test('only filters retained across all months restrict the quality estimate', () => {
    const { ctx, state } = dashboard();
    state.currentStatus = 'published';
    state.extraFilters.window = '30';
    assert.equal(ctx.getActiveQualityScope().hasAdditionalFilters, false);
    for (const extra of ['tier', 'source', 'saved', 'unread', 'kw']) {
        state.extraFilters = { [extra]: '1' };
        assert.equal(ctx.getActiveQualityScope().hasAdditionalFilters, true, extra);
    }
    state.extraFilters = { code: '1' };
    assert.equal(ctx.getActiveQualityScope().hasAdditionalFilters, false);
    state.currentPdf = 'missing';
    assert.equal(ctx.getActiveQualityScope().hasAdditionalFilters, true);
    state.currentPdf = 'available';
    state.currentStatus = 'preprint';
    assert.equal(ctx.getActiveQualityScope().hasAdditionalFilters, true);
});

test('filtered 30-day totals never compare a matching subset to the whole archive', () => {
    const { ctx, state, month } = dashboard('2026-12-12', '2026-12-12');
    Object.assign(state, {
        dataLoadStatus: 'ready', currentMonth: 'all', loadedMonth: 'all',
        currentLanguage: 'zh', extraFilters: { window: '30' }, filteredPapers: [{ id: 'zh' }],
    });
    state.monthsCache['2026-12'] = [
        { id: 'zh', published: '2026-12-02' }, { id: 'en', published: '2026-12-01' },
    ];
    ctx.updateMonthCard();
    assert.equal(month.querySelector('.summary-value').textContent, '1');
    assert.match(month.querySelector('.summary-detail').textContent, /窗口共 2 篇/);
    assert.doesNotMatch(month.querySelector('.summary-compare').textContent, /较前/);
    state.failedMonths = ['2026-11'];
    ctx.updateMonthCard();
    assert.equal(month.querySelector('.summary-value').textContent, '—');
    state.failedMonths = [];
    state.currentLanguage = 'all';
    ctx.updateMonthCard();
    assert.match(month.querySelector('.summary-compare').textContent, /较前 30 天 \+2 篇/);
});

test('unknown month buckets show their own totals and cannot navigate from a fictitious month', () => {
    const { ctx, state, month } = dashboard();
    Object.assign(state, {
        defaultMonth: '2026-12', currentMonth: '2026-unk', loadedMonth: '2026-unk',
        monthExplicit: true, dataLoadStatus: 'ready', filteredPapers: [{ id: 'zh' }],
    });
    state.monthsIndex.push({ month: '2026-unk', count: 137 });
    ctx.dom.monthlyPicker = {};
    const buttons = { monthPrevBtn: {}, monthNextBtn: {} };
    ctx.document.getElementById = id => buttons[id];
    ctx.updateMonthCard();
    assert.equal(String(month.querySelector('.summary-value').textContent), '137');
    assert.match(month.querySelector('.summary-label').textContent, /月份未详/);
    assert.match(month.querySelector('.summary-detail').textContent, /2026 年/);
    assert.doesNotMatch(month.querySelector('.summary-compare').textContent, /上月/);
    assert.equal(ctx.summaryActionIsActive('month'), true);
    assert.equal(ctx.dom.monthlyPicker.value, '');
    for (const button of Object.values(buttons)) assert.equal(button.disabled, true);
    state.currentLanguage = 'zh';
    ctx.updateMonthCard();
    assert.equal(month.querySelector('.summary-value').textContent, '1');
    state.currentMonth = '2026-12';
    state.currentLanguage = 'all';
    ctx.updateMonthCard();
    assert.equal(ctx.dom.monthlyPicker.value, '2026-12');
    for (const button of Object.values(buttons)) assert.equal(button.disabled, false);
});

test('active publication day and month distinguish matches from unfiltered totals', () => {
    const { ctx, state, day, month } = dashboard();
    Object.assign(state, {
        currentDate: '2026-12-11', loadedMonth: '2026-12', dataLoadStatus: 'ready',
        currentLanguage: 'zh', filteredPapers: [],
    });
    state.monthsCache['2026-12'] = [
        { id: 'en', published: '2026-12-11' }, { id: 'zh', published: '2026-12-01' },
    ];
    ctx.updateTodayCount();
    assert.equal(day.querySelector('.summary-value').textContent, '0');
    assert.match(day.querySelector('.summary-detail').textContent, /当日共 1 篇/);
    state.currentDate = '';
    state.monthExplicit = true;
    state.filteredPapers = [state.monthsCache['2026-12'][1]];
    ctx.updateMonthCard();
    assert.equal(month.querySelector('.summary-value').textContent, '1');
    assert.match(month.querySelector('.summary-detail').textContent, /当月共 2 篇/);
    assert.doesNotMatch(month.querySelector('.summary-compare').textContent, /较上月/);
    state.monthsIndex[0].count = 703;
    ctx.updateMonthCard();
    assert.match(month.querySelector('.summary-compare').textContent, /0\.14%/);
    state.monthExplicit = false;
    ctx.updateMonthCard();
    assert.equal(String(month.querySelector('.summary-value').textContent), '703');
});

test('month-precision placeholders cannot suppress the empty-day message or promise unfiltered results', () => {
    const { ctx, state } = dashboard();
    const src = fs.readFileSync(path.join(__dirname, '../scripts/templates/filters.js'), 'utf8');
    vm.runInContext(src.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), ctx);
    Object.assign(state, {
        currentDate: '2026-12-01', currentLanguage: 'zh', dataLoadStatus: 'ready',
        allPapersData: [{ id: 'monthOnly', published: '2026-12-01', date_precision: 'month' }],
    });
    const appended = [];
    ctx.document.createElement = () => ({ dataset: {}, append(...items) { appended.push(...items); } });
    ctx.dom.papersContainer = { appendChild(item) { appended.push(item); } };
    ctx.renderEmptyResults();
    const expand = appended.find(item => item.id === 'show-month-results');
    assert.ok(expand);
    assert.doesNotMatch(expand.textContent, /全部|1 篇/);
    assert.ok(appended.some(item => /暂无发表记录/.test(item.textContent)));
});

test('failed filtered weekly and ingestion cards never fall back to unfiltered totals', () => {
    const { ctx, state, day } = dashboard('2026-12-12', '2026-12-12');
    const value = day.querySelector('.summary-value');
    const lookup = ctx.document.getElementById;
    ctx.document.getElementById = id => id === 'seenCountsData' ? { textContent: '{"2026-12-12":9}' } : lookup(id);
    Object.assign(state, { currentMonth: 'all', currentLanguage: 'zh', filteredPapers: [] });
    for (const [extraFilters, currentSeenDate] of [[{ window: '7' }, ''], [{ seen_window: '7' }, ''], [{}, '2026-12-12']]) {
        Object.assign(state, { extraFilters, currentSeenDate, dataLoadStatus: 'loading', loadedMonth: null });
        ctx.updateTodayCount();
        assert.equal(value.textContent, '…');
        state.dataLoadStatus = 'ready';
        state.failedMonths = ['2026-12'];
        ctx.updateTodayCount();
        assert.equal(value.textContent, '—');
        state.loadedMonth = 'all';
        state.failedMonths = [];
        ctx.updateTodayCount();
        assert.equal(value.textContent, '0');
    }
    state.currentLanguage = 'all';
    ctx.updateTodayCount();
    assert.equal(value.textContent, '9');
});

test('partial months cannot supply a scoped quality or radar total, but a completed zero is valid', () => {
    const { ctx, state } = dashboard();
    const nodes = {
        qualityCombosData: { textContent: '{"0100":17064}' },
        qualityCountValue: { dataset: { defaultCount: '28910' } },
        qualitySubDetail: { dataset: {} },
        radarCountValue: { dataset: { defaultCount: '7094' } },
        radarSubDetail: { dataset: {} },
    };
    ctx.document.getElementById = id => nodes[id];
    const chip = { dataset: { quickCat: '前沿算法 / 示例', catCount: '8', catShort: '示例' } };
    ctx.document.querySelectorAll = () => [chip];
    ctx.document.querySelector = () => null;
    Object.assign(state, {
        currentMonth: 'all', extraFilters: { window: '30' }, dataLoadStatus: 'ready',
        currentStatus: 'published', filteredPapers: [{ id: 'partial' }], failedMonths: ['2026-11'],
    });
    ctx.updateQualityCard();
    assert.equal(nodes.qualityCountValue.textContent, '—');
    for (const category of ['流体力学 / 智能CFD', chip.dataset.quickCat]) {
        state.currentCategory = category;
        ctx.updateRadarCard();
        assert.equal(nodes.radarCountValue.textContent, '—');
    }
    Object.assign(state, { failedMonths: [], filteredPapers: [], loadedMonth: 'all' });
    ctx.updateRadarCard();
    assert.equal(nodes.radarCountValue.textContent, '0');
    state.currentCategory = 'all';
    ctx.updateQualityCard();
    assert.equal(nodes.qualityCountValue.textContent, '0');
});
