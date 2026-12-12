const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function setup() {
    const handlers = {}, links = [], blobs = [], notices = [], copies = [], appended = new Set();
    const elements = {};
    for (const id of ['exportBtn', 'copyDoiBtn', 'exportBib', 'exportRis', 'papers-container']) {
        elements[id] = { addEventListener(event, fn) { handlers[id + ':' + event] = fn; } };
    }
    const paper = id => ({
        id, title: 'Paper ' + id, month: '2026-11', doi: '10.5555/' + id, pdf_url: 'https://example.org/' + id + '.pdf',
    });
    const a = paper('A'), b = paper('B'), c = paper('C');
    const state = {
        allPapersData: [b], selectedPaperIds: new Set(['A', 'B', 'C']), extraFilters: {},
        monthsCache: { '2026-11': [a, b] }, frontierCache: [{ ...b }, c],
    };
    const document = {
        getElementById: id => elements[id], querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
        createElement: tag => tag === 'a' ? { click() { links.push(this.href); } } : { select() {} },
        body: { appendChild: node => appended.add(node), removeChild: node => appended.delete(node) },
    };
    const context = vm.createContext({
        document, state, dom: {}, alert: message => notices.push(message),
        window: { isSecureContext: true, location: { href: 'https://example.org/' } },
        navigator: { clipboard: { async writeText(text) { copies.push(text); } } },
        URL: class extends URL { static createObjectURL(blob) { blobs.push(blob); return 'blob:export'; } static revokeObjectURL() {} },
        Blob, setTimeout: (fn, ms) => setTimeout(fn, 0), clearTimeout, loadMonthsIndex() {}, debugLog() {},
        filterAndSortPapers() { state.visible = state.allPapersData.filter(p => !state.readPapers.has(p.id)); },
    });
    for (const file of ['utils.js', 'paper-card.js', 'dashboard.js', 'main.js']) {
        const text = fs.readFileSync(path.join(__dirname, '../scripts/templates', file), 'utf8');
        vm.runInContext(text.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), context);
    }
    const click = (id, event = { preventDefault() {} }) => handlers[id + ':click'](event);
    return { state, context, document, click, copies, links, blobs, notices, appended };
}

test('PDF, DOI, BibTeX and RIS resolve full selections across the current list, month and frontier caches', async () => {
    const { click, links, copies, blobs } = setup();
    await click('exportBtn');
    assert.deepEqual([...links].sort(), ['A', 'B', 'C'].map(id => 'https://example.org/' + id + '.pdf'));
    await click('copyDoiBtn');
    assert.deepEqual(copies[0].split('\n').slice(1).sort(), ['10.5555/A', '10.5555/B', '10.5555/C']);
    await click('exportBib');
    await click('exportRis');
    assert.equal(blobs.length, 2);
    for (const blob of blobs) {
        const text = await blob.text();
        assert.deepEqual(text.match(/Paper [ABC]/g).sort(), ['Paper A', 'Paper B', 'Paper C']);
    }
});

for (const id of ['exportBtn', 'copyDoiBtn', 'exportBib', 'exportRis']) {
    test(id + ' stops if one selected paper has not loaded', async () => {
        const { state, click, links, copies, blobs, notices } = setup();
        state.selectedPaperIds.add('not-loaded');
        await click(id);
        assert.deepEqual([links.length, copies.length, blobs.length], [0, 0, 0]);
        assert.match(notices.at(-1), /1 篇.*重试/);
        assert.equal(state.selectedPaperIds.size, 4);
    });
}

test('opening a paper with unread-only enabled preserves native navigation then refreshes results', async () => {
    const { state, click } = setup();
    state.extraFilters.unread = '1';
    const card = { dataset: { paperId: 'B' }, classList: { add() {} }, querySelector: () => null };
    const target = { closest: s => s === '.paper-card' ? card : s.includes('paper-title') ? target : null };
    click('papers-container', { target, preventDefault: () => assert.fail('must preserve native navigation') });
    assert.equal(state.visible, undefined);
    await new Promise(resolve => setTimeout(resolve, 5));
    assert.ok(state.readPapers.has('B'));
    assert.equal(state.visible?.length, 0);
});

test('midnight or returning to the page refreshes once, preserving explicit selections', () => {
    const { context, document, state } = setup();
    let today = '2026-12-12', timer, refreshed = 0, loaded = 0;
    state.currentDate = '2026-07-17';
    state.dataLoadStatus = 'ready';
    context.localToday = () => today;
    context.window.setTimeout = fn => { timer = fn; return 1; };
    context.window.clearTimeout = () => {};
    document.addEventListener = (type, fn) => { if (type === 'visibilitychange') document.resume = fn; };
    context.updateTodayCount = () => refreshed++;
    context.updateMonthCard = () => {};
    context.loadMonthData = month => { assert.equal(month, 'all'); loaded++; };
    context.watchCalendarDay();
    today = '2026-12-13';
    timer();
    document.resume();
    assert.equal(refreshed, 1);
    assert.equal(state.currentDate, '2026-07-17');
    state.currentDate = '';
    state.extraFilters.window = '7';
    today = '2027-01-01';
    document.resume();
    assert.equal(loaded, 1);
});

function crossYear(overrides = {}) {
    const { context, document, state } = setup();
    const loads = [];
    let today = '2026-12-31';
    Object.assign(state, {
        monthsIndex: [
            { month: '2027-02', count: 30 }, { month: '2027-unk', count: 1 },
            { month: '2027-01', count: 79 }, { month: '2026-12', count: 703 },
        ],
        currentMonth: '2026-12', defaultMonth: '2026-12', loadedMonth: '2026-12',
        currentLanguage: 'zh', ...overrides,
    });
    context.localToday = () => today;
    context.window.setTimeout = () => 1;
    context.window.clearTimeout = () => {};
    document.addEventListener = (type, fn) => { if (type === 'visibilitychange') document.resume = fn; };
    context.loadMonthData = month => loads.push(month);
    context.watchCalendarDay();
    today = '2027-01-01';
    document.hidden = true;
    document.resume();
    assert.equal(loads.length, 0);
    document.hidden = false;
    document.resume();
    document.resume();
    assert.equal(state.defaultMonth, '2027-01');
    assert.equal(state.currentLanguage, 'zh');
    return { state, loads };
}

test('new year advances an implicit home month once and keeps active filters', () => {
    const { state, loads } = crossYear();
    assert.equal(state.currentMonth, '2027-01');
    assert.deepEqual(loads, ['2027-01']);
});

test('new year keeps fixed dates, explicit months, searches and frontier results', () => {
    for (const scope of [
        { monthExplicit: true },
        { currentDate: '2026-12-12' },
        { currentMonth: 'all', currentSeenDate: '2026-12-12' },
        { currentMonth: 'all', extraFilters: { seen_window: '7' } },
        { currentMonth: 'all', searchTerm: 'fluid', scopeEscalatedFrom: { month: '2026-12', monthExplicit: false } },
        { loadedMonth: 'frontier' },
    ]) {
        const { state, loads } = crossYear(scope);
        assert.deepEqual(loads, []);
        if (scope.loadedMonth !== 'frontier') assert.equal(state.currentMonth, scope.currentMonth || '2026-12');
        if (scope.searchTerm) assert.equal(state.scopeEscalatedFrom.month, '2027-01');
    }
    const { state, loads } = crossYear({ currentMonth: 'all', extraFilters: { window: '30' } });
    assert.deepEqual(loads, ['all']);
    assert.equal(state.extraFilters.window, '30');
});

for (const fallback of [() => false, () => { throw new Error('denied'); }, undefined]) {
    test('clipboard fallback failure is reported and temporary nodes removed: ' + String(fallback), async () => {
        const { context, document, notices, appended } = setup();
        context.navigator.clipboard.writeText = async () => { throw new Error('blocked'); };
        document.execCommand = fallback;
        await context.copyTextWithFeedback('payload', 'success');
        assert.equal(appended.size, 0);
        assert.match(notices.at(-1), /复制失败/);
    });
}
