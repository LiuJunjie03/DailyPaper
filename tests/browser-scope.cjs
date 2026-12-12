const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const frontier = '前沿算法 / 闭环与后验训练 (SITL)';
function setup() {
    const handlers = {};
    const documentClicks = [];
    const element = name => ({ addEventListener(type, handler) { handlers[name + ':' + type] = handler; } });
    const categoryBar = element('category');
    const elements = { 'papers-container': element('papers'), clearAllBtn: element('clear'), selectedCount: {}, searchInput: element('search'),
        myFavorites: element('favorites'), dailyDatePicker: element('date') };
    const location = { href: 'https://example.org/', hash: '', pathname: '/' };
    const state = {
        currentMonth: '2026-12', defaultMonth: '2026-12', monthExplicit: false, currentCategory: 'all',
        currentPdf: 'all', currentStatus: 'all', currentLanguage: 'all', currentSort: 'date-desc',
        monthsIndex: [{ month: '2026-12', count: 1 }, { month: '2026-11', count: 1 }],
        monthsCache: { '2026-12': [{ id: 'A' }], '2026-11': [{ id: 'B' }] },
        frontierCache: [{ id: 'B', tags: [frontier] }], selectedPaperIds: new Set(),
        allPapersData: [], filteredPapers: [], extraFilters: {}, searchTerm: '',
    };
    function writeURL(_, __, url) { location.hash = url.startsWith('#') ? url : ''; }
    const app = vm.createContext({
        state, dom: {}, window: { location }, history: { pushState: writeURL, replaceState: writeURL },
        document: {
            querySelectorAll: () => [], querySelector: selector => selector === '.category-filters' ? categoryBar : null,
            addEventListener(type, fn) {
                if (type === 'click') documentClicks.push(fn);
                if (type === 'keydown') handlers.keydown = fn;
            },
            getElementById: id => elements[id] || null,
        },
        URLSearchParams, AbortController, setTimeout, clearTimeout,
        syncMonthControls() {}, getLatestSeenDate: () => '2026-12-12', getMinSeenDate: () => '2026-01-01',
    });
    function load(file) {
        const text = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
        vm.runInContext(text.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), app);
    }
    load('utils.js');
    load('filters.js');
    load('dashboard.js');
    app.syncMonthControls = () => {};
    load('data-loader.js');
    app.localToday = () => '2026-12-12';
    app.loadMonthsIndex = () => {}; // Supply a fully cached index and drive history explicitly.
    app.filterAndSortPapers = () => app.saveStateToURL();
    load('main.js');
    const navigate = hash => { location.hash = hash; return app.applyLocationHashToState(); };
    const category = value => handlers['category:click']({
        target: { closest: selector => selector === '.category-btn' ? { dataset: { category: value } } : null },
    });
    const click = (selector, dataset) => Promise.all(documentClicks.map(fn => fn({
        target: { closest: name => name === selector ? { dataset } : null },
        detail: 0, stopPropagation() {},
    })));
    return { app, handlers, state, location, navigate, category, click };
}

async function checkRoundTrip(ctx, expected) {
    const { state, location, navigate } = ctx;
    assert.equal(state.loadedMonth, expected, location.hash);
    const ids = Array.from(state.allPapersData, p => p.id);
    await navigate(location.hash);
    assert.equal(state.loadedMonth, expected, location.hash);
    assert.deepEqual(Array.from(state.allPapersData, p => p.id), ids);
}

test('clearing time filters restores the scope of the remaining filters and matches URL replay', async () => {
    const cat = 'category=' + encodeURIComponent(frontier);
    for (const [hash, key, expected] of [
        ['#month=2026-11&q=flow', 'month', 'all'],
        ['#month=2026-11&saved=1', 'month', 'all'],
        ['#date=2026-11-10&kw=flow', 'date', 'all'],
        ['#date=2026-11-10&q=flow', 'date', 'all'],
        ['#month=2026-11&' + cat, 'month', 'frontier'],
        ['#month=2026-11&q=a', 'month', '2026-12'],
        ['#month=2026-11&q=flow&' + cat, 'month', 'all'],
    ]) {
        const ctx = setup();
        await ctx.navigate(hash);
        await ctx.app.clearFilterByKey(key);
        await checkRoundTrip(ctx, expected);
    }
});

test('clearing a date via the picker or a summary reset respects search and frontier scopes', async () => {
    const ctx = setup();
    for (const [filter, expected] of [['q=flow', 'all'], ['category=' + encodeURIComponent(frontier), 'frontier']]) {
        await ctx.navigate('#date=2026-11-10&' + filter);
        await ctx.handlers['date:change'].call({ value: '' });
        await checkRoundTrip(ctx, expected);
        await ctx.navigate('#date=2026-11-10&' + filter);
        await ctx.click('[data-reset-bento]', { resetBento: 'day' });
        await checkRoundTrip(ctx, expected);
        await ctx.navigate('#month=2026-11&' + filter);
        await ctx.click('[data-reset-bento]', { resetBento: 'month' });
        await checkRoundTrip(ctx, expected);
    }
});

test('obsolete share filters never act like English or missing PDF, and undated months are still usable', async () => {
    const { state, navigate } = setup();
    await navigate('#month=2026-13&language=other&pdf=gone&sort=old&special=expired');
    assert.deepEqual([state.currentMonth, state.monthExplicit, state.currentLanguage, state.currentPdf,
        state.currentSort, state.currentSpecial], ['2026-12', false, 'all', 'all', 'date-desc', '']);
    state.monthsIndex.push({ month: '2026-unk', count: 1 });
    state.monthsCache['2026-unk'] = [{ id: 'C' }];
    await navigate('#month=2026-unk&language=zh&pdf=missing&sort=influence-desc&special=early-access');
    assert.deepEqual([state.loadedMonth, state.monthExplicit, state.currentLanguage, state.currentPdf,
        state.currentSort, state.currentSpecial], ['2026-unk', true, 'zh', 'missing', 'influence-desc', 'early-access']);
});

test('history navigation cancels pending input and starts a new search history entry', async () => {
    const { app, location, state, handlers, navigate } = setup();
    await navigate('#month=2026-12');
    const timers = new Set();
    app.setTimeout = callback => { timers.add(callback); return callback; };
    app.clearTimeout = callback => timers.delete(callback);
    const type = value => {
        app.dom.searchInput.value = value;
        handlers['search:input'].call(app.dom.searchInput);
    };
    const flush = () => { for (const fn of timers) fn(); timers.clear(); };
    const searches = [];
    app.applySearchQueryChange = () => { searches.push([state.searchTerm, state.pendingHistoryPush]); };
    type('fast');
    location.hash = '#month=2026-11&q=flow';
    app.handleBrowserHistoryNavigation();
    await Promise.resolve();
    flush();
    assert.deepEqual(searches, []);
    assert.equal(state.searchTerm, 'flow');
    type('air');
    flush();
    assert.deepEqual(searches, [['air', true]]);
});

test('explicit navigation discards a pending share link after a partial download', async () => {
    const ctx = setup();
    await ctx.navigate('#month=all');
    ctx.state.focusPaperId = 'missing-paper';
    ctx.state.failedMonths = ['2026-11'];
    await ctx.click('[data-quick-month]', { quickMonth: 'current' });
    assert.equal(ctx.state.focusPaperId, '');
    assert.equal(ctx.state.currentMonth, '2026-12');
});

test('a deliberate home month selection can narrow search or frontier, then release it', async () => {
    const ctx = setup();
    for (const [filter, expected] of [['q=flow', 'all'], ['category=' + encodeURIComponent(frontier), 'frontier']]) {
        await ctx.navigate('#' + filter);
        await ctx.click('[data-quick-month]', { quickMonth: 'current' });
        assert.match(ctx.location.hash, /month=2026-12/);
        await checkRoundTrip(ctx, '2026-12');
        await ctx.click('[data-quick-month]', { quickMonth: 'current' });
        await checkRoundTrip(ctx, expected);
        await ctx.navigate('#month=2026-11&' + filter);
        await ctx.app.selectCalendarMonth('2026-12');
        await checkRoundTrip(ctx, '2026-12');
    }
});

test('a single ASCII query does not keep all months after the last keyword or saved filter is removed', async () => {
    for (const [filter, key] of [['kw=flow', 'kw'], ['saved=1', 'saved']]) {
        const ctx = setup();
        await ctx.navigate('#q=a&' + filter);
        await ctx.app.clearFilterByKey(key);
        await checkRoundTrip(ctx, '2026-12');
        await ctx.navigate('#q=a&' + filter);
        if (key === 'saved') await ctx.handlers['favorites:click']();
        else await ctx.handlers['papers:click']({ target: { closest: selector => selector === '.paper-card'
            ? { dataset: { paperId: 'A' } } : selector === '[data-card-keyword]' ? { dataset: { cardKeyword: 'flow' } } : null } });
        await checkRoundTrip(ctx, '2026-12');
        await ctx.navigate('#q=a&' + filter + '&category=' + encodeURIComponent(frontier));
        await ctx.app.clearFilterByKey(key);
        await checkRoundTrip(ctx, 'frontier');
    }
});

test('shortcut D opens one native link and records the paper as read', () => {
    const { app, state, handlers } = setup();
    const opens = [];
    app.window.open = () => opens.push('window.open');
    const link = {
        href: 'https://example.org/paper',
        closest: selector => selector === '.paper-card' ? card : selector === '.paper-title a, [data-paper-pdf]' ? link : null,
        click() {
            opens.push('native');
            handlers['papers:click']({ target: link });
        },
    };
    const card = { dataset: { paperId: 'A' }, classList: { add() {} },
        querySelector: selector => selector === '.paper-title a' ? link : null };
    app.dom.papersContainer.querySelectorAll = () => [card];
    handlers.keydown({ key: 'D', preventDefault() {} });
    assert.equal(state.readPapers.has('A'), true);
    assert.deepEqual(opens, ['native']);
});

test('failed monthly abstract search refreshes the active results only', async () => {
    const { app, state, navigate } = setup();
    await navigate('#month=2026-11');
    app.window.LITE_MONTHS_ENABLED = true;
    state.searchTerm = 'flow';
    const renders = [];
    app.filterAndSortPapers = () => renders.push(state.currentMonth);
    app.hasMonthAbstractFailed = month => month === '2026-11';
    app.ensureMonthAbstracts = () => Promise.resolve(false);
    app.applySearchQueryChange();
    await Promise.resolve();
    assert.deepEqual(renders, ['2026-11', '2026-11']);
    app.applySearchQueryChange();
    state.currentMonth = '2026-12';
    await Promise.resolve();
    assert.deepEqual(renders, ['2026-11', '2026-11', '2026-11']);
});

test('frontier history can return to ordinary categories and enter again from cards', async () => {
    const { app, handlers, state, navigate, category } = setup();
    await navigate('#category=' + encodeURIComponent(frontier));
    assert.equal(state.loadedMonth, 'frontier');
    state.selectedPaperIds.add('B');
    await category('all');
    assert.equal(state.loadedMonth, '2026-12');
    assert.equal(state.allPapersData[0].id, 'A');
    state.selectedPaperIds.add('A');
    assert.deepEqual(Array.from(app.resolveSelectedPapers(), p => p.id).sort(), ['A', 'B']);
    await category(frontier);
    assert.equal(state.loadedMonth, 'frontier');
    await category('流体力学 / 智能CFD');
    assert.equal(state.loadedMonth, '2026-12');
    const card = { dataset: { paperId: 'A' } };
    const target = { closest: selector => selector === '.paper-card' ? card
        : selector === '[data-card-category]' ? { dataset: { cardCategory: frontier } } : null };
    await handlers['papers:click']({ target });
    assert.equal(state.loadedMonth, 'frontier');
    await navigate('#month=2026-11');
    await category(frontier);
    assert.equal(state.loadedMonth, '2026-11');
});

test('removing a frontier chip after a network fallback restores the default month', async () => {
    const ctx = setup();
    ctx.state.frontierCache = null;
    ctx.app.fetchSharedFrontier = async () => { throw new Error('frontier unavailable'); };
    await ctx.navigate('#category=' + encodeURIComponent(frontier));
    assert.equal(ctx.state.loadedMonth, 'all');
    await ctx.app.clearFilterByKey('category');
    await checkRoundTrip(ctx, '2026-12');
});

test('a single ASCII search stays scoped across history, typing and backspacing', async () => {
    const { app, state, location, navigate } = setup();
    await navigate('');
    state.searchTerm = 'a';
    await app.applySearchQueryChange();
    assert.equal(location.hash, '#q=a');
    await navigate(location.hash);
    assert.equal(state.loadedMonth, '2026-12');
    state.searchTerm = 'ab';
    await app.applySearchQueryChange();
    assert.equal(state.loadedMonth, 'all');
    state.searchTerm = 'a';
    await app.applySearchQueryChange();
    assert.equal(state.loadedMonth, '2026-12');
    for (const query of ['#q=流', '#month=all&q=a', '#q=a&kw=flow']) {
        await navigate(query);
        assert.equal(state.loadedMonth, 'all');
    }
    await navigate('#month=2026-11&q=ab');
    assert.equal(state.loadedMonth, '2026-11');
});

test('month and date-window changes keep selections, full index reconciliation prunes only absent papers', async () => {
    const { app, handlers, state, navigate } = setup();
    await navigate('#month=2026-11');
    state.selectedPaperIds.add('B');
    await navigate('#month=2026-12');
    state.selectedPaperIds.add('A');
    await navigate('#window=7');
    assert.deepEqual(Array.from(app.resolveSelectedPapers(), p => p.id).sort(), ['A', 'B']);
    state.selectedPaperIds.add('obsolete');
    await navigate('#month=all');
    assert.deepEqual([...state.selectedPaperIds].sort(), ['A', 'B']);
    handlers['clear:click']();
    assert.equal(state.selectedPaperIds.size, 0);
});
