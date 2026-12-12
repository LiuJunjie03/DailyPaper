const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function storage() {
    const records = new Map();
    return {
        getItem(key) { return records.get(key) ?? null; },
        setItem(key, value) { records.set(key, value); },
        clear() { records.clear(); },
        read(key) { return JSON.parse(this.getItem('dailypaper.' + key) || '[]').sort(); },
    };
}

function element(props = {}) {
    const listeners = {}, classes = new Set();
    return {
        classList: {
            contains: name => classes.has(name), add: name => classes.add(name), remove: name => classes.delete(name),
            toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
        },
        addEventListener(name, fn) { (listeners[name] ||= []).push(fn); },
        fire(name, event = {}) { for (const fn of listeners[name] || []) fn.call(this, event); },
        setAttribute(name, value) { this[name] = String(value); },
        ...props,
    };
}

function tab(localStorage, locks) {
    const notices = [], copies = [], opens = [];
    const papers = element(), elements = { 'papers-container': papers, copyDoiBtn: element() };
    for (const id of ['shortcutModal', 'scoringModal', 'galleryTimelineModal']) {
        elements[id] = element({ hidden: true });
    }
    const window = element({ localStorage, location: { href: 'https://example.org/' }, isSecureContext: true });
    const document = element({
        getElementById: id => elements[id], querySelector: () => null, querySelectorAll: () => [],
    });
    const state = {
        allPapersData: [{ id: 'A', doi: '10.5555/A' }, { id: 'B' }, { id: 'C', arxiv_id: '2607.00001' }],
        extraFilters: {}, selectedPaperIds: new Set(), loadedCount: 3, focusedCardIndex: -1,
    };
    state.filteredPapers = state.allPapersData;
    const cards = state.allPapersData.map(({ id }) => {
        const card = element({ dataset: { paperId: id } });
        const controls = {};
        for (const selector of ['.favorite-paper', '.toggle-read-btn', '.paper-title a', '.read-badge']) {
            const control = element({
                tagName: 'BUTTON',
                closest(s) {
                    if (s === '.paper-card') return card;
                    if (s === selector || (s === '[data-toggle-read]' && selector === '.toggle-read-btn')
                        || (s === '.paper-title a, [data-paper-pdf]' && selector === '.paper-title a')) return this;
                    return null;
                },
                click() {
                    if (selector === '.paper-title a') opens.push(id);
                    papers.fire('click', { target: this });
                },
            });
            if (selector === '.paper-title a') control.href = 'https://example.org/' + id;
            controls[selector] = control;
        }
        card.querySelector = s => controls[s] || null;
        return card;
    });
    papers.querySelectorAll = selector => selector === '.paper-card' ? cards : [];
    const context = vm.createContext({
        document, window, localStorage, state, dom: {}, setTimeout, clearTimeout,
        navigator: { locks, clipboard: { async writeText(text) { copies.push(text); } } },
        alert: message => notices.push(message), debugLog() {}, renderExtraFilters() {}, loadMonthsIndex() {},
        filterAndSortPapers() {
            state.filteredPapers = state.allPapersData.filter(p =>
                (!state.extraFilters.saved || state.favorites.has(p.id)) && (!state.extraFilters.unread || !state.readPapers.has(p.id)));
        },
    });
    for (const name of ['utils.js', 'main.js']) {
        const text = fs.readFileSync(path.join(__dirname, '../scripts/templates', name), 'utf8');
        vm.runInContext(text.replace(/^import .*;$/gm, '').replace(/^export /gm, ''), context);
    }
    return {
        context, state, document, cards, elements, notices, copies, opens,
        click: (index, selector) => cards[index].querySelector(selector).click(),
        key: key => document.fire('keydown', { key, preventDefault() {} }),
        sync: key => window.fire('storage', { key: key && 'dailypaper.' + key, storageArea: localStorage }),
    };
}

for (const [key, flag, selector, field] of [['favorites', 'saved', '.favorite-paper', 'favorites'], ['read', 'unread', '.toggle-read-btn', 'readPapers']]) {
    test(key + ' merges stale tab changes and handles removals, filtered views and clear()', () => {
        const store = storage(), a = tab(store), b = tab(store);
        a.click(0, selector);
        b.click(1, selector); // Storage event for A is still queued.
        assert.deepEqual(store.read(key), ['A', 'B']);
        a.sync(key);
        assert.deepEqual([...a.state[field]].sort(), ['A', 'B']);
        assert.equal(a.cards[1].querySelector(selector)['aria-pressed'], 'true');
        a.click(0, selector);
        b.click(2, selector);
        assert.deepEqual(store.read(key), ['B', 'C']);
        a.state.extraFilters[flag] = '1';
        a.sync(key);
        assert.deepEqual(a.state.filteredPapers.map(p => p.id), key === 'read' ? ['A'] : ['B', 'C']);
        store.clear();
        a.sync(null);
        assert.equal(a.state[field].size, 0);
    });
}

test('a queued write re-reads the latest shared record before committing', async () => {
    const store = storage(), queue = [];
    const locks = { request(name, fn) { queue.push(fn); return Promise.resolve(); } };
    const a = tab(store, locks), b = tab(store, locks);
    a.click(0, '.favorite-paper');
    b.click(1, '.favorite-paper');
    assert.equal(queue.length, 2);
    await queue[1]();
    await queue[0]();
    assert.deepEqual(store.read('favorites'), ['A', 'B']);
});

test('alias migration retains additions made in another tab', () => {
    const store = storage();
    store.setItem('dailypaper.favorites', '["legacy"]');
    const a = tab(store), b = tab(store);
    b.click(1, '.favorite-paper');
    a.state.favorites.delete('legacy');
    a.state.favorites.add('A');
    a.context.localPaperIDs('favorites', a.state.favorites);
    assert.deepEqual(store.read('favorites'), ['A', 'B']);
});

test('quota failure is visible, keeps session changes and retries on the next edit', () => {
    const store = storage(), a = tab(store), write = store.setItem;
    store.setItem = () => { throw new Error('quota'); };
    a.click(0, '.favorite-paper');
    assert.equal(a.state.favorites.has('A'), true);
    assert.match(a.notices.at(-1) || '', /当前页面|本页/);
    store.setItem = write;
    a.click(1, '.favorite-paper');
    assert.deepEqual(store.read('favorites'), ['A', 'B']);
});

test('dialogs block paper shortcuts and keep focus away from the search field', () => {
    const a = tab(storage());
    for (const id of ['shortcutModal', 'scoringModal', 'galleryTimelineModal']) {
        a.elements[id].hidden = false;
        for (const key of ['f', 'd', 'e', '/']) a.key(key);
        assert.deepEqual([...a.state.favorites], []);
        assert.deepEqual([...a.state.readPapers], []);
        assert.deepEqual(a.opens, []);
        a.elements[id].hidden = true;
    }
});

test('focus follows the actual card on Tab, W/S and DOM reorder', () => {
    const a = tab(storage());
    a.document.activeElement = a.cards[1].querySelector('.favorite-paper');
    a.elements['papers-container'].fire('focusin', { target: a.document.activeElement });
    a.key('f');
    assert.deepEqual([...a.state.favorites], ['B']);
    a.key('s');
    a.key('e');
    assert.deepEqual([...a.state.readPapers], ['C']);
    a.cards.reverse();
    a.key('d');
    assert.deepEqual(a.opens, ['C']);
});

test('mixed DOI and arXiv copy reports papers without identifiers separately', async () => {
    const a = tab(storage());
    a.state.selectedPaperIds = new Set(['A', 'B', 'C']);
    a.elements.copyDoiBtn.fire('click', { preventDefault() {} });
    await new Promise(resolve => setImmediate(resolve));
    assert.match(a.copies[0], /10\.5555\/A/);
    assert.match(a.copies[0], /2607\.00001/);
    assert.match(a.notices.at(-1), /1 篇.*(?:标识|DOI)/);
});
